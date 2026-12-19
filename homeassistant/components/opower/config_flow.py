"""Config flow for Opower integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import aiohttp
from opower import (
    CannotConnect,
    InvalidAuth,
    MfaChallenge,
    MfaHandlerBase,
    Opower,
    create_cookie_jar,
    get_supported_utility_names,
    select_utility,
)
import probatio

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.typing import VolDictType

from .const import CONF_LOGIN_DATA, CONF_TOTP_SECRET, CONF_UTILITY, DOMAIN

_LOGGER = logging.getLogger(__name__)

CONF_MFA_CODE = "mfa_code"
CONF_MFA_METHOD = "mfa_method"
PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _credentials_schema(accepts_totp_secret: bool) -> probatio.Schema:
    """Build the credentials schema for a utility."""
    schema_dict: VolDictType = {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): PASSWORD_SELECTOR,
    }
    if accepts_totp_secret:
        schema_dict[probatio.Optional(probatio.Secret(CONF_TOTP_SECRET))] = (
            PASSWORD_SELECTOR
        )
    return probatio.Schema(schema_dict)


class OpowerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Opower."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize a new OpowerConfigFlow."""
        self._data: dict[str, Any] = {}
        self.mfa_handler: MfaHandlerBase | None = None
        self._mfa_session: aiohttp.ClientSession | None = None
        self._reauth_prompted = False

    @override
    @callback
    def async_remove(self) -> None:
        """Detach any active MFA session when the flow ends."""
        if self._mfa_session is not None:
            self._mfa_session.detach()
            self._mfa_session = None

    async def _async_validate_login(self, data: Mapping[str, Any]) -> None:
        """Validate login data and raise exceptions on failure."""
        session = async_create_clientsession(
            self.hass, auto_cleanup=False, cookie_jar=create_cookie_jar()
        )
        api = Opower(
            session,
            data[CONF_UTILITY],
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            data.get(CONF_TOTP_SECRET),
            data.get(CONF_LOGIN_DATA),
        )
        try:
            await api.async_login()
        except MfaChallenge:
            if self._mfa_session is not None:
                self._mfa_session.detach()
            self._mfa_session = session
            raise
        except Exception:
            session.detach()
            raise
        session.detach()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step (select utility)."""
        if user_input is not None:
            self._data[CONF_UTILITY] = user_input[CONF_UTILITY]
            return await self.async_step_credentials()

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_UTILITY): probatio.In(
                        get_supported_utility_names()
                    )
                }
            ),
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle credentials step."""
        errors: dict[str, str] = {}
        utility = select_utility(self._data[CONF_UTILITY])

        if user_input is not None:
            self._data.update(user_input)

            self._async_abort_entries_match(
                {
                    CONF_UTILITY: self._data[CONF_UTILITY],
                    CONF_USERNAME: self._data[CONF_USERNAME],
                }
            )

            try:
                await self._async_validate_login(self._data)
            except MfaChallenge as exc:
                self.mfa_handler = exc.handler
                return await self.async_step_mfa_options()
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return self._async_create_opower_entry(self._data)

        return self.async_show_form(
            step_id="credentials",
            data_schema=self.add_suggested_values_to_schema(
                _credentials_schema(utility.accepts_totp_secret()), user_input
            ),
            errors=errors,
        )

    async def async_step_mfa_options(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle MFA options step."""
        errors: dict[str, str] = {}
        assert self.mfa_handler is not None

        if user_input:
            method = user_input[CONF_MFA_METHOD]
            try:
                await self.mfa_handler.async_select_mfa_option(method)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_mfa_code()

        try:
            mfa_options = await self.mfa_handler.async_get_mfa_options()
        except CannotConnect:
            return self.async_show_form(
                step_id="mfa_options",
                errors={"base": "cannot_connect"},
            )
        if not mfa_options:
            return await self.async_step_mfa_code()
        return self.async_show_form(
            step_id="mfa_options",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {probatio.Required(CONF_MFA_METHOD): probatio.In(mfa_options)}
                ),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_mfa_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle MFA code submission step."""
        assert self.mfa_handler is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            code = user_input[CONF_MFA_CODE]
            try:
                login_data = await self.mfa_handler.async_submit_mfa_code(code)
            except InvalidAuth:
                errors["base"] = "invalid_mfa_code"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                self._data[CONF_LOGIN_DATA] = login_data
                if self.source == SOURCE_REAUTH:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(),
                        title=self._entry_title(),
                        data=self._data,
                    )
                return self._async_create_opower_entry(self._data)

        return self.async_show_form(
            step_id="mfa_code",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({probatio.Required(CONF_MFA_CODE): str}), user_input
            ),
            errors=errors,
        )

    def _entry_title(self) -> str:
        """Return the config entry title for the current data."""
        return f"{self._data[CONF_UTILITY]} ({self._data[CONF_USERNAME]})"

    @callback
    def _async_create_opower_entry(
        self, data: dict[str, Any], **kwargs: Any
    ) -> ConfigFlowResult:
        """Create the config entry."""
        return self.async_create_entry(
            title=self._entry_title(),
            data=data,
            **kwargs,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle configuration by re-auth."""
        reauth_entry = self._get_reauth_entry()
        self._data = dict(reauth_entry.data)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        reauth_entry = self._get_reauth_entry()
        if user_input is None and not self._reauth_prompted:
            self._reauth_prompted = True
            return self.async_show_form(
                step_id="reauth_confirm",
                description_placeholders={"name": reauth_entry.title},
            )

        errors: dict[str, str] = {}
        utility = select_utility(self._data[CONF_UTILITY])
        if user_input:
            if user_input[CONF_USERNAME] != reauth_entry.data[CONF_USERNAME]:
                self._async_abort_entries_match(
                    {
                        CONF_UTILITY: self._data[CONF_UTILITY],
                        CONF_USERNAME: user_input[CONF_USERNAME],
                    }
                )
            self._data.update(user_input)
            if utility.accepts_totp_secret() and not user_input.get(CONF_TOTP_SECRET):
                self._data.pop(CONF_TOTP_SECRET, None)
            self._data.pop(CONF_LOGIN_DATA, None)

        try:
            await self._async_validate_login(self._data)
        except MfaChallenge as exc:
            self.mfa_handler = exc.handler
            return await self.async_step_mfa_options()
        except InvalidAuth:
            errors["base"] = "invalid_auth"
        except CannotConnect:
            errors["base"] = "cannot_connect"
        else:
            return self.async_update_reload_and_abort(
                reauth_entry,
                title=self._entry_title(),
                data=self._data,
            )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                _credentials_schema(utility.accepts_totp_secret()),
                {CONF_USERNAME: self._data[CONF_USERNAME]},
            ),
            errors=errors,
            description_placeholders={"name": reauth_entry.title},
        )
