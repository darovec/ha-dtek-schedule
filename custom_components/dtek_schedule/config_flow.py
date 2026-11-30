"""Configure a source and a Kyiv address."""

import voluptuous as vol

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from .const import DOMAIN
from .provider import AddressOption, ProviderError, providers, source_text


def _choices(options: list[AddressOption]) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(
        options=[{"value": option.id, "label": option.label} for option in options],
    ))


class DtekScheduleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up or reconfigure an address after validating it with the source."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        return await self._source("user", user_input)

    async def async_step_reconfigure(self, user_input=None) -> ConfigFlowResult:
        return await self._source("reconfigure", user_input)

    async def _source(self, step_id, user_input) -> ConfigFlowResult:
        sources = providers(self.hass)
        if user_input and user_input["source"] in sources:
            self._source_id = user_input["source"]
            self._provider = sources[self._source_id]
            self._labels = await source_text(self.hass)
            return await self.async_step_search()
        default = (
            self._get_reconfigure_entry().data["source"]
            if step_id == "reconfigure"
            else next(iter(sources))
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({
                vol.Required("source", default=default): _choices(
                    [AddressOption(key, provider.label) for key, provider in sources.items()]
                ),
            }),
        )

    async def async_step_search(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input:
            query = user_input["query"].strip()
            if not 3 <= len(query) <= 100 or not query.isprintable():
                errors["query"] = "invalid_query"
            else:
                try:
                    streets = await self._provider.streets(query)
                except ProviderError:
                    errors["base"] = "cannot_connect"
                else:
                    if streets:
                        self._streets = {street.id: street for street in streets}
                        return await self.async_step_street()
                    errors["query"] = "no_results"
        return self.async_show_form(
            step_id="search",
            data_schema=vol.Schema({vol.Required("query"): str}),
            errors=errors,
            description_placeholders={"source": self._provider.label},
        )

    async def async_step_street(self, user_input=None) -> ConfigFlowResult:
        if user_input:
            street_id = user_input["street"]
            if street_id == "__search":
                return await self.async_step_search()
            if street_id in self._streets:
                self._street = self._streets[street_id]
                return await self.async_step_house_search({})
        return self.async_show_form(
            step_id="street",
            data_schema=vol.Schema({
                vol.Required("street"): _choices([
                    *self._streets.values(),
                    AddressOption("__search", self._labels.get(
                        f"component.{DOMAIN}.common.search_street", "Search again"
                    )),
                ]),
            }),
        )

    async def async_step_house_search(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            query = user_input.get("query", "").strip()
            if len(query) > 32 or (query and not query.isprintable()):
                errors["query"] = "invalid_house_query"
            else:
                try:
                    houses = await self._provider.houses(self._street.id, query)
                except ProviderError:
                    errors["base"] = "cannot_connect"
                else:
                    if houses:
                        self._houses = {house.id: house for house in houses}
                        return await self.async_step_house()
                    errors["query"] = "no_results"
        return self.async_show_form(
            step_id="house_search",
            data_schema=vol.Schema({vol.Optional("query"): str}),
            errors=errors,
        )

    async def async_step_house(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input:
            house_id = user_input["house"]
            if house_id == "__search":
                return await self.async_step_house_search()
            if house_id in self._houses:
                try:
                    key = await self._provider.resolve(self._street.id, house_id)
                    await self._provider.schedule(key)
                except ProviderError:
                    errors["base"] = "cannot_connect"
                else:
                    return await self._finish(house_id)
        return self.async_show_form(
            step_id="house",
            data_schema=vol.Schema({
                vol.Required("house"): _choices([
                    *self._houses.values(),
                    AddressOption("__search", self._labels.get(
                        f"component.{DOMAIN}.common.search_house", "Search by number"
                    )),
                ]),
            }),
            errors=errors,
        )

    async def _finish(self, house_id: str) -> ConfigFlowResult:
        data = {"source": self._source_id, "street_id": self._street.id, "house_id": house_id}
        unique_id = f"{self._source_id}:{self._street.id}:{house_id}"
        title = self._provider.label
        await self.async_set_unique_id(unique_id)
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            if entry.unique_id != unique_id:
                self._abort_if_unique_id_configured()
            return self.async_update_reload_and_abort(entry, unique_id=unique_id, title=title, data=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=title, data=data)
