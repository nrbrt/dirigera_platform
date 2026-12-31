import logging
import string
from typing import Any, Dict

from dirigera.hub.auth import get_token, random_code, send_challenge
import voluptuous as vol

from homeassistant import config_entries, core
from homeassistant.components.light import PLATFORM_SCHEMA
from homeassistant.const import CONF_IP_ADDRESS, CONF_TOKEN
from homeassistant.core import callback
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    DOMAIN,
    CONF_DEVICE_SET_MODE,
    DEFAULT_DEVICE_SET_MODE,
    DEVICE_SET_MODES,
    CONF_POWER_PUSH_THROTTLE,
    CONF_ENABLED_PLATFORMS,
    DEFAULT_ENABLED_PLATFORMS,
    platform_choice,
    CONF_EXCLUDE_MATTER,
    DEFAULT_EXCLUDE_MATTER,
    PLATFORM_LABELS,
    DEFAULT_POWER_PUSH_THROTTLE,
)
from .device_sets import resolve_device_set_mode

# The labels are translated: strings.json, selector.device_set_mode.
DEVICE_SET_MODE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=list(DEVICE_SET_MODES),
        translation_key=CONF_DEVICE_SET_MODE,
        mode=SelectSelectorMode.DROPDOWN,
    )
)

logger = logging.getLogger("custom_components.dirigera_platform")

HUB_SCHEMA = vol.Schema({
    vol.Required(CONF_IP_ADDRESS): cv.string,
    # How lights that belong to an IKEA device set are imported.
    vol.Optional(CONF_DEVICE_SET_MODE, default=DEFAULT_DEVICE_SET_MODE): DEVICE_SET_MODE_SELECTOR,
    vol.Optional(CONF_POWER_PUSH_THROTTLE, default=DEFAULT_POWER_PUSH_THROTTLE): vol.All(vol.Coerce(int), vol.Range(min=0)),
    # Issue #47: pick which platforms to import. Everything is selected by
    # default, so a user who never touches this sees no change.
    vol.Optional(CONF_ENABLED_PLATFORMS, default=DEFAULT_ENABLED_PLATFORMS): cv.multi_select(PLATFORM_LABELS),
    # Issue #49: skip the devices the hub commissioned over Matter, for
    # people who already import those through the Matter integration.
    vol.Optional(CONF_EXCLUDE_MATTER, default=DEFAULT_EXCLUDE_MATTER): cv.boolean,
    })

NULL_SCHEMA = vol.Schema({})


def options_schema(data: Dict[str, Any]) -> vol.Schema:
    """HUB_SCHEMA with the entry's current values filled in.

    The options screen used to show an empty IP field, so every visit meant
    typing the address again even when nothing about the hub had changed.
    """
    return vol.Schema({
        vol.Required(CONF_IP_ADDRESS, default=data.get(CONF_IP_ADDRESS, "")): cv.string,
        # An entry without the option shows what it gets: sets with lights.
        vol.Optional(
            CONF_DEVICE_SET_MODE,
            default=resolve_device_set_mode(data),
        ): DEVICE_SET_MODE_SELECTOR,
        vol.Optional(
            CONF_POWER_PUSH_THROTTLE,
            default=data.get(CONF_POWER_PUSH_THROTTLE, DEFAULT_POWER_PUSH_THROTTLE),
        ): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional(
            CONF_ENABLED_PLATFORMS,
            default=data.get(CONF_ENABLED_PLATFORMS, DEFAULT_ENABLED_PLATFORMS),
        ): cv.multi_select(PLATFORM_LABELS),
        vol.Optional(
            CONF_EXCLUDE_MATTER,
            default=data.get(CONF_EXCLUDE_MATTER, DEFAULT_EXCLUDE_MATTER),
        ): cv.boolean,
    })


def token_still_works(ip: str, token: str) -> bool:
    """Whether the stored token still authenticates against the hub.

    Runs in the executor: it does blocking HTTP. get_scenes() is the smallest
    authenticated call the integration already makes during setup.
    """
    try:
        from .dirigera_lib_patch import HubX

        HubX(token, ip).get_scenes()
        return True
    except Exception as ex:  # noqa: BLE001 - any failure means: pair again
        logger.debug("Stored token did not work, falling back to pairing: %s", ex)
        return False


def get_dirigera_token_step_one(ip_address):
    logger.debug("In generate token step one ")
    ALPHABET = f"_-~.{string.ascii_letters}{string.digits}"
    CODE_LENGTH = 128
    code_verifier = random_code(ALPHABET, CODE_LENGTH)
    code = send_challenge(ip_address, code_verifier)
    logger.debug("returning from generate token step one")
    return code, code_verifier


def get_dirigera_token_step_two(ip_address, code, code_verifier):
    logger.debug("in generated token step two ")
    token = get_token(ip_address, code, code_verifier)
    logger.debug("returning from generate token step two")
    return token


