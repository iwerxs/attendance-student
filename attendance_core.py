#!/usr/bin/env python3
"""
Core attendance logic - CSV handling, matching, tap-in/tap-out rules.
No hardware dependency, so this can be unit tested and reused.
"""

import csv
import os
import sys
from datetime import datetime, timedelta
from threading import Lock

# Data lives separately from the code (FHS: /var/lib is for variable
# state data a program modifies while running). Override with the
# ATTENDANCE_DATA_DIR environment variable if you deploy elsewhere.
DATA_DIR = os.environ.get("ATTENDANCE_DATA_DIR", "/var/lib/attendance_system")
PERSONNEL_FILE = os.path.join(DATA_DIR, "personnel.csv")
ATTENDANCE_FILE = os.path.join(DATA_DIR, "attendance.csv")

ATTENDANCE_HEADERS = [
    "LogID", "Timestamp", "CardID", "StudentID", "FullName",
    "Status", "Action", "Clock-In", "Clock-Out",
]

LESSON_MINUTES = 60          # minimum minutes between tap-in and tap-out
DATE_FMT = "%y-%m-%d"        # YY-MM-DD
TIME_FMT = "%H:%M"           # 24 hour clock

AUTO_CLOCKOUT_LABEL = "AUTO CLOCKED OUT"   # written into Clock-Out instead
                                            # of a time, by the 20:30 sweep
                                            # (or the cross-midnight guard
                                            # below) for anyone who never
                                            # tapped out.

file_lock = Lock()


# --------------------------------------------------------------------------
# CSV helpers
# --------------------------------------------------------------------------
def load_personnel(path=PERSONNEL_FILE):
    """Return dict keyed by upper-case CardID -> personnel row (dict)."""
    if not os.path.exists(path):
        print(f"ERROR: '{path}' not found.")
        sys.exit(1)

    personnel = {}
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            card_id = row["CardID"].strip().upper()
            personnel[card_id] = row
    return personnel


def ensure_attendance_file(path=ATTENDANCE_FILE):
    if not os.path.exists(path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=ATTENDANCE_HEADERS)
            writer.writeheader()


def read_attendance(path=ATTENDANCE_FILE):
    ensure_attendance_file(path)
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_attendance(rows, path=ATTENDANCE_FILE):
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=ATTENDANCE_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp_path, path)  # atomic on same filesystem


def next_log_id(rows):
    if not rows:
        return 1
    return max(int(r["LogID"]) for r in rows) + 1


def find_open_session(rows, card_id):
    """Most recent row for this card with Clock-In set but Clock-Out empty."""
    open_rows = [
        r for r in rows
        if r["CardID"].strip().upper() == card_id
        and r["Clock-In"] and not r["Clock-Out"]
    ]
    if not open_rows:
        return None
    open_rows.sort(key=lambda r: (r["Timestamp"], r["Clock-In"]))
    return open_rows[-1]


# --------------------------------------------------------------------------
# Core tap logic
# --------------------------------------------------------------------------
def process_tap(card_id, personnel_path=PERSONNEL_FILE,
                 attendance_path=ATTENDANCE_FILE, now=None):
    """
    Process a single card tap.

    Returns a tuple (status, message) where status is one of:
        "unregistered", "clocked_in", "blocked", "clocked_out"
    """
    card_id = card_id.strip().upper()
    personnel = load_personnel(personnel_path)
    now = now or datetime.now()

    if card_id not in personnel:
        msg = f"UNREGISTERED ID CARD ({card_id})"
        print(f"[{now.strftime(TIME_FMT)}] {msg}")
        return "unregistered", msg

    person = personnel[card_id]
    full_name = f"{person['FirstName']} {person['LastName']}"
    status = person["Status"]
    student_id = person["StudentID"]

    today_str = now.strftime(DATE_FMT)
    time_str = now.strftime(TIME_FMT)

    with file_lock:
        rows = read_attendance(attendance_path)
        open_session = find_open_session(rows, card_id)

        # Guard against a stale open session from a PREVIOUS day (e.g. the
        # 20:30 closing-time sweep didn't run - machine was off, holiday,
        # etc.). Never let it be mistaken for today's tap-out: close it out
        # as an auto clock-out first, then treat this tap as a fresh
        # tap-in for today. This is what guarantees every new day starts
        # with a clean new row.
        if open_session is not None and open_session["Timestamp"] != today_str:
            for r in rows:
                if r["LogID"] == open_session["LogID"]:
                    r["Clock-Out"] = AUTO_CLOCKOUT_LABEL
                    r["Action"] = "Auto-Clocked-Out"
                    break
            open_session = None

        # ---------------- TAP-IN ----------------
        if open_session is None:
            new_row = {
                "LogID": str(next_log_id(rows)),
                "Timestamp": today_str,
                "CardID": card_id,
                "StudentID": student_id,
                "FullName": full_name,
                "Status": status,
                "Action": "Clock-In",
                "Clock-In": time_str,
                "Clock-Out": "",
            }
            rows.append(new_row)
            write_attendance(rows, attendance_path)
            msg = f"{full_name}: Clocked-In"
            print(f"[{time_str}] {msg}")
            return "clocked_in", msg

        # ---------------- TAP-OUT ATTEMPT ----------------
        clock_in_dt = datetime.strptime(
            f"{open_session['Timestamp']} {open_session['Clock-In']}",
            f"{DATE_FMT} {TIME_FMT}",
        )
        elapsed = now - clock_in_dt

        if elapsed < timedelta(minutes=LESSON_MINUTES):
            remaining = timedelta(minutes=LESSON_MINUTES) - elapsed
            mins_left = int(remaining.total_seconds() // 60) + 1
            msg = (f"{full_name}: No tap out allow, no entry made "
                   f"({mins_left} min remaining)")
            print(f"[{time_str}] {msg}")
            return "blocked", msg

        # allowed -> close the open session
        for r in rows:
            if r["LogID"] == open_session["LogID"]:
                r["Clock-Out"] = time_str
                r["Action"] = "Clock-Out"
                break
        write_attendance(rows, attendance_path)
        msg = f"{full_name}: Clocked-Out"
        print(f"[{time_str}] {msg}")
        return "clocked_out", msg


# --------------------------------------------------------------------------
# Closing-time auto clock-out (run once daily, e.g. via cron at 20:30)
# --------------------------------------------------------------------------
def auto_clockout_open_sessions(now=None, attendance_path=ATTENDANCE_FILE):
    """
    Close out every still-open session (Clock-In set, Clock-Out blank) by
    writing AUTO_CLOCKOUT_LABEL into Clock-Out instead of a time - for
    anyone who never tapped out before the college closed.

    Returns the number of sessions closed.
    """
    now = now or datetime.now()

    with file_lock:
        rows = read_attendance(attendance_path)
        closed = 0
        for r in rows:
            if r["Clock-In"] and not r["Clock-Out"]:
                r["Clock-Out"] = AUTO_CLOCKOUT_LABEL
                r["Action"] = "Auto-Clocked-Out"
                closed += 1
        if closed:
            write_attendance(rows, attendance_path)

    return closed
