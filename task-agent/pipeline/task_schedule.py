"""Human schedules for tasks.toml, parsed without external libraries.

    daily 08:00            every day
    weekdays 07:30         Monday to Friday
    weekly mon 09:00       one or more days: "weekly mon,thu 18:00"
    monthly 1 10:00        that day of the month (31 on a 30-day month runs on its last day)
    every 6h / every 30m   interval since the last run

A task is due when its latest scheduled time is newer than both its last run and the moment it was first seen.
So a task added at 15:00 with "daily 08:00" waits until tomorrow, and a server that was off for three days runs a
missed task once, not three times.
"""
import calendar
import re
from datetime import datetime, timedelta

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_TIME = r"([01]?\d|2[0-3]):([0-5]\d)"


class ScheduleError(ValueError):
    pass


class Schedule:
    def __init__(self, spec: str):
        self.spec = " ".join(spec.lower().split())
        self.interval = None
        self.weekdays = None      # set of 0..6, None = any day
        self.monthday = None
        s = self.spec
        if m := re.fullmatch(r"every (\d+)\s*([hm])", s):
            n = int(m[1])
            if n <= 0:
                raise ScheduleError(f"interval must be positive: {spec!r}")
            self.interval = timedelta(hours=n) if m[2] == "h" else timedelta(minutes=n)
            if self.interval < timedelta(minutes=5):
                raise ScheduleError(f"minimum interval is 5 minutes: {spec!r}")
            return
        if m := re.fullmatch(rf"daily {_TIME}", s):
            pass
        elif m := re.fullmatch(rf"weekdays {_TIME}", s):
            self.weekdays = {0, 1, 2, 3, 4}
        elif m := re.fullmatch(rf"weekly ([a-z,]+) {_TIME}", s):
            names = m[1].split(",")
            if not names or any(n not in DAYS for n in names):
                raise ScheduleError(f"unknown day in {spec!r} (use {', '.join(DAYS)})")
            self.weekdays = {DAYS.index(n) for n in names}
            m = re.fullmatch(rf"weekly [a-z,]+ {_TIME}", s)
        elif m := re.fullmatch(rf"monthly (\d{{1,2}}) {_TIME}", s):
            self.monthday = int(m[1])
            if not 1 <= self.monthday <= 31:
                raise ScheduleError(f"day of month must be 1-31: {spec!r}")
            m = re.fullmatch(rf"monthly \d{{1,2}} {_TIME}", s)
        else:
            raise ScheduleError(f"can't read schedule {spec!r}")
        self.hour, self.minute = int(m[1]), int(m[2])

    def _matches(self, d) -> bool:
        if self.weekdays is not None and d.weekday() not in self.weekdays:
            return False
        if self.monthday is not None:
            last = calendar.monthrange(d.year, d.month)[1]
            return d.day == min(self.monthday, last)
        return True

    def latest_slot(self, now: datetime) -> datetime | None:
        """Most recent scheduled time <= now (calendar schedules only). `now` must be timezone-aware."""
        for back in range(0, 63):
            d = (now - timedelta(days=back)).date()
            if not self._matches(d):
                continue
            slot = datetime(d.year, d.month, d.day, self.hour, self.minute, tzinfo=now.tzinfo)
            if slot <= now:
                return slot
        return None

    def is_due(self, now: datetime, last_run: float | None, since: float) -> bool:
        """now: aware datetime in the owner's timezone; last_run / since: epoch seconds."""
        ref = max(last_run or 0, since)
        if self.interval is not None:
            return now.timestamp() - ref >= self.interval.total_seconds()
        slot = self.latest_slot(now)
        return slot is not None and slot.timestamp() > ref
