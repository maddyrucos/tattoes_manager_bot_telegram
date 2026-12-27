"""aiogram 3 routers; credentials and polling belong to operator CLI only."""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram_calendar_buttons import CalendarCallback, CalendarOutcome, InlineCalendar
from pydantic import Field

from .config import Settings
from .scheduling import local_today, utc_now
from .store import DomainError, Store


class MenuAction(StrEnum):
    BOOK = "book"
    APPOINTMENTS = "mine"
    STAFF = "staff"
    ABOUT = "about"
    REVIEWS = "reviews"


class MenuCallback(CallbackData, prefix="apmenu"):
    action: MenuAction


class BookingAction(StrEnum):
    SERVICE = "s"
    EMPLOYEE = "e"
    SLOT = "t"
    PAGE = "p"
    CONFIRM = "c"
    ABORT = "x"


class BookingCallback(CallbackData, prefix="appt"):
    scope: str = Field(pattern=r"^[A-Za-z0-9_-]{16}$")
    action: BookingAction
    value: str = Field(pattern=r"^[A-Za-z0-9_-]{1,20}$")


class ManageAction(StrEnum):
    CANCEL = "cancel"
    COMPLETE = "complete"
    NO_SHOW = "noshow"
    REVIEW = "review"
    APPROVE = "approve"
    REJECT = "reject"


class ManageCallback(CallbackData, prefix="apact"):
    action: ManageAction
    record_id: int = Field(ge=1, le=2**63 - 1)


