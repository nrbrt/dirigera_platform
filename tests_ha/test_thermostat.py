"""The LILJEBAGGE radiator thermostat (#80) in a real Home Assistant.

The device is the hub response from sanjoyg/dirigera_platform#211, completed
with the fields every hub device has. It has no relationId, like the six in the
diagnostics file in #80. No thermostat was at hand: the shape of an event is an
assumption, these tests check what happens with it.
"""
from __future__ import annotations

import copy

import pytest
from conftest import FIXTURES, deliver
from dirigera.hub.hub import Hub
from homeassistant.const import CONF_IP_ADDRESS
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from test_pins import ENTRY_DATA, HUB_IP

from custom_components.dirigera_platform import config_flow
from custom_components.dirigera_platform.const import (
    ALL_PLATFORMS,
    CONF_ENABLED_PLATFORMS,
    CONF_EXCLUDE_MATTER,
    DOMAIN,
    PLATFORMS_BEFORE_CLIMATE,
)

FIXTURE = sorted(FIXTURES.glob("*.json"))[0].stem
DEVICE_ID = "thermostat-01_1"
THERMOSTAT = {
    "id": DEVICE_ID,
    "type": "unknown",
    "deviceType": "thermostat",
    "createdAt": "2026-12-01T08:00:00.000Z",
    "lastSeen": "2026-12-01T09:00:00.000Z",
    "isReachable": True,
    "customIcon": "products_radiator_thermostat",
    "attributes": {
        "customName": "WC",
        "manufacturer": "IKEA of Sweden",
        "model": "LILJEBAGGE radiator thermostat",
        "productCode": "E2497",
        "firmwareVersion": "1.1.6",
        "hardwareVersion": "P2.3",
        "thermostatLocalTemperature": 18.6,
        "thermostatTemperatureSetPoint": 15,
        "thermostatActivePreset": "",
        "thermostatActiveSchedule": "",
        "thermostatKeypadLockout": "noLockout",
        "thermostatTemperatureDisplayMode": "celsius",
        "thermostatCalibrationStatus": "calibrated",
        "thermostatCalibrationError": "noError",
        "windowOpen": False,
        "batteryPercentage": 50,
        "otaStatus": "upToDate",
    },
    "capabilities": {
        "canSend": [],
        "canReceive": ["thermostatTemperatureSetPoint", "thermostatKeypadLockout", "customName", "windowOpen"],
    },
    "deviceSet": [],
    "remoteLinks": [],
}


async def _setup(hass, **options):
    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, **options}, unique_id=HUB_IP)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _event(**attributes):
    return {"type": "deviceStateChanged", "data": {
        "id": DEVICE_ID, "type": "unknown", "deviceType": "thermostat", "attributes": attributes}}


def _state(hass, domain="climate", suffix=""):
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, DEVICE_ID + suffix)
    return entity_id and hass.states.get(entity_id)


def _device(hass, entity_id):
    return dr.async_get(hass).async_get(er.async_get(hass).async_get(entity_id).device_id)


@pytest.fixture
async def climate(hass, fake_hub, captured_listener):
    """Set up with one thermostat; returns its entity_id."""
    fake_hub(FIXTURE).devices.append(copy.deepcopy(THERMOSTAT))
    await _setup(hass)
    return _state(hass).entity_id


@pytest.fixture
def patches(monkeypatch, climate):
    """The PATCH requests sent, as (route, data). After climate: making the
    fake hub replaces Hub.patch too."""
    sent = []
    monkeypatch.setattr(Hub, "patch", lambda self, route, data: sent.append((route, data)))
    return sent


async def _set_temperature(hass, entity_id, **data):
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": entity_id, **data}, blocking=True)


async def test_what_the_hub_reports(hass, climate):
    state = hass.states.get(climate)
    assert state.state == "heat"
    assert state.attributes["hvac_modes"] == ["heat"]
    assert state.attributes["current_temperature"] == 18.6
    assert state.attributes["temperature"] == 15
    assert state.attributes["target_temp_step"] == 0.5
    assert _state(hass, "sensor", "BP01").state == "50"
    device = _device(hass, climate)
    assert (device.name, device.model) == ("WC", "LILJEBAGGE radiator thermostat")


