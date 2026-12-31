import logging

from .dirigera_lib_patch import HubX

from .base_classes import (
    battery_percentage_sensor,
    ikea_alpstuga_co2,
    ikea_vindstyrka_temperature,
    ikea_vindstyrka_humidity,
    ikea_vindstyrka_pm25,
    ikea_vindstyrka_voc_index,
    WhichPM25,
    ikea_starkvind_air_purifier_sensor,
    ikea_light_sensor_lux,
    current_amps_sensor ,
    current_active_power_sensor,
    current_voltage_sensor,
    total_energy_consumed_sensor,
    energy_consumed_at_last_reset_sensor,
    total_energy_consumed_last_updated_sensor,
    time_of_last_energy_reset_sensor
)
from .ikea_gateway import ikea_gateway
from .compat import MICROGRAMS_PER_CUBIC_METER

from homeassistant import config_entries, core
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import CONF_IP_ADDRESS, CONF_TOKEN, UnitOfTime
from homeassistant.core import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from .const import CONF_EXCLUDE_MATTER, DEFAULT_EXCLUDE_MATTER, DOMAIN, PLATFORM, DISCOVERY_COORDINATOR, CONF_POWER_PUSH_THROTTLE, DEFAULT_POWER_PUSH_THROTTLE
from .hub_event_listener import hub_event_listener, registry_entry

logger = logging.getLogger("custom_components.dirigera_platform")

async def async_setup_entry(
    hass: core.HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities,
):
    """Setup sensors from a config entry created in the integrations UI."""
    logger.debug("Staring async_setup_entry in SENSOR...")

    config = hass.data[DOMAIN][config_entry.entry_id]

    hub = HubX(
        config[CONF_TOKEN],
        config[CONF_IP_ADDRESS],
        exclude_matter=config.get(CONF_EXCLUDE_MATTER, DEFAULT_EXCLUDE_MATTER),
    )

    platform: ikea_gateway = hass.data[DOMAIN][config_entry.entry_id]["gateway"]

    # Precuationary delete all empty scenes
    if len(platform.empty_scenes) > 0:
        await hass.async_add_executor_job(hub.delete_empty_scenes)

    # Power-sensor push throttle (#40); configurable via the integration options.
    power_push_throttle = config_entry.data.get(CONF_POWER_PUSH_THROTTLE, DEFAULT_POWER_PUSH_THROTTLE)

    await add_controllers_sensors(hass, async_add_entities, hub, platform.controllers)
    await add_environment_sensors(async_add_entities, platform.environment_sensors, power_push_throttle)
    await add_outlet_power_attrs(async_add_entities, platform.outlets, power_push_throttle)

    # Add light sensor illuminance entities (MYGGSPRAY)
    light_sensor_entities = [ikea_light_sensor_lux(x) for x in platform.light_sensors]
    logger.debug(f"Found {len(light_sensor_entities)} light sensor entities...")
    async_add_entities(light_sensor_entities)

    # Add battery sensors
    # MYGGSPRAY exposes occupancySensor + lightSensor as a split-device sharing
    # relation_id; both report battery. Emit the battery once, from the motion side.
    motion_relation_ids = {
        s._json_data.relation_id for s in platform.motion_sensors
        if s._json_data.relation_id
    }
    battery_sensors = []
    battery_sensors.extend([battery_percentage_sensor(x) for x in platform.motion_sensors])
    battery_sensors.extend([battery_percentage_sensor(x) for x in platform.open_close_sensors])
    battery_sensors.extend([battery_percentage_sensor(x) for x in platform.water_sensors])
    battery_sensors.extend([
        battery_percentage_sensor(x) for x in platform.light_sensors
        if getattr(x, "battery_percentage", None) is not None
        and x._json_data.relation_id not in motion_relation_ids
    ])
    battery_sensors.extend([battery_percentage_sensor(x) for x in platform.environment_sensors if getattr(x,"battery_percentage",None) is not None])
    battery_sensors.extend([battery_percentage_sensor(x) for x in platform.blinds if getattr(x,"battery_percentage",None) is not None])
    battery_sensors.extend([battery_percentage_sensor(x) for x in platform.thermostats if x.battery_percentage is not None])

    logger.debug(f"Found {len(battery_sensors)} battery sensors...")
    async_add_entities(battery_sensors)

    await add_air_purifier_sensors(async_add_entities, platform.air_purifiers)

    # Register callback and known devices with discovery coordinator
    discovery = hass.data[DOMAIN][config_entry.entry_id].get("discovery")
    if discovery:
        discovery.register_platform_callback("sensor", async_add_entities)
        # A plug paired at runtime only gets its switch from discovery; the
        # power/energy sensors are built here at startup, so hand discovery the
        # same builder. Without it a new GRILLPLATS showed no energy until the
        # next restart.
        discovery.register_companion_factory(
            "outlet",
            lambda wrapper: build_outlet_power_entities([wrapper], power_push_throttle),
        )
        for sensor in platform.environment_sensors:
            discovery.register_known_device(sensor._json_data.id)
        for sensor in platform.light_sensors:
            discovery.register_known_device(sensor._json_data.id)
        for controller in platform.controllers:
            discovery.register_known_device(controller._json_data.id)
        total = len(platform.environment_sensors) + len(platform.light_sensors) + len(platform.controllers)
        logger.debug(f"Registered {total} sensors with discovery coordinator")

    logger.debug("sensor Complete async_setup_entry")

