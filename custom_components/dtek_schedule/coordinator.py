"""Refresh an address mapping and consume the shared schedule feed."""

from datetime import date, datetime, timedelta
from logging import getLogger
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import BINDING_INTERVAL, DOMAIN, KYIV, UPDATE_INTERVAL
from .provider import (
    AddressNotFound,
    AddressOption,
    Provider,
    ProviderError,
    Schedule,
    address_key,
)

from .schedule_events import EVENT_SCHEDULE_UPDATED, ScheduleHistory

_LOGGER = getLogger(__name__)


def _match_address(options: list[AddressOption], label: str) -> str:
    matches = [option.id for option in options if address_key(option.label) == address_key(label)]
    if len(matches) != 1:
        raise AddressNotFound("Address missing or ambiguous in source directory")
    return matches[0]


class ScheduleCoordinator(DataUpdateCoordinator[Schedule]):
    """Keep the current source mapping for a single config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, provider: Provider) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self._provider = provider
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            entry_type=DeviceEntryType.SERVICE,
            name=entry.title,
        )
        self._street_id = entry.data["street_id"]
        self._house_id = entry.data["house_id"]
        self._street_name = entry.data.get("street_name")
        self._house_number = entry.data.get("house_number")
        self._key = ""
        self._binding_expires = 0.0
        self._schedule_key = ""
        self.stale = False
        self.stale_dates: set[date] = set()
        self._history = ScheduleHistory(hass, entry) if entry.data.get("source") == "yasno" else None
        self._pending_events: list[dict] = []
        self._entities_ready = False

    async def _async_setup(self) -> None:
        if self._history is not None:
            await self._history.load()

    @callback
    def async_entities_ready(self) -> None:
        if self.config_entry is not None:
            cancel = async_at_started(self.hass, self._async_enable_events)
            if cancel is not None:
                self.config_entry.async_on_unload(cancel)

    @callback
    def _async_enable_events(self, _hass: HomeAssistant) -> None:
        self._entities_ready = True
        self._async_fire_events()

    @callback
    def _async_fire_events(self) -> None:
        for event in self._pending_events:
            self.hass.bus.async_fire(EVENT_SCHEDULE_UPDATED, event)
        self._pending_events.clear()

    @callback
    def async_update_listeners(self) -> None:
        super().async_update_listeners()
        if self._entities_ready:
            self._async_fire_events()

    async def _async_update_data(self) -> Schedule:
        try:
            if monotonic() >= self._binding_expires:
                self._key = await self._resolve()
                self._binding_expires = monotonic() + BINDING_INTERVAL
            schedule = await self._provider.schedule(self._key)
        except ProviderError as err:
            if self.data is None or not self.data.days or self._schedule_key != self._key:
                raise UpdateFailed(str(err)) from None
            if not self.stale:
                _LOGGER.warning("Using cached schedule after a source failure: %s", err)
            self.stale = True
            return self.data
        self.stale = False
        self.stale_dates = set()
        self._schedule_key = self._key
        if self._history is None:
            return schedule

        today = datetime.now(KYIV).date()
        previous = self._history.days or {}
        self._pending_events.extend(await self._history.update(schedule.days, today, self._key))
        days = {day.date: day for day in schedule.days}
        for date_key in (today, today + timedelta(days=1)):
            old, incoming = previous.get(date_key), days.get(date_key)
            if old and (incoming is None or incoming.status == "unknown"):
                days[date_key] = old
                self.stale_dates.add(date_key)
        return Schedule(tuple(days[key] for key in sorted(days)))

    async def _resolve(self) -> str:
        if self._street_name and self._house_number:
            streets = await self._provider.streets(self._street_name)
            street_id = _match_address(streets, self._street_name)
            houses = await self._provider.houses(street_id, self._house_number)
            house_id = _match_address(houses, self._house_number)
            return await self._provider.resolve(street_id, house_id)
        try:
            return await self._provider.resolve(self._street_id, self._house_id)
        except AddressNotFound:
            raise AddressNotFound("Saved address IDs are no longer valid; reconfigure the integration") from None
