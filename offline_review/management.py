"""Read-only queries for the local review workbench."""
import re
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path

from .language import ModelUnavailable


@lru_cache(maxsize=1)
def field_notes():
    notes = {}
    document = Path(__file__).resolve().parents[1] / "docs" / "shadow-database.md"
    for section in document.read_text(encoding="utf-8").split("\n## ")[1:]:
        table = section.split(" ", 1)[0]
        for field, note in re.findall(r"^\| `(\w+)` \| `[^`]+` \| (.+?) \|$", section, re.M):
            notes[table + "." + field] = note
    return notes


def management_intent(message, previous, classify):
    q = re.sub(r"\s+", "", message.lower()).strip("？?。！!")
    if not q:
        return None
    if re.search(r"\b(sql|select|pragma|insert|delete|update|drop|alter|attach)\b", message, re.I):
        return "unsupported"
    if re.search(r"(所有用户|其他用户|别人的|其他人|全部用户).*(对话|会话|提问|建议|复核)", q):
        return "unsupported"
    if re.fullmatch(r"(最近|最后|上)一[次条](提交|提问)?(是)?(什么时候|什么时间|几时|呢)", q):
        return {"review_count": "last_review", "last_review": "last_review",
                "questions": "last_question", "last_question": "last_question"}.get(previous, "unsupported")
    if re.fullmatch(r"(?:请问|查看|列出|查询)?(?:当前|现在)?(?:数据库|库里|库中|shadow.db)(?:中|里)?(?:都有|有|的)?(?:哪些表|多少张表|表结构|表名|数据表|所有表)", q):
        return "tables"
    if (re.search(r"[a-z][a-z0-9_]+", q)
            and re.search(r"字段值|取值|值(?:是|为|有|多少)|是多少|多少", q)):
        return None
    if (re.search(r"[a-z][a-z0-9_]+", q) and re.search(r"字段|什么意思|含义|怎么理解|表结构|解释", q)
            or re.fullmatch(r"[a-z_][a-z0-9_.]*是什么", q)):
        return "field"
    if re.fullmatch(r"(?:当前|现在)?(?:数据库|库里|库中)(?:中|里)?(?:一共|总共|共有|有)?(?:多少条记录|几条记录|记录数|多少条数据)", q):
        return "counts"
    if re.fullmatch(r"(?:哪些记录(?:存在|有)历史版本|查看历史版本|列出历史版本|有哪些历史版本)", q):
        return "archive"
    if re.fullmatch(r"(?:哪些记录(?:缺少|缺失|缺)[必要的]*字段|数据质量|检查数据完整性|字段缺失情况)", q):
        return "missing"
    if re.fullmatch(r"(?:我|我的)?(?:之前|以前|历史|最近)?(?:都)?(?:问过|提过|问了|提问过)(?:哪些问题|什么|什么问题)|(?:查看|列出)?我的(?:历史提问|提问记录)", q):
        return "questions"
    if re.fullmatch(r"(?:我|本人)?(?:最近|最后|上)一次提交(?:的)?(?:复核)?建议(?:是)?(?:什么时候|时间|什么时间)", q):
        return "last_review"
    if re.search(r"复核建议|提交.*建议|意见", q) and re.search(r"多少|几[条份次]|总数|数量|算算", q):
        if re.search(r"今天|昨日|昨天|本周|本月|上周|去年|今年|最近|近\d|\d{4}|[0-9]+月", q):
            return "unsupported"
        if "建议" in q:
            return "review_count"
        if classify:
            try:
                if classify(message) == "review_count":
                    return "review_count"
            except (TimeoutError, ModelUnavailable):
                return "review_count"
        return "unsupported"
    return None


