from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from aiogram import Bot

from .bot import create_dispatcher
from .config import ConfigError, load_settings, read_token
from .store import DomainError, Store


async def run_bot(settings, store):
    bot = Bot(read_token(settings.bot.token_file))
    dispatcher = create_dispatcher(settings, store)
    try:
        await dispatcher.start_polling(
            bot, allowed_updates=dispatcher.resolve_used_update_types(), tasks_concurrency_limit=16
        )
    finally:
        await bot.session.close()


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Venue appointment manager")
    parser.add_argument(
        "--config", type=Path, default=Path(os.environ.get("APPOINTMENT_CONFIG", ".local/config.toml"))
    )
    parser.add_argument("command", choices=["check", "init-db", "run"])
    args = parser.parse_args(argv)
    # Never emit third-party raw Telegram update payloads, URLs, credentials or PII.
    logging.disable(logging.CRITICAL)
    try:
        settings = load_settings(args.config)
        if args.command == "check":
            print(
                f"Configuration valid: {len(settings.employees)} employees, {len(settings.services)} services, IANA timezone {settings.venue.timezone}"
            )
            return 0
        if args.command == "run":
            read_token(settings.bot.token_file)
        store = Store(settings.database.path, settings)
        store.initialize()
        if args.command == "init-db":
            print("Private database initialized; no polling started.")
        else:
            asyncio.run(run_bot(settings, store))
        return 0
    except (ConfigError, DomainError) as exc:
        print(f"Operation refused: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(
            f"Operation failed ({type(exc).__name__}); check configuration, DB and service status.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
