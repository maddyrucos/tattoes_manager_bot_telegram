"""Venue-local working hours, unambiguous UTC slots, no DST guesswork."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .config import Employee, Service, Venue


@dataclass(frozen=True, slots=True)
class Slot:
    start: int  # UTC epoch seconds
    end: int
    local_date: date
    label: str


def utc_now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def local_today(now: int, venue: Venue) -> date:
    return datetime.fromtimestamp(now, timezone.utc).astimezone(venue.tz).date()


def local_instant(naive: datetime, venue: Venue) -> int | None:
    # Reject nonexistent or ambiguous wall times. Both folds yield the same
    # instant for ordinary times; DST overlaps yield two; gaps yield none.
    candidates = set()
    for fold in (0, 1):
        aware = naive.replace(tzinfo=venue.tz, fold=fold)
        back = aware.astimezone(timezone.utc).astimezone(venue.tz).replace(tzinfo=None)
        if back == naive:
            candidates.add(int(aware.timestamp()))
    return next(iter(candidates)) if len(candidates) == 1 else None


def date_in_horizon(day: date, now: int, venue: Venue) -> bool:
    today = local_today(now, venue)
    return today <= day <= today + timedelta(days=venue.booking_horizon_days - 1)


def candidates(day: date, employee: Employee, service: Service, venue: Venue, now: int):
    if not date_in_horizon(day, now, venue):
        return []
    result = []
    midnight = datetime.combine(day, time.min)
    for first, last in employee.hours_on(day):
        for minute in range(first, last - service.duration_minutes + 1, venue.slot_minutes):
            local_start = midnight + timedelta(minutes=minute)
            local_end = local_start + timedelta(minutes=service.duration_minutes)
            start, end = local_instant(local_start, venue), local_instant(local_end, venue)
            if start is None or end is None or end - start != service.duration_minutes * 60:
                continue  # DST gap, overlap or offset-crossing duration; never guess.
            if start < now + venue.min_notice_minutes * 60 or start <= now:
                continue
            result.append(Slot(start, end, day, local_start.strftime("%H:%M")))
    return result


def overlaps(slot: Slot, intervals: list[tuple[int, int]]) -> bool:
    return any(slot.start < end and slot.end > start for start, end in intervals)
