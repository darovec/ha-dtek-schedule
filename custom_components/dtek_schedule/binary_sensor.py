"""Report source update failures independently of the cached schedule."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ScheduleConfigEntry
from .coordinator import ScheduleCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ScheduleConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the source health diagnostic."""
    async_add_entities([UpdateProblem(entry)])


class UpdateProblem(CoordinatorEntity[ScheduleCoordinator], BinarySensorEntity):
    """Turn on when the most recent source update failed."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_translation_key = "update_problem"

    def __init__(self, entry: ScheduleConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_device_info = self.coordinator.device_info
        self._attr_unique_id = f"{entry.entry_id}_update_problem"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.stale or bool(self.coordinator.stale_dates) or not self.coordinator.last_update_success
