from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any

import httpx

_SERVICE_LABEL_CANDIDATES = ("app", "service_name", "service", "container", "job")

_ERROR_FILTER = '|~ "(?i)(error|exception|fatal|panic|critical)"'
_WARN_OR_ERROR_FILTER = '|~ "(?i)(warn|warning|error|exception|fatal|panic|critical|timeout|slow)"'


class LokiConnector:
    def __init__(self, base_url: str, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout)
        self._known_labels: list[str] | None = None

    def health(self) -> bool:
        try:
            r = self._client.get(f"{self.base_url}/ready")
            return r.status_code == 200
        except Exception:
            return False

    def discover_labels(self) -> list[str]:
        if self._known_labels is not None:
            return self._known_labels
        try:
            r = self._client.get(f"{self.base_url}/loki/api/v1/labels")
            r.raise_for_status()
            self._known_labels = r.json().get("data", [])
        except Exception:
            self._known_labels = []
        return self._known_labels

    def get_label_values(self, label: str = "app") -> list[str]:
        try:
            r = self._client.get(f"{self.base_url}/loki/api/v1/label/{label}/values")
            r.raise_for_status()
            return r.json().get("data", [])
        except Exception:
            return []

    def get_service_names(self) -> list[str]:
        available = set(self.discover_labels())
        for label in _SERVICE_LABEL_CANDIDATES:
            if label in available:
                values = self.get_label_values(label)
                if values:
                    return values
        for label in _SERVICE_LABEL_CANDIDATES:
            values = self.get_label_values(label)
            if values:
                return values
        return []

    def _service_selector_candidates(self, service: str) -> list[str]:
        available = set(self.discover_labels())
        candidates: list[str] = []
        for label in _SERVICE_LABEL_CANDIDATES:
            if not available or label in available:
                candidates.append(f'{{{label}="{service}"}}')
        return candidates or [f'{{app="{service}"}}']

    def query_range(
        self,
        query: str,
        start: datetime,
        end: datetime,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        params = {
            "query": query,
            "start": str(int(start.timestamp() * 1_000_000_000)),
            "end": str(int(end.timestamp() * 1_000_000_000)),
            "limit": limit,
            "direction": "backward",
        }
        r = self._client.get(f"{self.base_url}/loki/api/v1/query_range", params=params)
        r.raise_for_status()

        entries: list[dict] = []
        for stream in r.json().get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            for ts_ns, line in stream.get("values", []):
                entries.append(
                    {
                        "timestamp": datetime.fromtimestamp(
                            int(ts_ns) / 1_000_000_000
                        ).isoformat(),
                        "labels": labels,
                        "message": line,
                    }
                )
        return sorted(entries, key=lambda x: x["timestamp"])

    def query_service_logs(
        self, service: str, start: datetime, end: datetime, limit: int = 200
    ) -> list[dict]:
        for selector in self._service_selector_candidates(service):
            try:
                results = self.query_range(selector, start, end, limit=limit)
                if results:
                    return results
            except Exception:
                continue
        return []

    def query_service_warnings_or_errors(
        self, service: str, start: datetime, end: datetime, limit: int = 200
    ) -> list[dict]:
        for selector in self._service_selector_candidates(service):
            query = f"{selector} {_WARN_OR_ERROR_FILTER}"
            try:
                results = self.query_range(query, start, end, limit=limit)
                if results:
                    return results
            except Exception:
                continue
        return []

    def query_errors(
        self, service: str, start: datetime, end: datetime, limit: int = 200
    ) -> list[dict]:
        for selector in self._service_selector_candidates(service):
            query = f"{selector} {_ERROR_FILTER}"
            try:
                results = self.query_range(query, start, end, limit=limit)
                if results:
                    return results
            except Exception:
                continue
        return []

    def query_all_errors(
        self, start: datetime, end: datetime, limit: int = 500
    ) -> list[dict]:
        candidates = [
            '{job=~".+"} |~ "(?i)(error|exception|fatal|panic)"',
            '{namespace=~".+"} |~ "(?i)(error|exception|fatal|panic)"',
            '{app=~".+"} |~ "(?i)(error|exception|fatal|panic)"',
        ]
        for query in candidates:
            try:
                results = self.query_range(query, start, end, limit=limit)
                if results:
                    return results
            except Exception:
                continue
        return []

    def query_by_trace_id(
        self,
        trace_id: str,
        start: datetime,
        end: datetime,
        limit: int = 200,
    ) -> list[dict]:
        strategies = [
            f'{{job=~".+"}} | json | trace_id="{trace_id}"',
            f'{{job=~".+"}} | json | traceId="{trace_id}"',
            f'{{job=~".+"}} |= "{trace_id}"',
        ]
        for query in strategies:
            try:
                results = self.query_range(query, start, end, limit=limit)
                if results:
                    for entry in results:
                        entry["trace_id"] = trace_id
                    return results
            except Exception:
                continue
        return []

    @staticmethod
    def extract_error_patterns(logs: list[dict], top_n: int = 10) -> list[dict]:
        _NUM = re.compile(r"\b\d+\b")
        _UUID = re.compile(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            re.I,
        )

        def normalize(msg: str) -> str:
            msg = _UUID.sub("<uuid>", msg)
            msg = _NUM.sub("<N>", msg)
            return msg[:200]

        counter: Counter = Counter()
        for entry in logs:
            counter[normalize(entry["message"])] += 1

        return [
            {"pattern": pat, "count": cnt}
            for pat, cnt in counter.most_common(top_n)
        ]
