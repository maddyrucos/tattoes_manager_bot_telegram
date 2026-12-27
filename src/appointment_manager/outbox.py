"""Durable, at-least-once delivery of client-facing cancellation notices."""

from __future__ import annotations

import asyncio
import sqlite3

from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from .bot import date_label
from .scheduling import utc_now


class CancellationWorker:
    def __init__(self, settings, store, *, clock=utc_now):
        self.settings = settings
        self.store = store
        self.clock = clock

    async def deliver_one(self, bot):
        notice = await asyncio.to_thread(self.store.claim_cancellation, self.clock())
        if notice is None:
            return False
        appointment = notice["appointment_id"]
        date = date_label(notice["start_utc"], notice["timezone"])
        text = (
            f"Запись #{appointment} на {date} ({notice['timezone']}) отменена заведением. /appointments"
            if self.settings.venue.locale == "ru"
            else f"Appointment #{appointment} for {date} ({notice['timezone']}) was cancelled by the venue. /appointments"
        )
        retry_after = None
        try:
            # The request deadline fits inside the 90-second DB claim lease.
            await asyncio.wait_for(
                bot.send_message(notice["client_id"], text, parse_mode=None, request_timeout=30),
                timeout=35,
            )
        except (TelegramAPIError, TimeoutError) as exc:
            retry_after = min(3600, 5 * 2 ** min(notice["attempts"] - 1, 10))
            if isinstance(exc, TelegramRetryAfter):
                retry_after = max(retry_after, exc.retry_after)
        # A crash/cancellation between the Telegram send and ACK can duplicate
        # delivery. A stable appointment number lets the client recognize it.
        await asyncio.to_thread(
            self.store.finish_cancellation,
            appointment,
            notice["lease_token"],
            self.clock(),
            retry_after=retry_after,
        )
        return True

    async def run(self, bot):
        while True:
            try:
                work = await self.deliver_one(bot)
            except sqlite3.Error:
                # DB unavailable; claim lease guarantees later recovery.
                work = False
            if not work:
                await asyncio.sleep(2)
