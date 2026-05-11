from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta

import streamlit as st

from app.config import settings
from app.connectors.jaeger import JaegerConnector
from app.connectors.loki import LokiConnector
from app.connectors.prometheus import PrometheusConnector
from app.core.assembler import ContextAssembler
from app.core.dialogue import DialogueManager
from app.llm.client import LLMClient

_auth_log = logging.getLogger("sre_assistant.auth")

st.set_page_config(
    page_title="SRE Assistant",
    layout="wide",
)

def _pbkdf2(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 260_000
    ).hex()

def _verify_password(entered: str) -> bool:
    if not settings.auth_password_hash or not settings.auth_salt:
        return False
    computed = _pbkdf2(entered, settings.auth_salt)
    return hmac.compare_digest(computed, settings.auth_password_hash)

def _is_locked_out() -> bool:
    until = st.session_state.get("_auth_lockout_until", 0.0)
    return time.time() < until

def _remaining_lockout() -> int:
    until = st.session_state.get("_auth_lockout_until", 0.0)
    return max(0, int(until - time.time()))

def _record_failure() -> None:
    attempts: int = st.session_state.get("_auth_attempts", 0) + 1
    st.session_state._auth_attempts = attempts
    _auth_log.warning("Failed login attempt %d", attempts)
    if attempts >= settings.auth_max_attempts:
        st.session_state._auth_lockout_until = time.time() + settings.auth_lockout_seconds
        st.session_state._auth_attempts = 0
        _auth_log.warning(
            "Account locked for %d seconds after %d failed attempts",
            settings.auth_lockout_seconds,
            settings.auth_max_attempts,
        )


def _session_valid() -> bool:
    if not st.session_state.get("_authenticated"):
        return False
    if settings.auth_session_ttl > 0:
        login_at: float = st.session_state.get("_auth_login_at", 0.0)
        if time.time() - login_at > settings.auth_session_ttl:
            _invalidate_session()
            return False
    return True


def _invalidate_session() -> None:
    st.session_state._authenticated = False
    st.session_state.pop("_auth_login_at", None)


def _login_wall() -> bool:
    if not settings.auth_enabled:
        return True
    if _session_valid():
        return True

    st.markdown("## Вход в SRE Assistant")

    if _is_locked_out():
        st.error(
            f"Превышено число попыток входа. Повторите через {_remaining_lockout()} с."
        )
        return False

    with st.form("login_form", clear_on_submit=True):
        password = st.text_input("Пароль", type="password", label_visibility="collapsed")
        submitted = st.form_submit_button("Войти", use_container_width=True)

    if submitted:
        if _verify_password(password):
            st.session_state._authenticated = True
            st.session_state._auth_login_at = time.time()
            st.session_state._auth_attempts = 0
            _auth_log.info("Successful login")
            st.rerun()
        else:
            _record_failure()
            remaining = settings.auth_max_attempts - st.session_state.get("_auth_attempts", 0)
            st.error(f"Неверный пароль. Осталось попыток: {remaining}.")

    return False


if not _login_wall():
    st.stop()


if "dialogue" not in st.session_state:
    st.session_state.dialogue = None
if "messages" not in st.session_state:
    st.session_state.messages = []
if "context" not in st.session_state:
    st.session_state.context = ""
if "session_active" not in st.session_state:
    st.session_state.session_active = False
if "raw_metrics" not in st.session_state:
    st.session_state.raw_metrics = {}


