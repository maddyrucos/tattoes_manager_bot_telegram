"""Regression cases for independently reproduced review blockers."""

import asyncio
import sqlite3

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import EditMessageText, SendMessage
from aiogram_calendar_buttons import CalendarAction, CalendarCallback
from conftest import NOW
from test_domain import confirm, make_flow
from test_router import TOKEN, FakeSession, buttons, callback, command, last_edit, select_booking_markup

from appointment_manager.bot import BookingAction, create_dispatcher
from appointment_manager.outbox import CancellationWorker
from appointment_manager.store import DomainError, Store


def test_history_and_durable_delivery_through_dispatcher(settings, store):
    class FlakySession(FakeSession):
        async def make_request(self, bot, method, timeout=None):
            if isinstance(method, SendMessage) and method.chat_id == 12:
                raise TelegramNetworkError(method=method, message="Synthetic network failure")
            return await super().make_request(bot, method, timeout)

    row, _ = confirm(store, make_flow(store, 12))
    other, _ = confirm(store, make_flow(store, 12, message=11))
    now = [NOW]

    async def run():
        session = FlakySession()
        bot = Bot(TOKEN, session=session)
        dp = create_dispatcher(settings, store, clock=lambda: now[0])
        await dp.feed_update(bot, command(f"/cancel {row['id']}", actor=222))
        await dp.feed_update(bot, command(f"/cancel {row['id']}", actor=222, uid=2))
        assert store.client_appointments(12, NOW)[0]["status"] in {"cancelled", "booked"}
        assert await CancellationWorker(settings, store, clock=lambda: now[0]).deliver_one(bot)
        assert not await CancellationWorker(settings, store, clock=lambda: now[0]).deliver_one(bot)

        # Restart during a failed delivery; durable notice must be retried, exactly one row.
        now[0] += 5
        restarted = Store(settings.database.path, settings)
        restarted.initialize()
        fresh = FakeSession()
        new_bot = Bot(TOKEN, session=fresh)
        worker = CancellationWorker(settings, restarted, clock=lambda: now[0])
        assert await worker.deliver_one(new_bot)
        assert not await worker.deliver_one(new_bot)
        messages = [m for m in fresh.calls if isinstance(m, SendMessage)]
        assert len(messages) == 1 and messages[0].chat_id == 12
        assert f"#{row['id']}" in messages[0].text
        assert "Synthetic artist" not in messages[0].text
        assert messages[0].parse_mode is None
        now[0] = other["end_utc"]
        dp = create_dispatcher(settings, restarted, clock=lambda: now[0])
        await dp.feed_update(new_bot, command(f"/noshow {other['id']}", actor=222))
        await dp.feed_update(new_bot, command("/appointments", actor=12))
        history = [m.text for m in fresh.calls if isinstance(m, SendMessage) and m.chat_id == 12]
        assert "Cancelled" in history[-1] and "No-show" in history[-1]
        with restarted.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM cancellation_outbox").fetchone()[0] == 1
        await session.close()
        await fresh.close()

    asyncio.run(run())


def test_leases_recover_after_crash_and_fence_old_ack(settings, store):
    row, _ = confirm(store, make_flow(store, 12))
    store.cancel(999, row["id"], NOW)
    with pytest.raises(DomainError, match="cannot_cancel"):
        store.cancel(999, row["id"], NOW)
    claim = store.claim_cancellation(NOW)
    restarted = Store(settings.database.path, settings)
    restarted.initialize()
    assert restarted.claim_cancellation(NOW + 89) is None
    newer = restarted.claim_cancellation(NOW + 90)
    assert newer["appointment_id"] == claim["appointment_id"]
    assert newer["lease_token"] != claim["lease_token"]
    assert not store.finish_cancellation(row["id"], claim["lease_token"], NOW + 91)
    assert restarted.finish_cancellation(row["id"], newer["lease_token"], NOW + 91)
    assert restarted.claim_cancellation(NOW + 9999) is None


