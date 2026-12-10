import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import TypedDict
from zoneinfo import ZoneInfo

from flask import abort, current_app, request


class PeriodQuery(TypedDict, total=False):
    period: str
    year: int
    month: int


@dataclass(frozen=True)
class ReportingPeriod:
    key: str
    today: date
    zone: ZoneInfo
    start: date | None = None
    end: date | None = None
    explicit: bool = False

    def bounds(self, *, timestamps: bool = False) -> dict[str, str | None]:
        def encode(day: date | None) -> str | None:
            if day is None:
                return None
            if not timestamps:
                return day.isoformat()
            try:
                return datetime.combine(day, time.min, self.zone).astimezone(timezone.utc).isoformat()
            except OverflowError:
                return None

        return {"start": encode(self.start), "end": encode(self.end)}

    @property
    def query(self) -> PeriodQuery:
        if self.start is None:
            return {}
        if not self.explicit:
            return {"period": self.key}
        if self.key == "month":
            return {"year": self.start.year, "month": self.start.month}
        return {"year": self.start.year}


def reporting_period(*, selectable: bool = False) -> ReportingPeriod:
    key = request.args.get("period", "all")
    zone = ZoneInfo(current_app.config["TIMEZONE"])
    today = current_app.config["NOW"]().astimezone(zone).date()
    if selectable and ("year" in request.args or "month" in request.args):
        year = request.args.get("year", "")
        month = request.args.get("month", "")
        if year and (not re.fullmatch(r"[0-9]{1,4}", year) or int(year) == 0):
            abort(400, description="Gib ein gültiges Jahr ein.")
        if month and (not re.fullmatch(r"[0-9]{1,2}", month) or not 1 <= int(month) <= 12):
            abort(400, description="Wähle einen gültigen Monat aus.")
        if not year and not month:
            return ReportingPeriod("all", today, zone)
        return calendar_period(today, zone, int(year) if year else today.year, int(month) if month else None, explicit=True)
    if key == "all":
        return ReportingPeriod(key, today, zone)
    if key == "year":
        return calendar_period(today, zone, today.year, None, explicit=False)
    if key == "month":
        return calendar_period(today, zone, today.year, today.month, explicit=False)
    abort(404)


def calendar_period(
    today: date, zone: ZoneInfo, year: int, month: int | None, *, explicit: bool,
) -> ReportingPeriod:
    start = date(year, month or 1, 1)
    last_month = month or 12
    next_year = year + (last_month == 12)
    end = date(next_year, last_month % 12 + 1, 1) if next_year <= date.max.year else None
    return ReportingPeriod("month" if month else "year", today, zone, start, end, explicit)
