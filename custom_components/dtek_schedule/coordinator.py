"""Refresh an address mapping and consume the shared schedule feed."""

from logging import getLogger
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import BINDING_INTERVAL, DOMAIN, UPDATE_INTERVAL
from .provider import Provider, ProviderError, Schedule

_LOGGER = getLogger(__name__)


class ScheduleCoordinator(DataUpdateCoordinator[Schedule]):
    """Keep the current source mapping for a single config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, provider: Provider) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=UPDATE_INTERVAL, always_update=False,
        )
        self._provider = provider
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            entry_type=DeviceEntryType.SERVICE,
            name=entry.title,
        )
        self._street_id = entry.data["street_id"]
        self._house_id = entry.data["house_id"]
        self._key = ""
        self._binding_expires = 0.0

    async def _async_update_data(self) -> Schedule:
        try:
            if monotonic() >= self._binding_expires:
                self._key = await self._provider.resolve(self._street_id, self._house_id)
                self._binding_expires = monotonic() + BINDING_INTERVAL
            return await self._provider.schedule(self._key)
        except ProviderError as err:
            raise UpdateFailed(str(err)) from None
