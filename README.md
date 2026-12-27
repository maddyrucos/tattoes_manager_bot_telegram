# Appointment Manager · aiogram 3

[Русский](#русский) · [English](#english) · [Legacy migration](docs/migration.md)

## Русский

Конфигурируемый Telegram-бот записи в заведение: тату-студия, барбершоп,
салон, кабинет консультаций и т.д. Не привязан к прежнему салону или конкретным
часам. Современный aiogram 3, реальная опубликованная библиотека
[`aiogram-calendar-buttons`](https://pypi.org/project/aiogram-calendar-buttons/0.1.0/),
SQLite и серверная авторизация. Без платежей, чужих токенов, WebApp или
автоматической миграции реальных записей; это функциональный MVP для одного
заведения/одного бота. README и OpenSpec описывают рабочие команды и ограничения.

### Возможности

- **Клиент:** выбрать услугу → специалиста → дату в календаре → время → подтвердить;
  свои записи и отмена/перенос через отмену + новую запись; профили, портфолио,
  адрес и информация о заведении; отзыв после реально завершённой записи.
- **Сотрудник:** свои предстоящие и подлежащие завершению записи, выходной в
  календарную дату, отмена своей записи, отметка завершения или неявки.
- **Администратор:** записи всех специалистов, управление выходными/отменой/
  завершением, очередь отзывов и явная модерация. Список работников, услуг,
  часов и портфолио управляется отдельным TOML и перезапуском, а не правками кода
  или небезопасным вводом нового Telegram администратора в чате.
- **Расписание:** продолжительность услуг, несколько окон работы по дням недели,
  шаг старта, индивидуальные исключения, выходные, лимит записей за день,
  горизонт записи, минимальное время до записи, cutoff для самостоятельной отмены.
- **Надёжность:** запись фиксируется единственной SQLite транзакцией с повторной
  проверкой пересечений и доступности; повтор подтверждения возвращает ту же
  запись, не создавая новые. Клиентский callback привязан к реальному пользователю,
  чату, сообщению, этапу, TTL и случайному scope. Права ролей по числовым TG ID.
- **Приватность:** не запрашиваем телефон/имя клиента, публичные отзывы без
  идентификаторов клиента; только минимальный Telegram ID для доступа к
  собственным записям. Персональные данные не выводятся в логи или bulk XLSX.

### Запуск (локально, Mac/Linux или VPS)

Python 3.11+, [uv](https://docs.astral.sh/uv/), доступ по HTTPS к Telegram **только
для фактического запуска**. Не запускайте production до проверки конфигурации и
миграции старых записей. Dummy config и тесты не требуют токена.

```bash
git clone https://github.com/maddyrucos/tattoes_manager_bot_telegram.git
cd tattoes_manager_bot_telegram
uv sync --locked
umask 077
mkdir -p .local/secrets
chmod 700 .local .local/secrets
# Не перезаписывайте уже настроенный config:
test -e .local/config.toml || cp config.example.toml .local/config.toml
chmod 600 .local/config.toml
```

Откройте `.local/config.toml` в редакторе и заполните ваши данные. Проверьте
конфиг **без подключения к Telegram**:

```bash
uv run --locked appointment-manager --config .local/config.toml check
uv run --locked appointment-manager --config .local/config.toml init-db
```

Инициализация создаёт только новый private SQLite в каталоге конфига либо
указанном пути. Она откажется работать с прежней/неизвестной БД и другой зоной.
Храните файл, WAL/SHM и бэкапы приватно. CLI ожидает приватный каталог 0700 и
формат БД 0600. Ни команда `check`, ни `init-db` не запускает polling.

Для запуска создайте **собственного** бота через официальный @BotFather и
поместите токен в `.local/secrets/bot-token` (по умолчанию). Чтобы секрет не
попал в историю shell, в локальном интерактивном терминале выполните:

```bash
umask 077
python3 -c 'import getpass; from pathlib import Path; p=Path(".local/secrets/bot-token"); assert not p.exists(), "Token file already exists"; t=getpass.getpass("BotFather token: "); f=p.open("x"); f.write(t); f.close(); p.chmod(0o600)'
```

Не передавайте токен в чат, Git, командные аргументы или чужие сервисы. После
готовности и только по вашему решению запустите:

```bash
uv run --locked appointment-manager --config .local/config.toml run
```

На VPS запускайте от отдельного непривилегированного пользователя в одном
процессе через ваш supervisor/systemd, с абсолютным `WorkingDirectory`,
`ExecStart=/path/to/.venv/bin/appointment-manager --config /private/config.toml run`,
`Restart=on-failure`, `UMask=0077`. Не публикуйте БД/конфиг через веб-сервер.
HTTP listener не нужен: бот использует polling. Сначала вручную проверьте
`check`, `init-db`, Telegram sandbox и операции. Не запускайте параллельно два
polling процесса одного токена. SQLite рассчитана на локальный диск одного
узла; горизонтальное масштабирование/сетевой filesystem требуют отдельной
архитектуры. Резервируйте SQLite штатным backup API/CLI, в том числе при WAL;
проверяйте восстановление. Не копируйте живой `.sqlite3` в одиночку при записи.

### Настройка заведения, услуг и специалистов

Все ключи в `config.example.toml` описывают generic пример. Стабильные
`services.<id>` и `employees.<id>` — короткие ASCII slug (до 16 символов),
они используются в БД, не меняйте их для существующих записей. Названия/описания
можно свободно менять; подтверждённые записи сохраняют прежние snapshots.

```toml
[venue]
name = "Example Studio"
description = "Описание вашего заведения"
address = "Ваш адрес"
timezone = "Europe/Berlin"  # фактическая IANA зона заведения, не время сервера
locale = "ru"               # или en
week_start = 0              # понедельник; 6 = воскресенье
slot_minutes = 30
booking_horizon_days = 60   # 1..90 календарных дат, включая сегодня
min_notice_minutes = 30
cancel_notice_minutes = 120
flow_ttl_minutes = 15
notify_staff = true
admin_ids = []              # реальные проверенные числовые Telegram user IDs

[database]
path = "appointments.sqlite3"
[bot]
token_file = "secrets/bot-token"

[services.haircut]
name = "Стрижка"
duration_minutes = 45
[services.consultation]
name = "Консультация"
duration_minutes = 30

[employees.example]
name = "Ваш специалист"
description = "Описание и опыт"
services = ["haircut", "consultation"]
daily_limit = 8
# telegram_user_id = 123456789 # проверенный реальный ID сотрудника
portfolio = [{label="Портфолио",url="https://example.com/portfolio"}]
# photo_file_id = "..." # approved Telegram photo file ID именно этого бота

[employees.example.weekly_hours]
mon = ["09:00-13:00", "14:00-18:00"]
tue = ["09:30-18:00"]
wed = ["09:00-17:00"]
thu = ["09:00-17:00"]
fri = ["09:00-16:00"]
sat = []
sun = []

[[employees.example.exceptions]]
date = "2027-01-15"
hours = []  # выходной; иначе окна заменяют weekday-расписание этого дня
```

Пути к БД и token_file относительны к конфигу, а не cwd. Все дни/окна отсутствующие
в weekly schedule считаются закрытыми. Рабочие окна не пересекаются; диапазон
`HH:MM-HH:MM`, конец может быть `24:00`, ночные перенесите в два дня. Шаг слотов
отсчитывается от начала окна, услуга должна целиком помещаться в окно. Длительность
услуги задаёт реальное время в минутах, не обязана равняться шагу старта. Один
специалист не может обслуживать несколько записей одновременно; `daily_limit`
ограничивает число booked/completed/no-show за дату (cancelled освобождает лимит).
Если вам нужны дополнительные места, создайте отдельные реально независимые
ресурсы/специалистов; групповая ёмкость и многоресурсные услуги пока вне MVP.

**Что значит прежняя «2 часа в сутки».** В исходной реализации было строго два
допустимых начала: `09:00` и `14:00`, без сохранения длительности, а не ровно
два работавших часа. В generic demo `session=120 min`, два окна `09:00-11:00`
и `14:00-16:00`, `daily_limit=2`: результат ровно два стартовых времени. Для
другого заведения замените длительность, окна и лимит; 120 минут — явное
демонстрационное предположение, а не извлечённая историческая длительность.

**Часовые зоны.** Неоднозначные/несуществующие локальные времена DST и интервалы
с изменением offset не предлагаются (без автоматического выбора fold). UTC
времена хранятся вместе с исходной датой/зоной. Зона фиксируется в метаданных
БД, изменение её требует отдельной согласованной миграции. Редактирование
расписания не двигает и не отменяет подтверждённые записи; прежде чем убрать
специалиста или сократить его часы, согласуйте ранее сделанные записи.

**Портфолио**: до пяти HTTPS-кнопок и опциональный Telegram `photo_file_id`,
который оператор получил для этого бота; никакого чтения произвольных файлов
или скачивания контента на сервер. Убедитесь в правах на фото. Если file ID
недоступен, показываются текст и ссылки. Для просмотра клиентом `/staff`,
`/profile employee_id`, либо кнопка меню. Фактические Telegram ID не выводятся
в публичные карточки; по желанию настройте staff ID в config для управления
своими записями и получения минимальных уведомлений после бронирования.

### Команды и доступ

Все команды обрабатываются только в личном чате с ботом. Клиент — реальный
`from_user.id`, не username. Работник из `[employees.*].telegram_user_id`,
администраторы из `venue.admin_ids`; отсутствие IDs означает отсутствие прав.
Случайный scope, owner/chat/message/TTL и повторная транзакционная проверка
защищают booking от старых и поддельных callback. При изменении этапа scope
заменяется. Если меню истекло или слот занят, используйте `/book` снова.

| Роль | Команда | Что делает |
|---|---|---|
| Клиент | `/start`, `/book` | Меню, выбор услуги → сотрудник → календарь → время → confirm |
| Клиент | `/staff`, `/profile employee_id`, `/about` | Сотрудники, профиль/портфолио, адрес |
| Клиент | `/appointments`, `/cancel ID` | Только свои записи; отмена до cutoff; перенос через отмену и новую запись |
| Клиент | `/review APPOINTMENT_ID 5 Текст`, `/reviews` | Один отзыв только после завершения; просмотр одобренных |
| Сотрудник | `/work` | Только назначенные активные/ожидающие завершения записи |
| Сотрудник/админ | `/complete ID`, `/noshow ID` | Только прошедшая активная запись; no-show не допускает отзыв |
| Сотрудник/админ | `/cancel ID` | Отмена будущей записи своего специалиста или всех у админа |
| Сотрудник/админ | `/dayoff YYYY-MM-DD`, `/workday YYYY-MM-DD` | Закрыть дату/снять такой выходной; ранее сделанные записи блокируют закрытие |
| Админ | `/admin`, `/dayoff employee_id YYYY-MM-DD` | Все записи и управление конкретным сотрудником |
| Админ | `/reviews_pending`, `/approve_review ID`, `/reject_review ID` | Модерация pending отзывов, не роли клиентов/сотрудников |

Клавиатура предлагает актуальные доступные дни, навигацию и страницы слотов.
После выбора даты снова проверяется доступность; поддельная дата/время или чужой
callback не создаёт запись. Допустимо несколько непересекающихся записей клиента
(в отличие от старого грубого ограничения одной записи). Для переноса используйте
отмену + новую запись: операция **не атомарный перенос**, поэтому сначала
проверьте новое время с заведением, если исходная запись важна. После истечения
срока отмены обратитесь в заведение. Сотрудник может отметить выполненную запись
только после `end_utc`, а не выставить отзыв/положительную оценку самостоятельно.
`no-show` и `cancelled` не имеют права на отзыв. Клиентский текст отзывов до 500
символов, рейтинг 1–5, один на appointment, администратор утверждает или
отклоняет. Публикуется только approved, обычным текстом без HTML parse mode.
Администратор обязан проверять комментарии с возможными персональными данными.

Уведомления сотруднику отправляются best-effort только если `notify_staff=true`
и назначен его проверенный ID (без номера телефона, имени или ID клиента),
после успешного бронирования/отмены. Они не откатывают запись при ошибке Telegram;
дежурный всегда может проверить `/work`. При отмене сотрудником/администратором в той же транзакции создаётся
долговечное уведомление клиенту (номер записи, дата/время и зона, без имён,
телефонов или содержания услуги). При запуске polling отдельный worker
доставляет и повторяет недоставленные уведомления с backoff до часа; задержки
Telegram соблюдаются. Если Telegram заблокирован клиентом, доставка невозможна
до восстановления доступа. Сбой между отправкой и записью ACK может дать
повтор сообщения (at-least-once); уникальная запись outbox и номер записи
позволяют распознать повтор. Отключение `notify_staff` не отключает клиентское
уведомление. Смерть worker останавливает polling для перезапуска supervisor.
Напоминания, платежи, публичный web/API, multi-tenant и авто-перенос пока не входят в MVP.

Старое меню бронирования не переиспользуется после изменения конфигурации
(проверяется fingerprint; необходимо начать /book заново). Для SQLite новой
версии 1 → 2 сделайте проверенный приватный бэкап, затем `init-db` или обычный
запуск: миграция добавляет outbox, сохраняет записи/отзывы и закрывает старые
незавершённые меню, которые не имели fingerprint. Это не миграция aiogram 2.
Перенос через отмену + запись, ограничения списка (12/20), защита от
массового бронирования одним клиентом и обезличенный эксплуатационный
мониторинг остаются отдельными задачами перед масштабированием.

### Миграция и данные

Если у вас есть старая база из aiogram 2, **не указывайте её в новом конфиге**.
[Руководство](docs/migration.md) и `scripts/legacy_audit.py` помогают оценить
legacy-копию только чтением и смэпить данные. Старые `users.name/number`,
небезопасный выгрузчик XLSX и старые admin/usernames не переносим как полномочия.
Новая схема требует согласованной сверки будущих записей. Исходные старые файлы
живут в истории Git, никакие реальные DB не изменялись. Бэкапы, срок хранения и
законность обработки Telegram user IDs — ответственность оператора заведения.

### Проверки

```bash
uv sync --locked
uv run --locked ruff check src tests scripts
uv run --locked pytest -q
uv build
```

Тесты используют синтетические записи и настоящий aiogram Dispatcher с fake
Telegram session, SQLite на временном диске и опубликованный пакет календаря с
хэшами PyPI, а не vendored копию. Проверяются пересечения/гонки, idempotency,
ownership/scope, настройки, DST, статусы, отзывы и модерация. Реальный бот,
реальные пользователи, уведомления и production migration не запускались.
Спецификация — [OpenSpec](openspec/specs/appointment-manager/spec.md); CI без токена.

Исходный репозиторий не содержит явной лицензии. Новая версия сохраняет это
состояние; владелец должен выбрать лицензию перед самостоятельным распространением.

## English

Configurable one-venue Telegram booking MVP for a tattoo studio, barbershop,
salon or similar business. It uses aiogram 3.34+, the **published**
`aiogram-calendar-buttons==0.1.0` from PyPI, SQLite transactions and
operator-owned TOML. No bundled calendar, no bot token, no autostart, no public
web endpoint. Clients select service → employee → calendar date → time →
confirmation; view/cancel own appointments, and submit one moderated review for
a completed appointment. Staff manage assigned bookings, completion/no-show and
day-off exceptions; administrator uses an explicit numeric allowlist to manage
all bookings and moderate reviews. Staff profiles expose operator-supplied
portfolio HTTPS buttons and optional bot-specific Telegram photo file ID.

```bash
uv sync --locked
umask 077
mkdir -p .local/secrets
chmod 700 .local .local/secrets
test -e .local/config.toml || cp config.example.toml .local/config.toml
chmod 600 .local/config.toml
uv run --locked appointment-manager --config .local/config.toml check
uv run --locked appointment-manager --config .local/config.toml init-db
# Only after entering your own token in a 0600 token file:
uv run --locked appointment-manager --config .local/config.toml run
```

Edit the generic TOML example to set venue name, description, address, RU/EN,
IANA zone, service duration, staff numeric identities and services, weekday
windows, explicit date overrides, daily cap, slot interval, horizon, notice and
cancel cutoff. The legacy code had two specific starts (09:00 and 14:00), not
an explicit duration; the sample uses two 120-minute windows with one 120-minute
service to reproduce that behavior. DST nonexistent/ambiguous times and
cross-offset durations are excluded. UTC booking intervals and display snapshots
are durable; changing zone needs a deliberate DB migration. Same employee and
same client overlapping appointments are rejected transactionally; duplicate
confirmation is idempotent. Explicit daily cap applies booked/completed/no-show.

The Telegram entrypoint uses typed callbacks, random scope, persisted owner,
chat/message ID, phase and expiration. All confirmation checks run again in
`BEGIN IMMEDIATE`; private-chat owner, staff and admin authorization are not
trusted from callback fields. `/book`, `/appointments`, `/cancel ID`, `/staff`,
`/profile employee_id`, `/about`, `/reviews`, `/review ID RATING [COMMENT]`,
`/work`, `/admin`, `/complete ID`, `/noshow ID`, `/dayoff DATE`, `/workday DATE`,
`/reviews_pending`, `/approve_review ID`, `/reject_review ID`; see Russian guide
above for role restrictions and config details. Staff management, portfolio and
base working hours are changed by the operator in config and restart; day-off
is dynamic. Rescheduling is cancel + rebook (not atomic), not an implicit change
of a booked slot. Staff notifications are best-effort, no raw personal content. Staff/admin
cancellations atomically enqueue a minimal mandatory client notice; the
polling process drains the durable SQLite outbox with fenced leases and retry
backoff. Delivery is at-least-once: a crash after a successful Telegram send
but before the DB ACK may duplicate a notice with the same appointment number.
Blocked/unreachable clients cannot be notified until access returns.
Configuration changes invalidate old booking menus and require /book again.
Back up schema v1 before running init-db or polling; v1→v2 migration preserves
appointments/reviews and invalidates unverifiable in-progress menus. Atomic
rescheduling, pagination, per-client booking-abuse quotas and privacy-safe
operational monitoring remain separate improvements.

Use a new private SQLite path rather than the old `Database/tattoes.db`;
[legacy migration](docs/migration.md) requires offline backup/audit and explicit
reconciliation, not unsafe automatic conversion. No old DB was touched. User
phone/name collection and raw bulk export were omitted. Real Telegram operation,
real credentials, production rollout and live migration remain unverified. Run
`uv run --locked pytest -q`, `uv run --locked ruff check src tests scripts` and
`uv build` for local checks. The upstream repo did not contain a license; no new
license rights are asserted by this implementation.
