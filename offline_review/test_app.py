import importlib.util
import json
from contextlib import closing
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient


class StatisticsTest(unittest.TestCase):
    def test_field_values_use_selected_target_instead_of_schema_lookup(self):
        self.write(1, "T-1")
        self.agent.add_target({"target_id": "T-1", "reportingStation": "east", "timestamp": 1000,
                               "distanceToDeviceM": 1201.0, "speed": 20.0,
                               "sourceRadarTargets": [{"slant_range_m": 1200.0}]})
        client = self.client()
        no_selection = client.post("/v1/review/chat", json={
            "message": "speed字段值是多少"}).json()
        self.assertEqual(no_selection["kind"], "clarification")
        self.assertIn("选择", no_selection["text"])
        direct = client.post("/v1/review/chat", json={
            "page_record_id": "T-1", "message": "speed字段值是多少"}).json()
        self.assertEqual(direct["fields"], {"融合输入": {"speed": 20.0}})
        first = client.post("/v1/review/chat", json={
            "page_record_id": "T-1", "message": "该目标的斜距是多少？"}).json()
        self.assertEqual(first["fields"]["融合输入"], {
            "distanceToDeviceM": 1201.0, "sourceRadarTargets": [{"slant_range_m": 1200.0}]})
        self.assertEqual(first["status"], "ok")
        data = {"conversation_id": first["conversation_id"], "page_record_id": "T-1"}
        value = client.post("/v1/review/chat", json={
            **data, "message": "distanceToDeviceM这个字段值是距设备斜距，该字段值为多少"}).json()
        self.assertEqual(value["fields"], {"融合输入": {"distanceToDeviceM": 1201.0}})
        self.assertNotIn("provenance", value)
        speed = client.post("/v1/review/chat", json={**data, "message": "speed字段值是多少"}).json()
        self.assertEqual(speed["fields"], {"融合输入": {"speed": 20.0}})
        missing = client.post("/v1/review/chat", json={
            **data, "message": "ghost_field字段值是多少"}).json()
        self.assertEqual(missing["status"], "missing_field")
        definition = client.post("/v1/review/chat", json={
            **data, "message": "distanceToDeviceM 是什么意思？"}).json()
        self.assertEqual(definition["kind"], "management")
        self.assertEqual(definition["status"], "no_match")
        self.assertIn("数据字典未收录", definition["text"])

    def test_selected_target_and_conversation_references_query_input_fields(self):
        self.write(1, "T-1")
        self.write(2, "T-2")
        self.agent.add_target({"target_id": "T-1", "reportingStation": "east", "timestamp": 1000,
                               "sourceRadarTargets": [{"radial_speed_m_s": 12}]})
        self.agent.add_target({"target_id": "T-2", "reportingStation": "west", "timestamp": 2000,
                               "sourceRadarTargets": [{"radial_speed_m_s": 23}]})
        client = self.client()
        first = client.post("/v1/review/chat", json={
            "page_record_id": "T-1", "message": "该目标的输入径向速度是多少？"}).json()
        self.assertEqual(first["fields"]["融合输入"]["sourceRadarTargets"],
                         [{"radial_speed_m_s": 12}])
        conversation = first["conversation_id"]
        followup = client.post("/v1/review/chat", json={
            "conversation_id": conversation, "page_record_id": "T-1",
            "message": "它的径向速度呢？"}).json()
        self.assertEqual(followup["target_id"], "T-1")
        switched = client.post("/v1/review/chat", json={
            "conversation_id": conversation, "page_record_id": "T-2",
            "message": "上一条目标的径向速度是多少？"}).json()
        self.assertEqual(switched["target_id"], "T-2")
        explicit = client.post("/v1/review/chat", json={
            "conversation_id": conversation, "page_record_id": "T-2",
            "message": "目标 T-1 的径向速度是多少？"}).json()
        self.assertEqual(explicit["target_id"], "T-1")
        fresh = client.post("/v1/review/chat", json={
            "message": "它的径向速度是多少？"}).json()
        self.assertEqual(fresh["kind"], "clarification")
        self.assertIn("选择", fresh["text"])
        fresh_page = client.post("/v1/review/chat", json={
            "page_record_id": "T-2", "message": "它的径向速度是多少？"}).json()
        self.assertEqual(fresh_page["kind"], "clarification")
        page_reference = client.post("/v1/review/chat", json={
            "page_record_id": "T-2", "message": "该目标的径向速度是多少？"}).json()
        self.assertEqual(page_reference["target_id"], "T-2")

    def test_chat_answers_latest_target_fields_and_current_operation(self):
        self.agent.add_target({"target_id": "X-1", "reportingStation": "east", "timestamp": 1000,
                               "speed": 12, "sourceRadarTargets": [{"rcs": 2}]})
        self.agent.add_target({"target_id": "X-1", "reportingStation": "west", "timestamp": 2000,
                               "speed": 23, "sourceRadarTargets": [{"rcs": 4}]})
        self.agent.add_operation({"zone_id": 3, "protected_zone": [{"radius_Y": 3000}]}, 1000)
        self.agent.add_operation({"zone_id": 4, "protected_zone": [{"radius_Y": 4000}]}, 2000)
        client = self.client()
        answer = client.post("/v1/review/chat", json={
            "message": "目标 X-1 的速度、rcs 和防区编号是什么？"}).json()
        self.assertEqual(answer["kind"], "answer")
        self.assertEqual(answer["station"], "west")
        self.assertEqual(answer["event_ms"], 2000)
        self.assertEqual(answer["fields"]["融合输入"]["speed"], 23)
        self.assertEqual(answer["fields"]["当前作战要素"]["zone_id"], 4)
        self.assertEqual(answer["operation_effective_ms"], 2000)
        self.assertEqual(answer["fields"]["融合输入"]["sourceRadarTargets"], [{"rcs": 4}])
        for message in ("当前作战要素报文", "作战要素全部字段"):
            with self.subTest(message=message):
                full = client.post("/v1/review/chat", json={
                    "message": "目标 X-1 的" + message}).json()
                self.assertEqual(full["status"], "ok")
                self.assertEqual(full["fields"], {"当前作战要素": {
                    "zone_id": 4, "protected_zone": [{"radius_Y": 4000}]}})
        nested = client.post("/v1/review/chat", json={
            "message": "目标 X-1 的 protected_zone 中 radius_Y 是多少？"}).json()
        self.assertEqual(nested["fields"], {"当前作战要素": {
            "protected_zone": [{"radius_Y": 4000}]}})
        missing = client.post("/v1/review/chat", json={"message": "目标 X-1 的不存在字段是什么？"}).json()
        self.assertIn("没有找到所问字段", missing["text"])
        unknown = client.post("/v1/review/chat", json={"message": "目标 X-9 的速度是什么？"}).json()
        self.assertEqual(unknown["kind"], "clarification")

    def test_field_query_categories_and_failure_reasons(self):
        self.agent.add_target({"target_id": "X-1", "reportingStation": "east", "timestamp": 1000,
                               "speed": 12, "empty": None, "raw_payload": "AAH/"})
        client = self.client()
        no_operation = client.post("/v1/review/chat", json={
            "message": "目标 X-1 的当前作战要素报文"}).json()
        self.assertEqual(no_operation["status"], "missing_category")
        self.assertEqual(no_operation["fields"], {})
        self.agent.add_operation({"zone_id": 4, "protected_zone": [{"radius_Y": 4000}]}, 1000)
        for message in ("当前作战要素报文", "作战要素全部字段"):
            with self.subTest(message=message):
                result = client.post("/v1/review/chat", json={
                    "message": "目标 X-1 的" + message}).json()
                self.assertEqual(result["status"], "ok")
                self.assertTrue(result["full_query"])
                self.assertEqual(result["summary_only"], message == "当前作战要素报文")
                self.assertEqual(result["fields"], {"当前作战要素": {
                    "zone_id": 4, "protected_zone": [{"radius_Y": 4000}]}})
                self.assertNotIn("raw_payload", result["text"])
        fusion = client.post("/v1/review/chat", json={
            "message": "目标 X-1 的融合输入全部字段"}).json()
        self.assertEqual(fusion["fields"]["融合输入"]["raw_payload"], "AAH/")
        self.assertNotIn("AAH/", fusion["text"])
        cases = (
            ("目标 X-1 的作战要素 speed字段值是多少", "category_mismatch"),
            ("目标 X-1 的 ghost_field字段值是多少", "missing_field"),
            ("目标 X-1 的 empty字段值是多少", "field_empty"),
            ("目标 X-1 的什么情况", "unsupported"),
            ("目标 X-9 的作战要素报文", "missing_record"),
        )
        for message, status in cases:
            with self.subTest(message=message):
                result = client.post("/v1/review/chat", json={"message": message}).json()
                self.assertEqual(result["status"], status)
        partial = client.post("/v1/review/chat", json={
            "message": "目标 X-1 的作战要素 zone_id 和 speed字段值是多少"}).json()
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["fields"], {"当前作战要素": {"zone_id": 4}})
        self.assertIn("存在于其他类别", partial["text"])

    def test_paging_deduplicates_before_limit_and_preserves_full_list(self):
        self.write(1)
        self.write(2, "B-2")
        self.write(3, "C-3")
        with self.agent.db:
            self.agent.db.execute("UPDATE outbox SET created_ms=100")
            self.agent.db.execute("""
                INSERT INTO outbox(output_id,source_inbox_id,topic,key_bytes,body,headers,state,created_ms)
                SELECT '4',source_inbox_id,topic,key_bytes,body,headers,state,100 FROM outbox WHERE output_id='1'
            """)
        client = self.client()
        url = "/v1/review/records"
        first = client.get(url, params={"limit": 2}).json()
        second = client.get(url, params={"limit": 2, "offset": 2}).json()
        self.assertEqual([r["version"] for r in first["records"]], ["4", "3"])
        self.assertTrue(first["has_more"])
        self.assertFalse(second["has_more"])
        self.assertEqual(first["records"] + second["records"], client.get(url).json()["records"])
        self.assertEqual(client.get(url + "?limit=0").status_code, 422)
        self.assertEqual(client.get(url + "?offset=-1").status_code, 422)

    def test_unrelated_body_is_not_decoded_for_single_record_or_statistics(self):
        self.write(1)
        self.write(2, "B-2")
        with self.agent.db:
            self.agent.db.execute("UPDATE outbox SET body=? WHERE output_id='2'", (b"{",))
        client = self.client()
        with self.subTest("detail"):
            detail = client.get("/v1/review/records/A-1").json()
            self.assertEqual(detail["record"]["version"], "1")
        with self.subTest("question"):
            answer = client.post("/v1/review/chat", json={"message": "a-1 是什么等级？"}).json()
            self.assertEqual(answer["source"]["version"], "1")
        with self.subTest("statistics"):
            answer = client.post("/v1/review/chat", json={"message": "复核统计"}).json()
            self.assertEqual(answer["statistics"]["versions"], 2)

    def setUp(self):
        from threat_agent.storage import SQLiteStore
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "shared.db"
        self.agent = SQLiteStore(self.path, role="shadow")
        self.addCleanup(self.agent.close)

    def client(self, **options):
        from offline_review.app import create_app
        client = TestClient(create_app(self.path, **options), base_url="http://127.0.0.1:8091")
        self.addCleanup(client.close)
        return client

    def write(self, offset, target="A-1", headers=(), topic="threatResult"):
        inbox, _ = self.agent.ingest("fusion", "test", 0, offset, 1000, b"{}")
        self.agent.finish_with_outbox(inbox["inbox_id"], "DONE", {
            "output_id": str(offset), "topic": topic, "key": target.encode(),
            "headers": headers, "body": json.dumps({
                "target_id": target, "sendTime": 1000 * offset,
                "threatAssessment": [{"level": "3", "score": 52.5, "assess_reasoning": "sample"}],
            }).encode(),
        }, replace_result=True)

    def save_suggestion(self, client, level):
        result = client.post("/v1/review/chat", json={
            "message": f"建议 A-1 改为{level}，理由是复核说明{level}"
        }).json()
        data = {"draft_id": result["draft"]["draft_id"]}
        client.post("/v1/review/annotations", json=data).raise_for_status()
        return data

    def test_adoption_is_explicit_private_durable_and_visible_in_chat(self):
        self.write(1)
        original = self.agent.db.execute("SELECT body FROM outbox").fetchone()[0]
        client = self.client()
        suggestion = self.save_suggestion(client, "2")
        url = "/v1/review/records/A-1"
        adopt = "/v1/review/adoptions"
        before = client.get(url).json()["record"]
        self.assertEqual(before["effective_level"], "3")
        self.assertIsNone(before["adoption"])
        other = self.client()
        self.assertEqual(other.post(adopt, json=suggestion).status_code, 404)
        saved = client.post(adopt, json=suggestion)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json(), client.post(adopt, json=suggestion).json())
        self.assertEqual(other.get(url).json()["record"]["effective_level"], "3")
        again = self.client()
        again.cookies.update(client.cookies)
        detail = again.get(url).json()
        listing = again.get("/v1/review/records").json()["records"][0]
        chat = again.post("/v1/review/chat", json={"message": "查看该目标的评估记录", "page_record_id": "A-1"}).json()
        answer = again.post("/v1/review/chat", json={"message": "A-1 是什么等级？"}).json()
        for record in (detail["record"], listing, chat["records"][0], answer["source"]):
            self.assertEqual(record["level"], "3")
            self.assertEqual(record["score"], 52.5)
            self.assertEqual(record["effective_level"], "2")
            self.assertEqual(record["adoption"]["reason"], "复核说明2")
        self.assertIn("正式复核等级为2", answer["text"])
        self.assertEqual(detail["annotations"][0]["adopted_at"], saved.json()["adopted_at"])
        self.assertEqual(self.agent.db.execute("SELECT body FROM outbox").fetchone()[0], original)
        self.assertEqual(self.agent.db.execute("SELECT COUNT(*) FROM review_adoption").fetchone()[0], 1)

    def test_score_only_draft_does_not_restore_outdated_grade(self):
        self.write(1)
        client = self.client()
        draft = client.post("/v1/review/chat", json={"message": "修改分数为75，理由为核对",
                                                     "page_record_id": "A-1"}).json()["draft"]
        body = {"draft_id": draft["draft_id"]}
        url = "/v1/review/adoptions"
        client.post(url, json=self.save_suggestion(client, "2")).raise_for_status()
        client.post("/v1/review/annotations", json=body).raise_for_status()
        result = client.post(url, json=body).json()
        self.assertEqual((result["effective_level"], result["effective_score"]), ("2", 75))

    def test_review_once(self):
        self.write(1)
        client = self.client()
        data = {"page_record_id": "A-1"}
        def chat(message, **fields):
            result = client.post("/v1/review/chat", json={**data, "message": message, **fields}).json()
            data["conversation_id"] = result["conversation_id"]
            return result
        self.assertEqual(chat("确认复核")["kind"], "clarification")
        for message, grade, score in [("将分数修改为75", "3", 75), ("将等级修改为2", "2", 75),
                                      ("等级改为4，分数为0", "4", 0)]:
            self.assertNotIn("draft", chat(message))
            draft = chat("理由是人工核对")["draft"]
            fields = {"confirm_draft_id": draft["draft_id"]} if score == 0 else {}
            self.assertEqual(chat("确认复核", **fields)["kind"], "reviewed")
            record = chat("查询评估记录")["records"][0]
            self.assertFalse(record["pending_adoption"])
            self.assertEqual((record["effective_level"], record["effective_score"]), (grade, score))
        self.assertEqual(chat("确认复核")["kind"], "clarification")
        self.assertEqual(len(client.get("/v1/review/records/A-1").json()["annotations"]), 3)

    def test_existing_review_needs_preview(self):
        self.write(1)
        client = self.client()
        saved = self.save_suggestion(client, "2")
        data = {"page_record_id": "A-1", "message": "将待采纳建议设置为已采纳"}
        result = client.post("/v1/review/chat", json=data).json()
        self.assertEqual(result["preview"]["draft_id"], saved["draft_id"])
        self.assertIsNone(client.get("/v1/review/records/A-1").json()["record"]["adoption"])
        data.update(message="确认复核", conversation_id=result["conversation_id"])
        self.assertEqual(client.post("/v1/review/chat", json=data).json()["kind"], "reviewed")
        self.assertEqual(len(client.get("/v1/review/records/A-1").json()["annotations"]), 1)

    def test_review_binding(self):
        self.write(1)
        client = self.client()
        data = {"page_record_id": "A-1"}
        def chat(message, **fields):
            response = client.post("/v1/review/chat", json={**data, "message": message, **fields})
            if response.is_success:
                data["conversation_id"] = response.json()["conversation_id"]
            return response
        message = "将分数修改为75，理由为核对"
        old = chat(message).json()["draft"]["draft_id"]
        chat("取消复核").raise_for_status()
        self.assertEqual(chat("确认复核").json()["kind"], "clarification")
        chat(message).raise_for_status()
        self.assertEqual(chat("确认复核", confirm_draft_id=old).status_code, 409)
        self.assertEqual(client.get("/v1/review/records/A-1").json()["annotations"], [])
        other = self.save_suggestion(client, "2")
        client.post("/v1/review/adoptions", json=other).raise_for_status()
        self.assertEqual(chat("确认复核").status_code, 409)
        detail = client.get("/v1/review/records/A-1").json()
        self.assertEqual(len(detail["annotations"]), 1)
        self.assertEqual(detail["record"]["effective_score"], 52.5)

    def test_stale_review_rolls_back(self):
        self.write(1)
        client = self.client()
        data = {"page_record_id": "A-1", "message": "修改分数为75，理由是核对"}
        result = client.post("/v1/review/chat", json=data).json()
        data.update(message="确认复核", conversation_id=result["conversation_id"])
        self.write(2)
        self.assertEqual(client.post("/v1/review/chat", json=data).status_code, 409)
        self.assertEqual(client.get("/v1/review/records/A-1").json()["annotations"], [])

    def test_private_review_scores(self):
        self.write(1)
        client = self.client()
        url = "/v1/review/records/A-1"
        previous = 52.5
        for message, proposed, score, grade in [
            ("修改分数为75", 75, 75, "3"),
            ("将等级修改为2，分数为0", 0, 0, "2"),
            ("建议等级改为4", None, 0, "4"),
            ("建议分数为88.5", 88.5, 88.5, "4"),
        ]:
            draft = client.post("/v1/review/chat", json={"message": message + "，理由为复核说明",
                                                        "page_record_id": "A-1"}).json()["draft"]
            self.assertEqual(draft["proposed_score"], proposed)
            body = {"draft_id": draft["draft_id"]}
            for _ in range(2):
                self.assertEqual(client.post("/v1/review/annotations", json=body).json()["proposed_score"], proposed)
            before = client.get(url).json()["record"]
            self.assertEqual((before["proposed_score"], before["effective_score"]), (proposed, previous))
            for _ in range(2):
                self.assertEqual(client.post("/v1/review/adoptions", json=body).json()["effective_score"], score)
            detail = client.get(url).json()
            self.assertEqual(detail["annotations"][0]["proposed_score"], proposed)
            record = detail["record"]
            self.assertEqual((record["score"], record["effective_score"], record["effective_level"]), (52.5, score, grade))
            self.assertEqual(record["adoption"]["previous_score"], previous)
            previous = score
        self.assertEqual(self.client().get(url).json()["record"]["effective_score"], 52.5)

    def test_new_suggestion_needs_readoption_and_old_version_cannot_be_applied(self):
        self.write(1)
        client = self.client()
        url = "/v1/review/records/A-1"
        adopt = "/v1/review/adoptions"
        old = self.save_suggestion(client, "1")
        first = self.save_suggestion(client, "2")
        self.assertEqual(client.post(adopt, json=old).status_code, 409)
        client.post(adopt, json=first).raise_for_status()
        second = self.save_suggestion(client, "4")
        pending_record = client.get(url).json()["record"]
        self.assertEqual(pending_record["effective_level"], "2")
        self.assertIsNone(pending_record["adoption"]["previous"])
        client.post(adopt, json=second).raise_for_status()
        self.assertEqual(client.post(adopt, json=first).status_code, 409)
        replaced = client.get(url).json()["record"]
        self.assertEqual(replaced["effective_level"], "4")
        previous = replaced["adoption"]["previous"]
        self.assertEqual(previous["level"], "2")
        self.assertEqual(previous["adopted_at"], client.get(url).json()["annotations"][1]["adopted_at"])
        pending = self.save_suggestion(client, "5")
        self.write(2)
        self.assertEqual(client.post(adopt, json=pending).status_code, 409)
        detail = client.get(url).json()
        self.assertIsNone(detail["record"]["adoption"])
        self.assertEqual(detail["record"]["effective_level"], "3")
        self.assertEqual(sum(bool(a["adopted_at"]) for a in detail["annotations"]), 2)

    def test_identical_grade_in_new_suggestion_still_needs_adoption(self):
        self.write(1)
        client = self.client()
        url = "/v1/review/records/A-1"
        adopt = "/v1/review/adoptions"
        draft = client.post("/v1/review/chat", json={"message": "建议 A-1 改为2，理由是原建议"}).json()["draft"]
        first = {"draft_id": draft["draft_id"]}
        self.assertEqual(client.post(adopt, json=first).status_code, 404)
        client.post("/v1/review/annotations", json=first).raise_for_status()
        client.post(adopt, json=first).raise_for_status()
        second = self.save_suggestion(client, "2")
        record = client.get(url).json()["record"]
        self.assertTrue(record["pending_adoption"])
        self.assertEqual(record["adoption"]["reason"], "原建议")
        client.post(adopt, json=second).raise_for_status()
        record = client.get(url).json()["record"]
        self.assertFalse(record["pending_adoption"])
        self.assertEqual(record["adoption"]["reason"], "复核说明2")

    def test_numeric_contract_read_only_score_and_archive(self):
        self.write(1, headers=[["agent-review-required", "false"]])
        client = self.client()
        self.assertEqual(client.get("/v1/review/records").json()["records"][0]["score"], 52.5)
        for invalid in ("高", "0", "6", "12", "3.5"):
            result = client.post("/v1/review/chat", json={"message": f"建议 A-1 改为{invalid}，理由是测试"}).json()
            self.assertEqual(result["kind"], "clarification")
        for grade in "12345":
            result = client.post("/v1/review/chat", json={"message": f"建议 A-1 改为{grade}级，理由是测试"}).json()
            self.assertEqual(result["draft"]["proposed_level"], grade)
            self.assertEqual(result["draft"]["score"], 52.5)
        client.post("/v1/review/annotations", json={"draft_id": result["draft"]["draft_id"]}).raise_for_status()
        self.write(2)
        detail = self.client()
        detail.cookies.update(client.cookies)
        history = detail.get("/v1/review/records/A-1").json()["annotations"]
        self.assertEqual(history[0]["source"]["score"], 52.5)
        self.assertEqual(history[0]["level_format"], "numeric")
        row = self.agent.db.execute("SELECT original_score, original_level, original_reason, review_required "
                                    "FROM review_archive WHERE version='1'").fetchone()
        self.assertEqual(tuple(row), (52.5, "3", "sample", 0))

    def test_old_schema_migrates_twice_without_converting_or_guessing(self):
        self.write(1)
        self.agent.db.executescript("""
            CREATE TABLE draft_source(draft_id TEXT PRIMARY KEY, version TEXT, evaluated_at TEXT, level TEXT, reason TEXT);
            INSERT INTO draft_source VALUES ('active','1','t','3','sample'), ('past','v0','t','2','prior');
            CREATE TABLE review_archive(topic TEXT, version TEXT, record_key BLOB, created_ms INTEGER, state TEXT,
                                        PRIMARY KEY(topic, version));
            INSERT INTO review_archive VALUES ('threatResult','v0',X'41',1,'PUBLISHED'),
                                              ('threatResult','unknown',X'42',2,'PENDING');
            CREATE TRIGGER archive_review_version AFTER DELETE ON outbox BEGIN
                INSERT INTO review_archive VALUES (OLD.topic,OLD.output_id,OLD.key_bytes,OLD.created_ms,OLD.state);
            END;
        """)
        self.client()
        self.client()
        self.assertEqual(self.agent.db.execute("SELECT score FROM draft_source WHERE draft_id='active'").fetchone()[0], 52.5)
        self.write(2)
        rows = self.agent.db.execute("SELECT version,original_score,original_level,original_reason FROM review_archive ORDER BY version")
        self.assertEqual([tuple(row) for row in rows], [
            ("1", 52.5, "3", "sample"), ("unknown", None, None, None), ("v0", None, "2", "prior")])

    def test_old_conversation_has_no_invented_messages(self):
        client = self.client()
        client.get("/v1/review/records")
        with self.agent.db:
            self.agent.db.execute("INSERT INTO conversation SELECT 'old',id,2,'{}' FROM browser_session")
        url = "/v1/review/conversations/old"
        self.assertEqual(client.get(url).json()["messages"], [])
        client.post("/v1/review/chat", json={"conversation_id": "old", "message": "复核统计"}).raise_for_status()
        history = client.get(url).json()
        self.assertEqual(len(history["messages"]), 2)
        self.assertTrue(history["partial"])

    def test_archive_corrupt_body_keeps_unknowns_null(self):
        self.write(1)
        self.client()
        with self.agent.db:
            self.agent.db.execute("UPDATE outbox SET body=?, headers='{'", (b"{",))
        self.write(2)
        row = self.agent.db.execute("SELECT original_score,original_level,original_reason,review_required "
                                    "FROM review_archive").fetchone()
        self.assertEqual(tuple(row), (None, None, None, None))

    def test_transcript_is_private_and_resumable(self):
        self.write(1)
        client = self.client()
        message = "  A-1 是什么等级？  "
        first = client.post("/v1/review/chat", json={"message": message}).json()
        cid = first["conversation_id"]
        url = "/v1/review/conversations"
        other = self.client()
        self.assertEqual(other.get(url).json()["conversations"], [])
        self.assertEqual(other.get(url + "/" + cid).status_code, 404)
        again = self.client()
        again.cookies.update(client.cookies)
        self.assertEqual(again.get(url).json()["conversations"][0]["conversation_id"], cid)
        follow = again.post("/v1/review/chat", json={"message": "为什么？", "conversation_id": cid}).json()
        self.assertEqual(follow["source"]["reason"], "sample")
        rows = again.get(url + "/" + cid).json()["messages"]
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"] * 2)
        self.assertEqual(rows[0]["text"], message)
        self.assertEqual(rows[1]["text"], first["text"])
        self.assertEqual(rows[1]["source"]["version"], "1")
        self.assertTrue(all(r["created_at"] for r in rows))

    def test_all_states_and_review_flag_are_independent(self):
        self.write(1, headers=[["agent-review-required", "true"]])
        self.write(2, "B-2", [["agent-review-required", "false"]])
        self.write(3, "C-3")
        self.agent.mark_outbox_published("1")
        self.agent.quarantine_outbox("2", "test")
        client = self.client()
        records = client.get("/v1/review/records").json()["records"]
        self.assertEqual({r["target_id"]: (r["publication_state"], r["review_required"]) for r in records},
                         {"A-1": ("PUBLISHED", True), "B-2": ("QUARANTINED", False), "C-3": ("PENDING", None)})
        detail = client.get("/v1/review/records/B-2").json()["record"]
        self.assertEqual(detail["publication_state"], "QUARANTINED")
        answer = client.post("/v1/review/chat", json={"message": "A-1 是什么等级？"}).json()
        self.assertIs(answer["source"]["review_required"], True)

    def test_offline_replacements_restart_and_topic_isolation(self):
        self.write(1)
        self.agent.mark_outbox_published("1")
        self.client().close()
        self.write(2)
        self.agent.quarantine_outbox("2", "test")
        self.write(3)
        self.write(4, topic="other")
        self.write(5, topic="other")
        for _ in range(2):
            client = self.client()
            stats = client.get("/v1/review/statistics").json()
            self.assertEqual(stats["versions"], 3)
            self.assertEqual(stats["current_records"], 1)
            self.assertEqual(stats["states"], {"PUBLISHED": 1, "QUARANTINED": 1, "PENDING": 1})
            answer = client.post("/v1/review/chat", json={"message": "历史记录统计"}).json()
            self.assertEqual(answer["statistics"], stats)
            self.assertIn("不可统计", answer["text"])

    def test_invalid_quarantined_headers_do_not_hide_other_records(self):
        self.write(1)
        self.write(2, "B-2")
        self.agent.quarantine_outbox("1", "invalid outbox headers")
        with self.agent.db:
            self.agent.db.execute("UPDATE outbox SET headers='{' WHERE output_id='1'")
        with self.assertLogs(level="WARNING"):
            records = self.client().get("/v1/review/records").json()["records"]
        self.assertEqual(len(records), 2)
        self.assertIsNone(records[1]["review_required"])
        self.assertEqual(records[1]["publication_state"], "QUARANTINED")

    def test_corrupt_isolated_body_is_visible_but_cannot_be_reviewed(self):
        self.write(1)
        self.write(2, "B-2")
        self.agent.quarantine_outbox("1", "invalid outbox JSON body")
        with self.agent.db:
            self.agent.db.execute("UPDATE outbox SET body=? WHERE output_id='1'", (b"{",))
        client = self.client()
        with self.assertLogs(level="WARNING"):
            records = client.get("/v1/review/records").json()["records"]
            result = client.post("/v1/review/chat", json={"message": "建议 A-1 改为2，理由是测试"}).json()
        self.assertEqual([r["target_id"] for r in records], ["B-2", "A-1"])
        self.assertIsNone(records[1]["level"])
        self.assertIsNone(records[1]["evaluated_at"])
        self.assertEqual(records[1]["publication_state"], "QUARANTINED")
        self.assertEqual(result["kind"], "clarification")
        self.assertNotIn("draft", result)

    def test_statistics_does_not_replace_a_pending_review(self):
        self.write(1)
        client = self.client(summarize=lambda facts: "目前" + "，".join(facts.splitlines()) + "。")
        start = client.post("/v1/review/chat", json={"message": "建议 A-1 改为2"}).json()
        data = {"conversation_id": start["conversation_id"]}
        summary = client.post("/v1/review/chat", json={**data, "message": "全局复核统计"}).json()
        self.assertTrue(summary["text"].startswith("目前当前记录 1 条"))
        draft = client.post("/v1/review/chat", json={**data, "message": "理由是测试"}).json()["draft"]
        self.assertEqual(draft["version"], "1")

    def test_private_counts_survive_duplicate_confirmation_and_replacement(self):
        self.write(1)
        client = self.client()
        for i in range(2):
            draft = client.post("/v1/review/chat", json={"message": "建议 A-1 改为2，理由是测试"}).json()["draft"]
            for _ in range(2):
                self.assertEqual(client.post("/v1/review/annotations", json={"draft_id": draft["draft_id"]}).status_code, 200)
        self.write(2)
        answer = client.post("/v1/review/chat", json={"message": "我的复核统计"}).json()
        self.assertEqual(answer["statistics"]["annotations"], 2)
        self.assertEqual(answer["statistics"]["reviewed_versions"], 1)
        self.assertEqual(self.client().get("/v1/review/statistics").json()["annotations"], 0)
        history = client.post("/v1/review/chat", json={"message": "查看 A-1 的复核历史"}).json()
        self.assertEqual(len(history["annotations"]), 2)
        self.assertEqual(history["annotations"][0]["source"]["version"], "1")

    def test_summary_timeout_or_fabricated_numbers_keep_sql_result(self):
        def timeout(_):
            raise TimeoutError

        for summarize in (timeout, lambda _: "共计998条", lambda facts: facts.splitlines()[0]):
            result = self.client(summarize=summarize).post("/v1/review/chat", json={"message": "复核摘要"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["statistics"]["versions"], 0)
            self.assertNotIn("998", result.json()["text"])
            self.assertIn("模型", result.json()["text"])

    def test_model_can_add_colons_without_changing_the_counts(self):
        def with_colons(facts):
            return "。".join(line.replace(" ", "：", 1) for line in facts.splitlines())
        response = self.client(summarize=with_colons).post("/v1/review/chat", json={"message": "复核摘要"})
        self.assertIn("当前记录：0 条", response.json()["text"])


class SharedDatabaseTest(unittest.TestCase):
    def test_pre_upgrade_drafts_cannot_be_attached_to_current_record(self):
        import sqlite3
        from offline_review.storage import Store, StaleDraft

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE draft(id TEXT PRIMARY KEY, owner TEXT, record_id TEXT,
                                       proposed_level TEXT, reason TEXT);
                    INSERT INTO draft VALUES ('old', 'me', 'A', '中', '旧建议');
                    INSERT INTO draft VALUES ('pending', 'me', 'A', '高', '未提交');
                """)
            from threat_agent.storage import SQLiteStore
            # Initialize the shared database schema without claiming a role.
            with closing(SQLiteStore(path)):
                pass
            store = Store(path)
            with store.connection() as db:
                db.execute("INSERT INTO annotation(sequence,draft_id,owner,record_id,proposed_level,reason,saved_at) VALUES (1, 'old', 'me', 'A', '中', '旧建议', '2026-01-01')")
            self.assertIsNone(store.annotations("me", "A")[0]["source"])
            self.assertEqual(store.annotations("me", "A")[0]["level_format"], "legacy")
            self.assertIsNone(store.annotations("me", "A")[0]["adopted_at"])
            self.assertEqual(store.confirm("me", "old")["reason"], "旧建议")
            with self.assertRaises(StaleDraft):
                store.confirm("me", "pending")

    def test_reads_and_updates_agent_result_in_shared_database(self):
        from offline_review.app import create_app
        from threat_agent.storage import SQLiteStore
        import json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shared.db"
            with closing(SQLiteStore(path, role="shadow")) as agent:
                inbox, _ = agent.ingest("fusion", "MultiSrcFusData", 0, 1, 1000, b"{}")
                agent.finish_with_outbox(inbox["inbox_id"], "DONE", {
                    "output_id": "result-1", "topic": "threatResult", "key": b"T-900",
                    "body": json.dumps({"target_id": "T-900", "sendTime": 1000,
                                        "threatAssessment": [{"level": "3", "score": 52,
                                                              "assess_reasoning": "接近防护区"}]}).encode(),
                    "headers": [],
                })
            with TestClient(create_app(path), base_url="http://127.0.0.1:8091") as client:
                records = client.get("/v1/review/records").json()["records"]
                self.assertEqual([row["target_id"] for row in records], ["T-900"])
                self.assertEqual(records[0]["level"], "3")
                answer = client.post("/v1/review/chat", json={"message": "T-900 是什么等级？"}).json()
                self.assertEqual(answer["source"]["target_id"], "T-900")
                self.assertEqual(answer["source"]["level"], "3")
                self.assertEqual(client.get("/v1/review/records/T-900").json()["record"]["reason"],
                                 "接近防护区")
                draft = client.post("/v1/review/chat", json={
                    "message": "建议 T-900 改为4，理由是需要人工复核"
                }).json()["draft"]
                self.assertEqual(client.post("/v1/review/annotations", json={
                    "draft_id": draft["draft_id"]
                }).status_code, 200)
                self.assertEqual(client.get("/v1/review/records").json()["records"][0]
                                 ["proposed_level"], "4")
                stale = client.post("/v1/review/chat", json={
                    "message": "建议 T-900 改为2，理由是旧版草稿"
                }).json()["draft"]
                pending = client.post("/v1/review/chat", json={"message": "建议 T-900 改为2"}).json()
                cookies = dict(client.cookies)
            with closing(SQLiteStore(path, role="shadow")) as agent:
                self.assertEqual(agent.db.execute("SELECT count(*) FROM annotation").fetchone()[0], 1)
                inbox, _ = agent.ingest("fusion", "MultiSrcFusData", 0, 2, 2000, b"{}")
                agent.finish_with_outbox(inbox["inbox_id"], "DONE", {
                    "output_id": "result-2", "topic": "threatResult", "key": b"T-900",
                    "body": json.dumps({"target_id": "T-900", "sendTime": 2000,
                                        "threatAssessment": [{"level": "4", "score": 70,
                                                              "assess_reasoning": "继续接近"}]}).encode(),
                    "headers": [],
                }, replace_result=True)
            with TestClient(create_app(path), base_url="http://127.0.0.1:8091") as client:
                client.cookies.update(cookies)
                records = client.get("/v1/review/records").json()["records"]
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["level"], "4")
                with self.subTest("old suggestion is history only"):
                    self.assertIsNone(records[0]["proposed_level"])
                    detail = client.get("/v1/review/records/T-900").json()
                    self.assertIsNone(detail["record"]["proposed_level"])
                    source = detail["annotations"][0]["source"]
                    self.assertEqual(source["version"], "result-1")
                    self.assertEqual(source["level"], "3")
                    self.assertEqual(source["reason"], "接近防护区")
                with self.subTest("retry saved confirmation"):
                    self.assertEqual(client.post("/v1/review/annotations", json={
                        "draft_id": draft["draft_id"]}).status_code, 200)
                with self.subTest("stale draft"):
                    response = client.post("/v1/review/annotations", json={"draft_id": stale["draft_id"]})
                    self.assertEqual(response.status_code, 409)
                    self.assertIn("重新核对", response.json()["detail"])
                with self.subTest("pending proposal changed"):
                    turn = client.post("/v1/review/chat", json={
                        "conversation_id": pending["conversation_id"], "message": "理由是补充说明"
                    }).json()
                    self.assertEqual(turn["kind"], "clarification")
                    self.assertIn("重新核对", turn["text"])
                fresh = client.post("/v1/review/chat", json={
                    "message": "建议 T-900 改为2，理由是重新核对"
                }).json()["draft"]
                self.assertEqual(client.post("/v1/review/annotations", json={
                    "draft_id": fresh["draft_id"]}).status_code, 200)
                history = client.get("/v1/review/records/T-900").json()["annotations"]
                self.assertEqual(len(history), 2)

    def test_chat_finds_a_live_target_id_outside_demo_format(self):
        from offline_review.app import create_app
        from threat_agent.storage import SQLiteStore
        import json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shared.db"
            with closing(SQLiteStore(path, role="shadow")) as agent:
                inbox, _ = agent.ingest("fusion", "MultiSrcFusData", 0, 1, 1000, b"{}")
                agent.finish_with_outbox(inbox["inbox_id"], "DONE", {
                    "output_id": "result-1", "topic": "threatResult", "key": b"g-900",
                    "body": json.dumps({"target_id": "g-900", "sendTime": 1000,
                                        "threatAssessment": [{"level": "2", "score": 30,
                                                              "assess_reasoning": "远离防护区"}]}).encode(),
                    "headers": [],
                })
            with TestClient(create_app(path), base_url="http://127.0.0.1:8091") as client:
                answer = client.post("/v1/review/chat", json={
                    "message": "g-900 是什么等级？"
                }).json()
                self.assertEqual(answer["source"]["target_id"], "g-900")
                for context in ({"page_record_id": "g-900"}, {"conversation_id": answer["conversation_id"]}):
                    with self.subTest(context=context):
                        result = client.post("/v1/review/chat", json={
                            **context, "message": "g-901 是什么等级？"}).json()
                        self.assertEqual(result["kind"], "clarification")
                        self.assertNotIn("source", result)


class ReviewAppTest(unittest.TestCase):

    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("offline_review.app"), "离线复核入口尚未实现")
        from offline_review.app import create_app
        from offline_review.fixtures import RECORDS

        records_patch = patch("offline_review.storage.Store.records", return_value=RECORDS)
        records_patch.start()
        self.addCleanup(records_patch.stop)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "review.db"
        self.app = create_app(self.db)
        from threat_agent.storage import SQLiteStore
        with closing(SQLiteStore(self.db, role="shadow")) as agent:
            for offset, record in enumerate(RECORDS):
                inbox, _ = agent.ingest("fusion", "test", 0, offset, 1000, b"{}")
                agent.finish_with_outbox(inbox["inbox_id"], "DONE", {
                    "output_id": record.version, "topic": "threatResult",
                    "key": record.target_id.encode(), "body": b"{}",
                })
        self.client = self.new_client()
        self.conversation = None

    def new_client(self):
        client = TestClient(self.app, base_url="http://127.0.0.1:8091")
        self.addCleanup(client.close)
        return client

    def chat(self, message=None, page=None, selection=None):
        response = self.client.post("/v1/review/chat", json={
            "message": message, "page_record_id": page,
            "conversation_id": self.conversation, "selected_record_id": selection,
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.conversation = result["conversation_id"]
        return result

    def confirm(self, draft, client=None):
        return (client or self.client).post("/v1/review/annotations", json={"draft_id": draft})

    def detail(self, record, client=None):
        response = (client or self.client).get("/v1/review/records/" + record)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_lists_records_and_resolves_page_selection(self):
        response = self.client.get("/v1/review/records")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r["record_id"] for r in response.json()["records"]],
                         ["sim-042-b", "sim-042-a", "sim-017-a"])
        result = self.chat("这个目标是什么等级？", page="sim-042-a")
        self.assertEqual(result["source"]["record_id"], "sim-042-a")
        self.assertEqual(result["source"]["level"], "低")

    def test_record_cards_report_only_the_browsers_latest_saved_suggestion(self):
        original = self.client.get("/v1/review/records").json()["records"]
        self.assertIsNone(next(row for row in original if row["record_id"] == "sim-042-a")["proposed_level"])

        for level in ("2", "4"):
            draft = self.chat(f"建议改为{level}，理由是验证列表显示", page="sim-042-a")["draft"]
            self.assertEqual(self.confirm(draft["draft_id"]).status_code, 200)

        rows = {row["record_id"]: row for row in self.client.get("/v1/review/records").json()["records"]}
        self.assertEqual(rows["sim-042-a"]["level"], "低")
        self.assertEqual(rows["sim-042-a"]["proposed_level"], "4")
        self.assertIsNone(rows["sim-042-b"]["proposed_level"])

        stranger_rows = self.new_client().get("/v1/review/records").json()["records"]
        self.assertTrue(all(row["proposed_level"] is None for row in stranger_rows))

    def test_explicit_id_wins_and_followup_keeps_latest_resolved_record(self):
        result = self.chat("目标 t-042 是什么等级？", page="sim-017-a")
        self.assertEqual(result["source"]["record_id"], "sim-042-b")
        self.assertEqual(result["source"]["level"], "中")
        followup = self.chat("为什么？", page="sim-017-a")
        self.assertEqual(followup["source"]["record_id"], "sim-042-b")
        self.assertIn("第二版", followup["source"]["reason"])

    def test_date_disambiguates_and_missing_reason_is_explicit(self):
        result = self.chat("T-042 2026-12-08 是什么等级？")
        self.assertEqual(result["source"]["record_id"], "sim-042-a")
        missing = self.chat("为什么 T-017 是这个等级？")
        self.assertEqual(missing["source"]["record_id"], "sim-017-a")
        self.assertIsNone(missing["source"]["reason"])
        self.assertIn("没有保存", missing["text"])

    def test_spaced_id_resolves_and_unknown_explicit_id_never_uses_page(self):
        result = self.chat("t - 042 是什么等级？", page="sim-017-a")
        self.assertEqual(result["source"]["target_id"], "T-042")
        for message in ("编号 ABC 是什么等级？", "目标ID 9876 是什么等级？", "编号 a9b 是什么等级？"):
            with self.subTest(message=message):
                self.assertEqual(self.chat(message, page="sim-017-a")["kind"], "clarification")

    def test_unknown_target_does_not_use_the_page_record(self):
        result = self.chat("T-999 是什么等级？", page="sim-042-a")
        self.assertEqual(result["kind"], "clarification")
        self.assertNotIn("source", result)

    def test_explicit_page_reference_returns_to_the_selected_record(self):
        self.chat("T-042 是什么等级？", page="sim-017-a")
        result = self.chat("当前页面这条记录为什么是这个等级？", page="sim-017-a")
        self.assertEqual(result["source"]["record_id"], "sim-017-a")

    def test_opening_a_different_record_retargets_an_unqualified_question(self):
        self.chat("等级是什么？", page="sim-042-a")
        result = self.chat("等级是什么？", page="sim-017-a")
        self.assertEqual(result["source"]["record_id"], "sim-017-a")

    def test_global_chat_accepts_only_a_target_id(self):
        result = self.chat("T-042")
        self.assertEqual(result["source"]["record_id"], "sim-042-b")
        result = self.chat("T-042 2026-12-08")
        self.assertEqual(result["source"]["record_id"], "sim-042-a")

    def test_chat_lists_all_targets_and_records_even_with_a_record_open(self):
        result = self.chat("现在已有哪些目标的评估记录？", page="sim-017-a")
        self.assertEqual(result["kind"], "records")
        self.assertEqual([(r["target_id"], r["record_id"], r["level"]) for r in result["records"]], [
            ("T-042", "sim-042-b", "中"), ("T-042", "sim-042-a", "低"), ("T-017", "sim-017-a", "高"),
        ])
        self.assertIn("2 个", result["text"])
        self.assertIn("3 条", result["text"])

    def test_chat_filters_record_list_by_target_and_date(self):
        result = self.chat("T-042 有哪些评估记录？", page="sim-017-a")
        self.assertEqual([r["record_id"] for r in result["records"]], ["sim-042-b", "sim-042-a"])
        dated = self.chat("列出 T-042 2026-12-08 的评估记录")
        self.assertEqual([r["record_id"] for r in dated["records"]], ["sim-042-a"])
        missing = self.chat("T-999 有哪些评估记录？", page="sim-042-a")
        self.assertEqual(missing["records"], [])
        self.assertIn("没有找到", missing["text"])

    def test_chat_answers_id_followup_from_the_previous_record_list(self):
        from offline_review.app import create_app

        self.app = create_app(self.db, interpret_extra=lambda message: "records")
        self.client = self.new_client()
        first = self.chat("现在已有哪些目标的评估记录")
        followup = self.chat("2个模拟目标的ID分别是什么")
        self.assertEqual(followup["kind"], "target_ids")
        self.assertEqual(followup["target_ids"], ["T-042", "T-017"])
        self.assertIn("T-042、T-017", followup["text"])
        self.assertIn("T-042、T-017", first["text"])

    def test_id_followup_remembers_filtered_list_and_can_request_all_explicitly(self):
        self.chat("T-042 有哪些评估记录？", page="sim-017-a")
        followup = self.chat("它们的编号分别是什么？", page="sim-017-a")
        self.assertEqual(followup["target_ids"], ["T-042"])
        self.assertNotIn("T-017", followup["text"])
        explicit = self.chat("列出所有目标的 ID")
        self.assertEqual(explicit["target_ids"], ["T-042", "T-017"])

    def test_id_followup_to_an_empty_record_list_stays_empty(self):
        self.chat("T-999 有哪些评估记录？")
        followup = self.chat("这些目标的ID是什么？")
        self.assertEqual(followup["target_ids"], [])
        self.assertIn("上一条", followup["text"])

    def test_listing_records_does_not_replace_the_pending_annotation(self):
        self.chat("建议改为4", page="sim-042-a")
        listed = self.chat("这个目标有哪些历史记录？", page="sim-042-a")
        self.assertEqual([r["record_id"] for r in listed["records"]], ["sim-042-b", "sim-042-a"])
        draft = self.chat("理由是验证可以同时查记录")["draft"]
        self.assertEqual(draft["record_id"], "sim-042-a")

    def test_model_can_classify_an_unmatched_question_as_a_record_list(self):
        from offline_review.app import create_app

        self.app = create_app(self.db, interpret_extra=lambda text: "records")
        self.client = self.new_client()
        result = self.chat("请盘点一下手头的条目")
        self.assertEqual(len(result["records"]), 3)

    def test_assessment_rationale_wording_is_recognized(self):
        result = self.chat("T-042 的评估理由是什么？")
        self.assertIn("第二版", result["source"]["reason"])

    def test_chat_collects_reason_and_disambiguates_before_creating_draft(self):
        pending = self.chat("建议把 T-042 改为4")
        self.assertEqual(pending["kind"], "choose_record")
        self.assertEqual([r["record_id"] for r in pending["options"]], ["sim-042-b", "sim-042-a"])
        prompt = self.chat(selection="sim-042-a", page="sim-017-a")
        self.assertEqual(prompt["kind"], "clarification")
        draft = self.chat("因为要测试人工复核流程。", page="sim-017-a")["draft"]
        self.assertEqual(draft["record_id"], "sim-042-a")
        self.assertEqual(draft["proposed_level"], "4")
        self.assertEqual(draft["reason"], "要测试人工复核流程。")
        self.assertEqual(self.detail("sim-042-a")["annotations"], [])
        self.assertEqual(self.confirm(draft["draft_id"]).json()["record_id"], "sim-042-a")
        self.assertEqual(self.detail("sim-017-a")["annotations"], [])

    def test_bare_level_followup_collects_missing_grade_and_reason(self):
        result = self.chat("想修改建议等级", page="sim-042-a")
        self.assertEqual(result["kind"], "clarification")
        self.assertEqual(self.chat("2")["kind"], "clarification")
        draft = self.chat("理由是验证保存")["draft"]
        self.assertEqual(draft["proposed_level"], "2")
        self.assertEqual(draft["reason"], "验证保存")

    def test_references_in_annotation_text_do_not_retarget_a_pending_draft(self):
        self.chat("建议改为2", page="sim-042-a")
        draft = self.chat("理由是对照 T-017 的模拟记录。", page="sim-017-a")["draft"]
        self.assertEqual(draft["record_id"], "sim-042-a")
        self.assertIn("T-017", draft["reason"])

    def test_unoffered_record_selection_does_not_switch_target(self):
        self.chat("建议把 T-042 改为4，理由是演示调整")
        rejected = self.chat(selection="sim-017-a")
        self.assertEqual(rejected["kind"], "choose_record")
        self.assertEqual(self.chat(selection="sim-042-a")["draft"]["record_id"], "sim-042-a")

    def test_date_reply_selects_record_without_becoming_the_reason(self):
        self.chat("建议把 T-042 改为4")
        result = self.chat("2026-12-08")
        self.assertEqual(result["kind"], "clarification")
        self.assertIn("理由", result["text"])
        draft = self.chat("理由是验证历史评估的标注")["draft"]
        self.assertEqual(draft["record_id"], "sim-042-a")

    def test_grade_reply_keeps_existing_reason_and_bound_record(self):
        self.chat("想修改建议等级，理由是演示复核", page="sim-042-a")
        draft = self.chat("建议等级为2", page="sim-017-a")["draft"]
        self.assertEqual(draft["record_id"], "sim-042-a")
        self.assertEqual(draft["reason"], "演示复核")

    def test_lookup_does_not_clear_a_pending_annotation(self):
        self.chat("建议改为4", page="sim-042-a")
        self.assertEqual(self.chat("T-017 的评估理由是什么？")["source"]["record_id"], "sim-017-a")
        self.assertNotIn("draft", self.chat("模拟数据缺少等级依据，需复核 2026-12-08 的样例"))
        draft = self.chat("理由是模拟数据缺少等级依据，需复核 2026-12-08 的样例")["draft"]
        self.assertEqual(draft["record_id"], "sim-042-a")
        self.assertEqual(draft["reason"], "模拟数据缺少等级依据，需复核 2026-12-08 的样例")

    def test_mixed_request_keeps_score_across_questions(self):
        self.chat("将该目标的等级修改为2，分数修改为80", page="sim-042-a")
        for msg in ("这条记录何时生成？", "继续复核"):
            result = self.chat(msg)
            self.assertNotIn("draft", result)
            self.assertEqual(result["pending"]["score"], 80)
            self.assertIsNone(result["pending"]["note"])
        draft = self.chat("理由是检查原文")["draft"]
        self.assertEqual((draft["record_id"], draft["proposed_level"], draft["reason"]),
                         ("sim-042-a", "2", "检查原文"))
        self.assertEqual(self.detail("sim-042-a")["annotations"], [])

    def test_pending_controls_and_resume_are_session_local(self):
        self.chat("建议改为2", page="sim-042-a")
        for msg in ("我再看看", "能否说明原因？", "因为这个吗？", "我的复核统计", "数据库有哪些表？"):
            result = self.chat(msg)
            self.assertNotIn("draft", result)
            self.assertIsNone(result["pending"]["note"])
        url = "/v1/review/conversations/" + self.conversation
        self.assertEqual(self.client.get(url).json()["pending"]["record_id"], "sim-042-a")
        self.assertEqual(self.new_client().get(url).status_code, 404)
        self.assertIn("理由", self.chat("继续刚才的操作")["text"])
        self.assertIsNone(self.chat("取消复核")["pending"])
        self.assertIsNone(self.client.get(url).json()["pending"])
        self.assertNotIn("draft", self.chat("理由是已取消"))

    def test_score_input_preserves_pending_grade(self):
        self.chat("建议改为3", page="sim-042-a")
        for invalid in ("-1", "101", "NaN", "4.2.1", "5，分数改为10"):
            reply = self.chat(f"分数改为{invalid}，理由是测试")
            self.assertNotIn("draft", reply)
            self.assertEqual(reply["pending"]["level"], "3")
        self.chat("分数改为4")
        draft = self.chat("因为原文有误")["draft"]
        self.assertEqual((draft["proposed_level"], draft["proposed_score"]), ("3", 4))

    def test_model_cannot_turn_unknown_text_into_a_proposal(self):
        from offline_review.app import create_app
        self.app = create_app(self.db, interpret_extra=lambda _: "propose")
        self.client = self.new_client()
        self.chat("建议改为2", page="sim-042-a")
        result = self.chat("下一步该做什么")
        self.assertEqual(result["pending"]["level"], "2")
        self.assertIsNone(result["pending"]["note"])
        self.assertNotIn("draft", result)

    def test_explicit_reason_wins_over_management_keywords(self):
        self.chat("建议改为2", page="sim-042-a")
        draft = self.chat("理由是字段含义需要复核，检查 created_ms")["draft"]
        self.assertEqual(draft["reason"], "字段含义需要复核，检查 created_ms")

    def test_mixed_request_with_reason_requires_save(self):
        draft = self.chat("分数改为4，等级改为2，理由是核对记录", page="sim-042-a")["draft"]
        self.assertEqual(draft["proposed_score"], 4)
        self.assertEqual(draft["reason"], "核对记录")
        self.assertEqual(draft["proposed_level"], "2")

    def test_cancel_pending_after_record_is_removed(self):
        self.chat("建议改为2", page="sim-042-a")
        self.assertIsNone(self.chat("取消复核", page="gone")["pending"])

    def test_different_local_databases_keep_browser_identities_separate(self):
        from offline_review.app import create_app

        draft = self.chat("建议改为4，理由是调试", page="sim-042-a")["draft"]
        self.assertEqual(self.confirm(draft["draft_id"]).status_code, 200)
        another_app = create_app(self.db.with_name("another.db"))
        with TestClient(another_app, base_url="http://127.0.0.1:8092") as second_instance:
            second_instance.cookies.update(self.client.cookies)
            self.assertEqual(self.detail("sim-042-a", second_instance)["annotations"], [])
            self.client.cookies.update(second_instance.cookies)
        self.assertEqual(len(self.detail("sim-042-a")["annotations"]), 1)

    def test_confirmation_is_private_idempotent_and_keeps_history(self):
        draft = self.chat("建议改为4，理由是演示调整", page="sim-042-a")["draft"]
        stranger = self.new_client()
        self.assertEqual(self.confirm(draft["draft_id"], stranger).status_code, 404)
        # Two requests with the same browser identity may arrive together.
        duplicate = self.new_client()
        duplicate.cookies.update(self.client.cookies)
        with ThreadPoolExecutor(max_workers=2) as pool:
            confirmations = list(pool.map(lambda c: self.confirm(draft["draft_id"], c),
                                          [self.client, duplicate]))
        for response in confirmations:
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(confirmations[0].json(), confirmations[1].json())
        next_draft = self.chat("建议改为2，理由是复核演示", page="sim-042-a")["draft"]
        self.assertEqual(self.confirm(next_draft["draft_id"]).status_code, 200)
        detail = self.detail("sim-042-a")
        self.assertEqual(detail["record"]["level"], "低")
        self.assertEqual([a["proposed_level"] for a in detail["annotations"]], ["2", "4"])
        self.assertEqual(self.detail("sim-042-a", stranger)["annotations"], [])

    def test_conversation_context_is_private_and_durable(self):
        self.chat("T-042 是什么等级？")
        data = {"message": "为什么？", "conversation_id": self.conversation}
        response = self.new_client().post("/v1/review/chat", json=data)
        self.assertEqual(response.status_code, 404)
        from offline_review.app import create_app
        with TestClient(create_app(self.db), base_url="http://127.0.0.1:8091") as restarted:
            restarted.cookies.update(self.client.cookies)
            response = restarted.post("/v1/review/chat", json=data)
            self.assertEqual(response.json()["source"]["record_id"], "sim-042-b")

    def test_empty_and_oversized_chat_are_rejected(self):
        for text in ("   ", "字" * 1001):
            response = self.client.post("/v1/review/chat", json={"message": text})
            self.assertEqual(response.status_code, 422)

    def test_local_page_and_assets_are_served(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("离线评估复核", response.text)
        self.assertEqual(self.client.get("/assets/review.js").status_code, 200)
        self.assertEqual(self.client.get("/assets/review.css").status_code, 200)
        self.assertEqual(self.client.get("/", headers={"Host": "other.test"}).status_code, 400)

    def test_model_timeout_leaves_resolved_context_usable(self):
        from offline_review.app import create_app

        def unavailable(_):
            raise TimeoutError

        self.app = create_app(self.db, interpret_extra=unavailable)
        self.client = self.new_client()
        self.chat("T-042 是什么等级？")
        response = self.client.post("/v1/review/chat", json={
            "conversation_id": self.conversation, "message": "请讲讲前因后果",
        })
        self.assertEqual(response.status_code, 504)
        self.assertEqual(self.chat("为什么？")["source"]["record_id"], "sim-042-b")

    def test_cli_gguf_mode_uses_model_intent_to_read_the_fixture(self):
        from offline_review.__main__ import main

        model_path = self.db.with_suffix(".gguf").resolve()
        model_path.touch()

        class TestLlama:
            def __init__(self, *, model_path, **settings):
                self.path = Path(model_path)

            def create_chat_completion(self, *, messages, **settings):
                question = messages[-1]["content"]
                if question != "请讲讲前因后果" or self.path != model_path:
                    raise AssertionError("unexpected model call")
                return {"choices": [{"message": {"content": "reason"}}]}

        argv = ["offline_review", "--model-path", str(model_path), "--db", str(self.db)]
        with patch.dict(sys.modules, {"llama_cpp": SimpleNamespace(Llama=TestLlama)}), \
                patch.object(sys, "argv", argv), patch("offline_review.__main__.uvicorn.run") as launch:
            main()
        self.app = launch.call_args.args[0]
        self.client = self.new_client()
        self.assertEqual(self.chat("T-042 是什么等级？")["source"]["level"], "中")
        result = self.chat("请讲讲前因后果")
        self.assertEqual(result["source"]["record_id"], "sim-042-b")
        self.assertIn("第二版", result["source"]["reason"])


if __name__ == "__main__":
    unittest.main()
