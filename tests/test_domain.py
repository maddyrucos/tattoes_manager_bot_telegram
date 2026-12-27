from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from threading import Barrier

import pytest
from conftest import NOW, settings_for
from pydantic import ValidationError

from appointment_manager.config import Settings, load_settings
from appointment_manager.scheduling import candidates
from appointment_manager.store import DomainError, Store

DAY = date(2026, 1, 6)


def make_flow(store, owner, *, employee="artist", service="session", day=DAY, slot=None, now=NOW, message=10):
    flow = store.create_flow(owner, owner, now)
    store.bind_message(flow, message, now)
    flow = store.flow(flow.scope, owner, owner, message, now)
    flow = store.advance(flow, "employee", now, service=service)
    flow = store.advance(flow, "date", now, employee=employee)
    flow = store.advance(flow, "time", now, day=day)
    if slot is None:
        slot = store.available(employee, service, owner, day, day, now)[day][0].start
    return store.advance(flow, "confirm", now, slot=slot)


def confirm(store, flow, now=NOW):
    return store.confirm(flow.scope, flow.owner, flow.chat, flow.message, now)


def test_original_two_starts_and_configurable_duration(store):
    assert [s.label for s in store.available("artist", "session", 1, DAY, DAY, NOW)[DAY]] == [
        "09:00",
        "14:00",
    ]
    assert [s.label for s in store.available("artist", "quick", 1, DAY, DAY, NOW)[DAY]] == [
        "09:00",
        "09:30",
        "10:00",
        "10:30",
        "14:00",
        "14:30",
        "15:00",
        "15:30",
    ]
    assert (
        store.available("artist", "quick", 1, DAY, DAY, NOW)[DAY][0].end
        - store.available("artist", "quick", 1, DAY, DAY, NOW)[DAY][0].start
        == 1800
    )


def test_concurrent_employee_booking_is_atomic_and_replay_idempotent(store):
    flow1 = make_flow(store, 12)
    flow2 = make_flow(store, 13, slot=flow1.slot)
    barrier = Barrier(2)

    def race(f):
        barrier.wait()
        try:
            return confirm(store, f)
        except DomainError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(race, [flow1, flow2]))
    assert results.count("unavailable_slot") == 1
    winner = next(r for r in results if isinstance(r, tuple))
    row, created = winner
    assert created is True
    flow = flow1 if row["client_id"] == 12 else flow2
    replay, new = confirm(store, flow)
    assert replay["id"] == row["id"] and new is False
    assert len(store.client_appointments(row["client_id"], NOW)) == 1
    # Cancellation releases the slot; other client can now use its existing flow.
    store.cancel(row["client_id"], row["id"], NOW)
    loser = flow2 if flow == flow1 else flow1
    assert confirm(store, loser)[1] is True


def test_overlapping_different_duration_and_client_overlap(store):
    flow = make_flow(store, 12, service="quick")
    row, _ = confirm(store, flow)
    assert [s.label for s in store.available("artist", "session", 13, DAY, DAY, NOW)[DAY]] == ["14:00"]
    assert "09:00" not in [s.label for s in store.available("artist", "quick", 13, DAY, DAY, NOW)[DAY]]
    assert store.available("other", "session", 12, DAY, DAY, NOW)[DAY] == []
    assert store.available("other", "session", 13, DAY, DAY, NOW)[DAY]
    # Same employee, two bookings max irrespective of number of remaining slots.
    confirm(store, make_flow(store, 13, service="quick"))
    assert store.available("artist", "quick", 14, DAY, DAY, NOW)[DAY] == []
    store.cancel(12, row["id"], NOW)
    assert store.available("artist", "quick", 14, DAY, DAY, NOW)[DAY]


def test_scope_owner_message_expiry_stale_and_revalidation(store):
    f = store.create_flow(12, 12, NOW)
    with pytest.raises(DomainError, match="stale_flow"):
        store.flow(f.scope, 12, 12, 10, NOW)
    store.bind_message(f, 10, NOW)
    for owner, chat, msg in ((13, 13, 10), (12, 99, 10), (12, 12, 11)):
        with pytest.raises(DomainError, match="stale_flow"):
            store.flow(f.scope, owner, chat, msg, NOW)
    found = store.flow(f.scope, 12, 12, 10, NOW)
    with pytest.raises(DomainError, match="stale_flow"):
        store.flow(f.scope, 12, 12, 10, found.expires)
    changed = store.advance(found, "employee", NOW, service="session")
    with pytest.raises(DomainError):
        store.advance(found, "employee", NOW, service="session")
    store.abandon(changed, NOW)
    with pytest.raises(DomainError):
        store.flow(changed.scope, 12, 12, 10, NOW)
    f = make_flow(store, 12)
    store.set_day_off(222, "artist", DAY, True, NOW)
    with pytest.raises(DomainError, match="unavailable_slot"):
        confirm(store, f)


