"""Publication status for each day in Kyiv."""

from datetime import datetime, time, timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ScheduleConfigEntry
from .const import KYIV
from .coordinator import ScheduleCoordinator

STATES = ["published", "unpublished", "no_outages", "emergency", "unknown", "stale"]


async def async_setup_entry(
    hass: HomeAssistant, entry: ScheduleConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add today's and tomorrow's publication sensors."""
    async_add_entities([PublicationSensor(entry, offset) for offset in (0, 1)])


class PublicationSensor(CoordinatorEntity[ScheduleCoordinator], SensorEntity):
    """Show the status independently of the calendar's event count."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATES

    def __init__(self, entry: ScheduleConfigEntry, offset: int) -> None:
        super().__init__(entry.runtime_data)
        self._offset = offset
        self._attr_translation_key = "tomorrow" if offset else "today"
        self._attr_unique_id = f"{entry.entry_id}_{self._attr_translation_key}"
        self._attr_has_entity_name = True
        self._attr_device_info = self.coordinator.device_info

    @property
    def native_value(self) -> str:
        day = datetime.now(KYIV).date() + timedelta(days=self._offset)
        schedule = self.coordinator.data
        result = schedule.for_date(day) if schedule is not None else None
        if result is not None and (self.coordinator.stale or day in self.coordinator.stale_dates):
            return "stale"
        return result.status if result is not None else "unknown"

    async def async_added_to_hass(self) -> None:
        """Re-evaluate the local date at midnight without waiting for polling."""
        await super().async_added_to_hass()
        self._schedule_midnight()
        self.async_on_remove(lambda: self._cancel_midnight())

    @callback
    def _schedule_midnight(self) -> None:
        tomorrow = datetime.now(KYIV).date() + timedelta(days=1)
        self._cancel_midnight = async_track_point_in_time(
            self.hass, self._at_midnight, datetime.combine(tomorrow, time.min, KYIV)
        )

    @callback
    def _at_midnight(self, now: datetime) -> None:
        self.async_write_ha_state()
        self._schedule_midnight()
