from __future__ import annotations

import re
from typing import Any

_MASK_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r'(Bearer\s+)[A-Za-z0-9\-_\.]+', re.I), r'\1<token>'),
    (re.compile(r'(Authorization:\s*\S+\s+)[A-Za-z0-9\-_\.=]+', re.I), r'\1<token>'),
    (re.compile(r'(https?://[^:@\s]+:)[^@\s]+(@)', re.I), r'\1<password>\2'),
    (re.compile(r'[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}'), '<jwt>'),
    (re.compile(
        r'\b(?!10\.|172\.(?:1[6-9]|2\d|3[01])\.|192\.168\.)'
        r'(?:\d{1,3}\.){3}\d{1,3}\b'
    ), '<public-ip>'),
    (re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}'), '<email>'),
    (re.compile(
        r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I
    ), '<uuid>'),
]

def mask_sensitive(text: str) -> str:
    for pattern, replacement in _MASK_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class ContextAssembler:
    def __init__(self, mask_data: bool = True) -> None:
        self._mask = mask_data

    def _safe(self, text: str) -> str:
        return mask_sensitive(text) if self._mask else text

    def assemble(
        self,
        logs: list[dict],
        error_patterns: list[dict],
        traces: list[dict],
        metrics: dict[str, Any],
        incident_description: str = "",
        services: list[str] | None = None,
        time_range: tuple[str, str] | None = None,
        k8s_events: list[dict] | None = None,
        node_resources: list[dict] | None = None,
    ) -> str:
        parts: list[str] = []

        if incident_description:
            parts.append(f"## Описание инцидента\n{incident_description}")

        if time_range:
            parts.append(f"## Временной диапазон\nС {time_range[0]} по {time_range[1]}")

        if services:
            parts.append(f"## Затронутые сервисы\n{', '.join(services)}")

        if k8s_events:
            parts.append(self._format_k8s_events(k8s_events))

        if node_resources:
            parts.append(self._format_node_resources(node_resources))

        if error_patterns:
            parts.append(self._format_error_patterns(error_patterns))

        if logs and traces:
            parts.append(self.build_timeline(logs, traces))
        elif logs:
            parts.append(self._format_recent_logs(logs))
        elif traces:
            parts.append(self._format_traces(traces))

        if metrics:
            parts.append(self._format_metrics(metrics))

        return "\n\n".join(parts)

    def build_timeline(
        self,
        logs: list[dict],
        traces: list[dict],
        max_events: int = 40,
    ) -> str:
        events: list[dict] = []

        _TRACE_RE = re.compile(r'"?trace_?[Ii][Dd]"?\s*[=:]\s*"?([0-9a-f]{16,32})"?', re.I)

        for entry in logs:
            trace_id = entry.get("trace_id") or entry.get("labels", {}).get("trace_id", "")
            if not trace_id:
                m = _TRACE_RE.search(entry.get("message", ""))
                if m:
                    trace_id = m.group(1)

            labels = entry.get("labels", {})
            source = (
                labels.get("app")
                or labels.get("service_name")
                or labels.get("container")
                or "?"
            )
            events.append({
                "timestamp": entry.get("timestamp", ""),
                "type": "log",
                "source": source,
                "trace_id": trace_id,
                "detail": self._safe(entry.get("message", ""))[:180],
            })

        for t in traces:
            events.append({
                "timestamp": t.get("start_time", ""),
                "type": "trace",
                "source": ",".join(t.get("services", [])),
                "trace_id": t.get("trace_id", ""),
                "detail": (
                    f"op={t.get('root_operation','?')} "
                    f"dur={t.get('duration_ms',0)}ms "
                    f"spans={t.get('spans_count',0)}"
                    + (" [ERROR]" if t.get("has_error") else "")
                ),
            })

        events = [e for e in events if e["timestamp"]]
        events.sort(key=lambda x: x["timestamp"])

        trace_groups: dict[str, list[dict]] = {}
        no_trace: list[dict] = []
        for e in events:
            tid = e.get("trace_id", "")
            if tid:
                trace_groups.setdefault(tid, []).append(e)
            else:
                no_trace.append(e)

        lines = ["## Таймлайн инцидента (корреляция логов и трейсов по trace_id)"]

        count = 0
        for tid, group in list(trace_groups.items())[:15]:
            lines.append(f"\n### trace_id: {tid}")
            for e in group:
                prefix = "[log]" if e["type"] == "log" else "[jaeger]"
                lines.append(f"  {prefix} [{e['timestamp']}] [{e['source']}] {e['detail']}")
                count += 1
                if count >= max_events:
                    break
            if count >= max_events:
                break

        if no_trace and count < max_events:
            lines.append("\n### Логи без trace_id")
            for e in no_trace[: max_events - count]:
                lines.append(f"  [log] [{e['timestamp']}] [{e['source']}] {e['detail']}")

        if not trace_groups and not no_trace:
            lines.append("Данных для построения таймлайна нет.")

        return "\n".join(lines)

    @staticmethod
    def _format_k8s_events(events: list[dict]) -> str:
        if not events:
            return "## Kubernetes события\nСобытий не обнаружено."

        lines = ["## Kubernetes события"]
        severity_order = {"high": 0, "medium": 1, "low": 2}
        sorted_events = sorted(events, key=lambda e: severity_order.get(e.get("severity", "low"), 2))

        for e in sorted_events[:20]:
            etype = e.get("type", "")
            severity = e.get("severity", "")
            sev_label = "[HIGH]" if severity == "high" else "[MED]" if severity == "medium" else "[LOW]"

            if etype == "pod_restart":
                lines.append(
                    f"{sev_label} [pod_restart] {e.get('namespace')}/{e.get('pod')} "
                    f"container={e.get('container')} restarts={e.get('count')}"
                )
            elif etype == "oom_kill":
                lines.append(
                    f"{sev_label} [OOMKill] {e.get('namespace')}/{e.get('pod')} "
                    f"container={e.get('container')}"
                )
            elif etype == "pod_not_running":
                lines.append(
                    f"{sev_label} [pod_not_running] {e.get('namespace')}/{e.get('pod')} "
                    f"phase={e.get('phase')}"
                )
            else:
                lines.append(f"{sev_label} [{etype}] {e}")

        return "\n".join(lines)

    @staticmethod
    def _format_node_resources(resources: list[dict]) -> str:
        if not resources:
            return ""
        lines = ["## Утилизация ресурсов нод"]
        for r in resources:
            rtype = r.get("type", "")
            node = r.get("node", "")
            val = r.get("value", 0)
            label = "CPU" if "cpu" in rtype else "RAM"
            warn = " [warn: high]" if val > 85 else ""
            lines.append(f"- {node}: {label} {val}%{warn}")
        return "\n".join(lines)

    @staticmethod
    def _format_error_patterns(patterns: list[dict]) -> str:
        lines = ["## Топ паттернов ошибок (по частоте)"]
        for i, p in enumerate(patterns[:10], 1):
            lines.append(f"{i}. [{p['count']}x] {p['pattern']}")
        return "\n".join(lines)

    def _format_recent_logs(self, logs: list[dict], last_n: int = 20) -> str:
        lines = [f"## Последние {last_n} записей логов"]
        for entry in logs[-last_n:]:
            labels = entry.get("labels", {})
            svc = labels.get("app") or labels.get("service_name") or "?"
            lines.append(
                f"[{entry['timestamp']}] [{svc}] {self._safe(entry['message'][:200])}"
            )
        return "\n".join(lines)

    @staticmethod
    def _format_traces(traces: list[dict]) -> str:
        lines = ["## Трейсы (последние, с ошибками — в приоритете)"]
        error_traces = [t for t in traces if t.get("has_error")]
        normal_traces = [t for t in traces if not t.get("has_error")]
        shown = (error_traces + normal_traces)[:10]
        for t in shown:
            err_mark = " [ERROR]" if t.get("has_error") else ""
            lines.append(
                f"- traceID={t['trace_id']} | "
                f"root={t.get('root_operation', '?')} | "
                f"duration={t.get('duration_ms', 0)}ms | "
                f"spans={t.get('spans_count', 0)} | "
                f"services={','.join(t.get('services', []))}{err_mark}"
            )
        if not shown:
            lines.append("Трейсы не найдены.")
        return "\n".join(lines)

    @staticmethod
    def _format_metrics(metrics: dict) -> str:
        lines = ["## Метрики"]
        for name, value in metrics.items():
            lines.append(f"- {name}: {value}")
        if not metrics:
            lines.append("Метрики не загружены.")
        return "\n".join(lines)
