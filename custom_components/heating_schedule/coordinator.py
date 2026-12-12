"""Coordinator for heating_schedule: phase computation and device application."""

from __future__ import annotations

import asyncio
import logging
import time as monotime
from collections import deque
from datetime import datetime, time, timedelta
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    BRANCH_SENSORS,
    DEFAULTS,
    DEMAND_GRACE_S,
    DEV_ENTITY_ID,
    DEV_BOILER,
    DEV_BOILER_OFFSET,
    DEV_IS_BEDROOM,
    DEV_OFFSET,
    DOMAIN,
    OPT_BED_DAY_TO_NIGHT,
    OPT_BED_NIGHT_TEMP,
    OPT_BED_NIGHT_TO_DAY,
    OPT_BOILER_LEAD,
    OPT_BOILER_SMART,
    OPT_BOILER_SUMMER,
    OPT_BOILER_V3,
    OPT_BRANCHES,
    OPT_DAY_TEMP,
    OPT_DAY_TO_NIGHT,
    OPT_DEVICES,
    OPT_NIGHT_TEMP,
    OPT_NIGHT_TO_DAY,
    OPT_TRANSITION_MIN,
    PHASE_DAY,
    ROOM_TREND_JUMP,
    ROOM_TREND_MAX_SHIFT,
    ROOM_TREND_WINDOW_S,
    PHASE_NIGHT,
    PHASE_TRANSITION_TO_DAY,
    PHASE_TRANSITION_TO_NIGHT,
)

_LOGGER = logging.getLogger(__name__)

_UNUSABLE = ("unavailable", "unknown")


def _mins(t: time) -> int:
    return t.hour * 60 + t.minute


def _parse_time(value: str | time) -> time:
    if isinstance(value, time):
        return value
    parts = str(value).split(":")
    return time(int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) > 2 else 0)


def _in_range(now_min: int, start_min: int, end_min: int) -> bool:
    """[start, end) in modulo-1440 arithmetic; handles midnight wrap."""
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= now_min < end_min
    return now_min >= start_min or now_min < end_min


def compute_phase(
    now: time,
    day_to_night: time,
    night_to_day: time,
    transition_min: int,
) -> str:
    """Return the current phase for a single schedule.

    Phase wheel: [day]──(d2n - t)──[trans→night]──d2n──[night]──(n2d - t)──[trans→day]──n2d──[day]
    """
    n = _mins(now)
    d2n = _mins(day_to_night)
    n2d = _mins(night_to_day)
    t = max(0, int(transition_min))

    if _in_range(n, (d2n - t) % 1440, d2n):
        return PHASE_TRANSITION_TO_NIGHT
    if _in_range(n, d2n, (n2d - t) % 1440):
        return PHASE_NIGHT
    if _in_range(n, (n2d - t) % 1440, n2d):
        return PHASE_TRANSITION_TO_DAY
    return PHASE_DAY


def compute_target(phase: str, day_temp: float, night_temp: float) -> float:
    """Map phase -> effective setpoint, snapped to 0.5 °C."""
    if phase == PHASE_DAY:
        return float(day_temp)
    if phase == PHASE_NIGHT:
        return float(night_temp)
    return round((day_temp + night_temp)) / 2


def _with_offset(base: float, offset: Any) -> float:
    try:
        return round((base + float(offset)) * 2) / 2
    except (TypeError, ValueError):
        return base


