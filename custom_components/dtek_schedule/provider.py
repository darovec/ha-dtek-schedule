"""Provider interface and normalized schedules."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN


class ProviderError(Exception):
    """A sanitized source failure."""


class TemporaryProviderError(ProviderError):
    """A transient failure that may allow a cached schedule."""


class ProviderCooldown(TemporaryProviderError):
    """The provider is temporarily paused after a failed request."""


class AddressNotFound(ProviderError):
    """The source could not identify the configured address."""


def address_key(label: str) -> str:
    """Compare directory labels independently of case and spacing."""
    return " ".join(label.casefold().split())


@dataclass(frozen=True)
class AddressOption:
    id: str
    label: str


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    possible: bool


@dataclass(frozen=True)
class Day:
    date: date
    status: str
    windows: tuple[Window, ...] = ()


@dataclass(frozen=True)
class Schedule:
    days: tuple[Day, ...]

    def for_date(self, day: date) -> Day | None:
        return next((item for item in self.days if item.date == day), None)


class Provider(Protocol):
    @property
    def label(self) -> str: ...

    async def streets(self, query: str) -> list[AddressOption]: ...

    async def houses(self, street_id: str, query: str = "") -> list[AddressOption]: ...

    async def resolve(self, street_id: str, house_id: str) -> str: ...

    async def schedule(self, key: str) -> Schedule: ...


def providers(hass: HomeAssistant) -> dict[str, Provider]:
    """Return the shared built-in adapters."""
    from .yasno import Yasno

    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = {"yasno": Yasno(hass)}
    return hass.data[DOMAIN]


async def source_text(hass: HomeAssistant) -> dict[str, str]:
    """Load labels that are generated on the server in the system language."""
    return await async_get_translations(hass, hass.config.language, "common", {DOMAIN})
