"""Private SQLite storage. All booking decisions are serialized and revalidated."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import stat
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .config import Settings, clean_text
from .scheduling import candidates, date_in_horizon, overlaps


class DomainError(ValueError):
    """Stable error code, not sensitive user or database content."""


SCHEMA = """
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE flows (
  scope TEXT PRIMARY KEY, owner INTEGER NOT NULL UNIQUE, chat INTEGER NOT NULL,
  message INTEGER, stage TEXT NOT NULL CHECK(stage IN ('service','employee','date','time','confirm')),
  service TEXT, employee TEXT, day TEXT, slot INTEGER, expires INTEGER NOT NULL, config_fingerprint TEXT NOT NULL
);
CREATE INDEX flow_expiry ON flows(expires);
CREATE TABLE appointments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, request_scope TEXT NOT NULL UNIQUE,
  request_chat INTEGER NOT NULL, request_message INTEGER NOT NULL,
  client_id INTEGER NOT NULL, employee_id TEXT NOT NULL, employee_name TEXT NOT NULL,
  service_id TEXT NOT NULL, service_name TEXT NOT NULL, local_date TEXT NOT NULL,
  timezone TEXT NOT NULL, start_utc INTEGER NOT NULL, end_utc INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('booked','completed','cancelled','no_show')),
  created_utc INTEGER NOT NULL, updated_utc INTEGER NOT NULL,
  CHECK(end_utc>start_utc)
);
CREATE INDEX appointment_employee ON appointments(employee_id,status,local_date,start_utc);
CREATE INDEX appointment_client ON appointments(client_id,status,local_date,start_utc);
CREATE INDEX appointment_status ON appointments(status,start_utc,end_utc);
CREATE TABLE day_off (employee_id TEXT NOT NULL, day TEXT NOT NULL, actor INTEGER NOT NULL, PRIMARY KEY(employee_id,day));
CREATE TABLE reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  appointment_id INTEGER NOT NULL UNIQUE REFERENCES appointments(id),
  rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5), comment TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
  created_utc INTEGER NOT NULL, updated_utc INTEGER NOT NULL
);
CREATE INDEX review_status ON reviews(status,created_utc);
"""

OUTBOX_SCHEMA = """
CREATE TABLE cancellation_outbox (
  appointment_id INTEGER PRIMARY KEY REFERENCES appointments(id),
  next_attempt INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  lease_token TEXT, lease_until INTEGER, delivered_utc INTEGER
);
CREATE INDEX cancellation_due ON cancellation_outbox(delivered_utc,next_attempt,lease_until);
"""


@dataclass(frozen=True, slots=True)
class Flow:
    scope: str
    owner: int
    chat: int
    message: int | None
    stage: str
    service: str | None
    employee: str | None
    day: str | None
    slot: int | None
    expires: int
    config_fingerprint: str


class Store:
    def __init__(self, path: Path, settings: Settings, *, clock=None):
        self.path = path.absolute()
        self.settings = settings
        self.clock = clock
        source = settings.model_dump(mode="json", include={"venue", "employees", "services"})
        self.config_fingerprint = hashlib.sha256(
            json.dumps(source, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()

    def _now(self, proposed):
        # Read current time after BEGIN IMMEDIATE; injectable for deterministic tests.
        return max(proposed, self.clock()) if self.clock else proposed

    def initialize(self):
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = parent.stat()
        if parent.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise DomainError("private_database_directory_required")
        if self.path.is_symlink():
            raise DomainError("unsafe_database_path")
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            st = self.path.stat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise DomainError("private_database_file_required")
        else:
            os.close(fd)
        with self.connection() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if version == 0 and not tables:
                conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + OUTBOX_SCHEMA + "\nPRAGMA user_version=2;")
                conn.execute("INSERT INTO metadata VALUES('timezone',?)", (self.settings.venue.timezone,))
                conn.commit()
            elif version not in (1, 2):
                raise DomainError("legacy_or_unknown_database_use_new_path")
            try:
                row = conn.execute("SELECT value FROM metadata WHERE key='timezone'").fetchone()
            except sqlite3.DatabaseError as exc:
                raise DomainError("legacy_or_unknown_database_use_new_path") from exc
            if row is None or row[0] != self.settings.venue.timezone:
                raise DomainError("database_timezone_mismatch")
            if version == 1:
                # A v1 flow cannot prove what configuration was displayed; invalidate it.
                # Preserve all appointments and reviews, with transactional schema upgrade.
                conn.executescript(
                    "BEGIN IMMEDIATE;\n"
                    "ALTER TABLE flows ADD COLUMN config_fingerprint TEXT NOT NULL DEFAULT '';\n"
                    "DELETE FROM flows;\n" + OUTBOX_SCHEMA + "\nPRAGMA user_version=2;\nCOMMIT;"
                )
            conn.execute("PRAGMA journal_mode=WAL")

    @contextlib.contextmanager
    def connection(self):
        if self.path.is_symlink():
            raise DomainError("unsafe_database_path")
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def write(self):
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            else:
                conn.commit()

    def create_flow(self, owner: int, chat: int, now: int) -> Flow:
        if type(owner) is not int or owner <= 0 or owner != chat:
            raise DomainError("private_chat_required")
        scope = secrets.token_urlsafe(12)
        with self.write() as conn:
            now = self._now(now)
            expires = now + self.settings.venue.flow_ttl_minutes * 60
            conn.execute("DELETE FROM flows WHERE expires<=? OR owner=?", (now, owner))
            conn.execute(
                "INSERT INTO flows(scope,owner,chat,stage,expires,config_fingerprint) VALUES(?,?,?,'service',?,?)",
                (scope, owner, chat, expires, self.config_fingerprint),
            )
        return Flow(
            scope, owner, chat, None, "service", None, None, None, None, expires, self.config_fingerprint
        )

    def bind_message(self, flow: Flow, message: int, now: int):
        with self.write() as conn:
            now = self._now(now)
            cur = conn.execute(
                "UPDATE flows SET message=? WHERE scope=? AND owner=? AND chat=? AND message IS NULL AND expires>?",
                (message, flow.scope, flow.owner, flow.chat, now),
            )
            if cur.rowcount != 1:
                raise DomainError("stale_flow")

    def _flow(self, conn, scope, owner, chat, message, now):
        row = conn.execute(
            "SELECT * FROM flows WHERE scope=? AND owner=? AND chat=? AND message=? AND expires>? AND config_fingerprint=?",
            (scope, owner, chat, message, self._now(now), self.config_fingerprint),
        ).fetchone()
        if row is None:
            raise DomainError("stale_flow")
        return Flow(**dict(row))

    def flow(self, scope, owner, chat, message, now) -> Flow:
        with self.connection() as conn:
            return self._flow(conn, scope, owner, chat, message, now)

    def abandon(self, flow: Flow, now: int):
        with self.write() as conn:
            now = self._now(now)
            self._flow(conn, flow.scope, flow.owner, flow.chat, flow.message, now)
            conn.execute("DELETE FROM flows WHERE scope=? AND owner=?", (flow.scope, flow.owner))

    def advance(
        self, previous: Flow, stage: str, now: int, *, service=None, employee=None, day=None, slot=None
    ) -> Flow:
        sequence = {"service": "employee", "employee": "date", "date": "time", "time": "confirm"}
        if sequence.get(previous.stage) != stage or previous.message is None:
            raise DomainError("stale_flow")
        values = {
            "service": previous.service,
            "employee": previous.employee,
            "day": previous.day,
            "slot": previous.slot,
        }
        if stage == "employee":
            if service not in self.settings.services:
                raise DomainError("invalid_service")
            values["service"] = service
        elif stage == "date":
            if (
                employee not in self.settings.employees
                or previous.service not in self.settings.employees[employee].services
            ):
                raise DomainError("invalid_employee")
            values["employee"] = employee
        elif stage == "time":
            if type(day) is not date or not date_in_horizon(day, now, self.settings.venue):
                raise DomainError("invalid_date")
            values["day"] = day.isoformat()
        elif stage == "confirm":
            if type(slot) is not int:
                raise DomainError("unavailable_slot")
            values["slot"] = slot
        new_scope = secrets.token_urlsafe(12)
        with self.write() as conn:
            now = self._now(now)
            self._flow(conn, previous.scope, previous.owner, previous.chat, previous.message, now)
            if stage == "time" or stage == "confirm":
                selected = date.fromisoformat(values["day"])
                available = self._available(
                    conn, values["employee"], values["service"], previous.owner, selected, selected, now
                )[selected]
                if not available or stage == "confirm" and slot not in {s.start for s in available}:
                    raise DomainError("unavailable_slot")
            cur = conn.execute(
                "UPDATE flows SET scope=?,stage=?,service=?,employee=?,day=?,slot=? WHERE scope=? AND owner=? AND stage=?",
                (
                    new_scope,
                    stage,
                    values["service"],
                    values["employee"],
                    values["day"],
                    values["slot"],
                    previous.scope,
                    previous.owner,
                    previous.stage,
                ),
            )
            if cur.rowcount != 1:
                raise DomainError("stale_flow")
        return Flow(
            new_scope,
            previous.owner,
            previous.chat,
            previous.message,
            stage,
            values["service"],
            values["employee"],
            values["day"],
            values["slot"],
            previous.expires,
            previous.config_fingerprint,
        )

    def _available(self, conn, employee_id, service_id, client, first, last, now):
        employee = self.settings.employees.get(employee_id)
        service = self.settings.services.get(service_id)
        if employee is None or service is None or service_id not in employee.services:
            raise DomainError("invalid_employee_or_service")
        if (
            first > last
            or (last - first).days >= 90
            or not date_in_horizon(first, now, self.settings.venue)
            or not date_in_horizon(last, now, self.settings.venue)
        ):
            raise DomainError("invalid_date")
        closed = {
            row[0]
            for row in conn.execute(
                "SELECT day FROM day_off WHERE employee_id=? AND day BETWEEN ? AND ?",
                (employee_id, first.isoformat(), last.isoformat()),
            )
        }
        staff = {}
        client_busy = {}
        for row in conn.execute(
            "SELECT employee_id,client_id,local_date,start_utc,end_utc FROM appointments WHERE status='booked' AND local_date BETWEEN ? AND ? AND (employee_id=? OR client_id=?)",
            (first.isoformat(), last.isoformat(), employee_id, client),
        ):
            interval = (row["start_utc"], row["end_utc"])
            if row["employee_id"] == employee_id:
                staff.setdefault(row["local_date"], []).append(interval)
            if row["client_id"] == client:
                client_busy.setdefault(row["local_date"], []).append(interval)
        # Completed appointments still consume the daily count for the date;
        # cancellation releases capacity. Overlap only checks booked records.
        used = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT local_date,COUNT(*) FROM appointments WHERE employee_id=? AND status IN ('booked','completed','no_show') AND local_date BETWEEN ? AND ? GROUP BY local_date",
                (employee_id, first.isoformat(), last.isoformat()),
            )
        }
        result = {}
        for offset in range((last - first).days + 1):
            day = first + timedelta(days=offset)
            key = day.isoformat()
            if key in closed or used.get(key, 0) >= employee.daily_limit:
                result[day] = []
            else:
                busy = staff.get(key, []) + client_busy.get(key, [])
                result[day] = [
                    slot
                    for slot in candidates(day, employee, service, self.settings.venue, now)
                    if not overlaps(slot, busy)
                ]
        return result

    def available(self, employee, service, client, first, last, now):
        with self.connection() as conn:
            return self._available(conn, employee, service, client, first, last, now)

    def confirm(self, scope, owner, chat, message, now):
        """Re-read session and all availability inside BEGIN IMMEDIATE; idempotent retry."""
        with self.write() as conn:
            now = self._now(now)
            existing = conn.execute(
                "SELECT * FROM appointments WHERE request_scope=? AND client_id=? AND request_chat=? AND request_message=?",
                (scope, owner, chat, message),
            ).fetchone()
            if existing:
                return dict(existing), False
            f = self._flow(conn, scope, owner, chat, message, now)
            if f.stage != "confirm" or f.day is None or f.slot is None:
                raise DomainError("stale_flow")
            chosen = date.fromisoformat(f.day)
            available = self._available(conn, f.employee, f.service, owner, chosen, chosen, now)[chosen]
            slot = next((s for s in available if s.start == f.slot), None)
            if slot is None:
                raise DomainError("unavailable_slot")
            employee = self.settings.employees[f.employee]
            service = self.settings.services[f.service]
            result = conn.execute(
                """INSERT INTO appointments(request_scope,request_chat,request_message,client_id,employee_id,employee_name,service_id,service_name,local_date,timezone,start_utc,end_utc,status,created_utc,updated_utc) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'booked',?,?)""",
                (
                    scope,
                    chat,
                    message,
                    owner,
                    f.employee,
                    employee.name,
                    f.service,
                    service.name,
                    chosen.isoformat(),
                    self.settings.venue.timezone,
                    slot.start,
                    slot.end,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM appointments WHERE id=?", (result.lastrowid,)).fetchone()
            conn.execute("DELETE FROM flows WHERE scope=?", (scope,))
            return dict(row), True

    def client_appointments(self, actor, now):
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT a.*, r.status AS review_status FROM appointments a LEFT JOIN reviews r ON r.appointment_id=a.id WHERE a.client_id=? ORDER BY (a.status='booked' AND a.end_utc>?) DESC, CASE WHEN a.status='booked' AND a.end_utc>? THEN a.start_utc END ASC, a.start_utc DESC LIMIT 12""",
                (actor, now, now),
            ).fetchall()
            return [dict(row) for row in rows]

    def staff_appointments(self, actor, now):
        employee = self.settings.employee_for(actor)
        if not self.settings.is_admin(actor) and employee is None:
            raise DomainError("not_authorized")
        with self.connection() as conn:
            if self.settings.is_admin(actor):
                rows = conn.execute(
                    "SELECT * FROM appointments WHERE status='booked' ORDER BY (end_utc<=?) DESC,start_utc LIMIT 20",
                    (now,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM appointments WHERE employee_id=? AND status='booked' ORDER BY (end_utc<=?) DESC,start_utc LIMIT 20",
                    (employee, now),
                ).fetchall()
            return [dict(row) for row in rows]

    def cancel(self, actor, appointment, now):
        with self.write() as conn:
            now = self._now(now)
            row = conn.execute("SELECT * FROM appointments WHERE id=?", (appointment,)).fetchone()
            if row is None or not (
                row["client_id"] == actor or self.settings.manages(actor, row["employee_id"])
            ):
                raise DomainError("not_authorized_or_missing")
            if row["status"] != "booked" or row["start_utc"] <= now:
                raise DomainError("cannot_cancel")
            if (
                not self.settings.manages(actor, row["employee_id"])
                and row["start_utc"] < now + self.settings.venue.cancel_notice_minutes * 60
            ):
                raise DomainError("cannot_cancel")
            conn.execute(
                "UPDATE appointments SET status='cancelled',updated_utc=? WHERE id=?", (now, appointment)
            )
            if row["client_id"] != actor:
                conn.execute(
                    "INSERT INTO cancellation_outbox(appointment_id,next_attempt) VALUES(?,?)",
                    (appointment, now),
                )
            return {**dict(row), "status": "cancelled"}

    def complete(self, actor, appointment, now):
        with self.write() as conn:
            now = self._now(now)
            row = conn.execute("SELECT * FROM appointments WHERE id=?", (appointment,)).fetchone()
            if row is None or not self.settings.manages(actor, row["employee_id"]):
                raise DomainError("not_authorized_or_missing")
            if row["status"] != "booked" or row["end_utc"] > now:
                raise DomainError("cannot_complete")
            conn.execute(
                "UPDATE appointments SET status='completed',updated_utc=? WHERE id=?", (now, appointment)
            )

    def no_show(self, actor, appointment, now):
        with self.write() as conn:
            now = self._now(now)
            row = conn.execute("SELECT * FROM appointments WHERE id=?", (appointment,)).fetchone()
            if row is None or not self.settings.manages(actor, row["employee_id"]):
                raise DomainError("not_authorized_or_missing")
            if row["status"] != "booked" or row["end_utc"] > now:
                raise DomainError("cannot_complete")
            conn.execute(
                "UPDATE appointments SET status='no_show',updated_utc=? WHERE id=?", (now, appointment)
            )

    def set_day_off(self, actor, employee, day, closed, now):
        if employee not in self.settings.employees or not self.settings.manages(actor, employee):
            raise DomainError("not_authorized")
        with self.write() as conn:
            now = self._now(now)
            if not date_in_horizon(day, now, self.settings.venue):
                raise DomainError("invalid_date")
            if closed:
                if conn.execute(
                    "SELECT 1 FROM appointments WHERE employee_id=? AND local_date=? AND status='booked' LIMIT 1",
                    (employee, day.isoformat()),
                ).fetchone():
                    raise DomainError("day_has_bookings")
                conn.execute(
                    "INSERT OR IGNORE INTO day_off VALUES(?,?,?)", (employee, day.isoformat(), actor)
                )
            else:
                conn.execute("DELETE FROM day_off WHERE employee_id=? AND day=?", (employee, day.isoformat()))

    def add_review(self, actor, appointment, rating, comment, now):
        if type(rating) is not int or not 1 <= rating <= 5:
            raise DomainError("invalid_review")
        try:
            comment = clean_text(comment, maximum=500, empty=True)
        except ValueError as exc:
            raise DomainError("invalid_review") from exc
        with self.write() as conn:
            now = self._now(now)
            row = conn.execute(
                "SELECT client_id,status FROM appointments WHERE id=?", (appointment,)
            ).fetchone()
            if row is None or row["client_id"] != actor or row["status"] != "completed":
                raise DomainError("not_authorized_or_missing")
            if conn.execute("SELECT 1 FROM reviews WHERE appointment_id=?", (appointment,)).fetchone():
                raise DomainError("review_exists")
            result = conn.execute(
                "INSERT INTO reviews(appointment_id,rating,comment,status,created_utc,updated_utc) VALUES(?,?,?,'pending',?,?)",
                (appointment, rating, comment, now, now),
            )
            return result.lastrowid

    def pending_reviews(self, actor):
        if not self.settings.is_admin(actor):
            raise DomainError("not_authorized")
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT r.id,r.rating,r.comment,a.employee_name FROM reviews r JOIN appointments a ON a.id=r.appointment_id WHERE r.status='pending' ORDER BY r.created_utc LIMIT 12"
            ).fetchall()
            return [dict(row) for row in rows]

    def moderate(self, actor, review, approved, now):
        if not self.settings.is_admin(actor):
            raise DomainError("not_authorized")
        with self.write() as conn:
            now = self._now(now)
            result = conn.execute(
                "UPDATE reviews SET status=?,updated_utc=? WHERE id=? AND status='pending'",
                ("approved" if approved else "rejected", now, review),
            )
            if result.rowcount != 1:
                raise DomainError("review_not_pending")

    def public_reviews(self, employee=None):
        if employee is not None and employee not in self.settings.employees:
            raise DomainError("invalid_employee")
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT r.rating,r.comment,a.employee_name FROM reviews r JOIN appointments a ON a.id=r.appointment_id WHERE r.status='approved' AND (? IS NULL OR a.employee_id=?) ORDER BY r.created_utc DESC LIMIT 12""",
                (employee, employee),
            ).fetchall()
            return [dict(row) for row in rows]

    def claim_cancellation(self, now):
        """Lease one due notice. Unconfirmed sends are retried after expiry."""
        with self.write() as conn:
            now = self._now(now)
            row = conn.execute(
                """SELECT o.appointment_id,o.attempts,a.client_id,a.start_utc,a.timezone
                   FROM cancellation_outbox o JOIN appointments a ON a.id=o.appointment_id
                   WHERE o.delivered_utc IS NULL AND o.next_attempt<=?
                   AND (o.lease_until IS NULL OR o.lease_until<=?)
                   ORDER BY o.next_attempt,o.appointment_id LIMIT 1""",
                (now, now),
            ).fetchone()
            if row is None:
                return None
            token = secrets.token_urlsafe(16)
            conn.execute(
                "UPDATE cancellation_outbox SET lease_token=?,lease_until=?,attempts=attempts+1 WHERE appointment_id=?",
                (token, now + 90, row["appointment_id"]),
            )
            return {**dict(row), "lease_token": token, "attempts": row["attempts"] + 1}

    def finish_cancellation(self, appointment, token, now, *, retry_after=None):
        """Fence acknowledgements from expired/replaced leases."""
        with self.write() as conn:
            now = self._now(now)
            if retry_after is None:
                query = (
                    "UPDATE cancellation_outbox SET delivered_utc=?,lease_token=NULL,lease_until=NULL "
                    "WHERE appointment_id=? AND lease_token=? AND delivered_utc IS NULL"
                )
                stamp = now
            else:
                query = (
                    "UPDATE cancellation_outbox SET next_attempt=?,lease_token=NULL,lease_until=NULL "
                    "WHERE appointment_id=? AND lease_token=? AND delivered_utc IS NULL"
                )
                stamp = now + max(1, retry_after)
            return conn.execute(query, (stamp, appointment, token)).rowcount == 1
