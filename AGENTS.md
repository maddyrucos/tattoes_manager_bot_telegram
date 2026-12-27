# Appointment Manager development rules

OpenSpec defines current behavior. Any change to authorization, booking/timezone,
configuration, callback payloads, scheduling, reviews or deployment must update
requirements and tests. Never use raw interpolated SQL or Telegram usernames for
authorization. Preserve synchronous transactional conflict rechecking and idempotent
confirm. Do not vendor the calendar: use the released PyPI dependency and lock.
Test without Telegram tokens or networked polling; no real user data in fixtures.
Configuration/SQLite backups/secret files stay in private ignored storage. Never
migrate legacy DBs in-place or import ambiguous records without explicit review.
