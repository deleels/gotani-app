"""Time windows for corrections, all in Asia/Jakarta.

Three different windows exist on purpose; each has one name here:

- `same_day(moment)`: same Asia/Jakarta calendar day (POS void, own trial value fixes).
- `within_correction_days(moment)`: up to `CORRECTION_DAYS` calendar days later (stage undo, spoilage reversal).
- `backdate_limit`: `BACKDATE_DAYS` × 24 h before now, rolling (activity time, Lainnya on a closed cycle,
 the Berat scouting bell).

Reporting windows: `work_window_start` is the start of the "7 hari" work counts (Ringkasan, Laporan Kerja):
today plus the six calendar days before it, like Analitik's "7 hari" range.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

JAKARTA = ZoneInfo("Asia/Jakarta")
CORRECTION_DAYS = 3
BACKDATE_DAYS = 3


def jakarta_date(dt):
    """Calendar date of `dt` in Asia/Jakarta."""
    return timezone.localtime(dt, JAKARTA).date()


def jakarta_today(now=None):
    return jakarta_date(now or timezone.now())


def same_day(moment, now=None) -> bool:
    return jakarta_date(moment) == jakarta_today(now)


def within_correction_days(moment, today=None) -> bool:
    today = today or jakarta_today()
    return (today - jakarta_date(moment)).days <= CORRECTION_DAYS


def backdate_limit(now=None) -> datetime:
    return (now or timezone.now()) - timedelta(days=BACKDATE_DAYS)


WORK_WINDOW_DAYS = 7


def work_window_start(now=None) -> datetime:
    """Midnight Asia/Jakarta, six days before today: the "7 hari" counts cover 7 whole calendar days."""
    first = jakarta_today(now) - timedelta(days=WORK_WINDOW_DAYS - 1)
    return datetime.combine(first, datetime.min.time(), tzinfo=JAKARTA)
