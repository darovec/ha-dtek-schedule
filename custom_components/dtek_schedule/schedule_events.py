"""Normalize, compare and persist verified schedule days."""

from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, KYIV
from .provider import Day, Window

EVENT_SCHEDULE_UPDATED = "yasno_schedule_updated"
PLANNED = {"published", "no_outages"}
VERIFIED = PLANNED | {"unpublished", "emergency", "withdrawn"}


def _bounds(day: date) -> tuple[datetime, datetime]:
    return tuple(
        datetime.combine(value, time.min, KYIV).astimezone(UTC)
        for value in (day, day + timedelta(days=1))
    )


def normalize(day: Day) -> Day:
    """Clamp to the local day and merge windows of the same type in UTC."""
    if not day.windows or day.status != "published":
        return Day(day.date, day.status)
    start, end = _bounds(day.date)
    merged = []
    for possible in (False, True):
        ranges = sorted(
            (max(start, window.start.astimezone(UTC)), min(end, window.end.astimezone(UTC)))
            for window in day.windows
            if window.possible == possible
        )
        group = []
        for left, right in ranges:
            if right <= left:
                continue
            if group and left <= group[-1][1]:
                left, previous_right = group.pop()
                right = max(previous_right, right)
            group.append((left, right))
        merged.extend(Window(left, right, possible) for left, right in group)
    windows = tuple(sorted(merged, key=lambda window: (window.start, window.end, window.possible)))
    return Day(day.date, day.status, windows)


def _change_type(old: Day | None, new: Day) -> str | None:
    status = old.status if old else "unknown"
    if new.status == "emergency" and status != "emergency":
        return "emergency"
    if new.status == "withdrawn" and status in PLANNED:
        return "withdrawn"
    if new.status not in PLANNED:
        return None
    if status == "emergency":
        return "restored"
    if status not in PLANNED:
        return "published"
    if old.windows and new.status == "no_outages":
        return "cancelled"
    if old.windows != new.windows or status != new.status:
        return "updated"
    return None


def _interval(window: Window) -> dict[str, str]:
    return {
        "start": window.start.astimezone(KYIV).isoformat(),
        "end": window.end.astimezone(KYIV).isoformat(),
        "type": "possible" if window.possible else "definite",
    }


def _payload(old: Day | None, new: Day, kind: str, entry_id: str, key: str) -> dict:
    before = old.windows if old else ()
    after = new.windows
    outage = available = None
    if new.status in PLANNED:
        start, end = _bounds(new.date)
        outage = sum(
            int((window.end - window.start).total_seconds() // 60)
            for window in after if not window.possible
        )
        available = int((end - start).total_seconds() // 60) - outage
    return {
        "config_entry_id": entry_id,
        "group": key,
        "date": new.date.isoformat(),
        "change_type": kind,
        "old_status": old.status if old else "unknown",
        "new_status": new.status,
        "old_intervals": [_interval(window) for window in before],
        "new_intervals": [_interval(window) for window in after],
        "added_intervals": [_interval(window) for window in after if window not in before],
        "removed_intervals": [_interval(window) for window in before if window not in after],
        "outage_minutes": outage,
        "available_minutes": available,
    }


def compare(
    previous: dict[date, Day] | None,
    days: tuple[Day, ...],
    today: date,
    entry_id: str,
    key: str,
) -> tuple[dict[date, Day], list[dict]]:
    """Advance the baseline only for reliable statuses in the active horizon."""
    horizon = {today, today + timedelta(days=1)}
    baseline = {day: data for day, data in (previous or {}).items() if day in horizon}
    events = []
    for incoming in sorted(days, key=lambda day: day.date):
        if incoming.date not in horizon or incoming.status not in VERIFIED:
            continue
        new = normalize(incoming)
        old = baseline.get(new.date)
        if new.status == "unpublished" and old and old.status in PLANNED | {"emergency"}:
            continue
        if previous is not None and (kind := _change_type(old, new)):
            events.append(_payload(old, new, kind, entry_id, key))
        baseline[new.date] = new
    return baseline, events


def schedule_store(hass: HomeAssistant, entry_id: str) -> Store:
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.schedules", private=True, atomic_writes=True)


class ScheduleHistory:
    """Keep a minimal, date-keyed comparison baseline per configuration."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry_id = entry.entry_id
        self.store = schedule_store(hass, entry.entry_id)
        self.identity = sha256(repr((
            entry.unique_id, entry.data.get("source"),
            entry.data.get("street_name") or entry.data.get("street_id"),
            entry.data.get("house_number") or entry.data.get("house_id"),
        )).encode()).hexdigest()
        self.days: dict[date, Day] | None = None

    async def load(self) -> None:
        raw = await self.store.async_load()
        if not isinstance(raw, dict) or raw.get("identity") != self.identity:
            return
        try:
            self.days = {
                day: normalize(Day(day, item["status"], tuple(
                    Window(datetime.fromisoformat(window["start"]), datetime.fromisoformat(window["end"]),
                           window["type"] == "possible")
                    for window in item["intervals"]
                )))
                for value, item in raw["days"].items()
                if (day := date.fromisoformat(value)) and item["status"] in VERIFIED
            }
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            self.days = None

    async def update(self, days: tuple[Day, ...], today: date, key: str) -> list[dict]:
        baseline, events = compare(self.days, days, today, self.entry_id, key)
        if baseline != self.days and (baseline or self.days is not None):
            await self.store.async_save({
                "identity": self.identity,
                "days": {
                    day.isoformat(): {
                        "status": value.status,
                        "intervals": [_interval(window) for window in value.windows],
                    }
                    for day, value in baseline.items()
                },
            })
            self.days = baseline
        return events
