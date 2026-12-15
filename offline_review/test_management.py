import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from .app import create_app
from .storage import Store


class ManagementTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "shared.db"
        self.client = self.browser()
        self.store = Store(self.path)

    def browser(self, **options):
        client = TestClient(create_app(self.path, **options), base_url="http://127.0.0.1")
        self.addCleanup(client.close)
        return client

    def ask(self, text, previous=None, client=None):
        data = {"message": text}
        if previous:
            data["conversation_id"] = previous["conversation_id"]
        response = (client or self.client).post("/v1/review/chat", json=data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_schema_and_field_provenance(self):
        result = self.ask("数据库有哪些表？")
        self.assertIn("conversation_message", result["text"])
        self.assertNotIn("sqlite_sequence", result["text"])
        result = self.ask("created_ms 是什么意思？", result)
        self.assertIn("毫秒", result["text"])
        self.assertIn("outbox.created_ms", result["provenance"]["fields"])
        self.assertIn("inbox.created_ms", result["provenance"]["fields"])
        self.assertIn("saved_at", self.ask("annotation 表有哪些字段？")["text"])
        unknown = self.ask("annotation.unknown 是什么意思？")
        self.assertEqual(unknown["status"], "no_match")
        self.assertEqual(unknown["provenance"]["fields"], [])

    def test_counts_and_history_do_not_invent_missing_data(self):
        self.assertEqual(self.ask("当前数据库有多少条记录？")["data"]["current_records"], 0)
        self.assertEqual(self.ask("哪些记录存在历史版本？")["status"], "history_unavailable")
        with self.store.connection() as db:
            db.execute("INSERT INTO review_archive(topic,version,record_key,created_ms,state) VALUES(?,?,?,?,?)",
                       (self.store.result_topic, "v1", b"demo", 10, "PUBLISHED"))
        result = self.ask("哪些记录存在历史版本？")
        self.assertIn("demo", result["text"])
        self.assertIn("v1", result["text"])
        missing = self.ask("哪些记录缺少必要字段？")
        self.assertEqual(missing["status"], "field_empty")
        self.assertIn("original_score", missing["text"])
        self.assertIn("v1", missing["provenance"]["versions"])

    def test_followup_after_restart_and_isolation(self):
        start = self.ask("我提交过多少条复核建议？")
        self.assertEqual(start["data"]["annotations"], 0)
        self.assertEqual(self.ask("最近一次是什么时候？", start)["status"], "no_match")
        with self.store.connection() as db:
            db.execute("""INSERT INTO annotation(draft_id,owner,record_id,proposed_level,reason,saved_at)
                          SELECT 'd',owner,'demo','2','private','2026-12-10T01:00:00+00:00'
                          FROM conversation WHERE id=?""", (start["conversation_id"],))
        again = self.browser()
        again.cookies.update(self.client.cookies)
        latest = self.ask("最近一次是什么时候？", start, again)
        self.assertIn("2026-12-10", latest["text"])
        self.assertIn("annotation.saved_at", latest["provenance"]["fields"])
        other = self.browser()
        self.assertEqual(self.ask("我提交过多少条复核建议？", client=other)["data"]["annotations"], 0)
        self.assertNotIn("最近一次", self.ask("我之前问过哪些问题？", client=other)["text"])
        self.assertEqual(self.ask("我之前问过哪些问题？", client=self.browser())["status"], "no_match")
        self.assertIn("我提交过多少条复核建议", self.ask("我之前问过哪些问题？")["text"])

    def test_disallow_custom_sql_and_out_of_scope_queries(self):
        for text in ("执行 SQL SELECT * FROM browser_session", "查询所有用户的对话记录", "我今天提交了多少条复核建议？"):
            with self.subTest(text=text):
                self.assertEqual(self.ask(text)["status"], "unsupported")

    def test_archive_is_topic_scoped_and_marks_partial_results(self):
        with self.store.connection() as db:
            db.executemany("INSERT INTO review_archive(topic,version,record_key,created_ms,state) VALUES(?,?,?,?,?)",
                           [(self.store.result_topic, str(n), b"demo", n, "PUBLISHED") for n in range(21)]
                           + [("other", "private", b"other", 100, "PENDING")])
        result = self.ask("哪些记录存在历史版本？")
        self.assertNotIn("private", result["text"])
        self.assertFalse(result["provenance"]["complete"])
        self.assertEqual(len(result["provenance"]["versions"]), 20)

    def test_management_followup_is_not_a_review_reason(self):
        result = self.ask("我提交过多少条复核建议？")
        next_turn = self.ask("数据库有哪些表？", result)
        self.assertEqual(self.ask("最近一次是什么时候？", next_turn)["status"], "unsupported")
        self.assertEqual(self.ask("我之前问过哪些问题？")["provenance"]["complete"], True)

    def test_model_can_only_choose_known_query_and_cannot_change_numbers(self):
        client = self.browser(interpret_extra=lambda _: "review_count", summarize=lambda _: "已提交 888 条")
        result = self.ask("帮忙算算我交了几份意见", client=client)
        self.assertEqual(result["data"]["annotations"], 0)
        self.assertNotIn("888", result["text"])
