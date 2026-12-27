# Configurable appointment manager

## Requirement: Independent venue configuration
A single bot SHALL represent a configurable venue, with name, description,
address, locale (RU/EN), IANA timezone, calendar week start, slot increment,
booking horizon, minimum notice and client cancellation cutoff from validated
TOML. Staff and services SHALL have stable independent IDs, labels, durations,
accepted services, validated weekly local-time windows, per-date overrides,
optional approved HTTPS portfolio links and Telegram photo file ID, and
configurable daily appointment limit. Empty date windows close a day. Missing
or invalid config SHALL fail before polling. Staff/admin authorization SHALL use
explicit numeric Telegram user IDs, not usernames or old database admin fields.
No collection of phone/name fields; private Telegram user ID is used only for
client ownership, workflow and administrative authorization.

### Scenario: Different venue/service
- **WHEN** an operator sets a different venue, durations, staff and schedule
- **THEN** the bot SHALL display that information and calculate slots without code changes.

## Requirement: Correct, bounded scheduling
Candidate starts SHALL be generated within configured local windows on the
venue timezone, anchored to interval start, allowing only service durations
that wholly fit. Date horizon SHALL be bounded (1..90 days), no past starts or
starts inside minimum notice, and nonexistent/ambiguous DST times or durations
crossing an offset transition SHALL NOT be offered. Persist UTC integer
start/end with venue timezone and local date snapshots. One employee SHALL
only have one concurrent booked appointment; different durations and overlapping
client commitments SHALL be checked; daily capacity SHALL count booked/completed/
no-show, but cancelled frees capacity. Day-off changes SHALL be restricted to
assigned staff/admin and MUST NOT silently hide existing booked appointments.
Date windows overrides cannot alter already-confirmed booking records.

### Scenario: Overlap and concurrent booking
- **WHEN** two callbacks attempt to reserve the same overlapping employee slot
- **THEN** SQLite BEGIN IMMEDIATE SHALL revalidate config, availability, capacity,
  client overlap, ownership and current time in one transaction; only one wins.

### Scenario: DST and local exceptions
- **WHEN** a local working window includes a DST gap/overlap or explicit day closure
- **THEN** ambiguous/nonexistent/cross-offset slots SHALL be unavailable;
  configured exceptions replace normal weekday windows.

## Requirement: Durable scope-bound booking using external calendar library
The app SHALL consume real released `aiogram-calendar-buttons==0.1.0` from
PyPI, retain hash-locked dependency, render and resolve date selection through
that package. All custom callback payloads SHALL be typed, namespaced, canonical,
and <=64 UTF-8 bytes. Booking scope MUST be randomly generated and stored server-side
with actual private-chat owner, chat/message IDs, stage and expiration. Advance
SHALL rotate scope and validate current phase; calendar owner comes from stored
flow, not untrusted payload. Old/foreign/group/malformed callbacks SHALL not mutate
appointments. Expired and superseded scope, missing message binding, invalid
service/employee or stale slots SHALL fail closed. Confirm is idempotent on same
scope/owner/chat/message; duplicate callbacks SHALL NOT create duplicate booking or
additional staff notification. Telegram callback spinner is answered once; no real
Telegram calls in unit tests. Availability snapshots may change before confirmation.

## Requirement: Client, staff, admin and review lifecycle
A client SHALL see own appointments, cancel own future booked appointments only
outside configured cutoff, and reschedule by explicit cancel + rebook (not an atomic
reschedule). Staff SHALL see assigned appointments and manage only assigned employee;
admins can manage all. Only authorized staff/admin may complete/no-show an elapsed
booked appointment. Cancelled or no-show bookings SHALL NOT allow reviews. Review
requires actual owner and completed booking; rating 1..5, bounded comment, exactly
one per booking. Admin-only moderation SHALL transition pending -> approved/rejected;
only approved reviews are public and have no client IDs/names. Display user text
as plain text, not unescaped HTML. Optional staff notifications SHALL be minimal,
only to explicitly configured employees after successful booking/cancellation;
Telegram delivery is best-effort, no client PII in notice, no duplicates on retry.

### Scenario: Unauthorized action or review
- **WHEN** another client attempts cancellation, review before completion, or an
  unassigned worker tries completion/moderation
- **THEN** no mutation SHALL occur; review remains private until admin approval.

## Requirement: Secure runtime and legacy data protection
No network service, real Bot or DB SHALL be created at import. Operator explicitly
runs CLI with owner-only private config/token file and SQLite directory; token not
logged. `check` only validates config. SQLite queries SHALL use parameters; schema
version and venue timezone protected; unknown/legacy DB path SHALL fail closed.
Queries and configs bounded, no raw PII/error payload logs or plaintext bulk user
export. Legacy files remain in version history; provide offline audit and manual
migration instructions, no live database in-place migration or implicit outreach.
CI SHALL execute safe tests and lint/package check without real Telegram credentials.


## Requirement: Review blocker regressions

Client history SHALL render every appointment lifecycle status, including
cancelled/no-show. All private-chat commands and callbacks for one owner SHALL
be sequenced through the completion of their keyboard/network edits, so a
delayed navigation cannot overwrite a newer stage. Booking flows SHALL store a
canonical configuration fingerprint (venue/services/staff), validated during
each state transition and final confirmation; outdated configuration cannot
silently change the appointment consent. CLI runtime SHALL refresh current time
after acquiring a SQLite write lock before checking expirations/notice cutoffs.

Staff/admin cancellation of someone else's appointment SHALL atomically enqueue
exactly one minimal client notice, regardless of optional staff-notify setting.
A polling worker SHALL claim due notices with expiring fenced leases, send them
with bounded timeouts and retry Telegram errors/backoff across process restarts.
Acknowledged notices SHALL NOT be re-sent; a crash before ACK MAY cause an
at-least-once duplicate, never a duplicate appointment or outbox row. Client
notices SHALL contain only appointment number, date/time and timezone; no client
name, service or employee details. Unexpected worker exit SHALL stop polling so
a supervisor can restart it. New SQLite schema v2 SHALL migrate recognized
v1 data transactionally, preserve confirmed appointments/reviews and discard
old unverifiable booking menus (backup before upgrade). Legacy aiogram 2
databases remain unsupported by this automatic schema upgrade.
