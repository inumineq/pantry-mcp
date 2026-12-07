"""Den eneste kilde til "nu". Tests fryser tiden med fixturen `frozen_now`."""

import logging
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TZ = "Europe/Copenhagen"  # Pantry er bygget til danske husstande


def _zone() -> ZoneInfo:
    name = os.environ.get("PANTRY_TZ") or os.environ.get("TZ") or DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        logging.getLogger(__name__).warning(
            "Tidszonen %r fra PANTRY_TZ/TZ findes ikke. Bruger %s. Sæt PANTRY_TZ til et IANA-navn, fx Europe/Oslo.",
            name, DEFAULT_TZ,
        )
        return ZoneInfo(DEFAULT_TZ)


TZ = _zone()


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")
