"""Sensor platform for heating_schedule: phase + effective target sensors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DEVICE_MANUFACTURER,
    DEVICE_MODEL,
    DEVICE_NAME,
    DOMAIN,
    PHASE_DAY,
    PHASE_NIGHT,
    PHASE_TRANSITION_TO_DAY,
    PHASE_TRANSITION_TO_NIGHT,
)
from .coordinator import HeatingScheduleCoordinator

PHASE_OPTIONS = [
    PHASE_DAY,
    PHASE_TRANSITION_TO_NIGHT,
    PHASE_NIGHT,
    PHASE_TRANSITION_TO_DAY,
]


SENSOR_SPECS: list[dict[str, Any]] = [
    {
        "key": "current_main_phase",
        "name": "Main Phase",
        "icon": "mdi:home-thermometer",
        "data_path": ("main_phase",),
        "kind": "phase",
    },
    {
        "key": "current_bedroom_phase",
        "name": "Bedroom Phase",
        "icon": "mdi:bed-clock",
        "data_path": ("bed_phase",),
        "kind": "phase",
    },
    {
        "key": "current_main_target",
        "name": "Main Target",
        "icon": "mdi:thermometer",
        "data_path": ("main_target",),
        "kind": "temperature",
    },
    {
        "key": "current_bedroom_target",
        "name": "Bedroom Target",
        "icon": "mdi:thermometer",
        "data_path": ("bed_target",),
        "kind": "temperature",
    },
    {
        "key": "boiler_max_diff",
        "name": "Boiler Max Diff",
        "icon": "mdi:thermometer-alert",
        "data_path": ("boiler", "max_diff"),
        "kind": "temperature",
        # Carries the per-room breakdown behind the number, so a card can show
        # what set it without the integration growing an entity per room.
        "attrs": "demand",
    },
    {
        "key": "boiler_power_target",
        "name": "Boiler Power Target",
        "icon": "mdi:fire",
        "data_path": ("boiler", "power"),
        "kind": "power",
    },
    {
        # What the "Boiler PI" integral adds to the proportional power now,
        # learned by day, frozen overnight. 0 while the switch is off.
        "key": "boiler_integral",
        "name": "Boiler Power Integral",
        "icon": "mdi:sigma",
        "data_path": ("boiler", "integral"),
        "kind": "power",
    },
    {
        # The worst shortfall averaged over the last hour: what the integral
        # learns from. Empty for 20 min after a restart or a phase change.
        "key": "boiler_max_diff_avg",
        "name": "Boiler Max Diff Hour Average",
        "icon": "mdi:thermometer-lines",
        "data_path": ("boiler", "max_diff_avg"),
        "kind": "temperature",
    },
    {
        # Minutes the boiler switch is still held in its state by
        # "Boiler Min Off" / "Boiler Min On"; 0 when it follows the rooms.
        "key": "boiler_hold",
        "name": "Boiler Hold",
        "icon": "mdi:timer-sand",
        "data_path": ("boiler", "hold_min"),
        "kind": "minutes",
    },
    {
        # Smart algorithm: mean over all rooms of the positive predicted
        # shortfall -- what sets power above minimum.
        "key": "boiler_mean",
        "name": "Boiler Mean Shortfall",
        "icon": "mdi:thermometer-lines",
        "data_path": ("boiler", "mean"),
        "kind": "temperature",
    },
    {
        # v3: the learned base load, gas the house needs to hold its targets.
        "key": "boiler_v3_base",
        "name": "Boiler v3 Base",
        "icon": "mdi:fire",
        "data_path": ("boiler", "v3_base"),
        "kind": "gas",
    },
    {
        # v3: the gas the boiler is asked for now (sent as HS % by the map).
        "key": "boiler_v3_gas",
        "name": "Boiler v3 Gas",
        "icon": "mdi:gauge",
        "data_path": ("boiler", "v3_gas"),
        "kind": "gas",
    },
    {
        # v3: cont / pulse / pause / emergency / keep_on, with the details
        # (zone feed-forward, boost, DHW, frozen learning) as attributes.
        "key": "boiler_v3_mode",
        "name": "Boiler v3 Mode",
        "icon": "mdi:state-machine",
        "data_path": ("boiler", "v3_mode"),
        "kind": "text",
        "boiler_attrs": (
            "v3_zone_ff", "v3_boost", "v3_dhw", "v3_abnormal", "v3_frozen",
            "v3_duty", "v3_flow_cap", "v3_gas_min", "v3_zone_call", "v3_limited",
            "v3_room_frozen", "v3_dt_gas", "v3_plateau", "v3_unwind", "v3_answer",
            "v3_patience", "v3_knob_hint", "v3_knob_reason", "v3_knob_min",
            "v3_repay_min",
        ),
    },
    {
        "key": "boiler_rooms_short",
        "name": "Boiler Rooms Short",
        "icon": "mdi:counter",
        "data_path": ("boiler", "rooms_short"),
        "kind": "count",
    },
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HeatingScheduleCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [HeatingScheduleSensor(coordinator, entry, spec) for spec in SENSOR_SPECS]
    )


class HeatingScheduleSensor(
    CoordinatorEntity[HeatingScheduleCoordinator], SensorEntity
):
    """Sensor reading derived state from the coordinator."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: HeatingScheduleCoordinator,
        entry: ConfigEntry,
        spec: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._spec = spec
        self._attr_unique_id = f"{entry.entry_id}_{spec['key']}"
        self._attr_translation_key = spec["key"]
        self._attr_name = spec["name"]
        self._attr_icon = spec["icon"]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=DEVICE_NAME,
            manufacturer=DEVICE_MANUFACTURER,
            model=DEVICE_MODEL,
            entry_type=DeviceEntryType.SERVICE,
        )

        if spec["kind"] == "temperature":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        elif spec["kind"] == "count":
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif spec["kind"] == "minutes":
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = UnitOfTime.MINUTES
        elif spec["kind"] == "gas":
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = "m³/h"
            self._attr_suggested_display_precision = 2
        elif spec["kind"] == "text":
            pass
        elif spec["kind"] == "power":
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = "%"
        else:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = PHASE_OPTIONS

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        battrs = self._spec.get("boiler_attrs")
        if battrs:
            boiler = (self.coordinator.data or {}).get("boiler") or {}
            return {k: boiler.get(k) for k in battrs}
        key = self._spec.get("attrs")
        if not key:
            return None
        return {key: (self.coordinator.data or {}).get(key) or []}

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data or {}
        for key in self._spec["data_path"]:
            if not isinstance(data, dict):
                return None
            data = data.get(key)
            if data is None:
                return None
        return data
