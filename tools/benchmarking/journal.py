"""Durable per-query checkpoints and a pessimistic spend ledger."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path


class BudgetLimit(RuntimeError):
    """The next paid reservation cannot fit under the approved cap."""


def fingerprint(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class Journal:
    def __init__(self, path: Path, plan: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=15)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (id INTEGER PRIMARY KEY CHECK(id=1), plan TEXT);
            CREATE TABLE IF NOT EXISTS rows (
                track TEXT, replica INTEGER, query_id TEXT, lane TEXT, payload TEXT,
                PRIMARY KEY (track, replica, query_id, lane)
            );
            CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY, label TEXT, state TEXT, charge INTEGER,
                input_tokens INTEGER, output_tokens INTEGER, error TEXT
            );
            CREATE TABLE IF NOT EXISTS indexes (id INTEGER PRIMARY KEY, payload TEXT);
        """)
        signature = fingerprint(plan)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO meta VALUES (1, ?)", (signature,))
            saved = self.db.execute("SELECT plan FROM meta WHERE id=1").fetchone()[0]
        if saved != signature:
            self.db.close()
            raise ValueError("Checkpoint belongs to a different run plan. Choose a new run ID.")

    def close(self) -> None:
        self.db.close()

    def get(self, track: str, repeat: int, query_id: str, lane: str) -> dict | None:
        row = self.db.execute(
            "SELECT payload FROM rows WHERE track=? AND replica=? AND query_id=? AND lane=?",
            (track, repeat, query_id, lane),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, track: str, repeat: int, query_id: str, lane: str, value: dict) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO rows VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (track, repeat, query_id, lane, json.dumps(value, allow_nan=False)),
            )

    def rows(self, track: str) -> list[dict]:
        return [
            {"repeat": repeat, "query_id": query_id, "lane": lane, **json.loads(payload)}
            for repeat, query_id, lane, payload in self.db.execute(
                "SELECT replica, query_id, lane, payload FROM rows "
                "WHERE track=? ORDER BY replica, query_id, lane", (track,)
            )
        ]

    def import_retrieval(self, rows: list[dict]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT INTO rows VALUES ('retrieval', ?, ?, ?, ?)",
                [(row["repeat"], row["query_id"], row["lane"], json.dumps({
                    key: value for key, value in row.items()
                    if key not in {"repeat", "query_id", "lane"}
                }, allow_nan=False)) for row in rows],
            )

    def record_index(self, metrics: dict) -> None:
        with self.db:
            self.db.execute("INSERT INTO indexes (payload) VALUES (?)", (json.dumps(metrics),))

    def indexes(self) -> list[dict]:
        return [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM indexes ORDER BY id")]

    def reserve(self, label: str, charge: int, cap: int) -> int:
        # A reservation is durable before any network request. An interrupted
        # call remains charged at its full reservation on resume.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if charge and self.committed_spend() + charge > cap:
                raise BudgetLimit("The next request would exceed the approved spend cap.")
            cursor = self.db.execute(
                "INSERT INTO calls (label, state, charge) VALUES (?, 'reserved', ?)", (label, charge)
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def committed_spend(self) -> int:
        return self.db.execute("SELECT COALESCE(SUM(charge), 0) FROM calls").fetchone()[0]

    def finish_call(
        self, id_: int, *, state: str, error: str | None = None,
        usage: tuple[int, int, int] | None = None,
    ) -> None:
        with self.db:
            if usage is None:
                self.db.execute("UPDATE calls SET state=?, error=? WHERE id=?", (state, error, id_))
            else:
                inp, out, charge = usage
                self.db.execute(
                    "UPDATE calls SET state=?, error=?, input_tokens=?, output_tokens=?, charge=? "
                    "WHERE id=?", (state, error, inp, out, charge, id_)
                )

    def calls(self) -> list[dict]:
        return [
            dict(zip(("label", "state", "reserved_or_charged_microusd", "input_tokens",
                      "output_tokens", "error"), row, strict=True))
            for row in self.db.execute(
                "SELECT label, state, charge, input_tokens, output_tokens, error FROM calls ORDER BY id"
            )
        ]