def test_client_cancel_not_enqueued_and_outbox_is_atomic(store):
    row, _ = confirm(store, make_flow(store, 12))
    store.cancel(12, row["id"], NOW)
    assert store.claim_cancellation(NOW) is None
    row, _ = confirm(store, make_flow(store, 13))
    # Simulate storage failure while enqueueing. The appointment cancellation
    # must roll back, rather than disappearing without a durable notice.
    with store.connection() as conn:
        conn.execute(
            "CREATE TRIGGER reject_notice BEFORE INSERT ON cancellation_outbox "
            "BEGIN SELECT RAISE(ABORT,'synthetic'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.cancel(222, row["id"], NOW)
    assert store.client_appointments(13, NOW)[0]["status"] == "booked"


def test_confirmation_rejects_changed_config_and_replay_stays_idempotent(settings, store):
    f = make_flow(store, 12, service="quick")
    accepted, _ = confirm(store, make_flow(store, 13))
    changed = settings.model_copy(
        update={
            "services": {
                **settings.services,
                "quick": settings.services["quick"].model_copy(update={"duration_minutes": 60}),
            }
        }
    )
    restarted = Store(settings.database.path, changed)
    restarted.initialize()
    with pytest.raises(DomainError, match="stale_flow"):
        confirm(restarted, f)
    assert restarted.client_appointments(12, NOW) == []
    # The previously committed row is not reinterpreted under changed config.
    assert restarted.client_appointments(13, NOW)[0]["id"] == accepted["id"]
    f = make_flow(restarted, 12, service="quick")
    result, created = confirm(restarted, f)
    assert created and result["end_utc"] - result["start_utc"] == 3600
    assert confirm(restarted, f)[1] is False


def test_v1_upgrade_preserves_appointments_and_invalidates_sessions(settings, store):
    row, _ = confirm(store, make_flow(store, 12))
    stale = make_flow(store, 13)
    with store.connection() as conn:
        conn.execute("DROP TABLE cancellation_outbox")
        conn.execute("ALTER TABLE flows DROP COLUMN config_fingerprint")
        conn.execute("PRAGMA user_version=1")
    restarted = Store(settings.database.path, settings)
    restarted.initialize()
    restarted.initialize()
    with restarted.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert restarted.client_appointments(12, NOW)[0]["id"] == row["id"]
    with pytest.raises(DomainError, match="stale_flow"):
        confirm(restarted, stale)
    restarted.cancel(999, row["id"], NOW)
    assert restarted.claim_cancellation(NOW)["client_id"] == 12


def test_clock_revalidated_after_transaction_entry(settings, store):
    f = make_flow(store, 12)
    restarted = Store(settings.database.path, settings, clock=lambda: f.expires)
    with pytest.raises(DomainError, match="stale_flow"):
        confirm(restarted, f, NOW)


def test_delayed_calendar_edit_cannot_overwrite_newer_keyboard(settings, store):
    class DelaySession(FakeSession):
        def __init__(self):
            super().__init__()
            self.delay = False
            self.reached = asyncio.Event()
            self.release = asyncio.Event()

        async def make_request(self, bot, method, timeout=None):
            if self.delay and isinstance(method, EditMessageText):
                self.delay = False
                self.reached.set()
                await self.release.wait()
            return await super().make_request(bot, method, timeout)

    async def run():
        sess = DelaySession()
        bot = Bot(TOKEN, session=sess)
        dp = create_dispatcher(settings, store, clock=lambda: NOW)
        await dp.feed_update(bot, command("/book"))
        send = next(m for m in sess.calls if isinstance(m, SendMessage))
        msg = sess.next_id
        service = select_booking_markup(send.reply_markup, BookingAction.SERVICE, "session")
        await dp.feed_update(bot, callback(service, msg, uid=2))
        employee = select_booking_markup(last_edit(sess).reply_markup, BookingAction.EMPLOYEE, "artist")
        await dp.feed_update(bot, callback(employee, msg, uid=3))
        cal = [CalendarCallback.unpack(z.callback_data) for z in buttons(last_edit(sess).reply_markup)]
        nav = next(c for c in cal if c.action.value == "m" and c.month == 2)
        day = next(c for c in cal if c.action == CalendarAction.SELECT and c.day == 6)
        sess.delay = True
        first = asyncio.create_task(dp.feed_update(bot, callback(nav.pack(), msg, uid=4)))
        await asyncio.wait_for(sess.reached.wait(), 2)
        second = asyncio.create_task(dp.feed_update(bot, callback(day.pack(), msg, uid=5)))
        try:
            await asyncio.sleep(0)
            assert not second.done()
        finally:
            sess.release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 2)
        assert last_edit(sess).text.startswith("Choose a time")
        with store.connection() as conn:
            assert conn.execute("SELECT stage FROM flows").fetchone()[0] == "time"
        await sess.close()

    asyncio.run(run())


def test_run_bot_starts_worker_drains_persisted_notice_and_shuts_down(settings, store, monkeypatch):
    from appointment_manager import __main__ as cli

    row, _ = confirm(store, make_flow(store, 12))
    store.cancel(222, row["id"], NOW)
    fresh = Store(settings.database.path, settings)
    fresh.initialize()

    async def run():
        session = FakeSession()
        bot = Bot(TOKEN, session=session)

        class Poller:
            def resolve_used_update_types(self):
                return ["message", "callback_query"]

            async def start_polling(self, supplied_bot, **kwargs):
                assert supplied_bot is bot and not kwargs["close_bot_session"]
                for _ in range(100):
                    with fresh.connection() as conn:
                        delivered = conn.execute("SELECT delivered_utc FROM cancellation_outbox").fetchone()[
                            0
                        ]
                    if delivered is not None:
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("CLI worker did not deliver the cancellation")

        monkeypatch.setattr(cli, "Bot", lambda token: bot)
        monkeypatch.setattr(cli, "read_token", lambda path: TOKEN)
        monkeypatch.setattr(cli, "create_dispatcher", lambda settings, store: Poller())
        await asyncio.wait_for(cli.run_bot(settings, fresh), 3)
        notices = [m for m in session.calls if isinstance(m, SendMessage)]
        assert len(notices) == 1 and notices[0].chat_id == 12

    asyncio.run(run())
