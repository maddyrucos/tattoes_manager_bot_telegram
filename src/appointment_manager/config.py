from __future__ import annotations

import os
import re
import stat
import tomllib
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

KEY = re.compile(r"^[a-z][a-z0-9_-]{0,15}$")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ConfigError(ValueError):
    """Safe user-readable configuration error (never raw secrets)."""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)


def clean_text(value: str, *, maximum: int, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise ValueError("Invalid text length")
    if any(ord(c) < 32 and c != "\n" or ord(c) == 127 for c in value):
        raise ValueError("Control characters not allowed")
    return value.strip()


def parse_clock(value: str, *, end: bool = False) -> int:
    if end and value == "24:00":
        return 1440
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("Working time must be HH:MM; 24:00 allowed only as end")
    h, m = map(int, value.split(":"))
    return h * 60 + m


def windows(values: tuple[str, ...]) -> tuple[tuple[int, int], ...]:
    if len(values) > 12:
        raise ValueError("At most 12 working intervals per day")
    result = []
    for value in values:
        if not isinstance(value, str) or value.count("-") != 1:
            raise ValueError("Working intervals must be HH:MM-HH:MM")
        start, end = value.split("-")
        first, last = parse_clock(start), parse_clock(end, end=True)
        if first >= last:
            raise ValueError("Working interval must end after it starts on the same day")
        result.append((first, last))
    result.sort()
    if any(a[1] > b[0] for a, b in zip(result, result[1:])):
        raise ValueError("Working intervals may not overlap")
    return tuple(result)


class Venue(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=600)
    address: str = Field(default="", max_length=400)
    timezone: str = Field(max_length=100)
    locale: Literal["ru", "en"] = "ru"
    week_start: int = Field(default=0, ge=0, le=6, strict=True)
    slot_minutes: int = Field(default=30, ge=5, le=120, strict=True)
    booking_horizon_days: int = Field(default=60, ge=1, le=90, strict=True)
    min_notice_minutes: int = Field(default=30, ge=0, le=1440, strict=True)
    cancel_notice_minutes: int = Field(default=120, ge=0, le=10080, strict=True)
    flow_ttl_minutes: int = Field(default=15, ge=1, le=60, strict=True)
    notify_staff: bool = Field(default=True, strict=True)
    admin_ids: tuple[int, ...] = Field(default=(), max_length=20)

    @field_validator("name")
    @classmethod
    def name_text(cls, value):
        return clean_text(value, maximum=80)

    @field_validator("description", "address")
    @classmethod
    def info_text(cls, value):
        return clean_text(value, maximum=600, empty=True)

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Unknown IANA timezone") from exc
        if value in {"localtime", "posixrules"} or value.startswith(("posix/", "right/")):
            raise ValueError("Use a stable IANA timezone")
        return value

    @field_validator("admin_ids", mode="before")
    @classmethod
    def admins(cls, values):
        if (
            not isinstance(values, (tuple, list))
            or any(type(x) is not int or not 1 <= x <= 2**63 - 1 for x in values)
            or len(set(values)) != len(values)
        ):
            raise ValueError("Admin IDs must be unique positive numeric Telegram IDs")
        return values

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class Service(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    duration_minutes: int = Field(ge=5, le=720, strict=True)

    @field_validator("name", "description")
    @classmethod
    def labels(cls, value, info):
        return clean_text(value, maximum=400, empty=info.field_name == "description")


class PortfolioLink(StrictModel):
    label: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=10, max_length=1024)

    @field_validator("label")
    @classmethod
    def text(cls, value):
        return clean_text(value, maximum=64)

    @field_validator("url")
    @classmethod
    def https(cls, value):
        if any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
            raise ValueError("Invalid portfolio URL")
        target = urlsplit(value)
        if (
            target.scheme != "https"
            or not target.hostname
            or target.username is not None
            or target.password is not None
        ):
            raise ValueError("Portfolio URL must be HTTPS without credentials")
        return value


class ScheduleException(StrictModel):
    date: date
    hours: tuple[str, ...] = ()

    @field_validator("hours")
    @classmethod
    def validate_hours(cls, value):
        windows(value)
        return value


class Employee(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    telegram_user_id: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)
    services: tuple[str, ...] = Field(min_length=1, max_length=20)
    weekly_hours: dict[str, tuple[str, ...]]
    exceptions: tuple[ScheduleException, ...] = Field(default=(), max_length=366)
    daily_limit: int = Field(default=96, ge=1, le=96, strict=True)
    portfolio: tuple[PortfolioLink, ...] = Field(default=(), max_length=5)
    photo_file_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{10,512}$")

    @field_validator("name", "description")
    @classmethod
    def labels(cls, value, info):
        return clean_text(value, maximum=500, empty=info.field_name == "description")

    @model_validator(mode="after")
    def schedule(self):
        if set(self.weekly_hours) - set(WEEKDAYS):
            raise ValueError("Weekday keys must be mon..sun")
        for value in self.weekly_hours.values():
            windows(value)
        if len(set(self.services)) != len(self.services) or len({e.date for e in self.exceptions}) != len(
            self.exceptions
        ):
            raise ValueError("Duplicate service or date override")
        return self

    def hours_on(self, day: date) -> tuple[tuple[int, int], ...]:
        for value in self.exceptions:
            if value.date == day:
                return windows(value.hours)
        return windows(self.weekly_hours.get(WEEKDAYS[day.weekday()], ()))


class DatabaseSettings(StrictModel):
    path: Path


class BotSettings(StrictModel):
    token_file: Path


class Settings(StrictModel):
    venue: Venue
    database: DatabaseSettings
    bot: BotSettings
    services: dict[str, Service] = Field(min_length=1, max_length=20)
    employees: dict[str, Employee] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def references(self):
        if any(not KEY.fullmatch(key) for key in (*self.services, *self.employees)):
            raise ValueError("Service and employee IDs must be short ASCII slugs")
        seen = set()
        for employee in self.employees.values():
            if not set(employee.services) <= set(self.services):
                raise ValueError("Employee refers to unknown service")
            if employee.telegram_user_id is not None:
                if employee.telegram_user_id in seen:
                    raise ValueError("Staff Telegram IDs must be unique")
                seen.add(employee.telegram_user_id)
        return self

    def is_admin(self, actor: int) -> bool:
        return type(actor) is int and actor in self.venue.admin_ids

    def employee_for(self, actor: int) -> str | None:
        return next(
            (key for key, e in self.employees.items() if type(actor) is int and e.telegram_user_id == actor),
            None,
        )

    def manages(self, actor: int, employee: str) -> bool:
        return self.is_admin(actor) or self.employee_for(actor) == employee


def load_settings(path: Path) -> Settings:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        settings = Settings.model_validate(raw)
        db = settings.database.model_copy(update={"path": path.parent / settings.database.path})
        bot = settings.bot.model_copy(update={"token_file": path.parent / settings.bot.token_file})
        return settings.model_copy(update={"database": db, "bot": bot})
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError(
            "Invalid configuration: check required fields, schedules, roles and references"
        ) from exc


def read_token(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as file:
            st = os.fstat(file.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ConfigError("Bot token file must be owned by operator and private (0600)")
            token = file.read(257).strip()
    except OSError as exc:
        raise ConfigError("Could not read private token file") from exc
    if not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,128}", token):
        raise ConfigError("Invalid bot token file")
    return token
