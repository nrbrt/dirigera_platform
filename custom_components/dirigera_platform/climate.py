import logging

from homeassistant import config_entries, core

from .const import DOMAIN
from .thermostat import ikea_thermostat_climate

logger = logging.getLogger("custom_components.dirigera_platform")


async def async_setup_entry(
    hass: core.HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities,
):
    """Set up the radiator thermostats of a hub (#80)."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    thermostats = entry_data["gateway"].thermostats
    logger.debug(f"Found {len(thermostats)} thermostats to setup...")
    async_add_entities([ikea_thermostat_climate(device) for device in thermostats])

    # Register callback and known devices with discovery coordinator
    discovery = entry_data.get("discovery")
    if discovery:
        discovery.register_platform_callback("climate", async_add_entities)
        for device in thermostats:
            discovery.register_known_device(device._json_data.id)
