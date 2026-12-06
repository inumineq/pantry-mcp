"""Den eneste kilde til "nu". Tests fryser tiden med fixturen `frozen_now`."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Copenhagen")


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")
