"""Anonymous read-only access to the YASNO Kyiv schedule."""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from email.utils import parsedate_to_datetime
import json
from time import monotonic

from aiohttp import ClientError, ClientTimeout, DummyCookieJar
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import KYIV, UPDATE_INTERVAL
from .provider import (
    AddressNotFound,
    AddressOption,
    Day,
    ProviderCooldown,
    ProviderError,
    Schedule,
    TemporaryProviderError,
    Window,
)

BASE = "https://app.yasno.ua/api/blackout-service/public/shutdowns"
STREETS = "/addresses/v2/streets"
HOUSES = "/addresses/v2/houses"
GROUP = "/addresses/v2/group"
PLANNED = "/regions/25/dsos/902/planned-outages"
PARAMS = {"regionId": "25", "dsoId": "902"}
MAX_BYTES = 1024 * 1024
STATUSES = {
    "ScheduleApplies": "published",
    "WaitingForSchedule": "unpublished",
    "NoOutages": "no_outages",
    "EmergencyShutdowns": "emergency",
}
SLOTS = {"Definite", "Possible", "NotPlanned"}


def _retry_delay(header: str) -> float:
    try:
        if header.isascii() and header.isdecimal() and len(header) <= 10:
            return max(60, min(86400, int(header)))
        retry = parsedate_to_datetime(header)
        return max(60, min(86400, (retry - datetime.now(UTC)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 600


def _positive_id(value: object) -> bool:
    return type(value) is int and 0 < value <= 10**12


def _options(raw: object) -> list[AddressOption]:
    if not isinstance(raw, list) or len(raw) > 1000:
        raise ProviderError("Invalid address list")
    result = {}
    for item in raw:
        if (
            not isinstance(item, dict)
            or not _positive_id(item.get("id"))
            or not isinstance(label := item.get("value"), str)
            or not 0 < len(label.strip()) <= 160
            or not label.isprintable()
        ):
            raise ProviderError("Invalid address option")
        result[str(item["id"])] = AddressOption(str(item["id"]), label.strip())
    return list(result.values())


def _day(raw: object) -> Day | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ProviderError("Invalid schedule day")
    try:
        stamp = datetime.fromisoformat(raw["date"])
        if stamp.tzinfo is None:
            raise ValueError
        local = stamp.astimezone(KYIV)
        if local.time() != time.min or local.date() == datetime.max.date():
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ProviderError("Invalid schedule date") from None

    day = local.date()
    code = raw.get("status")
    status = STATUSES.get(code, "unknown") if isinstance(code, str) else "unknown"
    if status != "published":
        return Day(day, status)

    midnight = datetime.combine(day, time.min, KYIV)
    next_midnight = datetime.combine(day + timedelta(days=1), time.min, KYIV)
    if next_midnight.astimezone(UTC) - midnight.astimezone(UTC) != timedelta(days=1):
        return Day(day, "unknown")

    slots = raw.get("slots")
    if not isinstance(slots, list) or not 1 <= len(slots) <= 1440:
        return Day(day, "unknown")
    ranges = set()
    for slot in slots:
        if not isinstance(slot, dict):
            return Day(day, "unknown")
        start, stop, kind = slot.get("start"), slot.get("end"), slot.get("type")
        if (
            type(start) is not int
            or type(stop) is not int
            or not 0 <= start < stop <= 1440
            or not isinstance(kind, str)
            or kind not in SLOTS
        ):
            return Day(day, "unknown")
        ranges.add((start, stop, kind))

    windows = []
    end = 0
    previous_kind = None
    for start, stop, kind in sorted(ranges):
        if start > end or (start < end and kind != previous_kind):
            return Day(day, "unknown")
        if stop <= end:
            continue
        start = end
        end = stop
        previous_kind = kind
        if kind == "NotPlanned":
            continue
        window = Window(
            midnight + timedelta(minutes=start),
            midnight + timedelta(minutes=stop),
            kind == "Possible",
        )
        if windows and windows[-1].end == window.start and windows[-1].possible == window.possible:
            window = Window(windows.pop().start, window.end, window.possible)
        windows.append(window)
    if end != 1440:
        return Day(day, "unknown")
    return Day(day, "published" if windows else "no_outages", tuple(windows))


def parse_schedule(raw: object) -> Schedule:
    """Decode both published dates without filling gaps with assumptions."""
    if not isinstance(raw, dict):
        raise ProviderError("Invalid schedule")
    days = tuple(day for field in ("today", "tomorrow") if (day := _day(raw.get(field))) is not None)
    if not days or len({day.date for day in days}) != len(days):
        raise ProviderError("Missing or ambiguous schedule dates")
    return Schedule(days)


class Yasno:
    """Share one feed and source cooldown across config entries."""

    label = "YASNO"

    def __init__(self, hass: HomeAssistant) -> None:
        self._session = async_create_clientsession(
            hass, auto_cleanup=False, cookie_jar=DummyCookieJar()
        )

        @callback
        def close_session(event) -> None:
            self._session.detach()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, close_session)
        self._request_lock = asyncio.Lock()
        self._feed_lock = asyncio.Lock()
        self._feed: dict | None = None
        self._expires = 0.0
        self._cooldown = 0.0
        self._failures = 0

    async def _get(self, path: str, params: Mapping[str, str] | None = None) -> object:
        async with self._request_lock:
            if monotonic() < self._cooldown:
                raise ProviderCooldown("Source cooling down")
            try:
                async with self._session.get(
                    BASE + path,
                    params=params,
                    allow_redirects=False,
                    timeout=ClientTimeout(total=15),
                ) as response:
                    if response.status == 429 or response.status == 503:
                        self._cooldown = monotonic() + _retry_delay(response.headers.get("Retry-After", ""))
                        raise TemporaryProviderError(f"Source temporarily unavailable (HTTP {response.status})")
                    if response.status >= 500:
                        raise TemporaryProviderError(f"Source server error (HTTP {response.status})")
                    if response.status in (401, 403):
                        self._cooldown = monotonic() + 600
                        raise TemporaryProviderError(f"Source refused access (HTTP {response.status})")
                    if response.status == 404 and path == GROUP:
                        raise AddressNotFound("Address lookup returned HTTP 404")
                    if response.status != 200:
                        raise ProviderError(f"Unexpected source status (HTTP {response.status})")
                    if response.content_type != "application/json":
                        self._cooldown = monotonic() + 600
                        raise TemporaryProviderError("Source returned a non-JSON response (HTTP 200)")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(16384):
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise ProviderError("Source response too large")
                    data = json.loads(body)
            except (ClientError, TimeoutError) as err:
                self._backoff()
                raise TemporaryProviderError(f"Source request failed ({type(err).__name__})") from None
            except (ValueError, RecursionError):
                self._backoff()
                raise ProviderError("Invalid source JSON") from None
            except ProviderError as err:
                if self._cooldown <= monotonic() and not isinstance(err, AddressNotFound):
                    self._backoff()
                raise
            self._failures = 0
            return data

    def _backoff(self) -> None:
        self._failures = min(self._failures + 1, 5)
        self._cooldown = monotonic() + 30 * 2**self._failures

    async def streets(self, query: str) -> list[AddressOption]:
        return _options(await self._get(STREETS, {**PARAMS, "query": query}))

    async def houses(self, street_id: str, query: str = "") -> list[AddressOption]:
        params = {**PARAMS, "streetId": street_id}
        if query:
            params["query"] = query
        return _options(await self._get(HOUSES, params))

    async def resolve(self, street_id: str, house_id: str) -> str:
        raw = await self._get(GROUP, {**PARAMS, "streetId": street_id, "houseId": house_id})
        if not isinstance(raw, dict) or not _positive_id(raw.get("group")):
            raise ProviderError("Address has no supported schedule mapping")
        subgroup = raw.get("subgroup")
        if type(subgroup) is not int or not 0 <= subgroup <= 10**12:
            raise ProviderError("Invalid schedule mapping")
        return f"{raw['group']}.{subgroup}"

    async def schedule(self, key: str) -> Schedule:
        async with self._feed_lock:
            if self._feed is None or monotonic() >= self._expires:
                raw = await self._get(PLANNED)
                if not isinstance(raw, dict):
                    self._backoff()
                    raise ProviderError("Invalid schedule feed")
                self._feed = raw
                self._expires = monotonic() + UPDATE_INTERVAL.total_seconds()
            entry = self._feed.get(key)
            if entry is None:
                return Schedule(())
            return parse_schedule(entry)
