"""Config flow: Xiaomi account login with identity verification."""
from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import XiaoaiAuthError, XiaoaiClient, XiaoaiNeedVerify
from .const import (CONF_PANEL_UUIDS, CONF_PASSWORD,
                    CONF_POLL_INTERVAL, CONF_USERNAME, CONF_WAKE_SECONDS, DOMAIN)

_LOGGER = logging.getLogger(__name__)


class XiaoaiConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._client = None
        self._user_input = None
        self._verify_sid = None
        self._verify_channel = ""
        self._reauth_entry = None

    @staticmethod
    def async_get_options_flow(config_entry):
        return XiaoaiOptionsFlow(config_entry)

    async def _async_login_all(self, client):
        """Login both sids and discover devices; may raise NeedVerify."""
        await client.login("xiaomiio")
        return await client.device_list()

    async def _async_finish(self, devices):
        client = self._client
        if self._reauth_entry is not None:
            self.hass.config_entries.async_update_entry(
                self._reauth_entry,
                data={**self._reauth_entry.data,
                      "auth_state": client.export_state()})
            await self.hass.config_entries.async_reload(
                self._reauth_entry.entry_id)
            return self.async_abort(reason="reauth_successful")
        await self.async_set_unique_id(str(client.user_id))
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"小爱语音监听 ({len(devices)} 台设备)",
            data={**self._user_input,
                  "auth_state": client.export_state()})

    async def _async_start_verify(self, err: XiaoaiNeedVerify):
        self._verify_sid = err.sid
        self._verify_channel = await self._client.send_verify_ticket(err.url)
        return await self.async_step_verify()

    async def async_step_user(self, user_input=None):
        errors, placeholders = {}, {}
        if user_input is not None:
            self._user_input = user_input
            self._client = XiaoaiClient(
                async_get_clientsession(self.hass),
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
            try:
                devices = await self._async_login_all(self._client)
            except XiaoaiNeedVerify as err:
                try:
                    return await self._async_start_verify(err)
                except XiaoaiAuthError as verr:
                    errors["base"] = "need_verify"
                    placeholders["detail"] = str(verr)
            except XiaoaiAuthError as err:
                errors["base"] = ("need_captcha" if str(err) == "need_captcha"
                                  else "invalid_auth")
                placeholders["detail"] = str(err)
            except Exception as err:  # noqa: BLE001
                _LOGGER.exception("xiaoai_listener login error")
                errors["base"] = "cannot_connect"
                placeholders["detail"] = f"{type(err).__name__}: {err}"
            else:
                if not devices:
                    errors["base"] = "no_devices"
                else:
                    return await self._async_finish(devices)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): str,
            }),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_verify(self, user_input=None):
        errors, placeholders = {}, {
            "channel": "短信" if self._verify_channel == "Phone" else "邮箱",
            "sid": self._verify_sid or "",
        }
        if user_input is not None:
            try:
                await self._client.verify_ticket(
                    user_input["code"].strip(), self._verify_sid)
                devices = await self._async_login_all(self._client)
            except XiaoaiNeedVerify as err:
                # The other sid may need its own verification.
                try:
                    return await self._async_start_verify(err)
                except XiaoaiAuthError as verr:
                    errors["base"] = "need_verify"
                    placeholders["detail"] = str(verr)
            except XiaoaiAuthError as err:
                errors["base"] = "invalid_code"
                placeholders["detail"] = str(err)
            else:
                return await self._async_finish(devices)
        return self.async_show_form(
            step_id="verify",
            data_schema=vol.Schema({vol.Required("code"): str}),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reauth(self, entry_data):
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"])
        self._user_input = {
            CONF_USERNAME: entry_data[CONF_USERNAME],
            CONF_PASSWORD: entry_data[CONF_PASSWORD],
        }
        self._client = XiaoaiClient(
            async_get_clientsession(self.hass),
            entry_data[CONF_USERNAME], entry_data[CONF_PASSWORD])
        self._client.import_state(entry_data.get("auth_state"))
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        errors, placeholders = {}, {}
        if user_input is not None:
            try:
                devices = await self._async_login_all(self._client)
            except XiaoaiNeedVerify as err:
                try:
                    return await self._async_start_verify(err)
                except XiaoaiAuthError as verr:
                    errors["base"] = "need_verify"
                    placeholders["detail"] = str(verr)
            except XiaoaiAuthError as err:
                errors["base"] = "invalid_auth"
                placeholders["detail"] = str(err)
            else:
                return await self._async_finish(devices)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders=placeholders,
        )


class XiaoaiOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry):
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(
                    CONF_POLL_INTERVAL,
                    default=self._entry.options.get(CONF_POLL_INTERVAL, 3),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=60)),
                vol.Required(
                    CONF_WAKE_SECONDS,
                    default=self._entry.options.get(CONF_WAKE_SECONDS, 10),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=300)),
                vol.Optional(
                    CONF_PANEL_UUIDS,
                    default=self._entry.options.get(CONF_PANEL_UUIDS, ""),
                ): str,
            }),
        )