with st.sidebar:
    st.title("Конфигурация")

    if settings.auth_enabled:
        if st.button("Выйти", use_container_width=True):
            _invalidate_session()
            st.rerun()
        st.divider()

    st.subheader("LLM (Ollama)")
    llm_url = st.text_input("Base URL", value=settings.llm_base_url)
    llm_model = st.text_input("Модель", value=settings.llm_model)

    st.subheader("Источники данных")
    loki_url = st.text_input("Grafana Loki URL", value=settings.loki_url)
    jaeger_url = st.text_input("Jaeger URL", value=settings.jaeger_url)
    prometheus_url = st.text_input("Prometheus URL", value=settings.prometheus_url)

    st.divider()
    st.subheader("Статус подключений")

    @st.cache_data(ttl=15)
    def check_connections(loki: str, jaeger: str, prom: str, llm: str) -> dict:
        return {
            "loki": LokiConnector(loki).health(),
            "jaeger": JaegerConnector(jaeger).health(),
            "prometheus": PrometheusConnector(prom).health(),
            "llm": LLMClient(base_url=llm + "/v1" if not llm.endswith("/v1") else llm).health(),
        }

    if st.button("Проверить"):
        statuses = check_connections(loki_url, jaeger_url, prometheus_url, llm_url)
        for name, ok in statuses.items():
            status = "OK" if ok else "ERR"
            st.write(f"[{status}] {name.capitalize()}")


def get_loki() -> LokiConnector:
    return LokiConnector(loki_url)


def get_jaeger() -> JaegerConnector:
    return JaegerConnector(jaeger_url)


def get_prometheus() -> PrometheusConnector:
    return PrometheusConnector(prometheus_url)


def get_llm() -> LLMClient:
    base = llm_url if llm_url.endswith("/v1") else llm_url + "/v1"
    return LLMClient(base_url=base, model=llm_model)


def make_tools(start: datetime, end: datetime) -> dict:
    loki = get_loki()
    jaeger = get_jaeger()
    prometheus = get_prometheus()

    def query_loki(service: str = "", query: str = "", minutes_back: int = 30) -> list:
        t_end = end
        t_start = end - timedelta(minutes=minutes_back)
        if query:
            return loki.query_range(query, t_start, t_end)
        return loki.query_errors(service, t_start, t_end)

    def query_logs_by_trace_id(trace_id: str, minutes_back: int = 60) -> list:
        t_end = end
        t_start = end - timedelta(minutes=minutes_back)
        return loki.query_by_trace_id(trace_id, t_start, t_end)

    def query_traces(service: str = "", minutes_back: int = 30, errors_only: bool = True) -> list:
        t_end = end
        t_start = end - timedelta(minutes=minutes_back)
        if errors_only:
            return jaeger.get_error_traces(service, t_start, t_end)
        return jaeger.get_traces(service, t_start, t_end)

    def query_metrics(promql: str = "", minutes_back: int = 30) -> list:
        t_end = end
        t_start = end - timedelta(minutes=minutes_back)
        return prometheus.query_range(promql, t_start, t_end)

    return {
        "query_loki": query_loki,
        "query_logs_by_trace_id": query_logs_by_trace_id,
        "query_traces": query_traces,
        "query_metrics": query_metrics,
    }


st.title("SRE Troubleshooting Assistant")
st.caption("Интерактивный ассистент диагностики инцидентов на базе LLM")

tab_main, tab_data, tab_rca = st.tabs(["Диалог", "Данные", "RCA-отчёт"])