def management_reply(store, owner, intent, message, summarize):
    result = {"kind": "management", "status": "ok", "data": {},
              "provenance": {"fields": [], "versions": [], "complete": True,
                             "queried_at": datetime.now(timezone.utc).isoformat()}}
    source = result["provenance"]
    with store.connection() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if intent in ("tables", "field"):
            tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            source["fields"] = ["sqlite_master.name"]
            if intent == "tables":
                result["data"] = {"tables": tables}
                result["text"] = f"当前数据库有 {len(tables)} 张业务表。\n" + "、".join(tables)
            else:
                names = re.findall(r"[a-z][a-z0-9_]*", message.lower())
                table = names[0] if len(names) > 1 or names[0] in tables else None
                field = names[-1] if len(names) > 1 or not table else None
                lines = []
                for name in tables:
                    if table and name != table:
                        continue
                    for col in db.execute("SELECT name, type FROM pragma_table_info(?)", (name,)):
                        if field and field != col["name"]:
                            continue
                        key = name + "." + col["name"]
                        source["fields"].append(key)
                        unit = "（Unix 毫秒）" if col["name"].endswith("_ms") else ""
                        lines.append(f"{key} [{col['type']}] {field_notes().get(key, '数据字典未收录')}{unit}")
                if not lines:
                    result["status"] = "no_match"
                    source["fields"] = []
                result["text"] = "\n".join(lines) or "数据字典未收录该字段的定义。"
        elif intent == "counts":
            source["fields"] = ["outbox.topic", "outbox.key_bytes", "review_archive.version"]
            row = db.execute("""
                SELECT COUNT(DISTINCT key_bytes) AS current_records,
                       (SELECT COUNT(*) FROM review_archive WHERE topic=?) AS archived_versions
                FROM outbox WHERE topic=?
            """, (store.result_topic, store.result_topic)).fetchone()
            result["data"] = dict(row)
            result["text"] = f"当前结果主题有 {row[0]} 条最新记录，另有 {row[1]} 个归档版本。两项分开统计。"
        elif intent in ("archive", "missing"):
            source["fields"] = ["review_archive.record_key", "review_archive.version", "review_archive.created_ms"]
            if intent == "missing":
                source["fields"].extend("review_archive." + f for f in
                                        ("original_score", "original_level", "original_reason", "review_required"))
            rows = db.execute("""
                SELECT CAST(record_key AS TEXT) AS record_id, version,
                       original_score IS NULL AS original_score,
                       NULLIF(trim(original_level),'') IS NULL AS original_level,
                       NULLIF(trim(original_reason),'') IS NULL AS original_reason,
                       review_required IS NULL AS review_required
                FROM review_archive WHERE topic=? AND
                    (?='archive' OR original_score IS NULL OR NULLIF(trim(original_level),'') IS NULL
                     OR NULLIF(trim(original_reason),'') IS NULL OR review_required IS NULL)
                ORDER BY created_ms DESC, version DESC LIMIT 21
            """, (store.result_topic, intent)).fetchall()
            lines = []
            source["complete"] = len(rows) <= 20
            for row in rows[:20]:
                source["versions"].append(row["version"])
                line = f"{row['record_id']} · 版本 {row['version']}"
                if intent == "missing":
                    line += " · 缺失 " + "、".join(k for k in row.keys()[2:] if row[k])
                lines.append(line)
            if not rows:
                exists = db.execute("SELECT 1 FROM review_archive WHERE topic=? LIMIT 1", (store.result_topic,)).fetchone()
                result["status"] = "no_match" if exists else "history_unavailable"
                result["text"] = "归档摘要未发现所查字段缺失。" if exists else "没有保存的历史版本，无法还原启用归档前已覆盖的记录。"
            else:
                if intent == "missing":
                    result["status"] = "field_empty"
                result["text"] = "仅检查已保存的历史摘要" + ("，显示最近 20 条匹配记录" if len(rows) > 20 else "") + "。\n" + "\n".join(lines)
        elif intent in ("review_count", "last_review"):
            source["fields"] = ["annotation.owner", "annotation.saved_at"]
            count, latest = db.execute("SELECT COUNT(*), MAX(saved_at) FROM annotation WHERE owner=?", (owner,)).fetchone()
            result["data"] = {"annotations": count, "last_saved_at": latest}
            if intent == "last_review":
                result["text"] = f"最近一次确认建议的时间为 {latest}（UTC）。" if latest else "没有找到本人已确认的复核建议。"
            else:
                result["text"] = f"当前浏览器累计确认 {count} 条复核建议，不含草稿。"
            if not count:
                result["status"] = "no_match"
        elif intent in ("questions", "last_question"):
            source["fields"] = ["conversation.owner", "conversation_message.payload", "conversation_message.created_at"]
            limit = 1 if intent == "last_question" else 10
            rows = db.execute("""
                SELECT m.created_at, json_extract(m.payload,'$.text') FROM conversation_message m
                JOIN conversation c ON c.id=m.conversation_id WHERE c.owner=? AND m.role='user'
                  AND json_extract(m.payload,'$.kind')='message'
                ORDER BY m.created_at DESC,m.rowid DESC LIMIT ?
            """, (owner, limit + 1)).fetchall()
            source["complete"] = len(rows) <= limit or intent == "last_question"
            result["text"] = "当前浏览器最近保存的输入（UTC）\n" + "\n".join(f"{r[0]} · {r[1]}" for r in rows[:limit])
            if not rows:
                result.update(status="no_match", text="没有找到已保存的本人提问。升级前未保存的原文无法恢复。")
        else:
            result.update(status="unsupported", text="当前不支持该查询范围。可查询数据字典、归档摘要、本人累计复核数和本人历史提问。")
    if result["status"] in ("unsupported", "history_unavailable", "field_empty"):
        source["complete"] = False
    if summarize and intent in ("counts", "review_count"):
        facts = result["text"].rstrip("。").split("，")
        try:
            candidate = summarize("\n".join(facts))
        except (TimeoutError, ModelUnavailable):
            result["text"] += "（模型不可用，显示数据库统计。）"
        else:
            pattern = r"[，。；、\s]+".join(re.escape(f) for f in facts)
            if re.fullmatch(pattern + r"[。！]?", candidate):
                result["text"] = candidate
            else:
                result["text"] += "（模型摘要未通过核对，显示数据库统计。）"
    return result
