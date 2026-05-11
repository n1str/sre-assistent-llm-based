"""
Сценарии инцидентов (управляются env-переменными):
  FAILURE_RATE  — доля запросов с ошибкой 500 (по умолчанию 0.05 = 5%)
  SLOW_RATE     — доля медленных запросов (по умолчанию 0.10 = 10%)
  CHAOS_MODE    — true/false, режим «всё плохо» (rate = 0.5)
"""

from __future__ import annotations

import logging
import math
import os
import random
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import start_http_server
from pythonjsonlogger import jsonlogger

SERVICE_NAME = os.getenv("SERVICE_NAME", "order-service")
OTEL_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
METRICS_PORT = int(os.getenv("METRICS_PORT", "9090"))
APP_PORT = int(os.getenv("APP_PORT", "8080"))

FAILURE_RATE = float(os.getenv("FAILURE_RATE", "0.05"))
SLOW_RATE = float(os.getenv("SLOW_RATE", "0.10"))
CHAOS_MODE = os.getenv("CHAOS_MODE", "false").lower() == "true"

if CHAOS_MODE:
    FAILURE_RATE = 0.5
    SLOW_RATE = 0.4

class OtelTraceFilter(logging.Filter):
    """Инжектирует trace_id и span_id из активного OTel-спана в каждую лог-запись."""
    def filter(self, record: logging.LogRecord) -> bool:
        span = trace.get_current_span()
        ctx = span.get_span_context()
        record.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else ""
        record.span_id  = format(ctx.span_id,  "016x") if ctx.is_valid else ""
        record.service  = SERVICE_NAME
        return True