@pytest.mark.parametrize(("extra", "identifier"), [
    ({}, "thermostat-01_1"),  # what the hub reports today
    ({"relationId": "thermostat-01"}, "thermostat-01"),  # if it ever becomes part of a group
])
async def test_ids_stay_the_same(hass, fake_hub, captured_listener, extra, identifier):
    """History, automations and dashboards hang on these ids. The restructuring
    in 0.5 (#77) must not change them, so a failure here is not a reason to
    adjust the test."""
    fake_hub(FIXTURE).devices.append({**copy.deepcopy(THERMOSTAT), **extra})
    await _setup(hass)
    device = _device(hass, _state(hass).entity_id)
    assert device.identifiers == {(DOMAIN, identifier)}
    entities = er.async_entries_for_device(er.async_get(hass), device.id, include_disabled_entities=True)
    assert {(entity.domain, entity.unique_id) for entity in entities} == {
        ("climate", "thermostat-01_1"), ("sensor", "thermostat-01_1BP01")}


@pytest.mark.parametrize("temperature", [5, 21.5, 35])  # 5 and 35: the ends of the range
async def test_set_the_temperature(hass, patches, climate, temperature):
    await _set_temperature(hass, climate, temperature=temperature)
    assert patches == [(f"/devices/{DEVICE_ID}", [{"attributes": {"thermostatTemperatureSetPoint": temperature}}])]
    assert hass.states.get(climate).attributes["temperature"] == temperature


async def test_a_refused_command_leaves_the_setpoint(hass, climate, captured_listener, monkeypatch):
    def refuse(self, route, data):
        raise ValueError("400 Bad Request")

    monkeypatch.setattr(Hub, "patch", refuse)
    with pytest.raises(HomeAssistantError, match="400 Bad Request"):
        await _set_temperature(hass, climate, temperature=21.5)
    # Nothing is written after a failed command, so an event has to: it shows
    # what the model holds.
    deliver(captured_listener[0], _event(thermostatLocalTemperature=19))
    await hass.async_block_till_done()
    state = hass.states.get(climate)
    assert (state.attributes["current_temperature"], state.attributes["temperature"]) == (19, 15)


@pytest.mark.parametrize("temperature", [4, 36])
async def test_a_temperature_out_of_range_is_not_sent(hass, patches, climate, temperature):
    with pytest.raises(ServiceValidationError):
        await _set_temperature(hass, climate, temperature=temperature)
    assert patches == []


async def test_hub_events(hass, climate, captured_listener):
    deliver(captured_listener[0], _event(
        thermostatLocalTemperature=19.2, thermostatTemperatureSetPoint=20, batteryPercentage=49))
    await hass.async_block_till_done()
    state = hass.states.get(climate)
    assert (state.attributes["current_temperature"], state.attributes["temperature"]) == (19.2, 20)
    assert _state(hass, "sensor", "BP01").state == "49"
    deliver(captured_listener[0], {"type": "deviceStateChanged", "data": {
        "id": DEVICE_ID, "type": "unknown", "deviceType": "thermostat", "isReachable": False}})
    await hass.async_block_till_done()
    assert hass.states.get(climate).state == "unavailable"


async def test_update_entity_fetches_the_thermostat(hass, fake_hub, captured_listener):
    hub = fake_hub(FIXTURE)
    hub.devices.append(copy.deepcopy(THERMOSTAT))
    await _setup(hass)
    hub.devices[-1]["attributes"]["thermostatTemperatureSetPoint"] = 17
    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": _state(hass).entity_id}, blocking=True)
    assert _state(hass).attributes["temperature"] == 17


@pytest.mark.parametrize("missing", ["lastSeen", "remoteLinks", "capabilities", "attributes.hardwareVersion"])
async def test_a_thermostat_that_does_not_fit_the_model(hass, fake_hub, captured_listener, caplog, missing):
    """The other devices, a second thermostat included, are set up all the same."""
    hub = fake_hub(FIXTURE)
    odd = {**copy.deepcopy(THERMOSTAT), "id": "thermostat-02_1", "relationId": "thermostat-02"}
    *parents, field = missing.split(".")
    del (odd[parents[0]] if parents else odd)[field]
    hub.devices += [odd, copy.deepcopy(THERMOSTAT)]
    await _setup(hass)
    assert _state(hass).attributes["temperature"] == 15
    assert len(hass.states.async_entity_ids("climate")) == 1
    assert hass.states.async_entity_ids("light")
    warning = next(m for m in caplog.messages if m.startswith("Skipping a thermostat"))
    assert f"{missing}: Field required" in warning
    assert "WC" not in warning  # people paste this in a public issue