with tab_main:
    col_setup, col_chat = st.columns([1, 2])

    with col_setup:
        st.subheader("Параметры инцидента")

        incident_desc = st.text_area(
            "Описание инцидента",
            placeholder="Например: API gateway возвращает 500 ошибки, latency выросла до 3с",
            height=100,
        )

        col_t1, col_t2 = st.columns(2)
        with col_t1:
            start_dt = st.date_input("Начало")
            start_time = st.time_input("Время", key="start_time")
        with col_t2:
            end_dt = st.date_input("Конец", key="end_dt")
            end_time = st.time_input("Время", key="end_time")

        start = datetime.combine(start_dt, start_time)
        end = datetime.combine(end_dt, end_time)

        try:
            available_services = get_loki().get_service_names()
        except Exception:
            available_services = []

        selected_services = st.multiselect(
            "Сервисы",
            options=available_services,
            placeholder="Оставьте пустым для всех сервисов",
        )

        if st.button("Начать анализ", type="primary", use_container_width=True):
            with st.spinner("Загружаю телеметрию..."):
                loki = get_loki()
                jaeger = get_jaeger()
                prometheus = get_prometheus()

                all_logs: list = []
                all_traces: list = []
                metrics_summary: dict = {}

                services_to_check = selected_services or available_services or []

                for svc in services_to_check[:5]:
                    try:
                        logs = loki.query_service_warnings_or_errors(svc, start, end)
                        if not logs:
                            logs = loki.query_service_logs(svc, start, end)
                        all_logs.extend(logs[:100])
                    except Exception:
                        pass
                    try:
                        traces = jaeger.get_error_traces(svc, start, end)
                        if not traces:
                            traces = jaeger.get_traces(svc, start, end, limit=20)
                        all_traces.extend(traces[:20])
                    except Exception:
                        pass
                    try:
                        metrics_summary[svc] = prometheus.build_service_summary(svc, start, end)
                    except Exception:
                        metrics_summary[svc] = {"service": svc, "up_status": "unknown", "up_targets": 0}

                if not all_logs:
                    try:
                        all_logs = loki.query_all_errors(start, end)
                    except Exception:
                        pass

                seen_logs: set = set()
                dedup_logs = []
                for entry in all_logs:
                    key = (entry.get("timestamp"), entry.get("message"))
                    if key not in seen_logs:
                        seen_logs.add(key)
                        dedup_logs.append(entry)
                all_logs = dedup_logs[-120:]

                seen_traces: set = set()
                dedup_traces = []
                for trace in sorted(all_traces, key=lambda x: x.get("duration_ms", 0), reverse=True):
                    tid = trace.get("trace_id")
                    if tid and tid not in seen_traces:
                        seen_traces.add(tid)
                        dedup_traces.append(trace)
                all_traces = dedup_traces[:20]

                error_patterns = LokiConnector.extract_error_patterns(all_logs)

                k8s_events: list = []
                node_resources: list = []
                try:
                    k8s_events = prometheus.get_kubernetes_events()
                except Exception:
                    pass
                try:
                    node_resources = prometheus.get_node_resources()
                except Exception:
                    pass

                assembler = ContextAssembler(mask_data=True)
                context = assembler.assemble(
                    logs=all_logs,
                    error_patterns=error_patterns,
                    traces=all_traces,
                    metrics=metrics_summary,
                    incident_description=incident_desc,
                    services=selected_services or None,
                    time_range=(start.isoformat(), end.isoformat()),
                    k8s_events=k8s_events or None,
                    node_resources=node_resources or None,
                )

                llm = get_llm()
                dm = DialogueManager(llm)
                tools = make_tools(start, end)
                dm.new_session(context, time_range=(start, end), tools=tools)

                st.session_state.dialogue = dm
                st.session_state.context = context
                st.session_state.messages = []
                st.session_state.session_active = True
                st.session_state.raw_logs = all_logs
                st.session_state.raw_traces = all_traces
                st.session_state.error_patterns = error_patterns
                st.session_state.raw_metrics = metrics_summary
                st.session_state.k8s_events = k8s_events
                st.session_state.node_resources = node_resources

            with st.spinner("LLM анализирует инцидент..."):
                try:
                    initial_response = dm.initial_analysis()
                    st.session_state.messages.append(
                        {"role": "assistant", "content": initial_response}
                    )
                except Exception as exc:
                    st.error(f"Ошибка LLM: {exc}")

            st.rerun()

    with col_chat:
        st.subheader("Диалог с ассистентом")

        if not st.session_state.session_active:
            st.info("Заполните параметры инцидента и нажмите **Начать анализ**.")
        else:
            chat_container = st.container(height=500)
            with chat_container:
                for msg in st.session_state.messages:
                    with st.chat_message(msg["role"]):
                        st.markdown(msg["content"])

            user_input = st.chat_input("Задайте уточняющий вопрос...")
            if user_input:
                st.session_state.messages.append(
                    {"role": "user", "content": user_input}
                )
                with st.spinner("Думаю..."):
                    try:
                        answer = st.session_state.dialogue.chat(user_input)
                        st.session_state.messages.append(
                            {"role": "assistant", "content": answer}
                        )
                    except Exception as exc:
                        st.error(f"Ошибка: {exc}")
                st.rerun()

