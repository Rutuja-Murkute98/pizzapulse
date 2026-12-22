"""Small local-only benchmark. At most one authenticated question per process."""

import os
from urllib.parse import urlsplit

from locust import HttpUser, between, task


class ReadUser(HttpUser):
    wait_time = between(0.1, 0.4)

    def on_start(self):
        if urlsplit(self.host).hostname not in ("127.0.0.1", "localhost"):
            raise RuntimeError("Use the local synthetic test service")

    @task
    def endpoints(self):
        self.client.get("/live")
        self.client.get("/health")
        self.client.get("/api/v1/openapi.json")


class AskUser(ReadUser):
    fixed_count = 1

    def on_start(self):
        super().on_start()
        token = os.getenv("PP_LOAD_TOKEN")
        if token:
            with self.client.post(
                "/api/v1/ask",
                headers={"Authorization": "Bearer " + token},
                json={"question": "What were our sales last week?"},
                catch_response=True,
                allow_redirects=False,
                timeout=150,
            ) as response:
                if response.status_code != 200 or response.json().get("status") != "answered":
                    response.failure("Question did not produce an answer")
