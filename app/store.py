"""Idempotent, SQLite-backed context, suppression, and conversation store."""

import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ContextStore:
    """Thread-safe persistent store for contexts, suppressions, and conversations."""

    def __init__(self, db_path: str = "vera_state.db") -> None:
        self._db_path = db_path
        self._started_at = time.time()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    @property
    def uptime_seconds(self) -> int:
        return int(time.time() - self._started_at)

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS context_records (
                    scope TEXT NOT NULL,
                    context_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    delivered_at TEXT,
                    ack_id TEXT NOT NULL,
                    stored_at TEXT NOT NULL,
                    PRIMARY KEY (scope, context_id, version)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS suppression_log (
                    suppression_key TEXT PRIMARY KEY,
                    context_version_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    merchant_id TEXT,
                    customer_id TEXT,
                    trigger_id TEXT,
                    send_as TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    wait_until_iso TEXT,
                    auto_reply_count INTEGER NOT NULL DEFAULT 0,
                    turns_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS merchant_opt_outs (
                    merchant_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS auto_reply_fingerprints (
                    merchant_id TEXT NOT NULL,
                    msg_hash TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (merchant_id, msg_hash)
                )
                """
            )

    def upsert_context(
        self,
        scope: str,
        context_id: str,
        version: int,
        payload: dict[str, Any],
        delivered_at: str | None = None,
    ) -> tuple[bool, int, str, str]:
        """Store context atomically by (scope, context_id, version).

        Returns:
            (accepted, current_version, ack_id, stored_at)
            If a version >= incoming version already exists, accepted=False (stale_version).
        """
        with self._lock:
            row = self._conn.execute(
                """
                SELECT version, ack_id, stored_at FROM context_records
                WHERE scope = ? AND context_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (scope, context_id),
            ).fetchone()
            if row is not None and int(row["version"]) >= version:
                return False, int(row["version"]), str(row["ack_id"]), str(row["stored_at"])

            stored_at = _utc_now_iso()
            digest = hashlib.sha256(
                f"{scope}:{context_id}:{version}".encode("utf-8")
            ).hexdigest()[:12]
            ack_id = f"ack_{digest}"
            payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)

            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO context_records (
                        scope, context_id, version, payload_json, delivered_at, ack_id, stored_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (scope, context_id, version, payload_json, delivered_at, ack_id, stored_at),
                )
            return True, version, ack_id, stored_at

    def get_latest(self, scope: str, context_id: str) -> dict[str, Any] | None:
        """Return the highest-version record for a given (scope, context_id)."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT scope, context_id, version, payload_json, delivered_at, ack_id, stored_at
                FROM context_records
                WHERE scope = ? AND context_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (scope, context_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "scope": row["scope"],
            "context_id": row["context_id"],
            "version": int(row["version"]),
            "payload": json.loads(row["payload_json"]),
            "delivered_at": row["delivered_at"],
            "ack_id": row["ack_id"],
            "stored_at": row["stored_at"],
        }

    def get_scope_counts(self) -> dict[str, int]:
        """Return count of distinct context_ids loaded per scope."""
        counts = {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT scope, COUNT(DISTINCT context_id) AS cnt
                FROM context_records
                GROUP BY scope
                """
            ).fetchall()
        for r in rows:
            counts[str(r["scope"])] = int(r["cnt"])
        return counts

    def is_suppressed(self, suppression_key: str) -> bool:
        if not suppression_key:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM suppression_log WHERE suppression_key = ?",
                (suppression_key,),
            ).fetchone()
        return row is not None

    def mark_suppressed(self, suppression_key: str, version_hash: str = "1") -> None:
        if not suppression_key:
            return
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO suppression_log (suppression_key, context_version_hash, created_at)
                VALUES (?, ?, ?)
                """,
                (suppression_key, version_hash, _utc_now_iso()),
            )

    def is_merchant_opted_out(self, merchant_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM merchant_opt_outs WHERE merchant_id = ?",
                (merchant_id,),
            ).fetchone()
        return row is not None

    def mark_merchant_opt_out(self, merchant_id: str, reason: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO merchant_opt_outs (merchant_id, reason, created_at)
                VALUES (?, ?, ?)
                """,
                (merchant_id, reason, _utc_now_iso()),
            )

    def conversation_exists(self, conversation_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        return row is not None

    def create_or_update_conversation(
        self,
        *,
        conversation_id: str,
        merchant_id: str | None,
        customer_id: str | None,
        trigger_id: str | None,
        send_as: str | None,
        turn: dict[str, Any] | None = None,
        status: str | None = None,
        wait_until_iso: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            now_iso = _utc_now_iso()
            if row is None:
                turns = [turn] if turn else []
                with self._conn:
                    self._conn.execute(
                        """
                        INSERT INTO conversations (
                            conversation_id, merchant_id, customer_id, trigger_id, send_as,
                            status, wait_until_iso, auto_reply_count, turns_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            conversation_id,
                            merchant_id,
                            customer_id,
                            trigger_id,
                            send_as,
                            status or "active",
                            wait_until_iso,
                            json.dumps(turns, ensure_ascii=False),
                            now_iso,
                        ),
                    )
            else:
                turns = json.loads(row["turns_json"])
                if turn:
                    turns.append(turn)
                new_status = status or row["status"]
                new_wait = wait_until_iso if wait_until_iso is not None else row["wait_until_iso"]
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET turns_json = ?, status = ?, wait_until_iso = ?, updated_at = ?
                        WHERE conversation_id = ?
                        """,
                        (json.dumps(turns, ensure_ascii=False), new_status, new_wait, now_iso, conversation_id),
                    )
        return self.get_conversation(conversation_id) or {}

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "conversation_id": row["conversation_id"],
            "merchant_id": row["merchant_id"],
            "customer_id": row["customer_id"],
            "trigger_id": row["trigger_id"],
            "send_as": row["send_as"],
            "status": row["status"],
            "wait_until_iso": row["wait_until_iso"],
            "auto_reply_count": int(row["auto_reply_count"]),
            "turns": json.loads(row["turns_json"]),
            "updated_at": row["updated_at"],
        }

    def record_auto_reply_hit(self, conversation_id: str, merchant_id: str | None, message: str) -> int:
        """Increment auto-reply counters per conversation and per (merchant_id, message), returning max count."""
        normalized = " ".join(message.lower().split())
        msg_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        m_key = merchant_id or "__unknown__"
        now_iso = _utc_now_iso()

        with self._lock, self._conn:
            conv_row = self._conn.execute(
                "SELECT auto_reply_count FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            conv_cnt = (int(conv_row["auto_reply_count"]) + 1) if conv_row else 1
            if conv_row is not None:
                self._conn.execute(
                    "UPDATE conversations SET auto_reply_count = ?, updated_at = ? WHERE conversation_id = ?",
                    (conv_cnt, now_iso, conversation_id),
                )

            fp_row = self._conn.execute(
                "SELECT hit_count FROM auto_reply_fingerprints WHERE merchant_id = ? AND msg_hash = ?",
                (m_key, msg_hash),
            ).fetchone()
            fp_cnt = (int(fp_row["hit_count"]) + 1) if fp_row else 1
            self._conn.execute(
                """
                INSERT OR REPLACE INTO auto_reply_fingerprints (merchant_id, msg_hash, hit_count, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (m_key, msg_hash, fp_cnt, now_iso),
            )
        return max(conv_cnt, fp_cnt)

    def clear_all(self) -> None:
        """Wipe all stored contexts and conversation state (for /v1/teardown)."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM context_records")
            self._conn.execute("DELETE FROM suppression_log")
            self._conn.execute("DELETE FROM conversations")
            self._conn.execute("DELETE FROM merchant_opt_outs")
            self._conn.execute("DELETE FROM auto_reply_fingerprints")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
