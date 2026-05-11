from __future__ import annotations

import random
import string

from locust import HttpUser, between, events, tag, task
from locust.runners import MasterRunner

ITEMS = ["laptop", "phone", "tablet", "keyboard", "monitor",
         "headset", "webcam", "mouse", "charger", "cable"]


def random_order() -> dict:
    return {
        "item":     random.choice(ITEMS),
        "quantity": random.randint(1, 10),
        "price":    round(random.uniform(10.0, 2000.0), 2),
    }


def random_id(length: int = 8) -> str:
    return "".join(random.choices(string.hexdigits[:16], k=length))


class NormalUser(HttpUser):
    weight = 6
    wait_time = between(1, 3)

    @task(5)
    def list_orders(self):
        self.client.get("/api/orders", name="GET /api/orders")

    @task(3)
    def create_and_fetch_order(self):
        resp = self.client.post(
            "/api/orders",
            json=random_order(),
            name="POST /api/orders",
        )
        if resp.status_code == 201:
            order_id = resp.json().get("id", "")
            if order_id:
                self.client.get(
                    f"/api/orders/{order_id}",
                    name="GET /api/orders/[id]",
                )

    @task(2)
    def get_random_order(self):
        oid = random_id()
        with self.client.get(
            f"/api/orders/{oid}",
            name="GET /api/orders/[id]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 404:
                resp.success()

    @task(1)
    def update_order(self):
        oid = random_id()
        with self.client.patch(
            f"/api/orders/{oid}",
            json={"status": random.choice(["processing", "shipped", "delivered"])},
            name="PATCH /api/orders/[id]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 404:
                resp.success()

    @task(1)
    def delete_order(self):
        oid = random_id()
        with self.client.delete(
            f"/api/orders/{oid}",
            name="DELETE /api/orders/[id]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 404:
                resp.success()


class HeavyReadUser(HttpUser):
    weight = 3
    wait_time = between(0.2, 0.8)

    @task
    def list_orders_rapid(self):
        for _ in range(5):
            self.client.get("/api/orders?limit=50", name="GET /api/orders (bulk)")


class IncidentUser(HttpUser):
    weight = 1
    wait_time = between(0.1, 0.5)

    @task(8)
    def flood_create(self):
        self.client.post(
            "/api/orders",
            json=random_order(),
            name="POST /api/orders (flood)",
        )

    @task(2)
    def check_health(self):
        self.client.get("/health", name="GET /health")


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    stats = environment.stats
    total_req = stats.total.num_requests
    total_fail = stats.total.num_failures
    avg_rt = round(stats.total.avg_response_time, 1)
    p95_rt = round(stats.total.get_response_time_percentile(0.95) or 0, 1)

    print("\n" + "=" * 60)
    print(f"  ИТОГИ НАГРУЗОЧНОГО ТЕСТИРОВАНИЯ")
    print("=" * 60)
    print(f"  Всего запросов : {total_req}")
    print(f"  Ошибок         : {total_fail} ({round(total_fail/total_req*100, 1) if total_req else 0}%)")
    print(f"  Avg latency    : {avg_rt} ms")
    print(f"  P95 latency    : {p95_rt} ms")
    print("=" * 60)
