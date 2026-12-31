"""The hub's radiator thermostat (LILJEBAGGE, #80) as a model of the dirigera library.

The library has none for deviceType "thermostat". The attribute names come from
the GET /v1/devices response in sanjoyg/dirigera_platform#211 (hub firmware
2.975.4, thermostat firmware 1.1.6).

Kept free of Home Assistant imports, like dirigera_lib_patch, which uses it.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from dirigera.devices.device import Attributes, Device
from dirigera.hub.abstract_smart_home_hub import AbstractSmartHomeHub


class ThermostatAttributes(Attributes):
    thermostat_local_temperature: Optional[float] = None
    thermostat_temperature_set_point: Optional[float] = None
    battery_percentage: Optional[int] = None


class Thermostat(Device):
    dirigera_client: AbstractSmartHomeHub
    attributes: ThermostatAttributes

    def set_setpoint(self, temperature: float) -> None:
        """Blocking: send the setpoint and keep it once the hub accepted it."""
        data = [{"attributes": {"thermostatTemperatureSetPoint": temperature}}]
        self.dirigera_client.patch(route=f"/devices/{self.id}", data=data)
        self.attributes.thermostat_temperature_set_point = temperature


def dict_to_thermostat(data: Dict[str, Any], dirigera_client: AbstractSmartHomeHub) -> Thermostat:
    return Thermostat(dirigeraClient=dirigera_client, **data)