class dirigera_platform_config_flow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    # 2: the climate platform, see async_migrate_entry in __init__.py
    MINOR_VERSION = 2

    def __init__(self):
        self.ip = None
        self.code = None
        self.device_set_mode = DEFAULT_DEVICE_SET_MODE
        self.power_push_throttle = DEFAULT_POWER_PUSH_THROTTLE
        self.code_verifier = None

    async def async_step_user(
        self, user_input: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        logger.debug("CONFIG async_step_user called....")

        errors: Dict[str, str] = {}

        if user_input is not None and CONF_IP_ADDRESS in user_input:
            logger.debug("async step init user input is not none...")
            logger.debug("user_input is ")
            logger.debug(user_input)

            self.ip = user_input[CONF_IP_ADDRESS]
            self.device_set_mode = user_input.get(CONF_DEVICE_SET_MODE, DEFAULT_DEVICE_SET_MODE)
            self.power_push_throttle = user_input.get(CONF_POWER_PUSH_THROTTLE, DEFAULT_POWER_PUSH_THROTTLE)
            self.enabled_platforms = user_input.get(CONF_ENABLED_PLATFORMS, DEFAULT_ENABLED_PLATFORMS)
            self.exclude_matter = user_input.get(CONF_EXCLUDE_MATTER, DEFAULT_EXCLUDE_MATTER)

            if self.ip is None or len(self.ip.strip()) == 0:
                logger.debug("IP specified is blank...")
                errors["base"] = "ip_not_specified"
            else:
                # issue #39: prevent adding the same hub twice. Two config
                # entries for one hub race on the shared device-gateway at
                # startup, leaving entities missing non-deterministically.
                await self.async_set_unique_id(self.ip)
                self._abort_if_unique_id_configured()
                try:
                    logger.debug("Moving to second step....")
                    (
                        self.code,
                        self.code_verifier,
                    ) = await core.async_get_hass().async_add_executor_job(
                        get_dirigera_token_step_one, self.ip
                    )
                    return self.async_show_form(
                        step_id="action", data_schema=NULL_SCHEMA, errors=errors
                    )
                except Exception as ex:
                    logger.error("Failed to connect to dirigera hub")
                    logger.error(ex)
                    errors["base"] = "hub_connection_fail"

        return self.async_show_form(
            step_id="user", data_schema=HUB_SCHEMA, errors=errors
        )

    async def async_step_action(
        self, user_input: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        logger.debug("CONFIG async_step_action called....")
        # Since IP is specified we will try and get the auth token an set that up in
        # the config for use at a later time
        errors: Dict[str, str] = {}
        logger.debug("ip {}".format(self.ip))

        # Try and get the token step_2
        try:
            token = await core.async_get_hass().async_add_executor_job(
                get_dirigera_token_step_two, self.ip, self.code, self.code_verifier
            )
            logger.info("Successful generating token")

            user_input[CONF_IP_ADDRESS] = self.ip
            user_input[CONF_TOKEN] = token
            user_input[CONF_DEVICE_SET_MODE] = self.device_set_mode
            user_input[CONF_POWER_PUSH_THROTTLE] = self.power_push_throttle
            user_input.update(platform_choice(getattr(self, "enabled_platforms", DEFAULT_ENABLED_PLATFORMS)))
            user_input[CONF_EXCLUDE_MATTER] = getattr(self, "exclude_matter", DEFAULT_EXCLUDE_MATTER)

            return self.async_create_entry(
                title="IKEA Dirigera Hub : {}".format(user_input[CONF_IP_ADDRESS]),
                data=user_input,
            )
        except Exception as ex:
            logger.error("Failed to connect to dirigera hub")
            logger.error(ex)
            errors["base"] = "hub_connection_fail"

        return self.async_show_form(
            step_id="user", data_schema=NULL_SCHEMA, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Get the options flow for this handler."""
        return OptionsFlowHandler(config_entry)


class OptionsFlowHandler(config_entries.OptionsFlowWithConfigEntry):
    """Options flow handler - config_entry is provided by parent class."""

    async def async_step_init(
        self, user_input: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        # Called when configure is called from an existing configured integration
        # The first screen that is shown, asl called after IP when submitted

        logger.debug("OPTIONS async_step_init called....")

        errors: Dict[str, str] = {}

        if user_input is not None:
            logger.debug("async step init user input is not none...")

            self.ip = user_input[CONF_IP_ADDRESS]
            self.device_set_mode = user_input.get(
                CONF_DEVICE_SET_MODE, resolve_device_set_mode(dict(self.config_entry.data))
            )
            self.power_push_throttle = user_input.get(CONF_POWER_PUSH_THROTTLE, DEFAULT_POWER_PUSH_THROTTLE)
            self.enabled_platforms = user_input.get(CONF_ENABLED_PLATFORMS, DEFAULT_ENABLED_PLATFORMS)
            self.exclude_matter = user_input.get(CONF_EXCLUDE_MATTER, DEFAULT_EXCLUDE_MATTER)

            if self.ip is None or len(self.ip.strip()) == 0:
                logger.debug("IP specified is blank...")
                errors["base"] = "ip_not_specified"
            else:
                try:
                    # Re-pairing only exists to mint a NEW token. Changing an
                    # option does not invalidate the one already stored, so when
                    # the hub address is unchanged and that token still answers,
                    # skip the pairing steps entirely. Raised by Edocsyl in #47:
                    # every visit to this screen asked for the hub button again,
                    # which makes a setting you want to try a few times
                    # needlessly painful. Any doubt falls back to pairing.
                    stored = dict(self.config_entry.data)
                    if (
                        self.ip == stored.get(CONF_IP_ADDRESS)
                        and stored.get(CONF_TOKEN)
                        and await core.async_get_hass().async_add_executor_job(
                            token_still_works, self.ip, stored[CONF_TOKEN]
                        )
                    ):
                        logger.info(
                            "Hub unchanged and stored token still valid: "
                            "saving options without re-pairing"
                        )
                        return self._store(stored[CONF_TOKEN])

                    logger.debug("Moving to second step....")
                    (
                        self.code,
                        self.code_verifier,
                    ) = await core.async_get_hass().async_add_executor_job(
                        get_dirigera_token_step_one, self.ip
                    )
                    return self.async_show_form(
                        step_id="action", data_schema=NULL_SCHEMA, errors=errors
                    )
                except Exception as ex:
                    logger.error("Failed to connect to dirigera hub")
                    logger.error(ex)
                    errors["base"] = "hub_connection_fail"

        return self.async_show_form(
            step_id="init", data_schema=options_schema(dict(self.config_entry.data)), errors=errors
        )

    def _store(self, token: str) -> Dict[str, Any]:
        """Write the options onto the entry and finish the flow.

        Shared by the pairing path and by the short-circuit that skips it, so
        both end up writing exactly the same entry data.
        """
        data = {
            CONF_IP_ADDRESS: self.ip,
            CONF_TOKEN: token,
            CONF_DEVICE_SET_MODE: getattr(
                self, "device_set_mode", DEFAULT_DEVICE_SET_MODE
            ),
            CONF_POWER_PUSH_THROTTLE: getattr(
                self, "power_push_throttle", DEFAULT_POWER_PUSH_THROTTLE
            ),
            **platform_choice(getattr(
                self, "enabled_platforms", DEFAULT_ENABLED_PLATFORMS
            )),
            # Issue #61: #49 added this to the pairing path only, so saving an
            # option without re-pairing dropped it.
            CONF_EXCLUDE_MATTER: getattr(
                self, "exclude_matter", DEFAULT_EXCLUDE_MATTER
            ),
        }
        title = "IKEA Dirigera Hub : {}".format(self.ip)
        self.hass.config_entries.async_update_entry(
            self.config_entry, data=data, title=title
        )
        return self.async_create_entry(title=title, data=data)


    async def async_step_action(
        self, user_input: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        logger.debug("CONFIG async_step_action called....")
        logger.debug(user_input)
        # Since IP is specified we will try and get the auth token an set that up in
        # the config for use at a later time
        errors: Dict[str, str] = {}
        logger.debug("ip {}".format(self.ip))
        # Try and get the token step_2
        try:
            token = await core.async_get_hass().async_add_executor_job(
                get_dirigera_token_step_two, self.ip, self.code, self.code_verifier
            )
            logger.info("Successful generating token")

            user_input[CONF_IP_ADDRESS] = self.ip
            user_input[CONF_TOKEN] = token
            user_input[CONF_DEVICE_SET_MODE] = getattr(self, "device_set_mode", DEFAULT_DEVICE_SET_MODE)
            user_input[CONF_POWER_PUSH_THROTTLE] = getattr(self, "power_push_throttle", DEFAULT_POWER_PUSH_THROTTLE)
            user_input.update(platform_choice(getattr(self, "enabled_platforms", DEFAULT_ENABLED_PLATFORMS)))
            user_input[CONF_EXCLUDE_MATTER] = getattr(self, "exclude_matter", DEFAULT_EXCLUDE_MATTER)
            logger.debug("before create entry...")

            self.hass.config_entries.async_update_entry(self.config_entry, data=user_input,
                                                        title="IKEA Dirigera Hub : {}".format(user_input[CONF_IP_ADDRESS]),)
            #return self.async_create_entry(title=None, data=None)
            #return self.config_entry.async_update_entry(user_input)
            return self.async_create_entry(
                title="IKEA Dirigera Hub : {}".format(user_input[CONF_IP_ADDRESS]),
                data=user_input,
            )
        except Exception as ex:
            logger.error("Failed to connect to dirigera hub")
            logger.error(ex)
            errors["base"] = "hub_connection_fail"

        return self.async_show_form(
            step_id="init", data_schema=NULL_SCHEMA, errors=errors
        )