def _boundary_times(
    day_to_night: time,
    night_to_day: time,
    transition_min: int,
) -> set[time]:
    """Return the four clock instants where this schedule changes phase."""
    t = max(0, int(transition_min))
    d2n_min = _mins(day_to_night)
    n2d_min = _mins(night_to_day)
    boundaries = {
        (d2n_min - t) % 1440,
        d2n_min,
        (n2d_min - t) % 1440,
        n2d_min,
    }
    return {time(b // 60, b % 60) for b in boundaries}


class HeatingScheduleCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Owns schedule logic, time subscriptions, and device application."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN)
        self.entry = entry
        self.boiler = None  # set by __init__.py after construction
        self._unsub_times: list[Callable[[], None]] = []
        self._unsub_states: Callable[[], None] | None = None
        self._unsub_options: Callable[[], None] | None = None
        # Wakes the boiler up when a min on/off hold ends: the rooms may be
        # quiet then, and nothing else would re-evaluate it.
        self._unsub_hold: Callable[[], None] | None = None
        self._unsub_tick: Callable[[], None] | None = None
        # Per room: (monotonic time, reading) on each change, for its trend.
        self._samples: dict[str, deque[tuple[float, float]]] = {}
        # Last shortfall row per device, with the monotonic time it was read.
        self._last_rows: dict[str, tuple[float, dict[str, Any]]] = {}
        # Last target sent to each device, with the monotonic time.
        self._sent: dict[str, tuple[float, float]] = {}

    async def async_setup(self) -> None:
        self._register_time_listeners()
        self._register_state_listeners()
        self._unsub_options = self.entry.add_update_listener(self._on_options)
        # Predictions move on with time while sensors are quiet: the smart
        # algorithm looks again every minute. Nothing happens with it off.
        self._unsub_tick = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=60)
        )
        await self.async_refresh()

    async def async_teardown(self) -> None:
        for unsub in self._unsub_times:
            unsub()
        self._unsub_times.clear()
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None
        if self._unsub_options:
            self._unsub_options()
            self._unsub_options = None
        if self._unsub_hold:
            self._unsub_hold()
            self._unsub_hold = None
        if self._unsub_tick:
            self._unsub_tick()
            self._unsub_tick = None

    def _register_time_listeners(self) -> None:
        for unsub in self._unsub_times:
            unsub()
        self._unsub_times.clear()

        opts = self._opts()
        transition_min = int(opts[OPT_TRANSITION_MIN])

        boundaries: set[time] = set()
        boundaries |= _boundary_times(
            _parse_time(opts[OPT_DAY_TO_NIGHT]),
            _parse_time(opts[OPT_NIGHT_TO_DAY]),
            transition_min,
        )
        boundaries |= _boundary_times(
            _parse_time(opts[OPT_BED_DAY_TO_NIGHT]),
            _parse_time(opts[OPT_BED_NIGHT_TO_DAY]),
            transition_min,
        )

        for t in boundaries:
            unsub = async_track_time_change(
                self.hass,
                self._async_boundary_reached,
                hour=t.hour,
                minute=t.minute,
                second=0,
            )
            self._unsub_times.append(unsub)

    def _register_state_listeners(self) -> None:
        """Watch everything that feeds boiler demand.

        That is the tracked climate entities, whose current_temperature is now
        the ambient reading, and the sensors behind each zone. The boiler used
        to keep this subscription for a room list of its own; there is no such
        list any more.
        """
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None

        opts = self._opts()
        watched = {
            d[DEV_ENTITY_ID]
            for d in opts.get(OPT_DEVICES, []) or []
            if d.get(DEV_ENTITY_ID)
        }
        for branch in opts.get(OPT_BRANCHES, []) or []:
            watched.update(s for s in branch.get(BRANCH_SENSORS) or [] if s)

        if not watched:
            return

        self._unsub_states = async_track_state_change_event(
            self.hass, sorted(watched), self._async_source_changed
        )

    @callback
    def _async_boundary_reached(self, _now: datetime) -> None:
        self.hass.async_create_task(self.async_refresh())

    @callback
    def _async_tick(self, _now) -> None:
        opts = self._opts()
        if opts.get(OPT_BOILER_SMART) or opts.get(OPT_BOILER_V3):
            self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _async_hold_ended(self, _now) -> None:
        self._unsub_hold = None
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _async_source_changed(self, _event) -> None:
        self.hass.async_create_task(self.async_request_refresh())

    async def _on_options(
        self, _hass: HomeAssistant, _entry: ConfigEntry
    ) -> None:
        self._register_time_listeners()
        self._register_state_listeners()
        await self.async_refresh()

    def _opts(self) -> dict[str, Any]:
        """Return entry options with defaults filled in for any missing keys."""
        return {**DEFAULTS, **(self.entry.options or {})}

    async def _async_update_data(self) -> dict[str, Any]:
        opts = self._opts()
        now_t = dt_util.now().time()
        transition_min = int(opts[OPT_TRANSITION_MIN])

        main_phase = compute_phase(
            now_t,
            _parse_time(opts[OPT_DAY_TO_NIGHT]),
            _parse_time(opts[OPT_NIGHT_TO_DAY]),
            transition_min,
        )
        bed_phase = compute_phase(
            now_t,
            _parse_time(opts[OPT_BED_DAY_TO_NIGHT]),
            _parse_time(opts[OPT_BED_NIGHT_TO_DAY]),
            transition_min,
        )

        day_t = float(opts[OPT_DAY_TEMP])
        night_t = float(opts[OPT_NIGHT_TEMP])
        bed_night_t = float(opts[OPT_BED_NIGHT_TEMP])

        main_target = compute_target(main_phase, day_t, night_t)
        bed_target = compute_target(bed_phase, day_t, bed_night_t)

        demand = await self._apply_to_devices(opts, main_target, bed_target)
        # Worst shortfall first: that is the one setting the power level, and
        # the one worth seeing at the top of a breakdown.
        demand.sort(key=lambda row: row["diff"], reverse=True)

        boiler_state: dict[str, Any] = {
            "max_diff": None,
            "power": None,
            "switch": None,
            "active": False,
        }
        if self.boiler is not None:
            boiler_state = await self.boiler.evaluate_and_apply(
                opts,
                [row["diff"] for row in demand if row.get("boiler", True)],
                main_phase,
                [row for row in demand if row.get("boiler", True)],
            )
            if self._unsub_hold:
                self._unsub_hold()
                self._unsub_hold = None
            hold_min = boiler_state.get("hold_min") or 0
            if hold_min > 0:
                self._unsub_hold = async_call_later(
                    self.hass, hold_min * 60 + 5, self._async_hold_ended
                )

        return {
            "main_phase": main_phase,
            "bed_phase": bed_phase,
            "main_target": main_target,
            "bed_target": bed_target,
            "demand": demand,
            "boiler": boiler_state,
        }

    async def _apply_to_devices(
        self,
        opts: dict,
        main_target: float,
        bed_target: float,
    ) -> list[dict[str, Any]]:
        """Push targets to the tracked climate entities and read back demand.

        The shortfall is measured against the target the device is actually
        driven to, offset included, so a room deliberately kept warmer is not
        assessed as if it were not -- unless the device says its offset is
        only there to centre a head's own swing, then against the bare target.
        """
        summer = bool(opts.get(OPT_BOILER_SUMMER, False))
        demand: list[dict[str, Any]] = []
        tasks = []
        now = monotime.monotonic()

        for dev in opts.get(OPT_DEVICES, []) or []:
            entity_id: str = dev[DEV_ENTITY_ID]

            state = self.hass.states.get(entity_id)
            if state is None or state.state in _UNUSABLE:
                _LOGGER.debug("Skipping %s — state %s", entity_id, state)
                self._keep_last_row(entity_id, now, summer, demand)
                continue

            if summer:
                target = _max_temp_for(state)
            else:
                base = bed_target if dev.get(DEV_IS_BEDROOM) else main_target
                target = _with_offset(base, dev.get(DEV_OFFSET, 0.0))
                ambient = _as_float(state.attributes.get("current_temperature"))
                if ambient is not None:
                    row = _demand_row(
                        entity_id,
                        state.attributes.get("friendly_name") or entity_id,
                        target
                        if dev.get(DEV_BOILER_OFFSET, True)
                        else base,
                        ambient,
                    )
                    row["boiler"] = bool(dev.get(DEV_BOILER, True))
                    self._add_source_info(row, state)
                    self._add_prediction(entity_id, row, ambient, now, opts)
                    self._last_rows[entity_id] = (now, row)
                    demand.append(row)
                else:
                    self._keep_last_row(entity_id, now, summer, demand)

            if not self._target_due(entity_id, target, state, now):
                continue
            self._sent[entity_id] = (now, target)
            tasks.append(
                self.hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": entity_id, "temperature": target},
                    blocking=False,
                )
            )

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for r in results:
                if isinstance(r, Exception):
                    _LOGGER.warning("set_temperature failed: %s", r)

        return demand

    def _target_due(
        self, entity_id: str, target: float, state, now: float
    ) -> bool:
        """Whether the target has to be sent to this device now.

        It used to go to every device on every pass -- once a minute with the
        boiler's tick, also to battery heads over Zigbee. Now: when it
        changes; again after TARGET_RETRY_S while the device still shows
        another one (a lost command, a change made by hand); and every
        TARGET_RESYNC_S regardless.
        """
        last = self._sent.get(entity_id)
        if last is None or abs(last[1] - target) > 0.01:
            return True
        age = now - last[0]
        shown = _as_float(state.attributes.get("temperature"))
        if shown is None or abs(shown - target) > 0.01:
            return age >= TARGET_RETRY_S
        return age >= TARGET_RESYNC_S

    def _add_prediction(
        self, key: str, row: dict[str, Any], current: float, now: float,
        opts: dict[str, Any],
    ) -> None:
        """Add the room's trend (C/h) and predicted shortfall to its row.

        Least squares over the last ROOM_TREND_WINDOW_S of readings, the held
        reading included at `now` (a flat room has to read as flat). A step
        larger than ROOM_TREND_JUMP is a sensor or a zone minimum coming back,
        not a trend: the history restarts there.
        """
        dq = self._samples.setdefault(key, deque())
        if dq and abs(current - dq[-1][1]) > ROOM_TREND_JUMP:
            dq.clear()
        if not dq or dq[-1][1] != current:
            dq.append((now, current))
        cutoff = now - ROOM_TREND_WINDOW_S
        while len(dq) > 2 and dq[1][0] <= cutoff:
            dq.popleft()
        pts = [(max(t, cutoff), v) for t, v in dq] + [(now, current)]
        slope = None
        if len(pts) >= 3 and pts[-1][0] - pts[0][0] >= ROOM_TREND_WINDOW_S / 3:
            n = len(pts)
            mx = sum(t for t, _ in pts) / n
            my = sum(v for _, v in pts) / n
            sxx = sum((t - mx) ** 2 for t, _ in pts)
            if sxx > 0:
                slope = sum((t - mx) * (v - my) for t, v in pts) / sxx  # C/s
        try:
            lead_s = max(0.0, float(opts.get(OPT_BOILER_LEAD, 30))) * 60
        except (TypeError, ValueError):
            lead_s = 1800.0
        shift = 0.0
        if slope is not None:
            shift = max(-ROOM_TREND_MAX_SHIFT, min(ROOM_TREND_MAX_SHIFT, slope * lead_s))
        row["trend"] = None if slope is None else round(slope * 3600, 2)
        row["pred"] = round(row["diff"] - shift, 2)

    def _add_source_info(self, row: dict[str, Any], state) -> None:
        """Zone or head, its pump, and how long its sensor has been silent.

        A zone of this integration carries its pump and sensors in its
        attributes. The age is that of the reading behind the temperature:
        a Zigbee sensor that drops off the network keeps its last value, and
        the room would look steady for hours (the bedroom, 2026-12-11 night).
        """
        attrs = state.attributes
        now = dt_util.utcnow()
        is_zone = "hysteresis" in attrs and "sensors" in attrs
        row["zone"] = bool(is_zone and attrs.get("pump"))
        row["pump_on"] = row["zone"] and attrs.get("hvac_action") == "heating"
        sources = [state]
        if is_zone:
            sources = [
                st for st in (self.hass.states.get(e) for e in attrs.get("sensors") or [])
                if st is not None and st.state not in _UNUSABLE
            ]
        ages = [
            (now - (getattr(st, "last_reported", None) or st.last_updated)).total_seconds()
            for st in sources
        ]
        row["age_s"] = round(max(ages)) if ages else None

    def _keep_last_row(
        self,
        entity_id: str,
        now: float,
        summer: bool,
        demand: list[dict[str, Any]],
    ) -> None:
        """Let a room that went quiet keep its last shortfall for a while.

        Restarting a Zigbee2MQTT instance takes every room behind it offline
        for half a minute. Dropping those rooms from demand made the remaining
        ones decide alone, and the boiler was switched off and on again around
        each restart -- long enough for a head that missed the "on" to hold its
        valve shut. A room that stays silent past the grace period drops out
        as before.
        """
        last = self._last_rows.get(entity_id)
        if summer or last is None:
            return
        seen, row = last
        if now - seen > DEMAND_GRACE_S:
            self._last_rows.pop(entity_id, None)
            return
        demand.append({**row, "stale": True})


# A target the device does not show yet is sent again after this long, and
# every device is given its target again this often (0.15.1).
TARGET_RETRY_S = 300
TARGET_RESYNC_S = 1800


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _demand_row(
    key: str, name: str, target: float, current: float
) -> dict[str, Any]:
    """One room's contribution to boiler demand, as shown in the breakdown."""
    return {
        "key": key,
        "name": str(name),
        "target": round(target, 2),
        "current": round(current, 2),
        "diff": round(target - current, 2),
    }


def _max_temp_for(state) -> float:
    """Read climate entity's `max_temp` attribute, with a sane fallback."""
    try:
        return float(state.attributes.get("max_temp", 30.0))
    except (TypeError, ValueError):
        return 30.0
