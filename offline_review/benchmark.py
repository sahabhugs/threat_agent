"""Local TestClient timings. Only writes a temporary synthetic database."""
import json
import os
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from threat_agent.storage import SQLiteStore
from .app import create_app


if __name__ == "__main__":
    os.environ["AGENT_RESULT_TOPIC"] = "threatResult"
    with TemporaryDirectory() as folder:
        path = Path(folder) / "benchmark.db"
        with closing(SQLiteStore(path, role="shadow")) as store:
            inbox, _ = store.ingest("fusion", "test", 0, 1, 1000, b"{}")
            with store.db:
                store.db.executemany("""
                    INSERT INTO outbox(output_id,source_inbox_id,topic,key_bytes,body,headers,state,created_ms)
                    VALUES (?, ?, 'threatResult', ?, ?, '[]', 'PUBLISHED', ?)
                """, (
                    (str(i), inbox["inbox_id"], f"R-{i}".encode(), json.dumps({
                        "target_id": f"R-{i}", "sendTime": i,
                        "threatAssessment": [{"level": "3", "assess_reasoning": "x" * 2048}],
                    }).encode(), i) for i in range(2000)
                ))
        with TestClient(create_app(path), base_url="http://127.0.0.1") as client:
            for name, request in [
                ("list", lambda: client.get("/v1/review/records")),
                ("page", lambda: client.get("/v1/review/records?limit=50")),
                ("detail", lambda: client.get("/v1/review/records/R-0")),
                ("question", lambda: client.post("/v1/review/chat", json={"message": "R-0 是什么等级？"})),
                ("summary", lambda: client.post("/v1/review/chat", json={"message": "复核统计"})),
            ]:
                request().raise_for_status()
                samples = []
                for _ in range(7):
                    start = perf_counter()
                    request().raise_for_status()
                    samples.append((perf_counter() - start) * 1000)
                print(f"{name}: {median(samples):.2f} ms")
