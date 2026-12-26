"""小爱语音监听: poll XiaoAI conversation records per device."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import XiaoaiAuthError, XiaoaiClient, XiaoaiNeedVerify
from .const import (CONF_PANEL_UUIDS, CONF_PASSWORD, CONF_POLL_INTERVAL,
    CONF_WAKE_SECONDS,
    CONF_USERNAME, DOMAIN,
                    EVENT_CONVERSATION)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR]


class XiaoaiCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, client, devices):
        super().__init__(
            hass, _LOGGER, name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_POLL_INTERVAL, 3)))
        self.entry = entry
        self.client = client
        self.devices = devices  # list of device dicts
        self._last_time = {}    # deviceID -> last record time (ms)
        self.wake_until = {}    # deviceID -> epoch seconds
        self._first = True

    async def _async_update_data(self):
        results = {}
        try:
            records = await asyncio.gather(*(
                self.client.conversation_records(d) for d in self.devices
            ), return_exceptions=True)
        except XiaoaiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(str(err)) from err
        for device, recs in zip(self.devices, records):
            did = device.get("deviceID")
            if isinstance(recs, Exception) or not recs:
                results[did] = None
                continue
            record = recs[0]
            results[did] = {
                "latest": record,
                "history": [r.get("query") for r in recs[1:]],
            }
            ts = record.get("time") or 0
            if not self._first and ts > self._last_time.get(did, 0):
                answer = ""
                answers = record.get("answers") or []
                if answers:
                    tts = answers[0].get("tts") or {}
                    answer = tts.get("text", "")
                import time as _time
                self.wake_until[did] = _time.time() + self.entry.options.get(CONF_WAKE_SECONDS, 10)
                self.hass.bus.async_fire(EVENT_CONVERSATION, {
                    "device_id": did,
                    "device_name": device.get("name", ""),
                    "hardware": device.get("hardware", ""),
                    "query": record.get("query", ""),
                    "answer": answer,
                    "time": ts,
                })
            if ts > self._last_time.get(did, 0):
                self._last_time[did] = ts
        self._first = False
        return results


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    client = XiaoaiClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
    client.import_state(entry.data.get("auth_state"))
    client.manual_panel_uuids = [
        x.strip() for x in
        (entry.options.get(CONF_PANEL_UUIDS) or "").replace("，", ",")
        .split(",") if x.strip()]
    try:
        if "xiaomiio" not in client.export_state()["sid_tokens"]:
            await client.login("xiaomiio")
        devices = await client.device_list()
    except XiaoaiNeedVerify as err:
        # Triggers HA reauth flow: verification code popup in the UI.
        raise ConfigEntryAuthFailed(
            f"Xiaomi verification required ({err.sid})") from err
    except XiaoaiAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    # Persist tokens so restarts do not re-login (Xiaomi risk control).
    state = client.export_state()
    if state != entry.data.get("auth_state"):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "auth_state": state})
    coordinator = XiaoaiCoordinator(hass, entry, client, devices)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok
