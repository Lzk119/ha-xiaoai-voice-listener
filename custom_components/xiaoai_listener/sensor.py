"""Per-device conversation sensor."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        XiaoaiConversationSensor(coordinator, device)
        for device in coordinator.devices
    )


class XiaoaiConversationSensor(CoordinatorEntity, SensorEntity):
    _attr_icon = "mdi:account-voice"

    def __init__(self, coordinator, device):
        super().__init__(coordinator)
        self._device = device
        self._did = device.get("deviceID")
        name = device.get("name") or device.get("hardware") or self._did
        self._attr_name = f"{name} 对话"
        self._attr_unique_id = f"xiaoai_listener_{self._did}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._did)},
            name=name,
            manufacturer="Xiaomi",
            model=device.get("hardware"),
        )

    @property
    def _record(self):
        data = (self.coordinator.data or {}).get(self._did) or {}
        return data.get("latest")

    @property
    def _history(self):
        data = (self.coordinator.data or {}).get(self._did) or {}
        return data.get("history") or []

    @property
    def native_value(self):
        record = self._record
        return record.get("query") if record else None

    @property
    def extra_state_attributes(self):
        record = self._record
        if not record:
            return {}
        answer = ""
        answers = record.get("answers") or []
        if answers:
            answer = (answers[0].get("tts") or {}).get("text", "")
        ts = record.get("time")
        return {
            "answer": answer,
            "answers": answers,
            "history": self._history,
            "device_name": self._device.get("name", ""),
            "hardware": self._device.get("hardware", ""),
            "time": datetime.fromtimestamp(
                ts / 1000, tz=timezone.utc).isoformat() if ts else None,
        }
