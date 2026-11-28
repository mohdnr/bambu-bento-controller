"""SQLite storage. One file in the data volume; small JSON blobs where a schema would add nothing."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = [
    # v1
    """
    CREATE TABLE admin (id INTEGER PRIMARY KEY CHECK (id = 1), password_hash TEXT NOT NULL, created_at REAL NOT NULL);
    CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, created_at REAL NOT NULL, expires_at REAL NOT NULL);
    CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);
    CREATE TABLE stations (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        printer TEXT NOT NULL,
        plug TEXT NOT NULL,
        plug_key TEXT NOT NULL UNIQUE,
        automation_enabled INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL
    );
    CREATE TABLE station_state (station_id INTEGER PRIMARY KEY REFERENCES stations(id) ON DELETE CASCADE, data TEXT NOT NULL);
    CREATE TABLE filters (
        id INTEGER PRIMARY KEY,
        station_id INTEGER NOT NULL REFERENCES stations(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        runtime_s REAL NOT NULL DEFAULT 0,
        threshold_h REAL,
        reset_at REAL
    );
    CREATE TABLE events (id INTEGER PRIMARY KEY, station_id INTEGER, ts REAL NOT NULL, message TEXT NOT NULL);
    CREATE INDEX events_ts ON events (ts);
    """,
]

MAX_EVENTS = 500


class DB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def _migrate(self) -> None:
        with self._lock:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            for i, script in enumerate(SCHEMA[version:], start=version + 1):
                self.conn.executescript(f"BEGIN; {script} PRAGMA user_version = {i}; COMMIT;")

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, args).fetchall()

    def x(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, args)

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # ---- settings ----
    def get_settings(self) -> dict[str, Any]:
        rows = self.q("SELECT data FROM settings WHERE id = 1")
        return json.loads(rows[0]["data"]) if rows else {}

    def put_settings(self, data: dict[str, Any]) -> None:
        self.x("INSERT INTO settings (id, data) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET data = excluded.data",
               (json.dumps(data),))

    # ---- stations ----
    def stations(self) -> list[dict[str, Any]]:
        return [self._station(r) for r in self.q("SELECT * FROM stations ORDER BY id")]

    def station(self, sid: int) -> dict[str, Any] | None:
        rows = self.q("SELECT * FROM stations WHERE id = ?", (sid,))
        return self._station(rows[0]) if rows else None

    @staticmethod
    def _station(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"], "name": r["name"], "printer": json.loads(r["printer"]), "plug": json.loads(r["plug"]),
            "plug_key": r["plug_key"], "automation_enabled": bool(r["automation_enabled"]),
        }

    def insert_station(self, name: str, printer: dict, plug: dict, plug_key: str, now: float) -> int:
        with self._lock:
            cur = self.x(
                "INSERT INTO stations (name, printer, plug, plug_key, automation_enabled, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                (name, json.dumps(printer), json.dumps(plug), plug_key, now),
            )
            sid = cur.lastrowid
            for fname in ("HEPA filter", "Activated carbon"):
                self.x("INSERT INTO filters (station_id, name, runtime_s, reset_at) VALUES (?, ?, 0, ?)", (sid, fname, now))
            return sid

    def update_station(self, sid: int, name: str, printer: dict, plug: dict, plug_key: str, automation_enabled: bool) -> None:
        self.x(
            "UPDATE stations SET name = ?, printer = ?, plug = ?, plug_key = ?, automation_enabled = ? WHERE id = ?",
            (name, json.dumps(printer), json.dumps(plug), plug_key, int(automation_enabled), sid),
        )

    def delete_station(self, sid: int) -> None:
        self.x("DELETE FROM stations WHERE id = ?", (sid,))

    def plug_key_taken(self, plug_key: str, exclude_id: int | None = None) -> bool:
        rows = self.q("SELECT id FROM stations WHERE plug_key = ?", (plug_key,))
        return any(r["id"] != exclude_id for r in rows)

    # ---- per-station state ----
    def get_state(self, sid: int) -> dict[str, Any] | None:
        rows = self.q("SELECT data FROM station_state WHERE station_id = ?", (sid,))
        return json.loads(rows[0]["data"]) if rows else None

    def put_state(self, sid: int, data: dict[str, Any]) -> None:
        self.x(
            "INSERT INTO station_state (station_id, data) VALUES (?, ?) ON CONFLICT(station_id) DO UPDATE SET data = excluded.data",
            (sid, json.dumps(data)),
        )

    # ---- filters ----
    def filters(self, sid: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self.q("SELECT * FROM filters WHERE station_id = ? ORDER BY id", (sid,))]

    def add_filter_runtime(self, sid: int, seconds: float) -> None:
        self.x("UPDATE filters SET runtime_s = runtime_s + ? WHERE station_id = ?", (seconds, sid))

    def reset_filter(self, sid: int, fid: int, now: float) -> bool:
        return self.x("UPDATE filters SET runtime_s = 0, reset_at = ? WHERE id = ? AND station_id = ?",
                      (now, fid, sid)).rowcount > 0

    def update_filter(self, sid: int, fid: int, name: str, threshold_h: float | None) -> bool:
        return self.x("UPDATE filters SET name = ?, threshold_h = ? WHERE id = ? AND station_id = ?",
                      (name, threshold_h, fid, sid)).rowcount > 0

    # ---- events ----
    def add_event(self, sid: int | None, ts: float, message: str) -> None:
        with self._lock:
            self.x("INSERT INTO events (station_id, ts, message) VALUES (?, ?, ?)", (sid, ts, message))
            self.x("DELETE FROM events WHERE id <= (SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET ?)", (MAX_EVENTS,))

    def events(self, limit: int = 20, sid: int | None = None) -> list[dict[str, Any]]:
        if sid is None:
            rows = self.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self.q("SELECT * FROM events WHERE station_id = ? ORDER BY id DESC LIMIT ?", (sid, limit))
        return [dict(r) for r in rows]

    # ---- auth ----
    def admin_hash(self) -> str | None:
        rows = self.q("SELECT password_hash FROM admin WHERE id = 1")
        return rows[0]["password_hash"] if rows else None

    def create_admin(self, password_hash: str, now: float) -> bool:
        try:
            self.x("INSERT INTO admin (id, password_hash, created_at) VALUES (1, ?, ?)", (password_hash, now))
            return True
        except sqlite3.IntegrityError:
            return False

    def set_admin_hash(self, password_hash: str) -> None:
        self.x("UPDATE admin SET password_hash = ? WHERE id = 1", (password_hash,))

    def add_session(self, token_hash: str, now: float, expires: float) -> None:
        self.x("DELETE FROM sessions WHERE expires_at < ?", (now,))
        self.x("INSERT INTO sessions (token_hash, created_at, expires_at) VALUES (?, ?, ?)", (token_hash, now, expires))

    def session_valid(self, token_hash: str, now: float) -> bool:
        return bool(self.q("SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?", (token_hash, now)))

    def delete_session(self, token_hash: str) -> None:
        self.x("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_all_sessions(self) -> None:
        self.x("DELETE FROM sessions")
