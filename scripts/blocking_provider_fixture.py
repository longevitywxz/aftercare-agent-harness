"""Replacement fixture for the archived worker interruption tests."""

import json
import os
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from backend.analysis.runtime import DurableBudget, Runtime
from backend.config import Settings
from backend.db import Database
from backend.infra.queueing import SQLiteQueue


def main():
    settings = replace(Settings.from_env(), workflow_variant="legacy")
    marker = Path(os.environ["HMX_FAKE_MARKER"])
    point = os.environ["HMX_KILL_POINT"]

    def mark_and_pause():
        with marker.open("a", encoding="utf-8") as stream:
            stream.write(point + "\n")
        time.sleep(30)
        raise AssertionError("Worker should have been interrupted")

    def fake_post(url, **kwargs):
        assert url == settings.model_base_url + "/chat/completions"
        if point == "STARTED":
            mark_and_pause()
        content = json.dumps({"category": "APP", "summary": "应用闪退", "missingFields": []})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
            request=httpx.Request("POST", url),
        )

    def block_before_raw(*args, **kwargs):
        mark_and_pause()

    db = Database(settings.database_url)
    queue = SQLiteQueue(db)
    try:
        with patch("httpx.post", fake_post):
            if point == "RETURNED_BEFORE_RAW":
                with patch.object(DurableBudget, "raw", block_before_raw):
                    Runtime(db, settings, queue).tick()
            else:
                Runtime(db, settings, queue).tick()
    finally:
        queue.close()
        db.engine.dispose()


if __name__ == "__main__":
    main()
