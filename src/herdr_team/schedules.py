"""Human-friendly calendar, weekday, and cron schedule parsing and calculation."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEDULE_KINDS = ("interval", "daily", "weekdays", "weekly", "cron")
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_LABELS = {
    "mon": "Mon",
    "tue": "Tue",
    "wed": "Wed",
    "thu": "Thu",
    "fri": "Fri",
    "sat": "Sat",
    "sun": "Sun",
}
_WEEKDAY_INDEX = {name: idx for idx, name in enumerate(WEEKDAY_NAMES)}
_CRON_DOW_NAMES = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}
_HH_MM_RE = re.compile(r"^(\d{2}):(\d{2})$")
_DIGITS_RE = re.compile(r"^\d+$")


def validate_timezone(tz_name: str) -> str:
    """Validate an IANA timezone name; empty string normalizes to 'UTC'."""
    if tz_name is None:
        return "UTC"
    if not isinstance(tz_name, str):
        raise ValueError("timezone must be a string")
    clean = tz_name.strip()
    if not clean:
        return "UTC"
    try:
        ZoneInfo(clean)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValueError(f"Unknown timezone '{clean}'") from exc
    return clean


def _parse_hh_mm(raw: str) -> tuple[int, int, str]:
    if not isinstance(raw, str):
        raise ValueError("Schedule time must be a string in HH:MM format")
    clean = raw.strip()
    m = _HH_MM_RE.fullmatch(clean)
    if not m:
        raise ValueError(f"Invalid time '{clean}' (expected 24h HH:MM)")
    hh = int(m.group(1))
    mm = int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"Invalid time '{clean}' (hour must be 00-23, minute 00-59)")
    return hh, mm, f"{hh:02d}:{mm:02d}"


def _parse_weekly_spec(raw: str) -> tuple[set[int], int, int, str]:
    if not isinstance(raw, str) or "@" not in raw:
        raise ValueError("Weekly schedule must be '<days>@HH:MM' (e.g. 'fri@17:00' or 'mon,wed,fri@09:30')")
    days_part, time_part = raw.split("@", 1)
    if not days_part.strip():
        raise ValueError("Weekly schedule requires at least one weekday before '@'")
    seen: list[str] = []
    weekday_indices: set[int] = set()
    for chunk in days_part.split(","):
        day = chunk.strip().lower()
        if day not in _WEEKDAY_INDEX:
            raise ValueError(
                f"Invalid weekday '{chunk.strip()}' (expected comma-separated values from {', '.join(WEEKDAY_NAMES)})"
            )
        if day not in seen:
            seen.append(day)
            weekday_indices.add(_WEEKDAY_INDEX[day])
    hh, mm, norm_time = _parse_hh_mm(time_part)
    norm_spec = f"{','.join(seen)}@{norm_time}"
    return weekday_indices, hh, mm, norm_spec


def _parse_cron_atom(
    atom: str,
    minimum: int,
    maximum: int,
    *,
    is_dow: bool,
    is_range_end: bool,
) -> int:
    clean = atom.strip().lower()
    if not clean:
        raise ValueError("Empty cron value")
    if is_dow and clean in _CRON_DOW_NAMES:
        if clean == "sun" and is_range_end:
            return 7
        return _CRON_DOW_NAMES[clean]
    if not _DIGITS_RE.fullmatch(clean):
        raise ValueError(f"Invalid cron value '{atom}'")
    val = int(clean)
    if val < minimum or val > maximum:
        raise ValueError(f"Cron value {val} out of range [{minimum}..{maximum}]")
    return val


def _parse_cron_field(
    raw_field: str,
    minimum: int,
    maximum: int,
    *,
    is_dow: bool = False,
) -> tuple[set[int], bool]:
    clean = raw_field.strip()
    if not clean:
        raise ValueError("Empty cron field")
    is_wildcard = clean == "*"
    values: set[int] = set()

    for token in clean.split(","):
        tok = token.strip()
        if not tok:
            raise ValueError(f"Invalid empty list item in cron field '{raw_field}'")
        parts = tok.split("/")
        if len(parts) > 2:
            raise ValueError(f"Invalid step syntax '{tok}' in cron field '{raw_field}'")
        range_part = parts[0].strip()
        if len(parts) == 2:
            step_str = parts[1].strip()
            if not _DIGITS_RE.fullmatch(step_str):
                raise ValueError(f"Invalid cron step '{step_str}' in '{tok}'")
            step = int(step_str)
            if step < 1:
                raise ValueError(f"Cron step must be >= 1 in '{tok}'")
            if range_part != "*" and "-" not in range_part:
                raise ValueError(f"Invalid stepped cron range '{tok}' (use '*/step' or 'a-b/step')")
        else:
            step = 1

        if range_part == "*":
            lo, hi = minimum, maximum
        elif "-" in range_part:
            bounds = range_part.split("-")
            if len(bounds) != 2:
                raise ValueError(f"Invalid cron range '{range_part}'")
            lo = _parse_cron_atom(bounds[0], minimum, maximum, is_dow=is_dow, is_range_end=False)
            hi = _parse_cron_atom(bounds[1], minimum, maximum, is_dow=is_dow, is_range_end=True)
            if lo > hi:
                raise ValueError(f"Invalid cron range '{range_part}' (start > end)")
        else:
            val = _parse_cron_atom(range_part, minimum, maximum, is_dow=is_dow, is_range_end=False)
            lo = hi = val

        for num in range(lo, hi + 1, step):
            if is_dow:
                values.add((num - 1) % 7)
            else:
                values.add(num)

    return values, is_wildcard


def _parse_cron_spec(raw: str) -> tuple[set[int], set[int], set[int], bool, set[int], set[int], bool, str]:
    if not isinstance(raw, str):
        raise ValueError("Cron expression must be a string")
    fields = raw.strip().split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression '{raw.strip()}' must have exactly 5 fields: 'min hour dom mon dow'")
    min_f, hour_f, dom_f, mon_f, dow_f = fields
    minutes, _ = _parse_cron_field(min_f, 0, 59)
    hours, _ = _parse_cron_field(hour_f, 0, 23)
    doms, dom_wild = _parse_cron_field(dom_f, 1, 31)
    months, _ = _parse_cron_field(mon_f, 1, 12)
    dows, dow_wild = _parse_cron_field(dow_f, 0, 7, is_dow=True)
    norm_spec = " ".join(fields)
    return minutes, hours, doms, dom_wild, months, dows, dow_wild, norm_spec


def validate_schedule(
    schedule_kind: str,
    schedule_spec: str,
    interval_sec: int,
    timezone: str,
) -> tuple[str, str, int, str]:
    """Validate and normalize (schedule_kind, schedule_spec, interval_sec, timezone)."""
    if not isinstance(schedule_kind, str):
        raise ValueError("schedule_kind must be a string")
    kind = schedule_kind.strip().lower()
    if kind not in SCHEDULE_KINDS:
        raise ValueError(f"Invalid schedule_kind '{schedule_kind}' (expected one of {', '.join(SCHEDULE_KINDS)})")

    clean_tz = validate_timezone(timezone)

    if isinstance(interval_sec, bool) or not isinstance(interval_sec, int):
        raise ValueError("interval_sec must be an integer")

    if kind == "interval":
        if interval_sec < 1:
            raise ValueError("interval_sec must be >= 1")
        return "interval", "", interval_sec, clean_tz

    eff_interval = interval_sec if interval_sec >= 1 else 3600

    if kind in ("daily", "weekdays"):
        _, _, norm_time = _parse_hh_mm(schedule_spec)
        return kind, norm_time, eff_interval, clean_tz

    if kind == "weekly":
        _, _, _, norm_spec = _parse_weekly_spec(schedule_spec)
        return "weekly", norm_spec, eff_interval, clean_tz

    # cron
    _, _, _, _, _, _, _, norm_spec = _parse_cron_spec(schedule_spec)
    return "cron", norm_spec, eff_interval, clean_tz


def _ensure_utc_datetime(after_dt: datetime | None) -> datetime:
    if after_dt is None:
        return datetime.now(UTC)
    if after_dt.tzinfo is None:
        return after_dt.replace(tzinfo=UTC)
    return after_dt.astimezone(UTC)


def _cron_day_matches(
    d: date,
    doms: set[int],
    dom_wild: bool,
    months: set[int],
    dows: set[int],
    dow_wild: bool,
) -> bool:
    if d.month not in months:
        return False
    dom_match = d.day in doms
    dow_match = d.weekday() in dows
    if not dom_wild and not dow_wild:
        return dom_match or dow_match
    return dom_match and dow_match


def compute_next_run_at(
    schedule_kind: str,
    schedule_spec: str,
    *,
    interval_sec: int = 3600,
    timezone: str = "UTC",
    after_dt: datetime | None = None,
) -> str:
    """Compute the next run UTC ISO-8601 timestamp strictly after after_dt."""
    kind, norm_spec, eff_interval, clean_tz = validate_schedule(
        schedule_kind,
        schedule_spec,
        interval_sec,
        timezone,
    )
    after_utc = _ensure_utc_datetime(after_dt)

    if kind == "interval":
        return (after_utc + timedelta(seconds=eff_interval)).isoformat()

    tz = ZoneInfo(clean_tz)
    local_after = after_utc.astimezone(tz)
    start_date = local_after.date()

    if kind in ("daily", "weekdays", "weekly"):
        if kind == "daily":
            hh, mm, _ = _parse_hh_mm(norm_spec)
            allowed_weekdays = {0, 1, 2, 3, 4, 5, 6}
        elif kind == "weekdays":
            hh, mm, _ = _parse_hh_mm(norm_spec)
            allowed_weekdays = {0, 1, 2, 3, 4}
        else:
            allowed_weekdays, hh, mm, _ = _parse_weekly_spec(norm_spec)

        # Widen search window only for cron below; daily/weekdays/weekly repeat within 7 days.
        for day_offset in range(367):
            d = start_date + timedelta(days=day_offset)
            if d.weekday() not in allowed_weekdays:
                continue
            for fold in (0, 1):
                cand_local = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz, fold=fold)
                cand_utc = cand_local.astimezone(UTC)
                round_trip = cand_utc.astimezone(tz)
                if round_trip.hour != hh or round_trip.minute != mm:
                    continue
                if cand_utc > after_utc:
                    return cand_utc.isoformat()
        raise ValueError("No matching run time found within 366 days")

    # cron
    minutes, hours, doms, dom_wild, months, dows, dow_wild, _ = _parse_cron_spec(norm_spec)
    sorted_hours = sorted(hours)
    sorted_minutes = sorted(minutes)

    # Widen search window to cover worst-case Gregorian leap-day gaps (e.g. 2096 -> 2104).
    for day_offset in range(366 * 8 + 1):
        d = start_date + timedelta(days=day_offset)
        if not _cron_day_matches(d, doms, dom_wild, months, dows, dow_wild):
            continue
        # On a rollback day an earlier wall time's second fold can follow a
        # later wall time's first fold. Other days can use wall-clock order.
        start = datetime(d.year, d.month, d.day, tzinfo=tz)
        end = start.replace(hour=23, minute=59, second=59, fold=1)
        rollback = end.utcoffset() < start.utcoffset()
        earliest = None
        for hh in sorted_hours:
            if not rollback and day_offset == 0 and hh < local_after.hour:
                continue
            for mm in sorted_minutes:
                if not rollback and day_offset == 0 and (hh, mm) <= (local_after.hour, local_after.minute):
                    continue
                for fold in (0, 1) if rollback else (0,):
                    cand_local = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz, fold=fold)
                    cand_utc = cand_local.astimezone(UTC)
                    round_trip = cand_utc.astimezone(tz)
                    if round_trip.replace(tzinfo=None) != cand_local.replace(tzinfo=None):
                        continue
                    if cand_utc > after_utc:
                        if not rollback:
                            return cand_utc.isoformat()
                        if earliest is None or cand_utc < earliest:
                            earliest = cand_utc
        if earliest is not None:
            return earliest.isoformat()

    raise ValueError("No matching cron run time found within 8 years")


def describe_schedule(
    schedule_kind: str,
    schedule_spec: str,
    interval_sec: int,
    timezone: str,
) -> str:
    """Return a concise human-readable schedule summary."""
    kind = (schedule_kind or "interval").strip().lower()
    tz = (timezone or "UTC").strip() or "UTC"

    if kind == "interval":
        sec = max(1, int(interval_sec or 3600))
        if sec % 3600 == 0:
            return f"Every {sec // 3600}h"
        if sec % 60 == 0:
            return f"Every {sec // 60}m"
        return f"Every {sec}s"

    if kind == "daily":
        return f"Daily at {schedule_spec} ({tz})"

    if kind == "weekdays":
        return f"Weekdays at {schedule_spec} ({tz})"

    if kind == "weekly":
        if "@" in schedule_spec:
            days_part, time_part = schedule_spec.split("@", 1)
            day_labels = [WEEKDAY_LABELS.get(d.strip().lower(), d.strip()) for d in days_part.split(",") if d.strip()]
            return f"{', '.join(day_labels)} at {time_part} ({tz})"
        return f"Weekly {schedule_spec} ({tz})"

    if kind == "cron":
        return f"Cron: {schedule_spec} ({tz})"

    return f"{kind}: {schedule_spec} ({tz})"
