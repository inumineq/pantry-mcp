"""Den eneste kilde til "nu". Tests fryser tiden med fixturen `frozen_now`."""

import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

# PANTRY_TZ vinder over TZ. Standard er dansk tid, fordi Pantry er bygget til danske husstande.
TZ = ZoneInfo(os.environ.get("PANTRY_TZ") or os.environ.get("TZ") or "Europe/Copenhagen")


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")