async def add_environment_sensors(async_add_entities, env_devices, push_throttle=None):
    env_sensors = []
    for env_device in env_devices:
        # For each device setup up multiple entities
        # Some non IKEA environment sensors only have some of the attributes
        # hence check if it exists and then add
        if getattr(env_device,"current_temperature", None) is not None:
            env_sensors.append(ikea_vindstyrka_temperature(env_device))
        if getattr(env_device,"current_r_h", None) is not None:
            env_sensors.append(ikea_vindstyrka_humidity(env_device))
        if getattr(env_device,"current_p_m25", None) is not None:
            env_sensors.append(ikea_vindstyrka_pm25(env_device, WhichPM25.CURRENT))
        if getattr(env_device,"max_measured_p_m25", None) is not None:
            env_sensors.append(ikea_vindstyrka_pm25(env_device, WhichPM25.MAX))
        if getattr(env_device,"min_measured_p_m25", None) is not None:
            env_sensors.append(ikea_vindstyrka_pm25(env_device, WhichPM25.MIN))
        if getattr(env_device,"voc_index", None) is not None:
            env_sensors.append(ikea_vindstyrka_voc_index(env_device))
        if getattr(env_device,"current_c_o2", None) is not None:
            env_sensors.append(ikea_alpstuga_co2(env_device))

    # #40: the push-driven env sensors (temp / RH / current PM2.5 / VOC / CO2)
    # carry a class-default throttle; honour the configured interval here too,
    # mirroring the outlet power sensors. MIN/MAX PM2.5 are the fixed range of
    # the sensor and not polled (#207); they are written with the other
    # entities of the device (events, the safety net), throttled the same.
    if push_throttle is not None:
        for entity in env_sensors:
            entity._ha_push_throttle_seconds = push_throttle

    logger.debug("Found {} env entities to setup...".format(len(env_sensors)))

    async_add_entities(env_sensors)

async def add_outlet_power_attrs(async_add_entities, outlets, push_throttle=None):
    power_entities = build_outlet_power_entities(outlets, push_throttle)
    logger.debug(f"Found {len(power_entities)}, power attribute sensors for outlets")
    async_add_entities(power_entities)

def build_outlet_power_entities(outlets, push_throttle=None):
    """Build the power/energy sensors for outlets that report them.

    Shared by the startup path and by runtime discovery, so a plug paired
    while HA is running gets the same sensors as one present at startup.
    """
    power_entities = []
    # Explicit attr -> entity class map (used to be an eval on the attr name)
    power_attr_sensors = {
        "current_amps": current_amps_sensor,
        "current_active_power": current_active_power_sensor,
        "current_voltage": current_voltage_sensor,
        "total_energy_consumed": total_energy_consumed_sensor,
        "energy_consumed_at_last_reset": energy_consumed_at_last_reset_sensor,
        "time_of_last_energy_reset": time_of_last_energy_reset_sensor,
        "total_energy_consumed_last_updated": total_energy_consumed_last_updated_sensor,
    }
    # These ride the high-frequency (~8s) WebSocket push; throttle their HA
    # state pushes to spare the recorder (#40). The others (energy totals etc.)
    # change rarely and are left unthrottled.
    throttled_attrs = {"current_amps", "current_active_power", "current_voltage"}
    # Some outlets like INSPELNING Smart plug have ability to report power, so add those as well
    logger.debug("Looking for extra attributes of power/current/voltage in outlet....")
    for outlet in outlets:
        for attr, sensor_cls in power_attr_sensors.items():
            if getattr(outlet._json_data.attributes, attr, None) is not None:
                entity = sensor_cls(outlet)
                if push_throttle is not None and attr in throttled_attrs:
                    entity._ha_push_throttle_seconds = push_throttle
                power_entities.append(entity)
    return power_entities

