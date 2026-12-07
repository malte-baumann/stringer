from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from flask import abort, current_app, request


@dataclass(frozen=True)
class ReportingPeriod:
    key: str
    today: date
    zone: ZoneInfo
    start: date | None = None
    end: date | None = None

    def bounds(self, *, timestamps: bool = False) -> dict[str, str | None]:
        if self.start is None or self.end is None:
            return {"start": None, "end": None}
        if timestamps:
            return {
                name: datetime.combine(day, time.min, self.zone).astimezone(timezone.utc).isoformat()
                for name, day in (("start", self.start), ("end", self.end))
            }
        return {"start": self.start.isoformat(), "end": self.end.isoformat()}


def reporting_period() -> ReportingPeriod:
    key = request.args.get("period", "all")
    zone = ZoneInfo(current_app.config["TIMEZONE"])
    today = current_app.config["NOW"]().astimezone(zone).date()
    if key == "all":
        return ReportingPeriod(key, today, zone)
    if key == "year":
        return ReportingPeriod(key, today, zone, date(today.year, 1, 1), date(today.year + 1, 1, 1))
    if key == "month":
        start = today.replace(day=1)
        end = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        return ReportingPeriod(key, today, zone, start, end)
    abort(404)
