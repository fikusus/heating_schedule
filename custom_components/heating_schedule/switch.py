"""Switch platform for heating_schedule: boiler-control and zone-control toggles."""

from __future__ import annotations

from typing import Any, Callable

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    BRANCH_ACTUATOR,
    BRANCH_ID,
    BRANCH_NAME,
    BRANCH_PUMP,
    DEVICE_MANUFACTURER,
    DEVICE_MODEL,
    DEVICE_NAME,
    DOMAIN,
    OPT_BOILER_ENABLED,
    OPT_BOILER_KEEP_ON,
    OPT_BOILER_PI,
    OPT_BOILER_SMART,
    OPT_BOILER_SUMMER,
    OPT_BOILER_V3,
    OPT_BRANCHES,
    OPT_BRANCHES_RELEASED,
)


SWITCH_SPECS: list[dict[str, Any]] = [
    {
        "key": OPT_BOILER_ENABLED,
        "name": "Boiler Control",
        "icon": "mdi:fire",
    },
    {
        "key": OPT_BOILER_SUMMER,
        "name": "Boiler Summer Mode",
        "icon": "mdi:weather-sunny",
    },
    {
        "key": OPT_BOILER_KEEP_ON,
        "name": "Boiler Keep On",
        "icon": "mdi:fire-circle",
    },
    {
        "key": OPT_BOILER_PI,
        "name": "Boiler PI",
        "icon": "mdi:sigma",
    },
    {
        "key": OPT_BOILER_SMART,
        "name": "Boiler Smart",
        "icon": "mdi:brain",
    },
    {
        "key": OPT_BOILER_V3,
        "name": "Boiler v3",
        "icon": "mdi:fire-circle",
    },
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    entities: list[SwitchEntity] = [OptionSwitch(entry, spec) for spec in SWITCH_SPECS]
    entities += [
        ZoneControlSwitch(entry, zone)
        for zone in entry.options.get(OPT_BRANCHES, []) or []
        if zone.get(BRANCH_ID)
        and (zone.get(BRANCH_ACTUATOR) or zone.get(BRANCH_PUMP))
    ]
    async_add_entities(entities)


def _device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=DEVICE_NAME,
        manufacturer=DEVICE_MANUFACTURER,
        model=DEVICE_MODEL,
        entry_type=DeviceEntryType.SERVICE,
    )


class OptionSwitch(SwitchEntity):
    """Boolean switch backed by entry.options[key]."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, spec: dict[str, Any]) -> None:
        self._entry = entry
        self._key: str = spec["key"]
        self._attr_unique_id = f"{entry.entry_id}_{self._key}"
        self._attr_translation_key = self._key
        self._attr_name = spec["name"]
        self._attr_icon = spec["icon"]
        self._attr_device_info = _device_info(entry)
        self._unsub: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        self._unsub = self._entry.add_update_listener(self._on_options)
        self.async_on_remove(self._cleanup_listeners)

    @callback
    def _cleanup_listeners(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    async def _on_options(self, _hass, _entry) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return bool((self._entry.options or {}).get(self._key, False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def _set(self, value: bool) -> None:
        new_options = dict(self._entry.options or {})
        new_options[self._key] = value
        self.hass.config_entries.async_update_entry(self._entry, options=new_options)


class ZoneControlSwitch(OptionSwitch):
    """On: the schedule drives the zone's pump and valve by its temperature.

    Off: the zone is let go and heats whenever the boiler is on, as it would
    with no zone control at all -- the valve open, the pump running. The zone
    still reports its temperature and still counts towards boiler demand.
    """

    def __init__(self, entry: ConfigEntry, zone: dict[str, Any]) -> None:
        self._branch_id: str = zone[BRANCH_ID]
        super().__init__(
            entry,
            {
                "key": f"zone_control_{self._branch_id}",
                "name": f"{(zone.get(BRANCH_NAME) or 'Zone').strip()} Zone Control",
                "icon": "mdi:pump",
            },
        )
        self._attr_translation_key = None

    def _released(self) -> list[str]:
        return list((self._entry.options or {}).get(OPT_BRANCHES_RELEASED) or [])

    @property
    def is_on(self) -> bool:
        return self._branch_id not in self._released()

    async def _set(self, value: bool) -> None:
        released = [b for b in self._released() if b != self._branch_id]
        if not value:
            released.append(self._branch_id)
        new_options = dict(self._entry.options or {})
        new_options[OPT_BRANCHES_RELEASED] = released
        self.hass.config_entries.async_update_entry(self._entry, options=new_options)