async def add_air_purifier_sensors(async_add_entities, air_purifiers):
    #Now Air Purifier Sensors
    air_purifier_entities = []
    for air_purifier in air_purifiers:
        air_purifier_entities.append(
            ikea_starkvind_air_purifier_sensor(
                device=air_purifier,
                prefix="Filter Lifetime",
                device_class=SensorDeviceClass.DURATION,
                native_value_prop="filter_lifetime",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                icon_name="mdi:clock-time-eleven-outline",
            )
        )

        air_purifier_entities.append(
            ikea_starkvind_air_purifier_sensor(
                device=air_purifier,
                prefix="Filter Elapsed Time",
                device_class=SensorDeviceClass.DURATION,
                native_value_prop="filter_elapsed_time",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                icon_name="mdi:timelapse",
            )
        )

        air_purifier_entities.append(
            ikea_starkvind_air_purifier_sensor(
                device=air_purifier,
                prefix="Current pm25",
                device_class=SensorDeviceClass.PM25,
                native_value_prop="current_p_m25",
                native_unit_of_measurement=MICROGRAMS_PER_CUBIC_METER,
                icon_name="mdi:molecule",
            )
        )

        air_purifier_entities.append(
            ikea_starkvind_air_purifier_sensor(
                device=air_purifier,
                prefix="Motor Runtime",
                device_class=SensorDeviceClass.DURATION,
                native_value_prop="motor_runtime",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                icon_name="mdi:run-fast",
            )
        )

    async_add_entities(air_purifier_entities)

async def add_controllers_sensors(hass, async_add_entities, hub, controllers):
    logger.debug("Starting to add controller sensors...")
    # Multi-button controllers (BILRESA, SOMRIG, RODRET, STYRBAR, ...) are
    # returned by the hub as N separate controller devices that share a
    # relation_id. Each half still needs its own empty scene so that its
    # own button presses generate remotePressEvents.
    for controller in controllers:
        clicks_supported = controller._json_data.capabilities.can_send
        clicks_supported = [ x for x in clicks_supported if x.endswith("Press") ]

        if len(clicks_supported) == 0:
            logger.debug(f"Controller {controller._json_data.id} has no press capabilities in can_send: {controller._json_data.capabilities.can_send} - will still register for remotePressEvent")
        else:
            logger.debug(f"Will be creating empty scene for {controller._json_data.id}")
            await hass.async_add_executor_job(hub.create_empty_scene,controller._json_data.id, clicks_supported)

    # Group by physical device and elect one primary per group: only the
    # primary becomes an HA entity. Rebind the other halves' device_registry
    # entries to the primary so that remotePressEvents arriving for *their*
    # dirigera id still resolve to an HA-registered entity (needed for
    # entity.registry_entry.device_id / entity_id in hub_event_listener).
    groups = {}
    for controller in controllers:
        groups.setdefault(controller.device_identifier, []).append(controller)

    controller_entities = []
    for group in groups.values():
        primary = next(
            (c for c in group
             if getattr(c._json_data.attributes, "battery_percentage", None) is not None),
            None,
        )
        if primary is None:
            continue
        controller_entities.append(primary)
        for other in group:
            if other is primary:
                continue
            hub_event_listener.device_registry.setdefault(primary._hub.websocket_base_url, {})[other._json_data.id] = registry_entry(primary)

    logger.debug("Found {} controller devices to setup...".format(len(controller_entities)))
    async_add_entities(controller_entities)