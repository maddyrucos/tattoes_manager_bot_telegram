from datetime import datetime, timezone

import pytest

from appointment_manager.config import Settings
from appointment_manager.store import Store

NOW = int(datetime(2026, 1, 5, 7, 0, tzinfo=timezone.utc).timestamp())


def settings_for(tmp_path, *, venue=None, employees=None, services=None):
    root = tmp_path / "private"
    root.mkdir(mode=0o700, exist_ok=True)
    return Settings.model_validate(
        {
            "venue": {
                "name": "Synthetic Studio",
                "timezone": "Europe/Berlin",
                "locale": "en",
                "admin_ids": [999],
                "min_notice_minutes": 0,
                "cancel_notice_minutes": 0,
                "booking_horizon_days": 60,
                **(venue or {}),
            },
            "database": {"path": root / "appointments.sqlite3"},
            "bot": {"token_file": root / "token"},
            "services": services
            or {
                "session": {"name": "Synthetic session", "duration_minutes": 120},
                "quick": {"name": "Quick service", "duration_minutes": 30},
            },
            "employees": employees
            or {
                "artist": {
                    "name": "Synthetic artist",
                    "telegram_user_id": 222,
                    "services": ["session", "quick"],
                    "daily_limit": 2,
                    "weekly_hours": {
                        day: ["09:00-11:00", "14:00-16:00"]
                        for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
                    },
                },
                "other": {
                    "name": "Other synthetic artist",
                    "telegram_user_id": 333,
                    "services": ["session"],
                    "weekly_hours": {"tue": ["09:00-11:00"]},
                },
            },
        }
    )


@pytest.fixture
def settings(tmp_path):
    return settings_for(tmp_path)


@pytest.fixture
def store(settings):
    store = Store(settings.database.path, settings)
    store.initialize()
    return store