def setup_logging() -> logging.Logger:
    logger = logging.getLogger(SERVICE_NAME)
    logger.setLevel(logging.DEBUG)

    handler = logging.StreamHandler()
    formatter = jsonlogger.JsonFormatter(
        fmt="%(asctime)s %(levelname)s %(name)s %(message)s %(trace_id)s %(span_id)s %(service)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    handler.setFormatter(formatter)
    handler.addFilter(OtelTraceFilter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def setup_otel(logger: logging.Logger):
    resource = Resource.create({
        "service.name":    SERVICE_NAME,
        "service.version": "1.0.0",
        "deployment.environment": os.getenv("ENV", "demo"),
    })

    # --- Трейсы ---
    span_exporter = OTLPSpanExporter(endpoint=OTEL_ENDPOINT, insecure=True)
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    trace.set_tracer_provider(tracer_provider)
    logger.info("OTel traces configured", extra={"otlp_endpoint": OTEL_ENDPOINT})

    # --- Метрики (два экспортёра: OTLP + Prometheus) ---
    otlp_metric_exporter = OTLPMetricExporter(endpoint=OTEL_ENDPOINT, insecure=True)
    prometheus_reader = PrometheusMetricReader()
    periodic_reader = PeriodicExportingMetricReader(
        otlp_metric_exporter, export_interval_millis=15_000
    )
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[prometheus_reader, periodic_reader],
    )
    metrics.set_meter_provider(meter_provider)

    # Prometheus scrape-сервер на отдельном порту
    start_http_server(METRICS_PORT)
    logger.info("Prometheus metrics server started", extra={"port": METRICS_PORT})

    return trace.get_tracer(SERVICE_NAME), metrics.get_meter(SERVICE_NAME)

ORDERS: dict[str, dict] = {}


def _seed_orders(n: int = 20) -> None:
    items = ["laptop", "phone", "tablet", "keyboard", "monitor", "headset"]
    for _ in range(n):
        oid = str(uuid.uuid4())[:8]
        ORDERS[oid] = {
            "id": oid,
            "item": random.choice(items),
            "quantity": random.randint(1, 10),
            "price": round(random.uniform(50, 2000), 2),
            "status": random.choice(["pending", "processing", "shipped"]),
        }


log = setup_logging()
tracer, meter = setup_otel(log)

# OTel-метрики
request_counter = meter.create_counter(
    "orders_requests_total",
    description="Общее количество HTTP-запросов",
)
error_counter = meter.create_counter(
    "orders_errors_total",
    description="Количество ошибок (5xx)",
)
request_duration = meter.create_histogram(
    "orders_request_duration_seconds",
    description="Длительность обработки запроса в секундах",
    unit="s",
)
active_orders_gauge = meter.create_up_down_counter(
    "orders_active_total",
    description="Количество активных (необработанных) заказов",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _seed_orders()
    log.info("Order service started", extra={"orders_seeded": len(ORDERS)})
    yield
    log.info("Order service stopping")


app = FastAPI(title="Order Service Demo", lifespan=lifespan)

# Автоматическая инструментация FastAPI (span на каждый запрос)
FastAPIInstrumentor.instrument_app(app)
LoggingInstrumentor().instrument(set_logging_format=False)


def _maybe_fail(endpoint: str) -> None:
    """Случайно бросает 500 согласно FAILURE_RATE."""
    if random.random() < FAILURE_RATE:
        log.error(
            "Internal server error: downstream dependency unavailable",
            extra={"endpoint": endpoint, "dependency": "payment-gateway"},
        )
        raise HTTPException(
            status_code=500,
            detail="Internal error: downstream dependency unavailable",
        )


def _maybe_slow(endpoint: str) -> None:
    """Искусственная задержка согласно SLOW_RATE."""
    if random.random() < SLOW_RATE:
        delay = random.uniform(1.5, 5.0)
        log.warning(
            "Slow response detected",
            extra={"endpoint": endpoint, "delay_s": round(delay, 2)},
        )
        time.sleep(delay)


def _record_request(endpoint: str, status: int, duration: float) -> None:
    request_counter.add(1, {"endpoint": endpoint, "status": str(status)})
    request_duration.record(duration, {"endpoint": endpoint})
    if status >= 500:
        error_counter.add(1, {"endpoint": endpoint})


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/api/orders")
def list_orders(limit: int = 20):
    t0 = time.monotonic()
    with tracer.start_as_current_span("list_orders") as span:
        _maybe_slow("list_orders")
        _maybe_fail("list_orders")

        orders = list(ORDERS.values())[:limit]
        span.set_attribute("orders.count", len(orders))
        log.info("Orders listed", extra={"count": len(orders)})

        _record_request("GET /api/orders", 200, time.monotonic() - t0)
        return {"orders": orders, "total": len(ORDERS)}


@app.post("/api/orders", status_code=201)
def create_order(body: dict[str, Any]):
    t0 = time.monotonic()
    with tracer.start_as_current_span("create_order") as span:
        _maybe_slow("create_order")
        _maybe_fail("create_order")

        oid = str(uuid.uuid4())[:8]
        order = {
            "id": oid,
            "item": body.get("item", "unknown"),
            "quantity": body.get("quantity", 1),
            "price": body.get("price", 0.0),
            "status": "pending",
        }
        ORDERS[oid] = order
        active_orders_gauge.add(1)

        span.set_attribute("order.id", oid)
        span.set_attribute("order.item", order["item"])
        log.info("Order created", extra={"order_id": oid, "item": order["item"]})

        _record_request("POST /api/orders", 201, time.monotonic() - t0)
        return order


@app.get("/api/orders/{order_id}")
def get_order(order_id: str):
    t0 = time.monotonic()
    with tracer.start_as_current_span("get_order") as span:
        _maybe_slow("get_order")
        span.set_attribute("order.id", order_id)

        if order_id not in ORDERS:
            log.warning("Order not found", extra={"order_id": order_id})
            _record_request("GET /api/orders/{id}", 404, time.monotonic() - t0)
            raise HTTPException(status_code=404, detail=f"Order {order_id} not found")

        order = ORDERS[order_id]
        log.info("Order fetched", extra={"order_id": order_id})
        _record_request("GET /api/orders/{id}", 200, time.monotonic() - t0)
        return order


@app.patch("/api/orders/{order_id}")
def update_order(order_id: str, body: dict[str, Any]):
    t0 = time.monotonic()
    with tracer.start_as_current_span("update_order") as span:
        _maybe_fail("update_order")
        span.set_attribute("order.id", order_id)

        if order_id not in ORDERS:
            _record_request("PATCH /api/orders/{id}", 404, time.monotonic() - t0)
            raise HTTPException(status_code=404, detail=f"Order {order_id} not found")

        ORDERS[order_id].update(body)
        log.info("Order updated", extra={"order_id": order_id, "fields": list(body.keys())})
        _record_request("PATCH /api/orders/{id}", 200, time.monotonic() - t0)
        return ORDERS[order_id]


@app.delete("/api/orders/{order_id}")
def delete_order(order_id: str):
    t0 = time.monotonic()
    with tracer.start_as_current_span("delete_order") as span:
        _maybe_fail("delete_order")
        span.set_attribute("order.id", order_id)

        if order_id not in ORDERS:
            _record_request("DELETE /api/orders/{id}", 404, time.monotonic() - t0)
            raise HTTPException(status_code=404, detail=f"Order {order_id} not found")

        del ORDERS[order_id]
        active_orders_gauge.add(-1)
        log.info("Order deleted", extra={"order_id": order_id})
        _record_request("DELETE /api/orders/{id}", 200, time.monotonic() - t0)
        return {"deleted": order_id}


@app.post("/api/simulate/incident")
def simulate_incident(duration_seconds: int = 60):
    """Включить режим хаоса на заданное время (для демонстрации инцидента)."""
    global FAILURE_RATE, SLOW_RATE
    FAILURE_RATE = 0.6
    SLOW_RATE = 0.5
    log.critical(
        "INCIDENT SIMULATED: high error rate activated",
        extra={"failure_rate": FAILURE_RATE, "slow_rate": SLOW_RATE,
               "duration_seconds": duration_seconds},
    )
    return {"message": f"Incident mode ON for {duration_seconds}s",
            "failure_rate": FAILURE_RATE, "slow_rate": SLOW_RATE}


@app.post("/api/simulate/recover")
def simulate_recover():
    """Вернуть нормальный режим работы."""
    global FAILURE_RATE, SLOW_RATE
    FAILURE_RATE = 0.05
    SLOW_RATE = 0.10
    log.info("Service recovered: error rates restored to normal")
    return {"message": "Recovered", "failure_rate": FAILURE_RATE, "slow_rate": SLOW_RATE}

if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=APP_PORT, log_config=None)
