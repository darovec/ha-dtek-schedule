"""Schedule transitions, persistence, and coordinator delivery."""

from datetime import date, datetime, time, timedelta
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.dtek_schedule.const import KYIV
from custom_components.dtek_schedule.coordinator import ScheduleCoordinator
from custom_components.dtek_schedule.provider import Day, ProviderError, Schedule, Window
from custom_components.dtek_schedule.schedule_events import (
    EVENT_SCHEDULE_UPDATED,
    ScheduleHistory,
    compare,
)
from custom_components.dtek_schedule.yasno import parse_schedule

TODAY = date(2026, 11, 30)
TOMORROW = TODAY + timedelta(days=1)


def plan(*ranges, day=TODAY):
    return Day(day, "published", tuple(
        Window(datetime.combine(day, time(start), KYIV), datetime.combine(day, time(end), KYIV), possible)
        for start, end, possible in ranges
    ))


def compare_days(previous, *days, today=TODAY):
    return compare(previous, days, today, "entry", "4.1")


class ScheduleChanges(TestCase):
    def test_initial_baseline(self):
        baseline, events = compare_days(None, plan((8, 12, False)))
        self.assertIn(TODAY, baseline)
        self.assertEqual(events, [])

    def test_publication(self):
        for day in (plan((8, 12, False), day=TOMORROW), Day(TOMORROW, "no_outages")):
            with self.subTest(day=day):
                _, events = compare_days({TOMORROW: Day(TOMORROW, "unpublished")}, day)
                self.assertEqual(events[0]["change_type"], "published")
                self.assertEqual(events[0]["group"], "4.1")
                if day.status == "no_outages":
                    self.assertEqual((events[0]["outage_minutes"], events[0]["available_minutes"]), (0, 1440))

    def test_interval_changes(self):
        old, _ = compare_days(None, plan((8, 12, False), (18, 22, False)))
        for ranges, added, removed in (
            (((8, 12, False), (18, 23, False)), 1, 1),
            (((8, 12, False), (14, 16, False), (18, 22, False)), 1, 0),
            (((8, 12, False),), 0, 1),
            (((8, 12, True), (18, 22, False)), 1, 1),
        ):
            with self.subTest(ranges=ranges):
                _, (event,) = compare_days(old, plan(*ranges))
                self.assertEqual(event["change_type"], "updated")
                self.assertEqual(len(event["added_intervals"]), added)
                self.assertEqual(len(event["removed_intervals"]), removed)
                self.assertTrue(event["new_intervals"][0]["start"].endswith("+02:00"))

    def test_equivalent_intervals(self):
        old, _ = compare_days(None, plan((8, 12, False), (18, 22, False)))
        for ranges in (
            ((8, 12, False), (18, 22, False)),
            ((18, 22, False), (8, 12, False)),
            ((8, 12, False), (8, 12, False), (18, 22, False)),
            ((8, 10, False), (9, 11, False), (11, 12, False), (18, 22, False)),
        ):
            with self.subTest(ranges=ranges):
                self.assertEqual(compare_days(old, plan(*ranges))[1], [])

    def test_provider_accepts_reordered_duplicate_slots(self):
        slots = [
            {"start": 0, "end": 480, "type": "NotPlanned"},
            {"start": 480, "end": 720, "type": "Definite"},
            {"start": 720, "end": 1440, "type": "NotPlanned"},
        ]
        day = {"date": "2026-11-30T00:00:00+02:00", "status": "ScheduleApplies"}
        before = parse_schedule({"today": {**day, "slots": slots}, "updatedOn": "old"})
        after = parse_schedule({"today": {**day, "slots": [*reversed(slots), slots[1]]}, "updatedOn": "new"})
        self.assertEqual(before, after)

    def test_cancel_emergency_restore_withdraw(self):
        baseline, _ = compare_days(None, plan((8, 12, False)))
        for status, kind in (
            ("no_outages", "cancelled"), ("emergency", "emergency"),
            ("no_outages", "restored"), ("withdrawn", "withdrawn"),
        ):
            baseline, (event,) = compare_days(baseline, Day(TODAY, status))
            self.assertEqual(event["change_type"], kind)
            if status in {"emergency", "withdrawn"}:
                self.assertIsNone(event["outage_minutes"])
                self.assertIsNone(event["available_minutes"])

    def test_unverified_data_does_not_erase_baseline(self):
        baseline, _ = compare_days(None, plan((8, 12, False)))
        for days in ((), (Day(TODAY, "unknown"),), (Day(TODAY, "unpublished"),)):
            self.assertEqual(compare_days(baseline, *days), (baseline, []))

    def test_midnight_rollover(self):
        tomorrow = plan((8, 12, False), day=TOMORROW)
        baseline, _ = compare_days(None, plan((8, 12, False)), tomorrow)
        self.assertEqual(compare_days(baseline, tomorrow, today=TOMORROW), ({TOMORROW: baseline[TOMORROW]}, []))

    def test_both_days_change(self):
        baseline, _ = compare_days(None, plan((8, 12, False)), plan((8, 12, False), day=TOMORROW))
        _, events = compare_days(baseline, plan((8, 13, False)), plan((8, 13, False), day=TOMORROW))
        self.assertEqual([event["date"] for event in events], [TODAY.isoformat(), TOMORROW.isoformat()])

    def test_daylight_saving_and_clamping(self):
        for day, minutes in ((date(2026, 3, 29), 1380), (date(2026, 10, 25), 1500)):
            with self.subTest(day=day):
                start = datetime.combine(day - timedelta(days=1), time(23), KYIV)
                end = datetime.combine(day + timedelta(days=1), time(1), KYIV)
                _, (event,) = compare_days({}, Day(day, "published", (Window(start, end, False),)), today=day)
                self.assertEqual((event["outage_minutes"], event["available_minutes"]), (minutes, 0))
                self.assertIn("T00:00:00", event["new_intervals"][0]["start"])


