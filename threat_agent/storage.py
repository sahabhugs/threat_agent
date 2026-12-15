"""SQLite state for snapshots, history, Kafka inbox, and transactional outbox."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .levels import LEVEL_CONVENTION
from .rag import (EMBEDDING_VERSION, behavior_vector, compress_trajectory,
                  cosine_similarity, valid_embedding, validate_confirmed_case,
                  validate_trajectory_summary, active_standard_reference,
                  case_standard_compatibility, INCLUDED_CASE_STATUSES)


# Identify both the entry point and the fixture-only database format.
_ROLE_IDS = {'shadow': 0x53413031, 'debug': 0x53413032}


class SQLiteStore:
    def __init__(self, path, *, role=None, retention_ms=None):
        self._lock = threading.RLock()
        self.retention_ms = retention_ms
        self.path = None if str(path) == ':memory:' else Path(path).resolve()
        self.db = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            if role is not None:
                self._claim_role(_ROLE_IDS[role])
            self._initialize_schema()
        except Exception:
            self.db.close()
            raise

    def _claim_role(self, role_id):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            current = self.db.execute('PRAGMA application_id').fetchone()[0]
            if current == role_id:
                return
            if current or self.db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                raise ValueError('database role is incompatible or unclassified; use a fresh data file')
            self.db.execute(f'PRAGMA application_id={role_id}')

    def _initialize_schema(self):
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.executescript(
            '''
            CREATE TABLE IF NOT EXISTS operations (
                effective_ms INTEGER NOT NULL,
                body TEXT NOT NULL,
                source_meta TEXT NOT NULL DEFAULT '{}',
                stored_ms INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS targets (
                station TEXT NOT NULL,
                target_id TEXT NOT NULL,
                event_ms INTEGER NOT NULL,
                body TEXT NOT NULL,
                stored_ms INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_targets_history
                ON targets(station, target_id, event_ms);
            CREATE TABLE IF NOT EXISTS confirmed_cases (
                case_id TEXT PRIMARY KEY,
                body TEXT NOT NULL,
                embedding TEXT NOT NULL,
                embedding_version TEXT NOT NULL DEFAULT 'legacy-unverified',
                level_convention TEXT NOT NULL DEFAULT 'legacy-unverified',
                stored_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inbox (
                inbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL,
                partition_id INTEGER NOT NULL,
                offset_id INTEGER NOT NULL,
                event_ms INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body BLOB NOT NULL,
                state TEXT NOT NULL,
                error TEXT,
                created_ms INTEGER NOT NULL,
                updated_ms INTEGER NOT NULL,
                UNIQUE(topic, partition_id, offset_id)
            );
            CREATE INDEX IF NOT EXISTS idx_inbox_state ON inbox(state, event_ms);
            CREATE INDEX IF NOT EXISTS idx_inbox_waiting_created
                ON inbox(state, created_ms) WHERE state='WAITING_OPERATION';
            CREATE TABLE IF NOT EXISTS outbox (
                output_id TEXT PRIMARY KEY,
                source_inbox_id INTEGER NOT NULL,
                topic TEXT NOT NULL,
                key_bytes BLOB NOT NULL,
                body BLOB NOT NULL,
                headers TEXT NOT NULL,
                state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                created_ms INTEGER NOT NULL,
                published_ms INTEGER,
                quarantine_reason TEXT,
                FOREIGN KEY(source_inbox_id) REFERENCES inbox(inbox_id)
            );
            CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state, created_ms);
            '''
        )
        # Upgrade databases created by the first prototype without deleting data.
        self.db.execute('BEGIN IMMEDIATE')
        operation_columns = {
            row['name'] for row in self.db.execute('PRAGMA table_info(operations)').fetchall()
        }
        if 'source_meta' not in operation_columns:
            self.db.execute("ALTER TABLE operations ADD COLUMN source_meta TEXT NOT NULL DEFAULT '{}'")
        outbox_columns = {
            row['name'] for row in self.db.execute('PRAGMA table_info(outbox)').fetchall()
        }
        if 'quarantine_reason' not in outbox_columns:
            self.db.execute('ALTER TABLE outbox ADD COLUMN quarantine_reason TEXT')
        for table in ('operations', 'targets'):
            columns = {row['name'] for row in self.db.execute(f'PRAGMA table_info({table})')}
            if 'stored_ms' not in columns:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN stored_ms INTEGER NOT NULL DEFAULT 0')
        case_columns = {
            row['name'] for row in self.db.execute('PRAGMA table_info(confirmed_cases)')
        }
        if 'embedding_version' not in case_columns:
            self.db.execute("ALTER TABLE confirmed_cases ADD COLUMN embedding_version TEXT "
                            "NOT NULL DEFAULT 'legacy-unverified'")
        if 'level_convention' not in case_columns:
            self.db.execute("ALTER TABLE confirmed_cases ADD COLUMN level_convention TEXT "
                            "NOT NULL DEFAULT 'legacy-unverified'")
        for column in ('scoring_standard_id', 'scoring_standard_version'):
            if column not in case_columns:
                self.db.execute(f'ALTER TABLE confirmed_cases ADD COLUMN {column} TEXT')
        if 'scoring_standard_sha256' in case_columns:
            self.db.execute('ALTER TABLE confirmed_cases DROP COLUMN scoring_standard_sha256')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_cases_scoring_standard '
                        'ON confirmed_cases(scoring_standard_id, scoring_standard_version)')
        self.db.commit()

    def add_operation(self, operation, effective_ms, source_meta=None):
        with self._lock, self.db:
            self.db.execute(
                'INSERT INTO operations(effective_ms, body, source_meta, stored_ms) VALUES (?, ?, ?, ?)',
                (effective_ms, json.dumps(operation, ensure_ascii=False),
                 json.dumps(source_meta or {}, ensure_ascii=False), int(time.time() * 1000)),
            )

    def operation_snapshot_at(self, timestamp):
        cutoff = self._retention_cutoff()
        with self._lock:
            rows = self.db.execute(
                'SELECT effective_ms, body, source_meta FROM operations '
                'WHERE stored_ms > ? AND effective_ms=(SELECT max(effective_ms) FROM operations '
                'WHERE effective_ms <= ? AND stored_ms > ?) '
                'ORDER BY rowid',
                (cutoff, timestamp, cutoff),
            ).fetchall()
        if not rows:
            return None
        row = rows[-1]
        operations = [json.loads(item['body']) for item in rows]
        return {
            'effective_ms': row['effective_ms'],
            'operation': operations[-1],
            'source': json.loads(row['source_meta']),
            'ambiguous': len({item.get('plan_id') for item in operations}) > 1,
        }

    def operation_at(self, timestamp):
        snapshot = self.operation_snapshot_at(timestamp)
        return snapshot['operation'] if snapshot else None

    def add_target(self, fusion):
        body = json.dumps(fusion, ensure_ascii=False)
        with self._lock, self.db:
            exists = self.db.execute(
                'SELECT 1 FROM targets WHERE station=? AND target_id=? AND event_ms=? AND body=? LIMIT 1',
                (fusion['reportingStation'], fusion['target_id'], fusion['timestamp'],
                 body),
            ).fetchone()
            if not exists:
                self.db.execute(
                    'INSERT INTO targets(station, target_id, event_ms, body, stored_ms) VALUES (?, ?, ?, ?, ?)',
                    (fusion['reportingStation'], fusion['target_id'], fusion['timestamp'], body,
                     int(time.time() * 1000)),
                )

    def recent(self, fusion, window_ms=10_000, limit=30,
               identity_scope='station_target'):
        if identity_scope == 'station_target':
            identity_sql = 'station=? AND target_id=?'
            identity_args = (fusion['reportingStation'], fusion['target_id'])
        elif identity_scope == 'target_id':
            identity_sql = 'target_id=?'
            identity_args = (fusion['target_id'],)
        else:
            raise ValueError('invalid identity scope')
        with self._lock:
            rows = self.db.execute(
                f'SELECT body FROM targets WHERE {identity_sql} '
                'AND event_ms BETWEEN ? AND ? AND stored_ms > ? '
                'ORDER BY event_ms DESC, rowid DESC LIMIT ?',
                identity_args + (fusion['timestamp'] - window_ms, fusion['timestamp'],
                                 self._retention_cutoff(), limit),
            ).fetchall()
        return sorted((json.loads(row['body']) for row in rows), key=lambda item: item['timestamp'])

    def context_for(self, fusion, window_ms=10_000, limit=30,
                    identity_scope='station_target', top_k=3, scoring_standard_context=None):
        history = self.recent(fusion, window_ms, limit, identity_scope)
        summary = compress_trajectory(history, fusion)
        try:
            cases = self.retrieve_similar_cases(summary, top_k, scoring_standard_context)
        except (OverflowError, TypeError, ValueError):
            cases = []
        return {
            'raw_history': history,
            'trajectory_summary': summary,
            'retrieved_cases': cases,
        }

    def add_confirmed_case(self, case):
        case = validate_confirmed_case(case)
        embedding = behavior_vector(case['behavior_summary'])
        if not valid_embedding(embedding):
            raise ValueError('generated case embedding is invalid')
        reference = case['scoring_standard'] or {}
        with self._lock, self.db:
            self.db.execute(
                'INSERT OR REPLACE INTO confirmed_cases('
                'case_id, body, embedding, embedding_version, level_convention, stored_ms, '
                'scoring_standard_id, scoring_standard_version) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (case['case_id'], json.dumps(case, ensure_ascii=False, allow_nan=False),
                 json.dumps(embedding, allow_nan=False), EMBEDDING_VERSION,
                 LEVEL_CONVENTION, int(time.time() * 1000), reference.get('standard_id'),
                 reference.get('version')),
            )

    def retrieve_similar_cases(self, trajectory_summary, limit=3, scoring_standard_context=None):
        if type(limit) is not int or not 0 <= limit <= 10:
            raise ValueError('case retrieval limit must be in [0,10]')
        if limit == 0:
            return []
        query = behavior_vector(validate_trajectory_summary(trajectory_summary))
        active = active_standard_reference(scoring_standard_context)
        where = 'embedding_version=? AND level_convention=?'
        parameters = [EMBEDDING_VERSION, LEVEL_CONVENTION]
        if active is not None:
            where += ' AND scoring_standard_id=? AND scoring_standard_version=?'
            parameters.extend([active['standard_id'], active['version']])
        with self._lock:
            rows = self.db.execute(
                'SELECT body, embedding, scoring_standard_id, scoring_standard_version '
                'FROM confirmed_cases WHERE ' + where + ' ORDER BY case_id',
                parameters,
            ).fetchall()
        matches = []
        for row in rows:
            try:
                embedding = json.loads(row['embedding'])
                case = validate_confirmed_case(json.loads(row['body']))
                if not valid_embedding(embedding):
                    continue
                reference = case['scoring_standard'] or {}
                if any(row[column] != reference.get(key) for column, key in (
                        ('scoring_standard_id', 'standard_id'), ('scoring_standard_version', 'version'))):
                    continue
                compatibility = case_standard_compatibility(case, scoring_standard_context)
                if compatibility not in INCLUDED_CASE_STATUSES:
                    continue
                case['standard_compatibility'] = compatibility
                case['similarity'] = cosine_similarity(query, embedding)
                matches.append(case)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        return sorted(matches, key=lambda item: (-item['similarity'], item['case_id']))[:limit]

    def latest_target_timestamp(self, fusion, identity_scope='station_target'):
        if identity_scope == 'station_target':
            identity_sql = 'station=? AND target_id=?'
            identity_args = (fusion['reportingStation'], fusion['target_id'])
        elif identity_scope == 'target_id':
            identity_sql = 'target_id=?'
            identity_args = (fusion['target_id'],)
        else:
            raise ValueError('invalid identity scope')
        with self._lock:
            row = self.db.execute(
                f'SELECT max(event_ms) AS latest FROM targets WHERE {identity_sql} '
                'AND stored_ms > ?', identity_args + (self._retention_cutoff(),)
            ).fetchone()
        return row['latest']

    def ingest(self, kind, topic, partition, offset, event_ms, body):
        now = int(time.time() * 1000)
        with self._lock, self.db:
            cursor = self.db.execute(
                'INSERT OR IGNORE INTO inbox(topic, partition_id, offset_id, event_ms, kind, body, '
                'state, created_ms, updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (topic, partition, offset, event_ms, kind, sqlite3.Binary(body),
                 'RECEIVED', now, now),
            )
            row = self.db.execute(
                'SELECT * FROM inbox WHERE topic=? AND partition_id=? AND offset_id=?',
                (topic, partition, offset),
            ).fetchone()
        return self._inbox_dict(row), cursor.rowcount == 1

    @staticmethod
    def _inbox_dict(row):
        return {
            'inbox_id': row['inbox_id'], 'topic': row['topic'],
            'partition': row['partition_id'], 'offset': row['offset_id'],
            'event_ms': row['event_ms'], 'kind': row['kind'],
            'body': bytes(row['body']), 'state': row['state'], 'error': row['error'],
        }

    def inbox_state(self, topic, partition, offset):
        with self._lock:
            row = self.db.execute(
                'SELECT state FROM inbox WHERE topic=? AND partition_id=? AND offset_id=?',
                (topic, partition, offset),
            ).fetchone()
        return row['state'] if row else None

    def set_inbox_state(self, inbox_id, state, error=None):
        with self._lock, self.db:
            self.db.execute(
                'UPDATE inbox SET state=?, error=?, updated_ms=? WHERE inbox_id=?',
                (state, error, int(time.time() * 1000), inbox_id),
            )

    def waiting_fusions(self):
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM inbox WHERE kind='fusion' AND state='WAITING_OPERATION' "
                'AND created_ms > ? ORDER BY event_ms, inbox_id', (self._retention_cutoff(),),
            ).fetchall()
        return [self._inbox_dict(row) for row in rows]

    def finish_with_outbox(self, inbox_id, state, outbox=None, error=None,
                           replace_result=False):
        """Atomically record the terminal inbox state and its optional output."""
        now = int(time.time() * 1000)
        with self._lock, self.db:
            if outbox:
                if replace_result:
                    self.db.execute(
                        'DELETE FROM outbox WHERE topic=? AND key_bytes=?',
                        (outbox['topic'], sqlite3.Binary(outbox['key'])),
                    )
                self.db.execute(
                    'INSERT OR IGNORE INTO outbox(output_id, source_inbox_id, topic, key_bytes, '
                    'body, headers, state, created_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (outbox['output_id'], inbox_id, outbox['topic'],
                     sqlite3.Binary(outbox['key']), sqlite3.Binary(outbox['body']),
                     json.dumps(outbox.get('headers', []), ensure_ascii=False), 'PENDING', now),
                )
            self.db.execute(
                'UPDATE inbox SET state=?, error=?, updated_ms=? WHERE inbox_id=?',
                (state, error, now, inbox_id),
            )

    def pending_outbox(self, limit=100):
        with self._lock:
            rows = self.db.execute(
                "SELECT o.*, i.topic AS source_topic, i.kind AS source_kind, "
                "i.partition_id AS source_partition, i.offset_id AS source_offset "
                "FROM outbox AS o LEFT JOIN inbox AS i ON i.inbox_id = o.source_inbox_id "
                "WHERE o.state='PENDING' "
                "ORDER BY o.created_ms, o.output_id LIMIT ?",
                (limit,),
            ).fetchall()
        items = []
        for row in rows:
            try:
                headers = json.loads(row['headers'])
            except (ValueError, TypeError, RecursionError):
                headers = None
            items.append({
                'output_id': row['output_id'], 'source_inbox_id': row['source_inbox_id'],
                'source_topic': row['source_topic'], 'source_kind': row['source_kind'],
                'source_partition': row['source_partition'], 'source_offset': row['source_offset'],
                'topic': row['topic'], 'key': row['key_bytes'], 'body': row['body'],
                'headers': headers, 'attempts': row['attempts'],
            })
        return items

    def quarantine_outbox(self, output_id, reason):
        with self._lock, self.db:
            self.db.execute(
                "UPDATE outbox SET state='QUARANTINED', quarantine_reason=? "
                "WHERE output_id=? AND state='PENDING'",
                (reason, output_id),
            )

    def mark_outbox_attempt(self, output_id):
        with self._lock, self.db:
            self.db.execute('UPDATE outbox SET attempts=attempts+1 WHERE output_id=?', (output_id,))

    def mark_outbox_published(self, output_id):
        with self._lock, self.db:
            self.db.execute(
                "UPDATE outbox SET state='PUBLISHED', published_ms=? WHERE output_id=?",
                (int(time.time() * 1000), output_id),
            )

    def counts(self):
        with self._lock:
            waiting_count, oldest_created_ms = self.db.execute(
                "SELECT count(*), min(created_ms) FROM inbox WHERE state='WAITING_OPERATION'"
            ).fetchone()
            return {
                'waiting_inbox': waiting_count,
                'oldest_waiting_inbox_age_ms': (
                    max(0, int(time.time() * 1000) - oldest_created_ms) if waiting_count else 0
                ),
                'pending_outbox': self.db.execute(
                    "SELECT count(*) FROM outbox WHERE state='PENDING'"
                ).fetchone()[0],
            }

    def ping(self):
        with self._lock:
            return self.db.execute('SELECT 1').fetchone()[0] == 1

    def _retention_cutoff(self):
        return -1 if self.retention_ms is None else int(time.time() * 1000) - self.retention_ms

    def purge_expired(self):
        cutoff = self._retention_cutoff()
        with self._lock:
            with self.db:
                self.db.execute(
                    "DELETE FROM outbox WHERE state != 'PENDING' AND created_ms <= ?", (cutoff,),
                )
                self.db.execute(
                    'DELETE FROM inbox WHERE created_ms <= ? AND NOT EXISTS '
                    '(SELECT 1 FROM outbox WHERE outbox.source_inbox_id = inbox.inbox_id '
                    "AND outbox.state = 'PENDING')", (cutoff,),
                )
                self.db.execute('DELETE FROM targets WHERE stored_ms <= ?', (cutoff,))
                self.db.execute('DELETE FROM operations WHERE stored_ms <= ?', (cutoff,))
            return self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0

    def close(self):
        with self._lock:
            self.db.close()
