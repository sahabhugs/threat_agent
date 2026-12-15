import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from secrets import token_urlsafe
from uuid import uuid4

from .fixtures import LEVELS, Record


class UnknownConversation(Exception):
    pass


class ConcurrentTurn(Exception):
    pass


class StaleDraft(Exception):
    pass


class Store:
    def __init__(self, path, result_topic="threatResult"):
        self.path = path
        self.result_topic = result_topic
        with self.connection() as db:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS browser_session (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS conversation (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    revision INTEGER NOT NULL, state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_message (
                    conversation_id TEXT NOT NULL REFERENCES conversation(id),
                    revision INTEGER NOT NULL, role TEXT NOT NULL,
                    payload TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(conversation_id, revision, role)
                );
                CREATE INDEX IF NOT EXISTS conversation_owner ON conversation(owner);
                CREATE TABLE IF NOT EXISTS draft (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, record_id TEXT NOT NULL,
                    proposed_level TEXT NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS draft_source (
                    draft_id TEXT PRIMARY KEY REFERENCES draft(id),
                    version TEXT NOT NULL, evaluated_at TEXT NOT NULL,
                    level TEXT NOT NULL, reason TEXT
                );
                CREATE TABLE IF NOT EXISTS annotation (
                    sequence INTEGER PRIMARY KEY, draft_id TEXT NOT NULL UNIQUE,
                    owner TEXT NOT NULL, record_id TEXT NOT NULL,
                    proposed_level TEXT NOT NULL, reason TEXT NOT NULL, saved_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS annotation_history ON annotation(owner, record_id, sequence);
                CREATE TABLE IF NOT EXISTS review_adoption (
                    draft_id TEXT PRIMARY KEY REFERENCES annotation(draft_id),
                    adopted_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS review_latest ON outbox(topic, key_bytes, created_ms);
                CREATE INDEX IF NOT EXISTS review_order ON outbox(topic, created_ms);
                CREATE TABLE IF NOT EXISTS review_topic (
                    topic TEXT PRIMARY KEY, started_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS review_archive (
                    topic TEXT NOT NULL, version TEXT NOT NULL, record_key BLOB NOT NULL,
                    created_ms INTEGER NOT NULL, state TEXT NOT NULL,
                    PRIMARY KEY(topic, version)
                );
            """)
            if "score" not in {r["name"] for r in db.execute("PRAGMA table_info(draft_source)")}:
                db.execute("ALTER TABLE draft_source ADD COLUMN score REAL")
                db.execute("""
                    UPDATE draft_source SET score = (
                        SELECT json_extract(CAST(body AS TEXT), '$.threatAssessment[0].score')
                        FROM outbox WHERE output_id=draft_source.version AND json_valid(CAST(body AS TEXT))
                    )
                """)
            for table, column in (("draft", "proposed_score"), ("annotation", "proposed_score"),
                                  ("review_adoption", "effective_score")):
                if column not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} REAL CHECK ({column} BETWEEN 0 AND 100)")
                    if table == "review_adoption":
                        db.execute("""
                            UPDATE review_adoption SET effective_score = (
                                SELECT score FROM draft_source WHERE draft_id=review_adoption.draft_id
                            )
                        """)
            columns = {r["name"] for r in db.execute("PRAGMA table_info(review_archive)")}
            for name, kind in (("original_score", "REAL"), ("original_level", "TEXT"),
                               ("original_reason", "TEXT"), ("review_required", "INTEGER")):
                if name not in columns:
                    db.execute(f"ALTER TABLE review_archive ADD COLUMN {name} {kind}")
            if "original_level" not in columns:
                db.execute("""
                    UPDATE review_archive SET (original_level, original_reason, original_score) = (
                        SELECT level, reason, score FROM draft_source
                        WHERE draft_source.version=review_archive.version LIMIT 1
                    )
                """)
            db.execute("DROP TRIGGER IF EXISTS archive_review_version")
            db.execute("""
                CREATE TRIGGER archive_review_version AFTER DELETE ON outbox
                WHEN OLD.topic IN (SELECT topic FROM review_topic)
                BEGIN
                    INSERT INTO review_archive(topic, version, record_key, created_ms, state,
                                               original_score, original_level, original_reason, review_required)
                    SELECT OLD.topic, OLD.output_id, OLD.key_bytes, OLD.created_ms, OLD.state,
                           json_extract(doc, '$.threatAssessment[0].score'),
                           json_extract(doc, '$.threatAssessment[0].level'),
                           json_extract(doc, '$.threatAssessment[0].assess_reasoning'),
                           (SELECT CASE json_extract(h.value, '$[1]') WHEN 'true' THEN 1 WHEN 'false' THEN 0 END
                            FROM json_each(CASE WHEN json_valid(OLD.headers) THEN OLD.headers END) h
                            WHERE CASE WHEN h.type='array' THEN json_extract(h.value, '$[0]') END
                                  = 'agent-review-required')
                    FROM (SELECT CASE WHEN json_valid(CAST(OLD.body AS TEXT)) THEN CAST(OLD.body AS TEXT) END AS doc)
                    WHERE true ON CONFLICT(topic, version) DO UPDATE SET state = excluded.state;
                END;
            """)
            db.execute("INSERT INTO review_topic VALUES (?, ?) ON CONFLICT(topic) DO NOTHING",
                       (self.result_topic, datetime.now(timezone.utc).isoformat()))

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(str(self.path), timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def record_ids(self):
        with self.connection() as db:
            return [r[0].decode("utf-8") for r in db.execute(
                "SELECT DISTINCT key_bytes FROM outbox WHERE topic = ?", (self.result_topic,)
            )]

    def target_ids(self):
        with self.connection() as db:
            return [row[0] for row in db.execute("SELECT DISTINCT target_id FROM targets")]

    def target_context(self, target_id, now_ms):
        with self.connection() as db:
            target = db.execute("""
                SELECT station, event_ms, body FROM targets WHERE target_id = ?
                ORDER BY event_ms DESC, rowid DESC LIMIT 1
            """, (target_id,)).fetchone()
            if target is None:
                return None
            operation = db.execute("""
                SELECT effective_ms, body FROM operations WHERE effective_ms <= ?
                ORDER BY effective_ms DESC, rowid DESC LIMIT 1
            """, (now_ms,)).fetchone()
        return {
            "target_id": target_id, "station": target["station"],
            "event_ms": target["event_ms"], "fusion": json.loads(target["body"]),
            "operation_effective_ms": operation["effective_ms"] if operation else None,
            "operation": json.loads(operation["body"]) if operation else None,
        }

    def records(self, ids=None, *, limit=-1, offset=0):
        params = [self.result_topic]
        query = "SELECT output_id, key_bytes, body, state, headers FROM outbox o WHERE topic = ?"
        if ids is not None:
            if not ids:
                return ()
            query += " AND key_bytes IN (" + ",".join("?" for _ in ids) + ")"
            params.extend(key.encode("utf-8") for key in ids)
        if limit != -1 or offset:
            # Page after deduplication. Rowid breaks ties within one millisecond.
            query += """ AND o.rowid = (
                SELECT rowid FROM outbox WHERE topic=o.topic AND key_bytes=o.key_bytes
                ORDER BY created_ms DESC, rowid DESC LIMIT 1
            )"""
        query += " ORDER BY created_ms DESC, rowid DESC LIMIT ? OFFSET ?"
        with self.connection() as db:
            rows = db.execute(query, (*params, limit, offset)).fetchall()
        records = {}
        for row in rows:
            try:
                report = json.loads(row["body"])
                target_id = report["target_id"]
                evaluated = datetime.fromtimestamp(report["sendTime"] / 1000, timezone.utc).isoformat()
                assessment = report["threatAssessment"][0]
                level, reason = assessment["level"], assessment["assess_reasoning"]
                score = assessment.get("score")
            except (ValueError, TypeError, KeyError, IndexError, OverflowError, OSError) as error:
                if row["state"] != "QUARANTINED":
                    raise
                logging.warning("Unreadable quarantined review version %s: %s", row["output_id"], error)
                target_id = row["key_bytes"].decode("utf-8")
                evaluated = level = reason = score = None
            if target_id not in records:
                try:
                    headers = dict(json.loads(row["headers"]))
                except (TypeError, ValueError) as error:
                    logging.warning("Invalid headers for review version %s: %s", row["output_id"], error)
                    headers = {}
                records[target_id] = Record(
                    target_id, target_id, evaluated, level, row["output_id"], reason, row["state"],
                    {"true": True, "false": False}.get(headers.get("agent-review-required")),
                    score,
                )
        return tuple(records.values())

    def statistics(self, owner):
        with self.connection() as db:
            row = db.execute("""
                WITH current AS (
                    SELECT output_id, key_bytes, state FROM outbox WHERE topic = :topic
                ), versions AS (
                    SELECT state FROM current
                    UNION ALL
                    SELECT state FROM review_archive a WHERE topic = :topic
                    AND NOT EXISTS (SELECT 1 FROM current WHERE output_id = a.version)
                ), mine AS (
                    SELECT s.version FROM annotation a LEFT JOIN draft_source s USING(draft_id)
                    WHERE a.owner = :owner
                )
                SELECT (SELECT started_at FROM review_topic WHERE topic = :topic) AS started_at,
                       (SELECT COUNT(DISTINCT key_bytes) FROM current) AS current_records,
                       COUNT(*) AS versions,
                       COUNT(CASE WHEN state='PENDING' THEN 1 END) AS pending,
                       COUNT(CASE WHEN state='PUBLISHED' THEN 1 END) AS published,
                       COUNT(CASE WHEN state='QUARANTINED' THEN 1 END) AS quarantined,
                       (SELECT COUNT(*) FROM mine) AS annotations,
                       (SELECT COUNT(DISTINCT version) FROM mine) AS reviewed_versions,
                       (SELECT COUNT(*) FROM mine WHERE version IS NULL) AS unversioned
                FROM versions
            """, {"topic": self.result_topic, "owner": owner}).fetchone()
        stats = dict(row)
        stats["states"] = {key.upper(): stats.pop(key) for key in ("pending", "published", "quarantined")}
        return stats

    def session(self, candidate):
        with self.connection() as db:
            if candidate and db.execute("SELECT 1 FROM browser_session WHERE id = ?", (candidate,)).fetchone():
                return candidate
            token = token_urlsafe(32)
            db.execute("INSERT INTO browser_session VALUES (?)", (token,))
            return token

    def conversation(self, owner, conversation_id):
        if conversation_id is None:
            return uuid4().hex, None, {}
        with self.connection() as db:
            row = db.execute("SELECT revision, state FROM conversation WHERE id = ? AND owner = ?",
                             (conversation_id, owner)).fetchone()
        if row is None:
            raise UnknownConversation
        return conversation_id, row["revision"], json.loads(row["state"])

    def save_turn(self, owner, conversation_id, revision, state, user, result):
        preview = result.get("draft") or result.get("preview")
        if preview:
            state["confirmation"] = dict(draft_id=preview["draft_id"], record_id=preview["record_id"],
                                         version=preview["version"], page=user["page_record_id"],
                                         base=(preview.get("adoption") or {}).get("draft_id"))
        encoded = json.dumps(state, ensure_ascii=False)
        with self.connection() as db:
            if revision is None:
                db.execute("INSERT INTO conversation VALUES (?, ?, 0, ?)", (conversation_id, owner, encoded))
            else:
                updated = db.execute("""
                    UPDATE conversation SET revision = revision + 1, state = ?
                    WHERE id = ? AND owner = ? AND revision = ?
                """, (encoded, conversation_id, owner, revision))
                if updated.rowcount != 1:
                    raise ConcurrentTurn
            if result["kind"] == "reviewed":
                binding = result.pop("binding")
                current = db.execute("""
                    SELECT a.draft_id FROM annotation a JOIN draft_source s USING(draft_id)
                    JOIN review_adoption r USING(draft_id)
                    WHERE a.owner=? AND a.record_id=? AND s.version=? ORDER BY a.sequence DESC LIMIT 1
                """, (owner, binding["record_id"], binding["version"])).fetchone()
                if (current[0] if current else None) != binding["base"]:
                    raise StaleDraft
                saved = self._confirm(db, owner, binding["draft_id"])
                if not saved or not saved["reason"].strip():
                    raise StaleDraft
                review = self._adopt(db, owner, binding["draft_id"])
                result.update(review=review, text=f"已确认本人离线复核。等级 {review['effective_level']}，"
                              f"分数 {review['effective_score'] if review['effective_score'] is not None else '未知'}。")
            turn = 0 if revision is None else revision + 1
            now = datetime.now(timezone.utc).isoformat()
            db.executemany("INSERT INTO conversation_message VALUES (?, ?, ?, ?, ?)", [
                (conversation_id, turn, role, json.dumps(payload, ensure_ascii=False), now)
                for role, payload in (("user", user), ("assistant", result))
            ])
            draft = result.get("draft")
            if draft:
                db.execute("INSERT INTO draft(id,owner,record_id,proposed_level,reason,proposed_score) VALUES (?, ?, ?, ?, ?, ?)",
                           (draft["draft_id"], owner, draft["record_id"],
                            draft["proposed_level"] or "inherit", draft["reason"], draft["proposed_score"]))
                db.execute("INSERT INTO draft_source(draft_id,version,evaluated_at,level,reason,score) VALUES (?, ?, ?, ?, ?, ?)",
                           (draft["draft_id"], draft["version"], draft["evaluated_at"],
                            draft["level"], draft["original_reason"], draft["score"]))

    def conversations(self, owner):
        with self.connection() as db:
            rows = db.execute("""
                SELECT c.id AS conversation_id, m.created_at AS updated_at,
                       json_extract(m.payload,'$.text') AS preview
                FROM conversation c LEFT JOIN conversation_message m
                ON m.conversation_id=c.id AND m.revision=c.revision AND m.role='user'
                WHERE c.owner=? ORDER BY updated_at DESC, c.rowid DESC
            """, (owner,))
            return [dict(row) for row in rows]

    def messages(self, owner, conversation_id):
        with self.connection() as db:
            rows = db.execute("""
                SELECT m.role, m.created_at, m.payload FROM conversation_message m
                JOIN conversation c ON c.id=m.conversation_id
                WHERE c.owner=? AND c.id=? ORDER BY m.revision, m.role DESC
            """, (owner, conversation_id))
            return [dict(json.loads(r["payload"]), role=r["role"], created_at=r["created_at"]) for r in rows]

    def confirm(self, owner, draft_id):
        with self.connection() as db:
            # The version check and insertion must serialize with outbox replacement.
            db.execute("BEGIN IMMEDIATE")
            return self._confirm(db, owner, draft_id)

    def _confirm(self, db, owner, draft_id):
        saved = db.execute("""
            SELECT draft_id, record_id, proposed_level, proposed_score, reason, saved_at FROM annotation
            WHERE draft_id = ? AND owner = ?
        """, (draft_id, owner)).fetchone()
        if saved:
            return dict(saved)
        draft = db.execute("""
            SELECT d.record_id, d.proposed_score, d.reason, o.output_id,
                   CASE WHEN d.proposed_level='inherit' THEN COALESCE((
                       SELECT a.proposed_level FROM annotation a JOIN draft_source t USING(draft_id)
                       JOIN review_adoption r USING(draft_id)
                       WHERE a.owner=d.owner AND a.record_id=d.record_id AND t.version=s.version
                       ORDER BY a.sequence DESC LIMIT 1
                   ), s.level) ELSE d.proposed_level END AS proposed_level
            FROM draft d LEFT JOIN draft_source s ON s.draft_id = d.id
            LEFT JOIN outbox o ON o.output_id = s.version AND o.topic = ?
            WHERE d.id = ? AND d.owner = ?
        """, (self.result_topic, draft_id, owner)).fetchone()
        if draft is None:
            return None
        if draft["output_id"] is None or draft["proposed_level"] not in LEVELS:
            raise StaleDraft
        saved_at = datetime.now(timezone.utc).isoformat()
        db.execute("""
            INSERT INTO annotation (draft_id, owner, record_id, proposed_level, reason, saved_at, proposed_score)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (draft_id, owner, draft["record_id"], draft["proposed_level"], draft["reason"], saved_at, draft["proposed_score"]))
        return dict(draft_id=draft_id, record_id=draft["record_id"], proposed_level=draft["proposed_level"],
                    proposed_score=draft["proposed_score"], reason=draft["reason"], saved_at=saved_at)

    def adopt(self, owner, draft_id):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._adopt(db, owner, draft_id)

    def _adopt(self, db, owner, draft_id):
        row = db.execute("""
            SELECT a.record_id, a.proposed_level, s.version, r.adopted_at,
                   COALESCE(a.proposed_score, (
                       SELECT prev.effective_score FROM review_adoption prev
                       JOIN annotation b USING(draft_id) JOIN draft_source t USING(draft_id)
                       WHERE b.owner=a.owner AND b.record_id=a.record_id AND t.version=s.version
                       ORDER BY b.sequence DESC LIMIT 1
                   ), s.score) AS effective_score,
                   a.sequence = (
                       SELECT MAX(b.sequence) FROM annotation b JOIN draft_source t USING(draft_id)
                       WHERE b.owner=a.owner AND b.record_id=a.record_id AND t.version=s.version
                   ) AS latest,
                   s.version = (
                       SELECT output_id FROM outbox WHERE topic=? AND key_bytes=CAST(a.record_id AS BLOB)
                       ORDER BY created_ms DESC, rowid DESC LIMIT 1
                   ) AS current_version
            FROM annotation a LEFT JOIN draft_source s USING(draft_id)
            LEFT JOIN review_adoption r USING(draft_id)
            WHERE a.owner=? AND a.draft_id=?
        """, (self.result_topic, owner, draft_id)).fetchone()
        if row is None:
            return None
        if not row["latest"] or not row["current_version"] or row["proposed_level"] not in LEVELS:
            raise StaleDraft
        adopted_at = row["adopted_at"]
        if adopted_at is None:
            adopted_at = datetime.now(timezone.utc).isoformat()
            db.execute("INSERT INTO review_adoption(draft_id, adopted_at, effective_score) VALUES (?, ?, ?)",
                       (draft_id, adopted_at, row["effective_score"]))
        return dict(draft_id=draft_id, record_id=row["record_id"], version=row["version"],
                    effective_level=row["proposed_level"], effective_score=row["effective_score"], adopted_at=adopted_at)

    def annotations(self, owner, record_id):
        with self.connection() as db:
            rows = db.execute("""
                SELECT a.draft_id, record_id, proposed_level,
                       EXISTS(SELECT 1 FROM draft d WHERE d.id=a.draft_id AND d.proposed_level='inherit') AS inherited_level,
                       a.proposed_score, r.effective_score, a.reason, saved_at, r.adopted_at,
                       s.version, s.evaluated_at, s.level, s.score, s.reason AS original_reason
                FROM annotation a LEFT JOIN draft_source s ON s.draft_id = a.draft_id
                LEFT JOIN review_adoption r ON r.draft_id = a.draft_id
                WHERE owner = ? AND record_id = ? ORDER BY sequence DESC
            """, (owner, record_id)).fetchall()
            return [dict(draft_id=r["draft_id"], record_id=r["record_id"], proposed_level=r["proposed_level"],
                         inherited_level=bool(r["inherited_level"]), proposed_score=r["proposed_score"], effective_score=r["effective_score"],
                         reason=r["reason"], saved_at=r["saved_at"], adopted_at=r["adopted_at"],
                         level_format="numeric" if r["proposed_level"] in LEVELS else "legacy",
                         source=dict(version=r["version"], evaluated_at=r["evaluated_at"],
                                     level=r["level"], score=r["score"], reason=r["original_reason"]) if r["version"] else None)
                    for r in rows]

    def reviewed_records(self, owner, records):
        if not records:
            return ()
        with self.connection() as db:
            rows = db.execute("""
                WITH latest AS (
                    SELECT s.version, MAX(a.sequence) AS proposed,
                           MAX(CASE WHEN r.draft_id IS NOT NULL THEN a.sequence END) AS adopted
                    FROM annotation a JOIN draft_source s USING(draft_id)
                    LEFT JOIN review_adoption r USING(draft_id)
                    WHERE a.owner=:owner GROUP BY s.version
                ), accepted AS (
                    SELECT a.sequence, a.draft_id, a.proposed_level, a.reason, r.adopted_at,
                           a.proposed_score, r.effective_score,
                           LAG(r.effective_score, 1, s.score) OVER history AS previous_score,
                           LAG(a.proposed_level) OVER history AS previous_level,
                           LAG(r.adopted_at) OVER history AS previous_time
                    FROM annotation a JOIN draft_source s USING(draft_id)
                    JOIN review_adoption r USING(draft_id) WHERE a.owner=:owner
                    WINDOW history AS (PARTITION BY s.version ORDER BY a.sequence)
                )
                SELECT l.version, p.proposed_level, p.proposed_score, l.adopted IS NOT l.proposed AS pending,
                       a.draft_id, a.proposed_level AS level,
                       a.proposed_score AS adopted_score, a.effective_score, a.previous_score,
                       a.reason, a.adopted_at, a.previous_level, a.previous_time
                FROM latest l JOIN annotation p ON p.sequence=l.proposed
                LEFT JOIN accepted a ON a.sequence=l.adopted
            """, {"owner": owner}).fetchall()
        reviews = {}
        for row in rows:
            adoption = None
            if row["adopted_at"]:
                previous = (dict(level=row["previous_level"], adopted_at=row["previous_time"])
                            if row["previous_time"] else None)
                adoption = dict(draft_id=row["draft_id"], level=row["level"], previous=previous,
                                score=row["effective_score"], proposed_score=row["adopted_score"],
                                previous_score=row["previous_score"],
                                reason=row["reason"], adopted_at=row["adopted_at"])
            reviews[row["version"]] = dict(proposed_level=row["proposed_level"],
                                           proposed_score=row["proposed_score"], pending_adoption=bool(row["pending"]), adoption=adoption)
        return tuple(replace(r, **reviews[r.version]) if r.version in reviews else r for r in records)
