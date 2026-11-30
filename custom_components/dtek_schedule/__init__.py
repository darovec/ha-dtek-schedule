"""DTEK Schedule integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .coordinator import ScheduleCoordinator
from .provider import providers
from .schedule_events import schedule_store

PLATFORMS = [Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.SENSOR]
type ScheduleConfigEntry = ConfigEntry[ScheduleCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: ScheduleConfigEntry) -> bool:
    """Start polling for the configured address."""
    provider = providers(hass).get(entry.data.get("source"))
    if provider is None:
        raise ConfigEntryError("Unsupported schedule source")
    coordinator = ScheduleCoordinator(hass, entry, provider)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_entities_ready()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ScheduleConfigEntry) -> bool:
    """Unload the entities and release their polling subscriptions."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ScheduleConfigEntry) -> None:
    """Delete the comparison baseline when the config entry is removed."""
    await schedule_store(hass, entry.entry_id).async_remove()