def button(text, payload):
    return InlineKeyboardButton(text=text, callback_data=payload.pack())


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def parse_id(value: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > 2**63 - 1:
        raise DomainError("bad_command")
    return int(value)


def private_message(message):
    return (
        isinstance(message, Message)
        and message.chat.type == ChatType.PRIVATE
        and message.from_user is not None
        and not message.from_user.is_bot
        and message.chat.id == message.from_user.id
    )


def private_callback(query):
    return (
        isinstance(query.message, Message)
        and query.message.chat.type == ChatType.PRIVATE
        and not query.from_user.is_bot
        and query.message.chat.id == query.from_user.id
    )


def date_label(timestamp, zone):
    return (
        datetime.fromtimestamp(timestamp, timezone.utc).astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")
    )


def appointment_line(row):
    return f"#{row['id']} • {row['employee_name']} • {row['service_name']}\n{date_label(row['start_utc'], row['timezone'])}–{datetime.fromtimestamp(row['end_utc'], timezone.utc).astimezone(ZoneInfo(row['timezone'])).strftime('%H:%M')} ({row['timezone']})"


class AppointmentBot:
    PAGE_SIZE = 24

    def __init__(self, settings: Settings, store: Store, *, clock=utc_now):
        self.settings = settings
        self.store = store
        self.clock = clock

    def tr(self, ru, en):
        return ru if self.settings.venue.locale == "ru" else en

    async def db(self, method, *args, **kwargs):
        return await asyncio.to_thread(method, *args, **kwargs)

    def error(self, err):
        code = str(err)
        reasons = {
            "stale_flow": (
                "Это меню устарело. Начните заново: /book",
                "This menu expired. Start again: /book",
            ),
            "unavailable_slot": (
                "Время уже недоступно. Начните заново: /book",
                "This time is unavailable. Start again: /book",
            ),
            "not_authorized": ("Доступ запрещён.", "Access denied."),
            "not_authorized_or_missing": ("Запись недоступна.", "Record unavailable."),
            "cannot_cancel": (
                "Нельзя отменить эту запись. Обратитесь к заведению.",
                "This appointment cannot be cancelled. Contact the venue.",
            ),
            "cannot_complete": (
                "Завершить можно только прошедшую активную запись.",
                "Only an elapsed active appointment can be completed.",
            ),
            "invalid_date": ("Дата вне периода записи.", "Date outside the booking period."),
            "day_has_bookings": (
                "На этот день уже есть записи. Сначала согласуйте их отмену.",
                "This day has appointments. Resolve them before closing.",
            ),
            "review_exists": (
                "Отзыв на эту запись уже существует.",
                "A review already exists for this appointment.",
            ),
            "review_not_pending": (
                "Отзыв недоступен для модерации.",
                "Review is unavailable for moderation.",
            ),
            "invalid_review": (
                "Оценка 1–5, текст до 500 символов.",
                "Rating 1–5, text up to 500 characters.",
            ),
            "bad_command": ("Проверьте аргументы команды.", "Check command arguments."),
        }
        return self.tr(*reasons.get(code, ("Действие недоступно.", "Action unavailable.")))

    async def safe_error(self, message, err):
        await message.answer(self.error(err), parse_mode=None)

    async def edit(self, query, text, markup):
        try:
            await query.message.edit_text(text, reply_markup=markup, parse_mode=None)
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise

    def payload(self, flow, action, value="-"):
        return BookingCallback(scope=flow.scope, action=action, value=str(value))

    def abort_button(self, flow):
        return button(self.tr("Отмена", "Cancel"), self.payload(flow, BookingAction.ABORT))

    async def chunks(self, message, lines, markup=None):
        chunks = []
        part = ""
        for line in lines:
            if len((part + line).encode("utf-16-le")) // 2 + 2 > 3400 and part:
                chunks.append(part)
                part = ""
            part += line + "\n\n"
        if part:
            chunks.append(part.strip())
        for i, text in enumerate(chunks):
            await message.answer(text, reply_markup=markup if i == len(chunks) - 1 else None, parse_mode=None)

    async def start_menu(self, message):
        await message.answer(
            self.settings.venue.name,
            reply_markup=keyboard(
                [
                    [button(self.tr("Записаться", "Book appointment"), MenuCallback(action=MenuAction.BOOK))],
                    [
                        button(
                            self.tr("Мои записи", "My appointments"),
                            MenuCallback(action=MenuAction.APPOINTMENTS),
                        )
                    ],
                    [
                        button(self.tr("Специалисты", "Employees"), MenuCallback(action=MenuAction.STAFF)),
                        button(self.tr("О нас", "About"), MenuCallback(action=MenuAction.ABOUT)),
                    ],
                    [button(self.tr("Отзывы", "Reviews"), MenuCallback(action=MenuAction.REVIEWS))],
                ]
            ),
            parse_mode=None,
        )

    async def open_booking(self, message, actor):
        now = self.clock()
        flow = await self.db(self.store.create_flow, actor, message.chat.id, now)
        markup = keyboard(
            [
                [
                    button(
                        s.name + f" ({s.duration_minutes} min)",
                        self.payload(flow, BookingAction.SERVICE, key),
                    )
                ]
                for key, s in self.settings.services.items()
            ]
            + [[self.abort_button(flow)]]
        )
        sent = await message.answer(
            self.tr("Выберите услугу", "Choose a service"), reply_markup=markup, parse_mode=None
        )
        await self.db(self.store.bind_message, flow, sent.message_id, self.clock())

    async def employees(self, message):
        lines = [self.tr("Специалисты — /profile ID для портфолио", "Employees — /profile ID for portfolio")]
        for key, emp in self.settings.employees.items():
            lines.append(f"{emp.name} • /profile {key}")
        await self.chunks(message, lines)

    async def profile(self, message, key):
        employee = self.settings.employees.get(key)
        if employee is None:
            raise DomainError("invalid_employee")
        text = f"{employee.name}\n{employee.description}".strip()
        markup = (
            keyboard([[InlineKeyboardButton(text=p.label, url=p.url)] for p in employee.portfolio])
            if employee.portfolio
            else None
        )
        if employee.photo_file_id:
            try:
                await message.answer_photo(
                    employee.photo_file_id, caption=text, reply_markup=markup, parse_mode=None
                )
                return
            except TelegramAPIError:
                pass  # Invalid/not-available Telegram file_id; safe text fallback.
        await message.answer(text, reply_markup=markup, parse_mode=None)

    async def about(self, message):
        v = self.settings.venue
        await message.answer("\n\n".join(x for x in (v.name, v.description, v.address) if x), parse_mode=None)

    async def calendar_for(self, flow, now):
        today = local_today(now, self.settings.venue)
        last = today + timedelta(days=self.settings.venue.booking_horizon_days - 1)
        available = await self.db(
            self.store.available, flow.employee, flow.service, flow.owner, today, last, now
        )
        enabled = {day for day, slots in available.items() if slots}
        return InlineCalendar(
            locale=self.settings.venue.locale,
            week_start=self.settings.venue.week_start,
            min_date=today,
            max_date=last,
            scope=flow.scope,
            owner_id=flow.owner,
            is_selectable=lambda day: day in enabled,
        )

    async def calendar_screen(self, query, flow):
        now = self.clock()
        today = local_today(now, self.settings.venue)
        cal = await self.calendar_for(flow, now)
        await self.edit(query, self.tr("Выберите дату", "Choose a date"), cal.render(today.year, today.month))

    async def time_screen(self, query, flow, page=0):
        day = date.fromisoformat(flow.day)
        now = self.clock()
        slots = (await self.db(self.store.available, flow.employee, flow.service, flow.owner, day, day, now))[
            day
        ]
        if not slots:
            raise DomainError("unavailable_slot")
        pages = (len(slots) + self.PAGE_SIZE - 1) // self.PAGE_SIZE
        if not 0 <= page < pages:
            raise DomainError("stale_flow")
        displayed = slots[page * self.PAGE_SIZE : (page + 1) * self.PAGE_SIZE]
        buttons = [button(s.label, self.payload(flow, BookingAction.SLOT, s.start)) for s in displayed]
        rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
        paging = []
        if page > 0:
            paging.append(button("‹", self.payload(flow, BookingAction.PAGE, page - 1)))
        if page + 1 < pages:
            paging.append(button("›", self.payload(flow, BookingAction.PAGE, page + 1)))
        if paging:
            rows.append(paging)
        rows.append([self.abort_button(flow)])
        await self.edit(
            query,
            f"{self.tr('Выберите время', 'Choose a time')} • {day} ({self.settings.venue.timezone})",
            keyboard(rows),
        )

    async def confirm_screen(self, query, flow):
        service = self.settings.services[flow.service]
        employee = self.settings.employees[flow.employee]
        date_time = date_label(flow.slot, self.settings.venue.timezone)
        text = f"{self.tr('Подтвердите запись', 'Confirm appointment')}\n{employee.name} • {service.name}\n{date_time} • {service.duration_minutes} min ({self.settings.venue.timezone})"
        await self.edit(
            query,
            text,
            keyboard(
                [
                    [button(self.tr("Подтвердить", "Confirm"), self.payload(flow, BookingAction.CONFIRM))],
                    [self.abort_button(flow)],
                ]
            ),
        )

    async def notify(self, bot, row, action, *, actor=None):
        employee = self.settings.employees.get(row["employee_id"])
        if (
            not self.settings.venue.notify_staff
            or employee is None
            or employee.telegram_user_id is None
            or employee.telegram_user_id == row["client_id"]
            or employee.telegram_user_id == actor
        ):
            return
        text = f"{action}\n{appointment_line(row)}"
        try:
            await bot.send_message(employee.telegram_user_id, text, parse_mode=None)
        except TelegramAPIError:
            pass  # Notification is best-effort; do not roll back booking or print IDs/errors.

    async def my_appointments(self, message, actor):
        now = self.clock()
        rows = await self.db(self.store.client_appointments, actor, now)
        if not rows:
            await message.answer(self.tr("Нет записей. /book", "No appointments. /book"))
            return
        lines = []
        buttons = []
        labels = {
            "booked": self.tr("Записано", "Booked"),
            "completed": self.tr("Завершено", "Completed"),
            "cancelled": self.tr("Отменено", "Cancelled"),
            "no_show": self.tr("Неявка", "No-show"),
        }
        for row in rows:
            lines.append(appointment_line(row) + "\n" + labels[row["status"]])
            if (
                row["status"] == "booked"
                and row["start_utc"] > now
                and row["start_utc"] >= now + self.settings.venue.cancel_notice_minutes * 60
            ):
                buttons.append(
                    [
                        button(
                            f"{self.tr('Отменить', 'Cancel')} #{row['id']}",
                            ManageCallback(action=ManageAction.CANCEL, record_id=row["id"]),
                        )
                    ]
                )
            if row["status"] == "completed" and not row["review_status"]:
                buttons.append(
                    [
                        button(
                            f"{self.tr('Отзыв', 'Review')} #{row['id']}",
                            ManageCallback(action=ManageAction.REVIEW, record_id=row["id"]),
                        )
                    ]
                )
        lines.append(
            self.tr(
                "Для переноса: отмените доступную запись, затем /book. Если срок отмены прошёл, обратитесь в заведение.",
                "To reschedule, cancel an eligible appointment then /book. If the cancellation deadline passed, contact the venue.",
            )
        )
        await self.chunks(message, lines, keyboard(buttons) if buttons else None)

    async def staff_appointments(self, message, actor):
        now = self.clock()
        rows = await self.db(self.store.staff_appointments, actor, now)
        lines = [self.tr("Записи (до 20)", "Appointments (up to 20)")]
        buttons = []
        for row in rows:
            lines.append(appointment_line(row))
            if row["end_utc"] <= now:
                buttons.append(
                    [
                        button(
                            f"{self.tr('Завершить', 'Complete')} #{row['id']}",
                            ManageCallback(action=ManageAction.COMPLETE, record_id=row["id"]),
                        ),
                        button(
                            f"{self.tr('Неявка', 'No-show')} #{row['id']}",
                            ManageCallback(action=ManageAction.NO_SHOW, record_id=row["id"]),
                        ),
                    ]
                )
            elif row["start_utc"] > now:
                buttons.append(
                    [
                        button(
                            f"{self.tr('Отменить', 'Cancel')} #{row['id']}",
                            ManageCallback(action=ManageAction.CANCEL, record_id=row["id"]),
                        )
                    ]
                )
        lines.append(
            self.tr(
                "Выходной: /dayoff YYYY-MM-DD • Возврат: /workday YYYY-MM-DD. Администратор может добавить ID специалиста перед датой.",
                "Day off: /dayoff YYYY-MM-DD • restore: /workday YYYY-MM-DD. Admin can add employee ID before the date.",
            )
        )
        if self.settings.is_admin(actor):
            lines.append(self.tr("Модерация: /reviews_pending", "Moderation: /reviews_pending"))
        await self.chunks(message, lines, keyboard(buttons) if buttons else None)

    async def reviews(self, message, employee=None):
        rows = await self.db(self.store.public_reviews, employee)
        if not rows:
            await message.answer(self.tr("Пока нет опубликованных отзывов.", "No approved reviews yet."))
            return
        await self.chunks(
            message, [f"{'★' * row['rating']} • {row['employee_name']}\n{row['comment']}" for row in rows]
        )

    async def moderation(self, message, actor):
        rows = await self.db(self.store.pending_reviews, actor)
        if not rows:
            await message.answer(self.tr("Нет отзывов на модерации.", "No pending reviews."))
            return
        lines = []
        buttons = []
        for row in rows:
            lines.append(f"#{row['id']} • {'★' * row['rating']} • {row['employee_name']}\n{row['comment']}")
            buttons.append(
                [
                    button(
                        f"✓ #{row['id']}", ManageCallback(action=ManageAction.APPROVE, record_id=row["id"])
                    ),
                    button(
                        f"× #{row['id']}", ManageCallback(action=ManageAction.REJECT, record_id=row["id"])
                    ),
                ]
            )
        await self.chunks(message, lines, keyboard(buttons))

    async def menu(self, query, callback_data):
        if not private_callback(query) or callback_data.pack() != query.data:
            return
        actor = query.from_user.id
        message = query.message
        if callback_data.action is MenuAction.BOOK:
            await self.open_booking(message, actor)
        elif callback_data.action is MenuAction.APPOINTMENTS:
            await self.my_appointments(message, actor)
        elif callback_data.action is MenuAction.STAFF:
            await self.employees(message)
        elif callback_data.action is MenuAction.ABOUT:
            await self.about(message)
        elif callback_data.action is MenuAction.REVIEWS:
            await self.reviews(message)

    async def booking(self, query, cb):
        if not private_callback(query) or cb.pack() != query.data:
            return
        owner = query.from_user.id
        message = query.message
        now = self.clock()
        if cb.action is BookingAction.CONFIRM:
            if cb.value != "-":
                raise DomainError("bad_command")
            row, created = await self.db(
                self.store.confirm, cb.scope, owner, message.chat.id, message.message_id, now
            )
            title = (
                self.tr("Запись подтверждена", "Appointment confirmed")
                if row["status"] == "booked"
                else self.tr(
                    "Состояние записи изменилось. /appointments", "Appointment state changed. /appointments"
                )
            )
            await self.edit(query, title + "\n" + appointment_line(row), None)
            if created:
                await self.notify(query.bot, row, self.tr("Новая запись", "New appointment"))
            return
        flow = await self.db(self.store.flow, cb.scope, owner, message.chat.id, message.message_id, now)
        if cb.action is BookingAction.ABORT:
            if cb.value != "-":
                raise DomainError("bad_command")
            await self.db(self.store.abandon, flow, now)
            await self.edit(
                query, self.tr("Запись не создана. /book", "Appointment not created. /book"), None
            )
            return
        if cb.action is BookingAction.SERVICE and flow.stage == "service":
            next_flow = await self.db(self.store.advance, flow, "employee", now, service=cb.value)
            rows = [
                [button(e.name, self.payload(next_flow, BookingAction.EMPLOYEE, key))]
                for key, e in self.settings.employees.items()
                if cb.value in e.services
            ]
            rows.append([self.abort_button(next_flow)])
            await self.edit(
                query,
                self.tr("Выберите специалиста. Портфолио: /staff", "Choose an employee. Portfolios: /staff"),
                keyboard(rows),
            )
            return
        if cb.action is BookingAction.EMPLOYEE and flow.stage == "employee":
            next_flow = await self.db(self.store.advance, flow, "date", now, employee=cb.value)
            await self.calendar_screen(query, next_flow)
            return
        if (
            cb.action is BookingAction.PAGE
            and flow.stage == "time"
            and re.fullmatch(r"0|[1-9][0-9]{0,2}", cb.value)
        ):
            await self.time_screen(query, flow, int(cb.value))
            return
        if cb.action is BookingAction.SLOT and flow.stage == "time":
            next_flow = await self.db(self.store.advance, flow, "confirm", now, slot=parse_id(cb.value))
            await self.confirm_screen(query, next_flow)
            return
        raise DomainError("stale_flow")

    async def calendar_action(self, query, cb):
        if not private_callback(query) or cb.pack() != query.data:
            return
        owner = query.from_user.id
        message = query.message
        now = self.clock()
        flow = await self.db(self.store.flow, cb.scope, owner, message.chat.id, message.message_id, now)
        if flow.stage != "date":
            raise DomainError("stale_flow")
        cal = await self.calendar_for(flow, now)
        result = cal.resolve(query.data, actor_id=owner)
        if (
            result.outcome is CalendarOutcome.NAVIGATE
            and result.year is not None
            and result.month is not None
        ):
            await self.edit(
                query, self.tr("Выберите дату", "Choose a date"), cal.render(result.year, result.month)
            )
        elif result.outcome is CalendarOutcome.SELECT and result.selected is not None:
            next_flow = await self.db(self.store.advance, flow, "time", now, day=result.selected)
            await self.time_screen(query, next_flow)
        elif result.outcome is CalendarOutcome.UNAVAILABLE:
            raise DomainError("unavailable_slot")

    async def manage(self, query, cb):
        if not private_callback(query) or cb.pack() != query.data:
            return
        msg = query.message
        actor = query.from_user.id
        now = self.clock()
        if cb.action is ManageAction.CANCEL:
            row = await self.db(self.store.cancel, actor, cb.record_id, now)
            await msg.answer(
                self.tr("Запись отменена. Для новой записи: /book", "Appointment cancelled. To rebook: /book")
            )
            await self.notify(
                query.bot, row, self.tr("Запись отменена", "Appointment cancelled"), actor=actor
            )
        elif cb.action is ManageAction.COMPLETE:
            await self.db(self.store.complete, actor, cb.record_id, now)
            await msg.answer(self.tr("Запись завершена.", "Appointment completed."))
        elif cb.action is ManageAction.NO_SHOW:
            await self.db(self.store.no_show, actor, cb.record_id, now)
            await msg.answer(self.tr("Отмечена неявка.", "No-show recorded."))
        elif cb.action is ManageAction.REVIEW:
            rows = await self.db(self.store.client_appointments, actor, now)
            if not any(
                row["id"] == cb.record_id and row["status"] == "completed" and not row["review_status"]
                for row in rows
            ):
                raise DomainError("not_authorized_or_missing")
            await msg.answer(
                f"/review {cb.record_id} 5 {self.tr('Ваш отзыв', 'Your review')}", parse_mode=None
            )
        else:
            await self.db(self.store.moderate, actor, cb.record_id, cb.action is ManageAction.APPROVE, now)
            await msg.answer(self.tr("Решение сохранено.", "Decision saved."))

    def router(self):
        router = Router(name="appointment-manager")
        sequencer = OwnerSequencer()
        router.message.outer_middleware(sequencer)
        router.callback_query.outer_middleware(sequencer)

        @router.callback_query(MenuCallback.filter())
        async def menu_handler(query: CallbackQuery, callback_data: MenuCallback):
            await query.answer()
            try:
                await self.menu(query, callback_data)
            except DomainError as exc:
                if private_callback(query):
                    await self.safe_error(query.message, exc)

        @router.callback_query(BookingCallback.filter())
        async def book_callback(query: CallbackQuery, callback_data: BookingCallback):
            await query.answer()
            try:
                await self.booking(query, callback_data)
            except DomainError as exc:
                if private_callback(query):
                    await self.safe_error(query.message, exc)

        @router.callback_query(CalendarCallback.filter())
        async def calendar_handler(query: CallbackQuery, callback_data: CalendarCallback):
            await query.answer()
            try:
                await self.calendar_action(query, callback_data)
            except DomainError as exc:
                if private_callback(query):
                    await self.safe_error(query.message, exc)

        @router.callback_query(ManageCallback.filter())
        async def manage_handler(query: CallbackQuery, callback_data: ManageCallback):
            await query.answer()
            try:
                await self.manage(query, callback_data)
            except DomainError as exc:
                if private_callback(query):
                    await self.safe_error(query.message, exc)

        @router.callback_query(
            F.data.startswith("appt:")
            | F.data.startswith("mrcal:")
            | F.data.startswith("apact:")
            | F.data.startswith("apmenu:")
        )
        async def malformed(query: CallbackQuery):
            await query.answer()

        @router.message(Command("start", "help"))
        async def start(message: Message):
            if private_message(message):
                await self.start_menu(message)

        @router.message(Command("book"))
        async def book(message: Message):
            if private_message(message):
                await self.open_booking(message, message.from_user.id)

        @router.message(Command("appointments"))
        async def my(message: Message):
            if private_message(message):
                await self.my_appointments(message, message.from_user.id)

        @router.message(Command("staff"))
        async def staff_list(message: Message):
            if private_message(message):
                await self.employees(message)

        @router.message(Command("profile"))
        async def profile(message: Message, command: CommandObject):
            if private_message(message):
                try:
                    await self.profile(message, (command.args or "").strip())
                except DomainError as exc:
                    await self.safe_error(message, exc)

        @router.message(Command("about"))
        async def about(message: Message):
            if private_message(message):
                await self.about(message)

        @router.message(Command("reviews"))
        async def reviews(message: Message, command: CommandObject):
            if private_message(message):
                try:
                    await self.reviews(message, (command.args or "").strip() or None)
                except DomainError as exc:
                    await self.safe_error(message, exc)

        @router.message(Command("work", "admin"))
        async def work(message: Message, command: CommandObject):
            if not private_message(message):
                return
            try:
                if command.command == "admin" and not self.settings.is_admin(message.from_user.id):
                    raise DomainError("not_authorized")
                await self.staff_appointments(message, message.from_user.id)
            except DomainError as exc:
                await self.safe_error(message, exc)

        @router.message(Command("reviews_pending"))
        async def pending(message: Message):
            if private_message(message):
                try:
                    await self.moderation(message, message.from_user.id)
                except DomainError as exc:
                    await self.safe_error(message, exc)

        @router.message(Command("review"))
        async def review(message: Message, command: CommandObject):
            if not private_message(message):
                return
            try:
                args = (command.args or "").split(maxsplit=2)
                if len(args) < 2:
                    raise DomainError("bad_command")
                await self.db(
                    self.store.add_review,
                    message.from_user.id,
                    parse_id(args[0]),
                    parse_id(args[1]),
                    args[2] if len(args) == 3 else "",
                    self.clock(),
                )
                await message.answer(
                    self.tr("Отзыв отправлен на модерацию.", "Review submitted for moderation.")
                )
            except DomainError as exc:
                await self.safe_error(message, exc)

        @router.message(Command("dayoff", "workday"))
        async def dayoff(message: Message, command: CommandObject):
            if not private_message(message):
                return
            try:
                args = (command.args or "").split()
                actor = message.from_user.id
                if len(args) == 1:
                    employee = self.settings.employee_for(actor)
                    d = args[0]
                elif len(args) == 2 and self.settings.is_admin(actor):
                    employee, d = args
                else:
                    raise DomainError("bad_command")
                if employee is None or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d):
                    raise DomainError("bad_command")
                try:
                    day = date.fromisoformat(d)
                except ValueError as exc:
                    raise DomainError("bad_command") from exc
                await self.db(
                    self.store.set_day_off, actor, employee, day, command.command == "dayoff", self.clock()
                )
                await message.answer(self.tr("Расписание обновлено.", "Schedule updated."))
            except DomainError as exc:
                await self.safe_error(message, exc)

        @router.message(Command("cancel", "complete", "noshow", "approve_review", "reject_review"))
        async def action_command(message: Message, command: CommandObject):
            if not private_message(message):
                return
            try:
                record = parse_id((command.args or "").strip())
                actor = message.from_user.id
                now = self.clock()
                if command.command == "cancel":
                    row = await self.db(self.store.cancel, actor, record, now)
                    await message.answer(self.tr("Запись отменена. /book", "Appointment cancelled. /book"))
                    await self.notify(
                        message.bot, row, self.tr("Запись отменена", "Appointment cancelled"), actor=actor
                    )
                elif command.command == "complete":
                    await self.db(self.store.complete, actor, record, now)
                    await message.answer(self.tr("Запись завершена.", "Appointment completed."))
                elif command.command == "noshow":
                    await self.db(self.store.no_show, actor, record, now)
                    await message.answer(self.tr("Отмечена неявка.", "No-show recorded."))
                else:
                    await self.db(
                        self.store.moderate, actor, record, command.command == "approve_review", now
                    )
                    await message.answer(self.tr("Решение сохранено.", "Decision saved."))
            except DomainError as exc:
                await self.safe_error(message, exc)

        return router


class OwnerSequencer(BaseMiddleware):
    """Bounded lock stripes: one owner cannot overwrite its newer keyboard."""

    def __init__(self):
        # Locks are bounded rather than retaining arbitrary Telegram user IDs.
        self.locks = [asyncio.Lock() for _ in range(128)]

    async def __call__(self, handler, event, data):
        if not (private_message(event) or isinstance(event, CallbackQuery) and private_callback(event)):
            return await handler(event, data)
        async with self.locks[event.from_user.id % len(self.locks)]:
            return await handler(event, data)


def create_dispatcher(settings, store, *, clock=utc_now):
    dispatcher = Dispatcher(disable_fsm=True)
    dispatcher.include_router(AppointmentBot(settings, store, clock=clock).router())
    return dispatcher
