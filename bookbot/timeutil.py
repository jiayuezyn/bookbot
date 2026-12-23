from datetime import date, datetime, time, tzinfo


def parse_dt(value: str, tz: tzinfo) -> datetime:
    # Python 3.10 fromisoformat doesn't accept a trailing "Z".
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=tz)


def fmt_dt(dt: datetime, tz: tzinfo) -> str:
    return dt.astimezone(tz).isoformat(timespec="minutes")


def parse_date(value: str) -> date:
    return date.fromisoformat(value.strip()[:10])


def parse_hm(value: str) -> time:
    hour, sep, rest = value.strip().partition(":")  # owners type "9:00" in the sheet
    return time.fromisoformat(hour.zfill(2) + sep + rest)


def at(day: date, hm: time, tz: tzinfo) -> datetime:
    return datetime.combine(day, hm, tzinfo=tz)
