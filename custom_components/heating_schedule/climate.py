"""Climate platform: every zone is presented as a thermostat.

A zone is a room or loop with its own temperature sensors. Some also own a valve
actuator and a circulation pump; those are the heating branches, and their
hardware is driven by BranchController, which holds the interlock keeping the
pump off while the valve is shut. A zone with no hardware controls nothing and
exists to report an ambient temperature -- useful wherever a thermostatic head
measures the air by the radiator, or reports none at all.

Being a climate entity is the whole point: a zone is added to the tracked
devices like any thermostatic head, and from there the schedule sets its target
and its offset exactly as it does for the rest. There is no second, private
channel -- an earlier version had one, and its target quietly overwrote the one
the schedule had just set, which looked like the device offset being ignored.

Policy lives here: sensors, setpoint, hysteresis, hvac_mode. It asks the
controller to heat or stop, and the controller may refuse.
"""

from __future__ import annotations

import time as monotime

from collections import deque
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .branch import BranchController, read_min_temperature, readable_sensors
from .const import (
    BRANCH_ACTUATOR,
    BRANCH_HYSTERESIS,
    BRANCH_ID,
    BRANCH_LEAD_MIN,
    BRANCH_MIN_RUN_S,
    BRANCH_NAME,
    BRANCH_PUMP,
    BRANCH_SENSORS,
    DATA_BRANCHES,
    DATA_ZONE_FLIP,
    DEFAULT_HYSTERESIS,
    DEFAULT_LEAD_MIN,
    DEFAULT_MIN_RUN_S,
    DEVICE_MANUFACTURER,
    DEVICE_MODEL,
    DEVICE_NAME,
    DOMAIN,
    LEAD_MAX_SHIFT,
    OPT_BOILER_SUMMER,
    OPT_BOILER_SWITCH_ENTITY,
    OPT_BRANCHES,
    OPT_BRANCHES_RELEASED,
    OPT_ZONE_OVERRUN,
    OPT_ZONE_STAGGER,
    TEMP_MAX,
    TEMP_MIN,
    TEMP_STEP,
    TREND_WINDOW_S,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    controllers: dict[str, BranchController] = hass.data[DOMAIN][
        f"{entry.entry_id}_{DATA_BRANCHES}"
    ]
    async_add_entities(
        HeatingZoneClimate(entry, zone, controllers.get(zone[BRANCH_ID]))
        for zone in entry.options.get(OPT_BRANCHES, []) or []
        if zone.get(BRANCH_ID)
    )


class HeatingZoneClimate(ClimateEntity, RestoreEntity):
    """A zone, behaving like a thermostatic head."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_min_temp = TEMP_MIN
    _attr_max_temp = TEMP_MAX
    _attr_target_temperature_step = TEMP_STEP
    # HA 2024.x shim: we implement turn_on/turn_off ourselves.
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(
        self,
        entry: ConfigEntry,
        zone: dict[str, Any],
        controller: BranchController | None,
    ) -> None:
        self._entry = entry
        self._branch_id: str = zone[BRANCH_ID]
        self._controller = controller
        self._demand = False
        self._call = False
        # When the call last flipped, for the minimum on/off time.
        self._call_since: datetime | None = None
        self._unsub_hold = None
        # Recent (time, reading) pairs, for the trend behind anticipation.
        self._samples: deque[tuple[datetime, float]] = deque()
        self._trend_per_s: float | None = None
        self._predicted: float | None = None
        # Which sensors could be read on the last pass. When it changes the
        # zone minimum jumps (a sensor coming back after a restart), and that
        # step is not a trend: the samples are dropped (0.12.9).
        self._readable: tuple[str, ...] | None = None
        # Zone pumps (0.13.0): when the boiler last went off, whether the
        # schedule (not a person) did it, and whether this zone was heating.
        self._boiler_off_at: float | None = None
        self._overrun_ok = False
        self._unsub_zone_timer = None
        self._unsub_sensors = None
        self._attr_unique_id = f"{entry.entry_id}_branch_{self._branch_id}"
        self._attr_name = zone.get(BRANCH_NAME) or "Zone"
        self._attr_icon = "mdi:pipe-valve" if controller else "mdi:home-thermometer"
        self._attr_hvac_mode = HVACMode.HEAT
        self._attr_target_temperature: float | None = None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=DEVICE_NAME,
            manufacturer=DEVICE_MANUFACTURER,
            model=DEVICE_MODEL,
            entry_type=DeviceEntryType.SERVICE,
        )

    # ------------------------------------------------------------- lifecycle

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        # Restoring both matters: until the zone is added to the tracked devices
        # nothing sets its target, and a blank setpoint would mean it can never
        # decide to heat.
        last = await self.async_get_last_state()
        if last is not None:
            if last.state in (HVACMode.HEAT, HVACMode.OFF):
                self._attr_hvac_mode = HVACMode(last.state)
            restored = last.attributes.get(ATTR_TEMPERATURE)
            if restored is not None:
                try:
                    self._attr_target_temperature = float(restored)
                except (TypeError, ValueError):
                    pass

        self._subscribe_sensors()
        if self._controller is not None:
            self.async_on_remove(
                self._controller.add_listener(self._async_branch_changed)
            )
        self.async_on_remove(
            self._entry.add_update_listener(self._async_options_changed)
        )
        boiler_switch = (self._entry.options or {}).get(OPT_BOILER_SWITCH_ENTITY)
        if boiler_switch and self._controller is not None:
            # The pump follows the boiler being on, however it got switched.
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [boiler_switch], self._async_boiler_changed
                )
            )
        # Anticipation looks at the trend, which moves on with time even while
        # the sensors are quiet; a slow tick keeps the decision current. Cheap
        # and harmless when anticipation is off.
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_tick, timedelta(seconds=60)
            )
        )
        self.async_on_remove(self._cancel_hold)
        self.async_on_remove(self._cancel_zone_timer)
        await self._async_control()

    async def _async_tick(self, _now) -> None:
        if self._lead_s() > 0:
            await self._async_control_and_write()

    def _cancel_zone_timer(self) -> None:
        if self._unsub_zone_timer is not None:
            self._unsub_zone_timer()
            self._unsub_zone_timer = None

    def _zone_recheck(self, delay: float) -> None:
        self._cancel_zone_timer()
        self._unsub_zone_timer = async_call_later(
            self.hass, max(1.0, delay) + 1, self._async_zone_timer
        )

    async def _async_zone_timer(self, _now) -> None:
        self._unsub_zone_timer = None
        await self._async_control_and_write()

    def _opt_min_s(self, key: str, default: float) -> float:
        try:
            return max(0.0, float((self._entry.options or {}).get(key, default))) * 60
        except (TypeError, ValueError):
            return default * 60

    def _cancel_hold(self) -> None:
        if self._unsub_hold is not None:
            self._unsub_hold()
            self._unsub_hold = None

    def _released(self) -> bool:
        released = (self._entry.options or {}).get(OPT_BRANCHES_RELEASED) or []
        return self._branch_id in released

    def _boiler_on(self) -> bool:
        """Whether the boiler's on/off switch is actually on.

        Read from the switch itself, so a boiler turned off by hand counts too:
        a pump has no business moving cold water. A missing or unreadable
        switch counts as on, the way the loop ran before it had a zone.
        """
        entity_id = (self._entry.options or {}).get(OPT_BOILER_SWITCH_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        return state is None or state.state != "off"

    def _subscribe_sensors(self) -> None:
        if self._unsub_sensors is not None:
            self._unsub_sensors()
            self._unsub_sensors = None
        sensors = [s for s in self._config().get(BRANCH_SENSORS) or [] if s]
        if not sensors:
            return
        self._unsub_sensors = async_track_state_change_event(
            self.hass, sensors, self._async_sensor_changed
        )
        self.async_on_remove(self._unsub_sensors)

    # ---------------------------------------------------------------- config

    def _config(self) -> dict[str, Any]:
        for zone in self._entry.options.get(OPT_BRANCHES, []) or []:
            if zone.get(BRANCH_ID) == self._branch_id:
                return zone
        return {}

    # ------------------------------------------------------------- readbacks

    @property
    def available(self) -> bool:
        return bool(self._config())

    @property
    def current_temperature(self) -> float | None:
        return read_min_temperature(self.hass, self._config().get(BRANCH_SENSORS))

    @property
    def hvac_action(self) -> HVACAction:
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._controller is None:
            # Nothing to drive. The zone still calls for heat, and that call is
            # what reaches the boiler, so report it rather than a flat idle.
            return HVACAction.HEATING if self._demand else HVACAction.IDLE
        if self._controller.is_heating:
            return HVACAction.HEATING
        if self._controller.is_opening:
            # Heat is wanted but the pump is still held back, waiting on either
            # the actuator or the anti-short-cycle delay.
            return HVACAction.PREHEATING
        return HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        cfg = self._config()
        return {
            "sensors": cfg.get(BRANCH_SENSORS) or [],
            "actuator": cfg.get(BRANCH_ACTUATOR),
            "pump": cfg.get(BRANCH_PUMP),
            "hysteresis": self._hysteresis(),
            "lead_min": self._lead_s() / 60,
            "min_run_s": self._min_run_s(),
            "trend_c_per_h": (
                round(self._trend_per_s * 3600, 1)
                if self._trend_per_s is not None
                else None
            ),
            "predicted_temperature": (
                round(self._predicted, 1) if self._predicted is not None else None
            ),
            "demand": self._demand,
            "zone_control": not self._released(),
            "summer_mode": self._summer_mode(),
        }

    def _summer_mode(self) -> bool:
        return bool((self._entry.options or {}).get(OPT_BOILER_SUMMER, False))

    def _hysteresis(self) -> float:
        try:
            return float(self._config().get(BRANCH_HYSTERESIS, DEFAULT_HYSTERESIS))
        except (TypeError, ValueError):
            return DEFAULT_HYSTERESIS

    def _lead_s(self) -> float:
        try:
            return max(0.0, float(self._config().get(BRANCH_LEAD_MIN, DEFAULT_LEAD_MIN))) * 60
        except (TypeError, ValueError):
            return 0.0

    def _min_run_s(self) -> float:
        try:
            return max(0.0, float(self._config().get(BRANCH_MIN_RUN_S, DEFAULT_MIN_RUN_S)))
        except (TypeError, ValueError):
            return 0.0

    def _record(self, now: datetime, current: float) -> None:
        """Keep readings for the trend; one per change, the window trimmed."""
        if not self._samples or self._samples[-1][1] != current:
            self._samples.append((now, current))
        cutoff = now - timedelta(seconds=TREND_WINDOW_S)
        # Keep one sample older than the window: it anchors the start of a
        # slow ramp that has changed only once inside it.
        while len(self._samples) > 2 and self._samples[1][0] <= cutoff:
            self._samples.popleft()

    def _trend(self, now: datetime, current: float) -> float | None:
        """Least-squares slope (C/s) over the window, the held reading included.

        The present reading is added at `now`: a sensor that has stopped
        changing is a flat zone, and the slope has to fall as time passes
        without a new step. None while there is too little to go on.
        """
        cutoff = now - timedelta(seconds=TREND_WINDOW_S)
        pts = [(max(t, cutoff), v) for t, v in self._samples]
        pts.append((now, current))
        if len(pts) < 3:
            return None
        xs = [(t - now).total_seconds() for t, _ in pts]
        if xs[-1] - xs[0] < TREND_WINDOW_S / 3:
            return None
        n = len(pts)
        mx = sum(xs) / n
        my = sum(v for _, v in pts) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 0:
            return None
        return sum((x - mx) * (v - my) for x, (_, v) in zip(xs, pts)) / sxx

    # -------------------------------------------------------------- commands

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the setpoint. This is how the schedule reaches a zone."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        self._attr_target_temperature = float(temperature)
        await self._async_control_and_write()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in self._attr_hvac_modes:
            return
        self._attr_hvac_mode = hvac_mode
        await self._async_control_and_write()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    # --------------------------------------------------------------- control

    async def _async_control(self) -> None:
        """Decide whether the zone is calling for heat, and act on it."""
        # The thermostat's own decision, kept across passes: the deadband
        # needs the previous one even while the boiler holds the pump back.
        current = self.current_temperature
        target = self._attr_target_temperature
        if current is None or target is None:
            # No readable sensor, or no setpoint yet. Do not guess.
            self._call = False
        else:
            now = dt_util.utcnow()
            readable = readable_sensors(self.hass, self._config().get(BRANCH_SENSORS))
            if readable != self._readable:
                if self._readable is not None:
                    self._samples.clear()
                self._readable = readable
            self._record(now, current)
            lead = self._lead_s()
            self._trend_per_s = self._trend(now, current)
            judged = current
            if lead > 0 and self._trend_per_s is not None:
                shift = max(-LEAD_MAX_SHIFT, min(LEAD_MAX_SHIFT, self._trend_per_s * lead))
                judged = current + shift
            self._predicted = judged if lead > 0 else None

            half = self._hysteresis() / 2
            diff = target - judged
            wanted = self._call
            if diff >= half:
                wanted = True
            elif diff <= -half:
                wanted = False
            # Inside the deadband the previous decision stands.

            if wanted != self._call:
                hold = self._min_run_s()
                if self._call_since is not None and hold > 0:
                    left = hold - (now - self._call_since).total_seconds()
                else:
                    left = 0
                if left > 0:
                    # Too soon to flip back; look again when the hold ends.
                    if self._unsub_hold is None:
                        self._unsub_hold = async_call_later(
                            self.hass, left + 1, self._async_hold_over
                        )
                else:
                    self._call = wanted
                    self._call_since = now

        now_m = monotime.monotonic()
        staggered = False
        if self._attr_hvac_mode == HVACMode.OFF or self._summer_mode():
            # Summer mode pushes tracked climate devices to their max_temp so
            # valves open. Taken literally that would run a branch pump all
            # summer, so a zone stops instead.
            demand = False
        elif self._controller is None:
            demand = self._call
        elif not self._boiler_on():
            # The boiler is off, by the schedule or by hand: no pump moves
            # cold water. The zone's temperature still reaches boiler demand.
            # Except right after the schedule paused it: a zone that was
            # heating keeps its pump for the overrun, so the heat left in the
            # boiler and pipes goes to the rooms rather than up the flue.
            demand = False
            overrun = self._opt_min_s(OPT_ZONE_OVERRUN, 5)
            if (
                self._overrun_ok and self._call and overrun > 0
                and self._boiler_off_at is not None
            ):
                left = overrun - (now_m - self._boiler_off_at)
                if left > 0:
                    demand = True
                    self._zone_recheck(left)
        elif self._released():
            # Zone control switched off: heat whenever the boiler heats, as
            # the loop did before it had a zone.
            demand = True
        else:
            demand = self._call
            staggered = True

        if self._controller is not None and demand != self._demand:
            # Zone pumps switching together make a step of several kW in what
            # the boiler sees: at minimum power it overheats and cycles. A
            # flip waits until another zone's last flip is "stagger" old.
            # Only for the thermostat's own decisions while the boiler runs;
            # stops for any other reason never wait.
            flips = self.hass.data.setdefault(DOMAIN, {})
            key = f"{DATA_ZONE_FLIP}_{self._entry.entry_id}"
            last = flips.get(key)
            stagger = self._opt_min_s(OPT_ZONE_STAGGER, 5)
            if (
                staggered and stagger > 0 and last is not None
                and last[1] != self._branch_id and now_m - last[0] < stagger
            ):
                self._zone_recheck(stagger - (now_m - last[0]))
                demand = self._demand
            else:
                flips[key] = (now_m, self._branch_id)
        self._demand = demand

        if self._controller is not None:
            await self._controller.async_set_demand(self._demand)

    async def _async_hold_over(self, _now) -> None:
        self._unsub_hold = None
        await self._async_control_and_write()

    async def _async_control_and_write(self) -> None:
        await self._async_control()
        self.async_write_ha_state()

    @callback
    def _async_sensor_changed(self, _event) -> None:
        self.hass.async_create_task(self._async_control_and_write())

    @callback
    def _async_boiler_changed(self, event) -> None:
        new_state = event.data.get("new_state")
        if new_state is not None and new_state.state == "off":
            # A person switching the boiler off means stop now; the schedule
            # pausing it lets a heating zone run on (overrun).
            self._boiler_off_at = monotime.monotonic()
            self._overrun_ok = self._demand and new_state.context.user_id is None
        elif new_state is not None and new_state.state == "on":
            self._boiler_off_at = None
            self._overrun_ok = False
        self.hass.async_create_task(self._async_control_and_write())

    @callback
    def _async_branch_changed(self) -> None:
        """The controller moved the valve or the pump; hvac_action changed."""
        self.async_write_ha_state()

    async def _async_options_changed(self, _hass, _entry) -> None:
        if self._controller is not None:
            self._controller.update_config(self._config())
        await self._async_control_and_write()
