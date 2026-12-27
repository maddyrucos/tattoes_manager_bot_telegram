import asyncio
import importlib.metadata
from datetime import datetime, timezone
from pathlib import Path

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetMe, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from aiogram_calendar_buttons import CalendarAction, CalendarCallback
from conftest import NOW

from appointment_manager.bot import (
    BookingAction,
    BookingCallback,
    ManageAction,
    ManageCallback,
    create_dispatcher,
)

TOKEN = "123456:synthetic_token_only_for_local_tests"


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.next_id = 100

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetMe):
            return User(id=123456, is_bot=True, first_name="Synthetic bot", username="synthetic_bot")
        if isinstance(method, SendMessage):
            self.next_id += 1
            return Message(
                message_id=self.next_id,
                date=datetime.now(timezone.utc),
                chat=Chat(id=method.chat_id, type="private"),
                text=method.text,
                reply_markup=method.reply_markup,
            )
        return True

    async def stream_content(self, *args, **kwargs):
        raise AssertionError("Network forbidden in tests")
        yield b""


def command(text, actor=12, uid=1, chat=None):
    target = chat or Chat(id=actor, type="private")
    return Update(
        update_id=uid,
        message=Message(
            message_id=uid,
            date=datetime.now(timezone.utc),
            chat=target,
            from_user=User(id=actor, is_bot=False, first_name="Synthetic client"),
            text=text,
        ),
    )


def callback(raw, msgid, actor=12, uid=1, chat=None):
    target = chat or Chat(id=actor, type="private")
    return Update(
        update_id=uid,
        callback_query=CallbackQuery(
            id=f"cq{uid}",
            from_user=User(id=actor, is_bot=False, first_name="Synthetic"),
            chat_instance="test",
            data=raw,
            message=Message(
                message_id=msgid, date=datetime.now(timezone.utc), chat=target, text="Synthetic calendar"
            ),
        ),
    )


def last_edit(session):
    return next(m for m in reversed(session.calls) if isinstance(m, EditMessageText))


def buttons(markup):
    return [b for row in markup.inline_keyboard for b in row if b.callback_data]


def select_booking_markup(markup, action, value=None):
    return next(
        b.callback_data
        for b in buttons(markup)
        if BookingCallback.unpack(b.callback_data).action == action
        and (value is None or BookingCallback.unpack(b.callback_data).value == value)
    )


def test_published_calendar_not_vendored():
    import aiogram_calendar_buttons

    assert importlib.metadata.version("aiogram-calendar-buttons") == "0.1.0"
    assert "site-packages" in Path(aiogram_calendar_buttons.__file__).parts
    assert (
        "sha256:490e3254767791bcaa7725aeb7cdb1c13658e8771b108cf2971ae1e37b363515"
        in Path("uv.lock").read_text()
    )


def test_full_fake_bot_booking_scope_and_staff_reviews(settings, store):
    async def run():
        now = [NOW]
        session = FakeSession()
        bot = Bot(TOKEN, session=session)
        dp = create_dispatcher(settings, store, clock=lambda: now[0])
        await dp.feed_update(bot, command("/book"))
        send = next(m for m in session.calls if isinstance(m, SendMessage))
        msgid = session.next_id
        s = select_booking_markup(send.reply_markup, BookingAction.SERVICE, "session")
        # Stolen scope in another private chat must never advance state.
        await dp.feed_update(bot, callback(s, msgid, actor=13, uid=2))
        assert not any(isinstance(m, EditMessageText) for m in session.calls)
        await dp.feed_update(bot, callback(s, msgid, uid=3))
        e = select_booking_markup(last_edit(session).reply_markup, BookingAction.EMPLOYEE, "artist")
        await dp.feed_update(bot, callback(s, msgid, uid=4))  # stale copied keyboard
        await dp.feed_update(bot, callback(e, msgid, uid=5))
        mark = last_edit(session).reply_markup
        assert mark.inline_keyboard[0][0].text == "January 2026"
        raw_day = next(
            b.callback_data
            for b in buttons(mark)
            if CalendarCallback.unpack(b.callback_data).action == CalendarAction.SELECT
            and CalendarCallback.unpack(b.callback_data).day == 6
        )
        await dp.feed_update(bot, callback(raw_day, msgid, uid=6))
        t = select_booking_markup(last_edit(session).reply_markup, BookingAction.SLOT)
        await dp.feed_update(bot, callback(t, msgid, uid=7))
        c = select_booking_markup(last_edit(session).reply_markup, BookingAction.CONFIRM)
        await dp.feed_update(bot, callback(c, msgid, uid=8))
        await dp.feed_update(bot, callback(c, msgid, uid=9))  # same confirmation replays idempotently
        rows = store.client_appointments(12, NOW)
        assert len(rows) == 1 and rows[0]["employee_id"] == "artist"
        assert len([m for m in session.calls if isinstance(m, SendMessage) and m.chat_id == 222]) == 1
        appointment = rows[0]["id"]
        await dp.feed_update(
            bot,
            callback(
                ManageCallback(action=ManageAction.CANCEL, record_id=appointment).pack(),
                msgid,
                actor=13,
                uid=10,
            ),
        )
        assert store.client_appointments(12, NOW)[0]["status"] == "booked"
        await dp.feed_update(bot, command(f"/complete {appointment}", actor=12, uid=11))
        assert store.client_appointments(12, NOW)[0]["status"] == "booked"
        now[0] = rows[0]["end_utc"]
        await dp.feed_update(bot, command(f"/complete {appointment}", actor=222, uid=12))
        assert store.client_appointments(12, now[0])[0]["status"] == "completed"
        await dp.feed_update(bot, command(f"/review {appointment} 5 <b>Synthetic</b>", actor=12, uid=13))
        reviews = store.pending_reviews(999)
        assert len(reviews) == 1 and store.public_reviews() == []
        await dp.feed_update(bot, command(f"/approve_review {reviews[0]['id']}", actor=222, uid=14))
        assert store.public_reviews() == []
        await dp.feed_update(bot, command(f"/approve_review {reviews[0]['id']}", actor=999, uid=15))
        assert store.public_reviews()[0]["comment"] == "<b>Synthetic</b>"
        await dp.feed_update(bot, command("/reviews", actor=13, uid=16))
        public = next(m for m in reversed(session.calls) if isinstance(m, SendMessage))
        assert "<b>Synthetic</b>" in public.text and public.parse_mode is None
        answers = [m.callback_query_id for m in session.calls if isinstance(m, AnswerCallbackQuery)]
        assert len(answers) == len(set(answers)) == 9
        await session.close()

    asyncio.run(run())


def test_groups_and_malformed_callbacks_are_inert(settings, store):
    async def run():
        session = FakeSession()
        bot = Bot(TOKEN, session=session)
        dp = create_dispatcher(settings, store, clock=lambda: NOW)
        group = Chat(id=-123, type="group", title="Untrusted group")
        await dp.feed_update(bot, command("/book", chat=group))
        assert session.calls == []
        await dp.feed_update(bot, callback("appt:bad:content", 5, uid=2, chat=group))
        await dp.feed_update(bot, callback("mrcal:bad", 5, uid=3))
        assert all(isinstance(m, AnswerCallbackQuery) for m in session.calls) and len(session.calls) == 2
        assert store.client_appointments(12, NOW) == []
        await session.close()

    asyncio.run(run())
