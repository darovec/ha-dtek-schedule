"""Read-only calendar of published outage windows."""

from datetime import UTC, datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ScheduleConfigEntry
from .const import DOMAIN, KYIV
from .coordinator import ScheduleCoordinator
from .provider import Window, source_text


async def async_setup_entry(
    hass: HomeAssistant, entry: ScheduleConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the outage calendar."""
    async_add_entities([OutageCalendar(entry, await source_text(hass))])


class OutageCalendar(CoordinatorEntity[ScheduleCoordinator], CalendarEntity):
    """Expose current published windows as events."""

    _attr_has_entity_name = True
    _attr_translation_key = "outages"

    def __init__(self, entry: ScheduleConfigEntry, labels: dict[str, str]) -> None:
        super().__init__(entry.runtime_data)
        self._labels = labels
        self._attr_device_info = self.coordinator.device_info
        self._attr_unique_id = f"{entry.entry_id}_calendar"

    def _event(self, window: Window) -> CalendarEvent:
        key = "possible_outage" if window.possible else "scheduled_outage"
        default = "Possible outage" if window.possible else "Scheduled outage"
        summary = self._labels.get(f"component.{DOMAIN}.common.{key}", default)
        if self.coordinator.stale or window.start.astimezone(KYIV).date() in self.coordinator.stale_dates:
            suffix = self._labels.get(f"component.{DOMAIN}.common.cached", "cached")
            summary = f"{summary} ({suffix})"
        return CalendarEvent(
            start=window.start,
            end=window.end,
            summary=summary,
        )

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        return {"stale": self.coordinator.stale or bool(self.coordinator.stale_dates)}

    def _windows(self):
        if not self.available or self.coordinator.data is None:
            return
        today = datetime.now(KYIV).date()
        for day in sorted(self.coordinator.data.days, key=lambda item: item.date):
            if (day.date - today).days in (0, 1):
                yield from day.windows

    @property
    def event(self) -> CalendarEvent | None:
        now = datetime.now(UTC)
        return next((self._event(window) for window in self._windows() if window.end > now), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [
            self._event(window)
            for window in self._windows()
            if window.start < end_date and window.end > start_date
        ]