class ScheduleLifecycle(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.hass = HomeAssistant(directory.name)

    def entry(self, entry_id="one"):
        return SimpleNamespace(
            entry_id=entry_id, unique_id=entry_id, title="YASNO",
            async_on_unload=lambda _: None, pref_disable_polling=False,
            data={"source": "yasno", "street_id": "1", "house_id": "2"},
        )

    async def test_store_restart_and_entries(self):
        first = ScheduleHistory(self.hass, self.entry())
        self.assertEqual(await first.update((plan((8, 12, False)),), TODAY, "4.1"), [])
        restarted = ScheduleHistory(self.hass, self.entry())
        await restarted.load()
        self.assertEqual(await restarted.update((plan((8, 12, False)),), TODAY, "4.1"), [])
        other = ScheduleHistory(self.hass, self.entry("two"))
        await other.load()
        self.assertEqual(await other.update((plan((8, 13, False)),), TODAY, "4.1"), [])
        event, = await restarted.update((plan((8, 13, False)),), TODAY, "4.1")
        self.assertEqual(event["config_entry_id"], "one")
        self.assertEqual(event["change_type"], "updated")

    async def test_error_recovery_and_event_order(self):
        provider = AsyncMock()
        provider.resolve.return_value = "4.1"
        provider.schedule.side_effect = [
            Schedule((plan((8, 12, False)),)), ProviderError("request failed"),
            Schedule((plan((8, 12, False)),)), ProviderError("bad JSON"),
            Schedule((plan((8, 13, False)),)),
        ]
        coordinator = ScheduleCoordinator(self.hass, self.entry(), provider)
        observed = []
        state_written = []
        coordinator.async_add_listener(lambda: state_written.append(coordinator.data))
        self.hass.bus.async_listen(EVENT_SCHEDULE_UPDATED, lambda event: observed.append((event.data, state_written[-1])))
        coordinator._async_enable_events(self.hass)
        with patch("custom_components.dtek_schedule.coordinator.datetime") as clock:
            clock.now.return_value = datetime.combine(TODAY, time(12), KYIV)
            for _ in range(5):
                await coordinator.async_refresh()
            await self.hass.async_block_till_done()
        (event, state), = observed
        self.assertEqual(event["change_type"], "updated")
        self.assertEqual(state.days[0], plan((8, 13, False)))
