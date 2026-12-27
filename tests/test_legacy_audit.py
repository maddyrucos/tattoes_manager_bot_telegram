import json
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_legacy_audit_counts_and_does_not_modify(tmp_path):
    path = tmp_path / "legacy-copy.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE users(user_id,username,name,number);
        CREATE TABLE workers(user_id,username,name,photos,description,admin);
        CREATE TABLE sessions(id,worker,client,date,time);
        INSERT INTO users VALUES (42,'syntheticprivate','Synthetic name','Synthetic phone');
        INSERT INTO workers VALUES (43,'employee','Synthetic employee','','',0);
        INSERT INTO sessions VALUES (1,'employee','42','2026-01-06','9:00');
        INSERT INTO sessions VALUES (2,'employee','42','2026-01-06','09:00');
        """)
    before = path.read_bytes()
    script = Path(__file__).resolve().parents[1] / "scripts" / "legacy_audit.py"
    result = subprocess.run(
        [sys.executable, str(script), str(path)], check=True, capture_output=True, text=True
    )
    counts = json.loads(result.stdout)
    assert counts["duplicate_slot_groups"] == 1
    assert counts["orphan_client_rows"] == 0
    assert counts["unexpected_dates_or_times"] == 0
    assert "syntheticprivate" not in result.stdout
    assert path.read_bytes() == before
