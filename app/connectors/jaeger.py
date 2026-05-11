from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx


class JaegerConnector:
    def __init__(self, base_url: str, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout)

    def health(self) -> bool:
        try:
            r = self._client.get(f"{self.base_url}/api/services")
            return r.status_code == 200
        except Exception:
            return False

    def get_services(self) -> list[str]:
        try:
            r = self._client.get(f"{self.base_url}/api/services")
            r.raise_for_status()
            return r.json().get("data", [])
        except Exception:
            return []

    def get_traces(
        self,
        service: str,
        start: datetime,
        end: datetime,
        limit: int = 100,
        tags: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "service": service,
            "start": int(start.timestamp() * 1_000_000),
            "end": int(end.timestamp() * 1_000_000),
            "limit": limit,
        }
        if tags:
            params["tags"] = str(tags)

        try:
            r = self._client.get(f"{self.base_url}/api/traces", params=params)
            r.raise_for_status()
        except Exception:
            return []

        try:
            payload = r.json()
        except Exception:
            return []

        raw_traces = self._extract_traces_from_payload(payload)
        result = []
        for raw in raw_traces:
            try:
                result.append(self._summarize_trace(raw))
            except Exception:
                continue
        return result

    def get_trace(self, trace_id: str) -> dict[str, Any]:
        try:
            r = self._client.get(f"{self.base_url}/api/traces/{trace_id}")
            r.raise_for_status()
            payload = r.json()
        except Exception:
            return {}

        raw_traces = self._extract_traces_from_payload(payload)
        if not raw_traces:
            return {}
        try:
            return self._summarize_trace(raw_traces[0])
        except Exception:
            return {}

    def get_error_traces(
        self, service: str, start: datetime, end: datetime, limit: int = 50
    ) -> list[dict]:
        traces = self.get_traces(service, start, end, limit=limit)
        return [t for t in traces if t.get("has_error")]

    @staticmethod
    def _extract_traces_from_payload(payload: Any) -> list[dict]:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            if "data" in payload and isinstance(payload["data"], list):
                return payload["data"]
            result = payload.get("result", {})
            if isinstance(result, dict) and "items" in result:
                return result["items"]
        return []

    @staticmethod
    def _extract_error_from_span(span: dict) -> bool:
        for tag in span.get("tags", []):
            key = tag.get("key", "")
            val = tag.get("value")
            if key == "error" and val in (True, "true", "True", 1):
                return True
            if key == "otel.status_code" and str(val).upper() == "ERROR":
                return True
        for log_entry in span.get("logs", []):
            for field in log_entry.get("fields", []):
                if field.get("key") in ("error", "exception", "error.object"):
                    return True
        return False

    @classmethod
    def _summarize_trace(cls, raw: dict) -> dict[str, Any]:
        spans = raw.get("spans", [])
        if not spans:
            return {
                "trace_id": raw.get("traceID", ""),
                "spans_count": 0,
                "duration_ms": 0,
                "has_error": False,
                "services": [],
                "root_operation": "",
                "start_time": "",
            }

        has_error = any(cls._extract_error_from_span(s) for s in spans)

        root_span = next((s for s in spans if not s.get("references")), spans[0])
        duration_us = root_span.get("duration", 0)

        processes = raw.get("processes", {})
        services: set[str] = set()
        for span in spans:
            process_id = span.get("processID", "")
            proc = processes.get(process_id, {})
            svc = proc.get("serviceName", "") or span.get("serviceName", "")
            if svc:
                services.add(svc)

        start_us = root_span.get("startTime", 0)
        start_iso = (
            datetime.fromtimestamp(start_us / 1_000_000).isoformat()
            if start_us
            else ""
        )

        return {
            "trace_id": raw.get("traceID", ""),
            "spans_count": len(spans),
            "duration_ms": round(duration_us / 1000, 2),
            "has_error": has_error,
            "services": sorted(services),
            "root_operation": root_span.get("operationName", ""),
            "start_time": start_iso,
        }
