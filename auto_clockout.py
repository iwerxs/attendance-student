#!/usr/bin/env python3
"""
Closing-time auto clock-out.
-----------------------------
Run once daily at the college's closing time (20:30) via cron. Anyone
still tapped-in at that point (no second tap recorded) has their
Clock-Out field set to "AUTO CLOCKED OUT" (text, not a timestamp)
instead of being left blank.

This does NOT need the RFID reader - it only touches attendance.csv -
so it can run on its own via cron even if attendance_system.py isn't
running at the time (though normally it will be, if you start it each
morning and leave it running through the day).
"""

import sys
from datetime import datetime

import attendance_core as core


def main():
    now = datetime.now()
    closed = core.auto_clockout_open_sessions(now=now)
    print(f"[{now.strftime(core.TIME_FMT)}] Closing-time sweep: "
          f"{closed} open session(s) marked '{core.AUTO_CLOCKOUT_LABEL}'.")


if __name__ == "__main__":
    sys.exit(main())
