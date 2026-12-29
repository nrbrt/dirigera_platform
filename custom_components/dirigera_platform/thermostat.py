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

# Not measured: the hub does not report the range or the step. Asked for in #80.
MIN_SETPOINT = 5.0
MAX_SETPOINT = 30.0
SETPOINT_STEP = 0.5


class ikea_thermostat_device(ikea_base_device):
    # Not polled, like every other type. Which values the hub pushes for a
    # thermostat is NOT measured; the safety net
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
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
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
    def current_temperature(self) -> float | None:
        return self._device.thermostat_local_temperature

    @property
    def target_temperature(self) -> float | None:
        return self._device.thermostat_temperature_set_point

    async def async_set_temperature(self, **kwargs) -> None:
        # Home Assistant has checked the range; a call with only hvac_mode
        # carries no temperature and there is nothing to send for it.
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is not None:
            await self._device.async_set_setpoint(temperature)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Heat is the only mode, so there is nothing to change."""
