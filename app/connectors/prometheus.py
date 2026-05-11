from __future__ import annotations

from datetime import datetime
from typing import Any
import httpx

class PrometheusConnector:
    def __init__(self, base_url: str, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout)

    def health(self) -> bool:
        try:
            r = self._client.get(f"{self.base_url}/-/ready")
            return r.status_code == 200
        except Exception:
            return False

    def query(self, promql: str, at: datetime | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": promql}
        if at:
            params["time"] = at.timestamp()
        try:
            r = self._client.get(f"{self.base_url}/api/v1/query", params=params)
            r.raise_for_status()
            return r.json().get("data", {}).get("result", [])
        except Exception:
            return []

    def query_range(
        self,
        promql: str,
        start: datetime,
        end: datetime,
        step: str = "60s",
    ) -> list[dict[str, Any]]:
        params = {
            "query": promql,
            "start": start.timestamp(),
            "end": end.timestamp(),
            "step": step,
        }
        try:
            r = self._client.get(f"{self.base_url}/api/v1/query_range", params=params)
            r.raise_for_status()
            return r.json().get("data", {}).get("result", [])
        except Exception:
            return []

    def build_service_summary(self, service: str, start: datetime, end: datetime) -> dict[str, Any]:
        summary: dict[str, Any] = {"service": service}

        candidate_up_queries = [
            f'up{{job="{service}"}}',
            f'up{{container="{service}"}}',
            f'up{{service="{service}"}}',
            f'up{{service_name="{service}"}}',
        ]
        up_results: list[dict[str, Any]] = []
        for q in candidate_up_queries:
            result = self.query(q)
            if result:
                up_results = result
                break
        summary["up_targets"] = len(up_results)
        summary["up_status"] = "up" if up_results else "unknown"

        probe_queries = {
            "request_rate": [
                f'rate(http_server_request_duration_seconds_count{{job="{service}"}}[5m])',
                f'rate(http_server_request_duration_seconds_count{{container="{service}"}}[5m])',
                f'rate(http_server_requests_seconds_count{{job="{service}"}}[5m])',
            ],
            "latency_p95": [
                f'histogram_quantile(0.95, rate(http_server_request_duration_seconds_bucket{{job="{service}"}}[5m]))',
                f'histogram_quantile(0.95, rate(http_server_request_duration_seconds_bucket{{container="{service}"}}[5m]))',
                f'histogram_quantile(0.95, rate(http_request_duration_seconds_bucket{{job="{service}"}}[5m]))',
            ],
            "error_rate": [
                f'rate(http_server_requests_total{{job="{service}",status=~"5.."}}[5m])',
                f'rate(http_server_requests_total{{container="{service}",status=~"5.."}}[5m])',
                f'rate(http_requests_total{{job="{service}",status=~"5.."}}[5m])',
            ],
        }

        for key, queries in probe_queries.items():
            found = None
            for q in queries:
                result = self.query(q)
                if result:
                    found = result[:3]
                    break
            summary[key] = found if found is not None else []

        return summary

    def get_pod_restarts(self, namespace: str = "default") -> list[dict]:
        return self.query(
            f'kube_pod_container_status_restarts_total{{namespace="{namespace}"}}'
        )

    def get_kubernetes_events(self, namespace: str = "") -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        ns_filter = f'namespace="{namespace}"' if namespace else 'namespace=~".+"'

        restarts = self.query(
            f'kube_pod_container_status_restarts_total{{{ns_filter}}} > 0'
        )
        for r in restarts:
            metric = r.get("metric", {})
            value = r.get("value", [None, "0"])
            count = int(float(value[1])) if len(value) > 1 else 0
            if count > 0:
                events.append({
                    "type": "pod_restart",
                    "namespace": metric.get("namespace", ""),
                    "pod": metric.get("pod", ""),
                    "container": metric.get("container", ""),
                    "count": count,
                    "severity": "high" if count >= 5 else "medium" if count >= 2 else "low",
                })

        oom = self.query(
            f'kube_pod_container_status_last_terminated_reason{{{ns_filter},reason="OOMKilled"}} == 1'
        )
        for r in oom:
            metric = r.get("metric", {})
            events.append({
                "type": "oom_kill",
                "namespace": metric.get("namespace", ""),
                "pod": metric.get("pod", ""),
                "container": metric.get("container", ""),
                "severity": "high",
            })

        not_running = self.query(
            f'kube_pod_status_phase{{{ns_filter},phase!~"Running|Succeeded"}} == 1'
        )
        for r in not_running:
            metric = r.get("metric", {})
            phase = metric.get("phase", "Unknown")
            if phase not in ("Pending",):
                events.append({
                    "type": "pod_not_running",
                    "namespace": metric.get("namespace", ""),
                    "pod": metric.get("pod", ""),
                    "phase": phase,
                    "severity": "high" if phase in ("Failed", "Unknown") else "medium",
                })

        return events

    def get_node_resources(self) -> list[dict[str, Any]]:
        resources: list[dict[str, Any]] = []

        cpu_results = self.query(
            '100 - (avg by(instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)'
        )
        for r in cpu_results:
            val = r.get("value", [None, "0"])
            resources.append({
                "type": "cpu_utilization_pct",
                "node": r.get("metric", {}).get("instance", ""),
                "value": round(float(val[1]), 1) if len(val) > 1 else 0,
            })

        mem_results = self.query(
            '100 * (1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))'
        )
        for r in mem_results:
            val = r.get("value", [None, "0"])
            resources.append({
                "type": "memory_utilization_pct",
                "node": r.get("metric", {}).get("instance", ""),
                "value": round(float(val[1]), 1) if len(val) > 1 else 0,
            })

        return resources

    def get_error_rate(self, service: str, start: datetime, end: datetime) -> list[dict]:
        promql = (
            f'rate(http_server_requests_total{{service="{service}",status=~"5.."}}[5m])'
        )
        return self.query_range(promql, start, end)

    def get_latency_p99(self, service: str, start: datetime, end: datetime) -> list[dict]:
        promql = (
            f'histogram_quantile(0.99, rate(http_server_request_duration_seconds_bucket'
            f'{{service="{service}"}}[5m]))'
        )
        return self.query_range(promql, start, end)
