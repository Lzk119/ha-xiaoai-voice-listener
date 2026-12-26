"""Per-device wake binary sensor: on for a few seconds after wake-up."""
from __future__ import annotations

import time

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        XiaoaiWakeSensor(coordinator, device)
        for device in coordinator.devices
    )


class XiaoaiWakeSensor(CoordinatorEntity, BinarySensorEntity):
    _attr_icon = "mdi:microphone"

    def __init__(self, coordinator, device):
        super().__init__(coordinator)
        self._device = device
        self._did = device.get("deviceID")
        name = device.get("name") or device.get("hardware") or self._did
        self._attr_name = f"{name} 唤醒"
        self._attr_unique_id = f"xiaoai_listener_wake_{self._did}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._did)},
            name=name,
            manufacturer="Xiaomi",
            model=device.get("hardware"),
        )
        self._unsub = None

    @property
    def _wake_until(self):
        return self.coordinator.wake_until.get(self._did, 0)

    @property
    def is_on(self):
        return time.time() < self._wake_until

    @property
    def extra_state_attributes(self):
        data = (self.coordinator.data or {}).get(self._did) or {}
        record = data.get("latest") or {}
        return {
            "query": record.get("query", ""),
            "time": record.get("time"),
            "device_name": self._device.get("name", ""),
            "hardware": self._device.get("hardware", ""),
        }

    def _handle_coordinator_update(self):
        super()._handle_coordinator_update()
        if self._unsub:
            self._unsub()
            self._unsub = None
        remaining = self._wake_until - time.time()
        if remaining > 0:
            # Turn back off exactly when the wake window ends.
            self._unsub = async_call_later(
                self.hass, remaining + 0.1,
                lambda _now: self.async_write_ha_state())

    async def async_will_remove_from_hass(self):
        if self._unsub:
            self._unsub()
        await super().async_will_remove_from_hass()