def test_role_cancellation_completion_no_show_and_review_moderation(store):
    row, _ = confirm(store, make_flow(store, 12))
    appointment = row["id"]
    with pytest.raises(DomainError):
        store.cancel(13, appointment, NOW)
    with pytest.raises(DomainError):
        store.complete(333, appointment, row["end_utc"])
    with pytest.raises(DomainError):
        store.complete(222, appointment, NOW)
    with pytest.raises(DomainError):
        store.add_review(12, appointment, 5, "before completed", NOW)
    with pytest.raises(DomainError):
        store.set_day_off(222, "artist", DAY, True, NOW)
    with pytest.raises(DomainError):
        store.set_day_off(333, "artist", DAY, True, NOW)
    assert [r["id"] for r in store.staff_appointments(222, NOW)] == [appointment]
    assert store.staff_appointments(333, NOW) == []
    with pytest.raises(DomainError):
        store.staff_appointments(12, NOW)
    past = row["end_utc"]
    store.complete(222, appointment, past)
    with pytest.raises(DomainError):
        store.add_review(13, appointment, 5, "not mine", past)
    review = store.add_review(12, appointment, 5, "<b>Synthetic comment</b>", past)
    with pytest.raises(DomainError, match="review_exists"):
        store.add_review(12, appointment, 4, "duplicate", past)
    assert store.public_reviews() == []
    with pytest.raises(DomainError):
        store.pending_reviews(222)
    with pytest.raises(DomainError):
        store.moderate(222, review, True, past)
    assert store.pending_reviews(999)[0]["id"] == review
    store.moderate(999, review, True, past)
    public = store.public_reviews()[0]
    assert public["comment"] == "<b>Synthetic comment</b>" and set(public) == {
        "rating",
        "comment",
        "employee_name",
    }
    with pytest.raises(DomainError):
        store.moderate(999, review, False, past)
    second, _ = confirm(store, make_flow(store, 14))
    store.no_show(999, second["id"], second["end_utc"])
    with pytest.raises(DomainError):
        store.add_review(14, second["id"], 5, "no show", second["end_utc"])


def test_dayoff_reopening_cancel_notice_and_past(tmp_path):
    settings = settings_for(tmp_path, venue={"cancel_notice_minutes": 120, "min_notice_minutes": 60})
    store = Store(settings.database.path, settings)
    store.initialize()
    row, _ = confirm(store, make_flow(store, 12))
    with pytest.raises(DomainError, match="cannot_cancel"):
        store.cancel(12, row["id"], row["start_utc"] - 60)
    store.cancel(222, row["id"], row["start_utc"] - 60)
    store.set_day_off(999, "artist", DAY, True, NOW)
    assert store.available("artist", "session", 12, DAY, DAY, NOW)[DAY] == []
    store.set_day_off(222, "artist", DAY, False, NOW)
    assert store.available("artist", "session", 12, DAY, DAY, NOW)[DAY]
    with pytest.raises(DomainError, match="invalid_date"):
        store.available("artist", "session", 12, date(2025, 12, 31), date(2025, 12, 31), NOW)
    with pytest.raises(DomainError):
        store.set_day_off(999, "artist", date(2026, 12, 31), True, NOW)


@pytest.mark.parametrize(
    "day,now,gap",
    [
        (date(2026, 3, 29), datetime(2026, 3, 20, tzinfo=timezone.utc), "02:"),
        (date(2026, 10, 25), datetime(2026, 10, 20, tzinfo=timezone.utc), "02:"),
    ],
)
def test_dst_gap_fold_skip_ambiguous_wall_time(tmp_path, day, now, gap):
    settings = settings_for(
        tmp_path,
        employees={"artist": {"name": "A", "services": ["quick"], "weekly_hours": {"sun": ["01:00-05:00"]}}},
    )
    slots = candidates(
        day, settings.employees["artist"], settings.services["quick"], settings.venue, int(now.timestamp())
    )
    assert slots and all(not slot.label.startswith(gap) for slot in slots)
    assert "01:00" in {s.label for s in slots} and "03:00" in {s.label for s in slots}
    assert all(s.end - s.start == 1800 for s in slots)


def test_config_and_legacy_database_guard(tmp_path, settings):
    import os
    import sqlite3

    assert (
        load_settings(__import__("pathlib").Path("config.example.toml")).employees["example"].daily_limit == 2
    )
    for changes in (
        {"timezone": "Bad/Zone"},
        {"booking_horizon_days": 999},
        {"admin_ids": [True]},
        {"slot_minutes": 1},
    ):
        raw = settings.model_dump()
        raw["venue"].update(changes)
        with pytest.raises(ValidationError):
            Settings.model_validate(raw)
    raw = settings.model_dump()
    raw["employees"]["artist"]["weekly_hours"]["tue"] = ["09:00-12:00", "11:00-13:00"]
    with pytest.raises(ValidationError):
        Settings.model_validate(raw)
    raw = settings.model_dump()
    raw["employees"]["artist"]["portfolio"] = [{"label": "x", "url": "http://example.test/"}]
    with pytest.raises(ValidationError):
        Settings.model_validate(raw)
    db_path = settings.database.path
    fd = os.open(db_path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    with sqlite3.connect(db_path) as c:
        c.execute("CREATE TABLE users(user_id INTEGER)")
    with pytest.raises(DomainError, match="legacy_or_unknown_database"):
        Store(db_path, settings).initialize()
    with sqlite3.connect(db_path) as c:
        assert c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("users",)]


def test_schedule_exception_replaces_weekly_hours(tmp_path):
    cfg = settings_for(
        tmp_path,
        employees={
            "artist": {
                "name": "Synthetic artist",
                "services": ["session"],
                "weekly_hours": {"tue": ["09:00-11:00"]},
                "exceptions": [{"date": "2026-01-06", "hours": ["15:00-17:00"]}, {"date": "2026-01-13"}],
            }
        },
    )
    st = Store(cfg.database.path, cfg)
    st.initialize()
    assert [s.label for s in st.available("artist", "session", 1, DAY, DAY, NOW)[DAY]] == ["15:00"]
    closed = date(2026, 1, 13)
    assert st.available("artist", "session", 1, closed, closed, NOW)[closed] == []