with tab_data:
    if not st.session_state.session_active:
        st.info("Сначала запустите анализ инцидента.")
    else:
        import pandas as pd

        col_l, col_t = st.columns(2)

        with col_l:
            st.subheader("Логи (ошибки)")
            raw_logs = st.session_state.get("raw_logs", [])
            if raw_logs:
                df_logs = pd.DataFrame(raw_logs)
                df_logs["service"] = df_logs["labels"].apply(
                    lambda x: x.get("app", x.get("service_name", "?")) if isinstance(x, dict) else "?"
                )
                st.dataframe(
                    df_logs[["timestamp", "service", "message"]],
                    use_container_width=True,
                    height=400,
                )
                st.caption(f"Всего записей: {len(raw_logs)}")
            else:
                st.warning("Логи не загружены.")

            st.subheader("Паттерны ошибок")
            patterns = st.session_state.get("error_patterns", [])
            if patterns:
                df_pat = pd.DataFrame(patterns)
                st.dataframe(df_pat, use_container_width=True)

        with col_t:
            st.subheader("Трейсы")
            raw_traces = st.session_state.get("raw_traces", [])
            if raw_traces:
                df_traces = pd.DataFrame(raw_traces)
                st.dataframe(
                    df_traces[["trace_id", "root_operation", "duration_ms", "has_error", "services"]],
                    use_container_width=True,
                    height=320,
                )
                st.caption(f"Всего трейсов: {len(raw_traces)}")

                try:
                    import plotly.express as px
                    fig = px.histogram(
                        df_traces,
                        x="duration_ms",
                        color="has_error",
                        title="Распределение latency трейсов (мс)",
                        labels={"duration_ms": "Duration, ms", "has_error": "Ошибка"},
                    )
                    st.plotly_chart(fig, use_container_width=True)
                except Exception:
                    pass
            else:
                st.warning("Трейсы не загружены.")

            st.subheader("Метрики")
            raw_metrics = st.session_state.get("raw_metrics", {})
            if raw_metrics:
                metrics_rows = []
                for svc, info in raw_metrics.items():
                    metrics_rows.append({
                        "service": svc,
                        "up_status": info.get("up_status", "unknown"),
                        "up_targets": info.get("up_targets", 0),
                        "request_rate_points": len(info.get("request_rate", []) or []),
                        "latency_p95_points": len(info.get("latency_p95", []) or []),
                        "error_rate_points": len(info.get("error_rate", []) or []),
                    })
                st.dataframe(pd.DataFrame(metrics_rows), use_container_width=True, height=220)
            else:
                st.warning("Метрики не загружены.")

        st.subheader("Kubernetes события")
        k8s_evts = st.session_state.get("k8s_events", [])
        node_res = st.session_state.get("node_resources", [])
        if k8s_evts:
            st.dataframe(pd.DataFrame(k8s_evts), use_container_width=True, height=200)
        else:
            st.info("Kubernetes-события не обнаружены или Prometheus недоступен.")
        if node_res:
            st.dataframe(pd.DataFrame(node_res), use_container_width=True, height=150)

        st.subheader("Контекст для LLM")
        with st.expander("Показать сформированный контекст"):
            st.text(st.session_state.context)

with tab_rca:
    if not st.session_state.session_active:
        st.info("Сначала запустите анализ инцидента.")
    else:
        st.subheader("Итоговый RCA-отчёт")
        st.caption("Отчёт генерируется на основе всей истории диалога и собранных данных.")

        if st.button("Сгенерировать RCA-отчёт", type="primary"):
            with st.spinner("Генерирую отчёт..."):
                try:
                    rca = st.session_state.dialogue.generate_rca()
                    st.session_state.rca_report = rca
                except Exception as exc:
                    st.error(f"Ошибка: {exc}")

        rca_report = st.session_state.get("rca_report", "")
        if rca_report:
            st.markdown(rca_report)
            st.download_button(
                "Скачать отчёт (Markdown)",
                data=rca_report,
                file_name=f"rca_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md",
                mime="text/markdown",
            )
