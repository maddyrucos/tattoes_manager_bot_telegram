# Migrate from the old aiogram 2 bot / Переход со старого бота

The old source used `Database/tattoes.db`, `users(user_id, username, name,
number)`, `workers(user_id, username, name, photos, description, admin)`
and `sessions(id, worker, client, date, time)`. It booked precisely two starts,
09:00 and 14:00, with no explicit service duration or timezone, and represented
a worker's day off as a synthetic session with `client='Выходной'`.
The old code did not atomically prevent overlapping/duplicate bookings, did not
reliably validate ownership on cancellation, and did not store completion status.
Consequently **there is no automatic conversion or silent reinterpretation of
legacy reservations**. Existing data may contain duplicates, orphaned usernames,
conflicting slots, past sessions, and sensitive client phone/name fields.

## Safe offline migration checklist

1. Stop **your old bot** during an explicitly scheduled migration; this project
   does not stop or start it. Make a separate private, verified SQLite backup
   with the SQLite backup tool while writers are stopped. Keep original DB and
   backup untouched. Do not copy them into Git or chat.
2. On the private copy run `python scripts/legacy_audit.py /path/to/legacy-copy.db`.
   It opens mode=ro/query_only, reports aggregate counts only, never prints
   names/phone/TG IDs or writes migrated rows. Resolve reported ambiguities;
   a zero count does not prove the old data is safe or complete.
3. Choose the real IANA venue timezone and service lengths with the venue owner.
   Configure stable employee keys, verified numeric staff/admin Telegram IDs,
   names and authorized portfolio links/file IDs. Do not trust historical
   username lookup or legacy `admin` booleans as current authorization.
   Map `workers.user_id` only after verifying ownership/account succession.
4. Review the old active reservations offline with authorized staff. Assign
   actual employee/service and correct local start/end; reconcile duplicates,
   calendar conflicts and DST ambiguity. Confirm old `Выходной` entries with
   the employee; don't infer a whole-day closure solely from an old row if
   real appointments also exist. Don't infer completed/no-show/cancelled status
   from past dates; reviews require actual completed booking.
5. Create **a different new private path** and run `uv run --locked
   appointment-manager --config .local/config.toml init-db`. The initializer
   refuses unknown/legacy schema and timezone changes. It never writes to the
   old DB as part of conversion. Configure known dates/availability overrides.
6. Reconcile future appointments with the venue/customer through explicitly
   authorized contact and rebook in the new bot (or implement a separately
   reviewed offline importer that goes through the transaction and proves
   the confirmed mappings). There is deliberately no unaudited SQL bulk import
   path, impersonation of customer IDs or blanket external outreach. The current
   MVP does not automate migration of active production reservations; do not
   switch the production bot until reconciliation is complete. Keep old records
   read-only for necessary retention, do not assign review rights automatically.
7. Client phone/name collection and plaintext bulk XLSX export from the previous
   bot are not carried forward. The new bot uses numeric Telegram IDs only for
   identity and authorization; public reviews have no client identity fields.
   Dispose of legacy PII only under the venue's own authorized retention policy.

## Русский

Старая БД содержала пользователей с телефоном/именем, работников с username и
записи с двумя строковыми временами (09:00/14:00), без длительности, timezone,
статуса завершения и надёжной защиты от пересечения/чужих отмен. Новая схема
не совместима с `Database/tattoes.db`; автоматического переноса нет и это
намеренное решение, чтобы не потерять реальные записи и не выдать чужие права.

1. Остановите старый бот на согласованное окно миграции. Сделайте отдельную
   SQLite-копию и храните исходник/бэкап приватно. Код нового бота не делает этого за вас.
2. Выполните `python scripts/legacy_audit.py /private/path/legacy-copy.db` на
   копии. Скрипт только читает и выводит агрегатные счётчики, включая дубли,
   неизвестных работников/клиентов, выходные и неожиданные даты/время.
3. Подтвердите с владельцем реальную зону IANA и длительности услуг, настройте
   стабильные ключи сотрудников, проверенные числовые Telegram ID и расписание;
   старые usernames и `admin` не дают права автоматически. Не переносите
   номера телефонов/имена клиентов, если они не нужны.
4. Согласуйте оставшиеся будущие записи вручную, исправьте дубль/конфликты,
   перенесите подтверждённые исключения. Создайте **новую** БД (`init-db` в
   отдельном приватном каталоге) и заново оформите согласованные записи по
   подтверждённому сценарию; массовый импорт требует отдельной проверки
   соответствия и транзакционного импорта. Не переключайте production, пока
   не завершена сверка. Не размечайте прошедшие записи автоматически как
   выполненные: для отзывов нужна достоверная история статуса.
5. Старые данные не удаляются, хранятся read-only согласно политике владельца.
   Не рассылайте уведомления старым клиентам без соответствующего разрешения.

Нет обязательного автоматического переноса старых реальных записей; это
оговорённый pre-production шаг. Любая будущая автоматическая миграция должна
иметь dry-run, mapping approved by operator, rollback/backup and tests.
