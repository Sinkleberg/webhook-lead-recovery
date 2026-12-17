"""A local SQLite destination for synthetic webhook deliveries."""

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3


EVENT_ID = re.compile(r"EVT-[0-9]{3,12}")
LEAD_KEY = re.compile(r"LEAD-[0-9]{3,12}")
STAGES = {"new", "qualified"}
SOURCES = {"form", "import"}
FIELDS = {"event_id", "lead_key", "stage", "source", "possible_lead_keys"}


@dataclass(frozen=True)
class Receipt:
    outcome: str
    event_id: str | None
    lead_key: str | None
    reason: str | None = None
    replayed: bool = False


def identifier(raw: object, pattern: re.Pattern) -> str | None:
    return raw if isinstance(raw, str) and pattern.fullmatch(raw) else None


def validate(payload: dict, event_id: str | None, lead_key: str | None) -> str | None:
    if event_id is None:
        return "invalid_event_id"
    if payload.keys() - FIELDS:
        return "unexpected_fields"

    hints = payload.get("possible_lead_keys", [])
    if not isinstance(hints, list) or any(identifier(item, LEAD_KEY) is None for item in hints):
        return "invalid_candidate_list"
    if hints and (lead_key is None or set(hints) != {lead_key}):
        return "ambiguous_lead"
    if lead_key is None:
        return "invalid_lead_key"
    if not isinstance(payload.get("stage"), str) or payload["stage"] not in STAGES:
        return "invalid_stage"
    if not isinstance(payload.get("source"), str) or payload["source"] not in SOURCES:
        return "invalid_source"
    return None


class Ledger:
    """Store the event result and its destination change in one transaction."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with closing(self._connect()) as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS leads (
                    lead_key TEXT PRIMARY KEY,
                    stage TEXT NOT NULL,
                    source TEXT NOT NULL,
                    first_event_id TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS receipts (
                    event_id TEXT PRIMARY KEY,
                    request_digest TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    lead_key TEXT,
                    reason TEXT
                );

                CREATE TABLE IF NOT EXISTS review_holds (
                    request_digest TEXT PRIMARY KEY,
                    event_id TEXT,
                    lead_key TEXT,
                    outcome TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    def receive(self, event: object) -> Receipt:
        """Process a JSON-compatible value and return only after SQLite commits."""
        serialized = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = sha256(serialized.encode("utf-8")).hexdigest()
        payload = event if isinstance(event, dict) else {}
        event_id = identifier(payload.get("event_id"), EVENT_ID)
        lead_key = identifier(payload.get("lead_key"), LEAD_KEY)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            response = self._receive(connection, payload, digest, event_id, lead_key)
        return response

    def _receive(
        self, connection: sqlite3.Connection, payload: dict, digest: str,
        event_id: str | None, lead_key: str | None,
    ) -> Receipt:
        hold = connection.execute(
            "SELECT outcome, event_id, lead_key, reason FROM review_holds WHERE request_digest = ?",
            (digest,),
        ).fetchone()
        if hold is not None:
            return Receipt(**dict(hold), replayed=True)

        prior = connection.execute(
            "SELECT request_digest, outcome, lead_key, reason FROM receipts WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if prior is not None:
            if prior["request_digest"] == digest:
                return Receipt(prior["outcome"], event_id, prior["lead_key"], prior["reason"], replayed=True)
            response = Receipt("held_conflict", event_id, lead_key, "event_id_reused")
            self._hold(connection, digest, response)
            return response

        invalid_reason = validate(payload, event_id, lead_key)
        if invalid_reason == "ambiguous_lead":
            response = Receipt("held_ambiguous", event_id, lead_key, invalid_reason)
        elif invalid_reason is not None:
            response = Receipt("held_invalid", event_id, lead_key, invalid_reason)
        else:
            response = self._write_lead(connection, payload, event_id, lead_key)

        if response.reason is not None:
            self._hold(connection, digest, response)
        if event_id is not None:
            connection.execute(
                """
                INSERT INTO receipts (event_id, request_digest, outcome, lead_key, reason)
                VALUES (?, ?, ?, ?, ?)
                """,
                (event_id, digest, response.outcome, lead_key, response.reason),
            )
        return response

    @staticmethod
    def _hold(connection: sqlite3.Connection, digest: str, result: Receipt) -> None:
        connection.execute(
            """
            INSERT INTO review_holds (request_digest, event_id, lead_key, outcome, reason)
            VALUES (?, ?, ?, ?, ?)
            """,
            (digest, result.event_id, result.lead_key, result.outcome, result.reason),
        )

    @staticmethod
    def _write_lead(
        connection: sqlite3.Connection, payload: dict, event_id: str | None, lead_key: str | None,
    ) -> Receipt:
        profile = (payload["stage"], payload["source"])
        current = connection.execute(
            "SELECT stage, source FROM leads WHERE lead_key = ?", (lead_key,),
        ).fetchone()
        if current is not None:
            if tuple(current) == profile:
                return Receipt("already_exists", event_id, lead_key)
            return Receipt("held_conflict", event_id, lead_key, "lead_profile_conflict")

        connection.execute(
            "INSERT INTO leads (lead_key, stage, source, first_event_id) VALUES (?, ?, ?, ?)",
            (lead_key, *profile, event_id),
        )
        return Receipt("created", event_id, lead_key)

    def snapshot(self) -> dict:
        """Read a consistent, sorted snapshot using only columns safe for the demo."""
        queries = {
            "leads": "SELECT * FROM leads ORDER BY lead_key",
            "receipts": "SELECT event_id, outcome, lead_key, reason FROM receipts ORDER BY event_id",
            "review_holds": """
                SELECT event_id, lead_key, outcome, reason FROM review_holds
                ORDER BY event_id, reason, request_digest
            """,
        }
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN")
            return {
                table: [dict(row) for row in connection.execute(query)]
                for table, query in queries.items()
            }