async def test_matter_exclusion_covers_the_thermostat(hass, fake_hub, captured_listener):
    matter = copy.deepcopy(THERMOSTAT)
    matter["attributes"].update(discriminator=-1, qrCode="", setupCode="")
    fake_hub(FIXTURE).devices.append(matter)
    await _setup(hass, **{CONF_EXCLUDE_MATTER: True})
    assert _state(hass) is None
    assert _state(hass, "sensor", "BP01") is None


async def test_paired_while_home_assistant_runs(hass, fake_hub, captured_listener):
    hub = fake_hub(FIXTURE)
    await _setup(hass)
    assert _state(hass) is None
    hub.devices.append(copy.deepcopy(THERMOSTAT))
    deliver(captured_listener[0], {"type": "deviceAdded", "data": {
        "id": DEVICE_ID, "type": "unknown", "deviceType": "thermostat"}})
    await hass.async_block_till_done()
    assert _state(hass).attributes["temperature"] == 15
    assert _state(hass, "sensor", "BP01").state == "50"


async def test_a_known_thermostat_is_not_added_again(hass, climate, captured_listener, caplog):
    deliver(captured_listener[0], {"type": "deviceAdded", "data": {
        "id": DEVICE_ID, "type": "unknown", "deviceType": "thermostat"}})
    await hass.async_block_till_done()
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize(("stored", "has_climate"), [
    (None, True),                                # never chosen: everything
    (sorted(PLATFORMS_BEFORE_CLIMATE), True),    # everything there was: the new one too
    (["light", "scene"], False),                 # a narrower choice stays as it is
])
async def test_an_entry_from_before_the_climate_platform(hass, fake_hub, captured_listener, stored, has_climate):
    fake_hub(FIXTURE).devices.append(copy.deepcopy(THERMOSTAT))
    entry = await _setup(hass, **({CONF_ENABLED_PLATFORMS: stored} if stored else {}))
    assert (_state(hass) is not None) is has_climate
    assert entry.minor_version == 2


@pytest.mark.parametrize(("chosen", "stored"), [
    (ALL_PLATFORMS, None),               # everything: no list, so later platforms come along
    (["climate", "light"], ["climate", "light"]),
])
async def test_what_the_options_form_stores(hass, fake_hub, captured_listener, monkeypatch, chosen, stored):
    fake_hub(FIXTURE)
    entry = await _setup(hass)
    monkeypatch.setattr(config_flow, "token_still_works", lambda ip, token: True)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_IP_ADDRESS: HUB_IP, CONF_ENABLED_PLATFORMS: chosen})
    await hass.async_block_till_done()
    assert entry.data.get(CONF_ENABLED_PLATFORMS) == stored


async def test_a_new_entry_with_everything_stores_no_list(hass, fake_hub, captured_listener, monkeypatch):
    fake_hub(FIXTURE)
    monkeypatch.setattr(config_flow, "get_dirigera_token_step_one", lambda ip: ("code", "verifier"))
    monkeypatch.setattr(config_flow, "get_dirigera_token_step_two", lambda ip, code, verifier: "token")
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    form = await hass.config_entries.flow.async_configure(form["flow_id"], {CONF_IP_ADDRESS: HUB_IP})
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert CONF_ENABLED_PLATFORMS not in result["data"]
    assert result["minor_version"] == 2


async def test_climate_deselected_later_stays_off(hass, fake_hub, captured_listener):
    """The migration runs once: it does not select climate again."""
    fake_hub(FIXTURE).devices.append(copy.deepcopy(THERMOSTAT))
    entry = await _setup(hass, **{CONF_ENABLED_PLATFORMS: sorted(PLATFORMS_BEFORE_CLIMATE)})
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_ENABLED_PLATFORMS: sorted(PLATFORMS_BEFORE_CLIMATE)})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    state = _state(hass)
    assert state is None or state.state == "unavailable"
