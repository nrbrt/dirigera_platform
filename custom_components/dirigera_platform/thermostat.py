"""Radiator thermostat: IKEA LILJEBAGGE, E2497 (#80).

The device as the hub reports it (thermostat_model.py) has no attribute for
off, nor one that tells whether the valve is open, so neither is offered: the
entity is always in heat mode and has no hvac_action.
"""
from __future__ import annotations

import logging

from homeassistant import core
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistantError

from .base_classes import ikea_base_device, ikea_base_device_sensor
from .thermostat_model import Thermostat

logger = logging.getLogger("custom_components.dirigera_platform")

# The hub reports neither the range nor the step. The range is what a tester
# reports in #80; the step is an assumption.
MIN_SETPOINT = 5.0
MAX_SETPOINT = 35.0
SETPOINT_STEP = 0.5


class ikea_thermostat_device(ikea_base_device):
    # Not polled, like every other type. Testers in #80 see a new setpoint
    # arrive within seconds; whether the hub also pushes the measured
    # temperature and the battery is NOT measured. The safety net
    # (hub_event_listener.SAFETY_NET_INTERVAL) catches what an event misses.

    def __init__(self, hass: core.HomeAssistant, hub, thermostat: Thermostat) -> None:
        super().__init__(hass, hub, thermostat, hub.get_thermostat_by_id)

    async def async_set_setpoint(self, temperature: float) -> None:
        try:
            await self._command(self._json_data.set_setpoint, temperature)
        except Exception as ex:
            logger.error(f"error encountered setting the temperature of {self.name}: {ex}")
            raise HomeAssistantError(f"The hub did not accept the temperature: {ex}") from ex


class ikea_thermostat_climate(ikea_base_device_sensor, ClimateEntity):
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_hvac_modes = [HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.HEAT
    _attr_min_temp = MIN_SETPOINT
    _attr_max_temp = MAX_SETPOINT
    _attr_target_temperature_step = SETPOINT_STEP

    def __init__(self, device: ikea_thermostat_device) -> None:
        # No suffix or name: the entity carries the name of the device.
        super().__init__(device)

    @property
    def native_current_temperature(self) -> float | None:
        return self._device.thermostat_local_temperature

    @property
    def native_target_temperature(self) -> float | None:
        return self._device.thermostat_temperature_set_point

    # The same three under the names Home Assistant uses before 2026.11. Newer
    # versions ignore these, without a warning, when the native ones are there.
    # Remove them once 2026.11 is the oldest version we support.
    _attr_temperature_unit = _attr_native_temperature_unit
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature

    async def async_set_temperature(self, **kwargs) -> None:
        # Home Assistant has checked the range; a call with only hvac_mode
        # carries no temperature and there is nothing to send for it.
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is not None:
            await self._device.async_set_setpoint(temperature)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Heat is the only mode, so there is nothing to change."""
