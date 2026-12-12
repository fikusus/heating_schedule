"""Boiler power-level controller for heating_schedule.

Demand arrives already computed, as one shortfall per room:

    shortfall = target - ambient

The coordinator produces those, because it is the part that knows each room's
target including its offset. This module only maps the worst shortfall onto a
power level and an on/off state:

    max_diff = max(shortfalls)
    clamped  = clamp(max_diff, 0, 1)
    power    = round(clamped * 99 + 1)
    switch   = OFF if max_diff < 0 else ON

With "Boiler PI" on, an integral is added to that power:

    integral += PI_KI * (avg_max_diff - band) * minutes
                                                (day or night, once the rooms
                                                 have reached the target, not
                                                 saturated)
    power     = clamp(round(clamped * 99 + 1 + integral), 1, 100)

The proportional part alone holds power only while a room stays short of its
target, so the house settled a fixed distance below it -- 0.5 to 1 C on frosty
days. The integral removes that offset without an outdoor sensor.

It is applied in every phase but learns only in the settled ones. During a
transition the target moves, so the shortfall says nothing about the power the
house needs: the morning ramp would wind it up by tens of percent.

Within a settled phase it learns both ways, but only from the moment the worst
room first reaches the target. The boiler is switched off as soon as every room
is above its target, so learning only while it runs (0.12.0/0.12.1) meant the
integral could only grow: on a milder day the boiler then came on at the power
of the coldest night. Now a house that is too warm unwinds it, boiler off or
not. The wait for the target keeps the evening set-back from wiping it: while
the house coasts down to the night target it is above it on purpose. It
survives restarts.

It learns from the worst shortfall averaged over the last hour (0.12.5), not
from its instant value. Every room swings around its own target, and with five
or six rooms one of them is nearly always at the bottom of its swing: the
instant worst shortfall sat above zero ~96 % of a mild day while every room
averaged on target and the heads throttled to 0-40 %, so the integral never
unwound and the boiler stayed at 100 %. The power itself still follows the
instant value. The average restarts with each phase and after a restart, and
learning waits until it covers PI_AVG_MIN_FILL_MIN.

The average alone did not unwind it either (0.12.5): it stayed near +0.2,
because at every moment some room is at the bottom of its swing. Room
temperatures cannot show surplus heat while the heads throttle it away; only
accepting a little shortfall and seeing whether it grows can. So the integral
learns from that average minus a tolerance, "Boiler PI Tolerance" (0.25 C by
default, a little over the zone pumps' 0.2 C hysteresis): within it the power
is slowly taken down, past it put back.

Pauses (0.12.9). The switch used to follow max_diff >= 0 on every pass: the
boiler went off only while every room was above its target and came back the
moment one dipped, so a pause lasted minutes and each one cost a slow
re-ignition. Now it goes off once the worst room is less than "Boiler Off
Below" short (0.0 = the old rule), and each state is held: "Boiler Min Off"
(15 min) before it may come back, "Boiler Min On" (10 min) before it may go off
again. A room BOILER_FORCE_ON_DIFF short ends a pause early; keep-on, summer
and control off are never held. The timers start afresh after a restart.

Smart algorithm (0.13.0, switch "Boiler Smart"). The worst room alone used to
decide: one room that never quite reached its target (a sensor on an outside
wall, a bathroom) held the boiler on, and the proportional part gave it +30 %
for 0.3 C while every other head throttled the surplus away. The boiler can
not burn below ~14 kW, so heat it is not asked for is heat wasted. Now every
room is judged on where it will be in "Boiler Lead" minutes (its trend, from
the coordinator), and:

    on    -> off  (0.13.2: only once the power is down to "Boiler Pause
                  Below", 10 %; in a frost a pause is paid back at high power)
                  when every room is predicted at its target, allowing one
                  room still short by up to "Boiler Off Allow" if it is not
                  falling (a sensor on an outside wall that never quite gets
                  there must not hold the boiler on)
    off   -> on   when "Boiler On Rooms" rooms are predicted short by more than
                  "Boiler Room Short", or the mean predicted shortfall is above
                  "Boiler On Mean"; any room "Boiler Force On" short starts it
                  at once, past the minimum off time
    power         1 + "Boiler P Gain" x mean predicted shortfall + integral
                  (the integral learns from the hour average of that mean
                  against "Boiler Mean Tolerance": up only while the boiler
                  runs, down at any time)

Between the two conditions the boiler keeps its state: once started it runs
until the rooms are fed. The minimum on/off times of 0.12.9 still apply.

Algorithm v3 (0.14.0, switch "Boiler v3") replaces both while on: a base
load learned in gas units, no rectified mean, long cycles at minimum only when
the house needs less than the burner's minimum. See boiler_v3.py.

Earlier versions read a separate list of room sensors of their own. That list
duplicated what the climate entities already knew, and comparing against the
bare schedule target meant a room's offset was ignored: a room driven to
target + 1.0 was assessed as if it were driven to target, so the boiler
consistently under-read demand exactly where it had been raised by hand.
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    BOILER_FORCE_ON_DIFF,
    DOMAIN,
    OPT_BOILER_ENABLED,
    OPT_BOILER_KEEP_ON,
    OPT_BOILER_FORCE,
    OPT_BOILER_LEAD,
    OPT_BOILER_MEAN_BAND,
    OPT_BOILER_MIN_OFF,
    OPT_BOILER_OFF_ALLOW,
    OPT_BOILER_ON_MEAN,
    OPT_BOILER_ON_ROOMS,
    OPT_BOILER_P_GAIN,
    OPT_BOILER_PAUSE_BELOW,
    OPT_BOILER_ROOM_SHORT,
    OPT_BOILER_SMART,
    OPT_BOILER_MIN_ON,
    OPT_BOILER_OFF_BELOW,
    OPT_BOILER_PI,
    OPT_BOILER_PI_BAND,
    OPT_BOILER_POWER_ENTITY,
    OPT_BOILER_PUMPS,
    OPT_BOILER_SUMMER,
    OPT_BOILER_SWITCH_ENTITY,
    OPT_BOILER_FLOW_TEMP_ENTITY,
    OPT_BOILER_RETURN_TEMP_ENTITY,
    OPT_BOILER_GAS_FLOW_ENTITY,
    OPT_BOILER_V3,
    OPT_V3_COMFORT,
    OPT_V3_MAX_GAS,
    OPT_V3_STALE_MIN,
    OPT_V3_ZONE_FF,
    PHASE_DAY,
    PHASE_NIGHT,
    PI_AVG_MIN_FILL_MIN,
    PI_AVG_WINDOW_MIN,
    PI_INTEGRAL_MAX,
    PI_INTEGRAL_MIN,
    PI_KI,
    PI_MAX_STEP_MIN,
    ROOM_RISING_C_PER_H,
    SMART_PI_SCALE,
    ROOM_SATISFIED,
)
from .boiler_v3 import BoilerV3

# Phases in which the integral learns; it is applied in all of them.
_PI_LEARN_PHASES = (PHASE_DAY, PHASE_NIGHT)
_STORE_VERSION = 1
_SAVE_DELAY_S = 60
# v3's running state (room averages, boost, timers) changes every minute. It
# is written this often at most, and at shutdown: a save is always pending,
# so Home Assistant's final write takes the state as it is then.
_SAVE_IDLE_S = 600

_LOGGER = logging.getLogger(__name__)

EMPTY_STATE: dict[str, Any] = {
    "max_diff": None,
    "power": None,
    "switch": None,
    "active": False,
}


class BoilerController:
    """Maps room shortfalls onto boiler power, on/off state and pumps."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        coordinator,  # HeatingScheduleCoordinator (avoid circular import)
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._store: Store = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.boiler_pi"
        )
        self._integral = 0.0
        self._loaded = False
        self._last_eval: float | None = None  # monotonic seconds
        # The phase the integral last saw, and whether the worst room has reached
        # its target since that phase began (learning waits for it).
        self._pi_phase: str | None = None
        self._pi_mode: str | None = None
        self._settled = False
        # Worst shortfall history for the averaged learning signal:
        # (end of interval, value held over it, interval length in minutes).
        self._hist: deque[tuple[float, float, float]] = deque()
        self._prev_diff: float | None = None
        self._avg_diff: float | None = None
        # The switch state this controller decided, and since when (monotonic).
        self._sw: str | None = None
        self._sw_since = 0.0
        self._hold_left_s = 0.0
        self._v3 = BoilerV3()
        self._save_due: float | None = None   # monotonic: when the pending write is due

    @staticmethod
    def _opt_float(opts: dict[str, Any], key: str, default: float) -> float:
        try:
            return float(opts.get(key, default))
        except (TypeError, ValueError):
            return default

    def _decide_smart(
        self, opts: dict[str, Any], rows: list[dict[str, Any]], keep_on: bool,
        power_now: float = 0.0,
    ) -> tuple[str, float, int]:
        """Smart on/off; returns (switch, mean predicted shortfall, rooms short)."""
        f = self._opt_float
        room_short = f(opts, OPT_BOILER_ROOM_SHORT, 0.15)
        on_rooms = max(1, int(f(opts, OPT_BOILER_ON_ROOMS, 2)))
        on_mean = f(opts, OPT_BOILER_ON_MEAN, 0.1)
        off_allow = f(opts, OPT_BOILER_OFF_ALLOW, 0.3)
        force_at = f(opts, OPT_BOILER_FORCE, 0.6)

        preds = [r["pred"] for r in rows]
        mean = sum(max(p, 0.0) for p in preds) / len(preds)
        short = sum(1 for p in preds if p > room_short)
        force = any(max(r["pred"], r["diff"]) >= force_at for r in rows)
        hungry = [r for r in rows if r["pred"] > ROOM_SATISFIED]
        fed = not hungry or (
            len(hungry) == 1
            and hungry[0]["diff"] <= off_allow
            and (hungry[0].get("trend") or 0.0) > -ROOM_RISING_C_PER_H
        )
        # Fed is not enough while the house still needs more than the burner's
        # minimum: then the power comes down first and the pause waits.
        pausable = fed and power_now <= f(opts, OPT_BOILER_PAUSE_BELOW, 10)
        want_on = force or short >= on_rooms or mean > on_mean

        now = time.monotonic()
        self._hold_left_s = 0.0
        if keep_on:
            target = "on"
        elif self._sw is None:
            target = "on" if (want_on or not pausable) else "off"
        else:
            held = now - self._sw_since
            target = self._sw
            if self._sw == "on" and pausable:
                hold = f(opts, OPT_BOILER_MIN_ON, 10) * 60
                if held >= hold:
                    target = "off"
                else:
                    self._hold_left_s = hold - held
            elif self._sw == "off" and want_on:
                hold = 0.0 if force else f(opts, OPT_BOILER_MIN_OFF, 15) * 60
                if held >= hold:
                    target = "on"
                else:
                    self._hold_left_s = hold - held
        if target != self._sw:
            self._sw = target
            self._sw_since = now
        return target, mean, short

    def _decide_switch(
        self, opts: dict[str, Any], max_diff: float, keep_on: bool
    ) -> str:
        """On/off with a threshold and minimum on/off times."""
        now = time.monotonic()
        off_below = self._opt_float(opts, OPT_BOILER_OFF_BELOW, 0.0)
        want = "on" if (max_diff >= off_below or keep_on) else "off"
        target = want
        self._hold_left_s = 0.0
        if self._sw is not None and want != self._sw and not keep_on:
            held = now - self._sw_since
            if self._sw == "off":
                hold = self._opt_float(opts, OPT_BOILER_MIN_OFF, 15) * 60
                if max_diff >= BOILER_FORCE_ON_DIFF:
                    hold = 0.0                # a room is well short: no waiting
            else:
                hold = self._opt_float(opts, OPT_BOILER_MIN_ON, 10) * 60
            if held < hold:
                target = self._sw
                self._hold_left_s = hold - held
        if target != self._sw:
            self._sw = target
            self._sw_since = now
        return target

    def _average(self, now: float, minutes: float, max_diff: float) -> float | None:
        """Time-weighted worst shortfall over the window; None while too short."""
        if self._prev_diff is not None and minutes > 0:
            self._hist.append(
                (now, self._prev_diff, min(minutes, PI_MAX_STEP_MIN))
            )
        self._prev_diff = max_diff
        while self._hist and self._hist[0][0] < now - PI_AVG_WINDOW_MIN * 60:
            self._hist.popleft()
        fill = sum(w for _, _, w in self._hist)
        if fill <= 0:
            return None
        avg = sum(v * w for _, v, w in self._hist) / fill
        return avg if fill >= PI_AVG_MIN_FILL_MIN else None

    async def _async_load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        data = await self._store.async_load() or {}
        try:
            self._integral = float(data.get("integral", 0.0))
        except (TypeError, ValueError):
            self._integral = 0.0
        self._v3.load(data.get("v3"))

    def _pi(
        self, opts: dict[str, Any], phase: str | None, max_diff: float,
        base_power: float, boiler_on: bool,
        signal: float | None = None, band: float | None = None,
    ) -> float:
        """Advance the integral and return the part of it to apply now."""
        now = time.monotonic()
        minutes = 0.0 if self._last_eval is None else (now - self._last_eval) / 60
        self._last_eval = now

        if not opts.get(OPT_BOILER_PI, False):
            if self._integral:
                self._integral = 0.0          # off means plain P, from scratch
                self._save()
            return 0.0
        mode = "smart" if signal is not None else "worst"
        if phase != self._pi_phase or mode != self._pi_mode:
            self._pi_phase = phase
            self._pi_mode = mode
            self._settled = False
            self._hist.clear()                # a new target: old shortfalls mean nothing
            self._prev_diff = None
        if max_diff >= 0:
            self._settled = True              # the worst room is at or below target
        avg = self._average(now, minutes, max_diff if signal is None else signal)
        self._avg_diff = avg

        if (
            phase in _PI_LEARN_PHASES and self._settled and minutes > 0
            and avg is not None
        ):
            if band is None:
                try:
                    band = float(opts.get(OPT_BOILER_PI_BAND, 0.25))
                except (TypeError, ValueError):
                    band = 0.25
            err = avg - band
            if signal is not None:
                err *= SMART_PI_SCALE
            err = max(-1.0, min(1.0, err))
            if signal is not None and not boiler_on and err > 0:
                err = 0.0                     # a pause is meant to be short of heat
            total = base_power + self._integral
            # Anti-windup: no further push into a limit already reached.
            if not ((err > 0 and total >= 100) or (err < 0 and total <= 1)):
                step = PI_KI * err * min(minutes, PI_MAX_STEP_MIN)
                self._integral = max(
                    PI_INTEGRAL_MIN, min(PI_INTEGRAL_MAX, self._integral + step)
                )
                self._save()
        return self._integral

    def _save(self, soon: bool = True) -> None:
        """Schedule a write: in a minute after a change that matters, within
        ten minutes otherwise. A later call never postpones a write that is
        already due sooner (async_delay_save restarts its timer each time)."""
        now = time.monotonic()
        due = now + (_SAVE_DELAY_S if soon else _SAVE_IDLE_S)
        if self._save_due is None or due < self._save_due:
            self._save_due = due
        self._store.async_delay_save(
            self._save_data, max(1.0, self._save_due - now)
        )

    def _save_data(self) -> dict[str, Any]:
        self._save_due = None
        return {
            "integral": round(self._integral, 2),
            "v3": self._v3.dump(),
        }

    @property
    def integral(self) -> float:
        return self._integral

    async def evaluate_and_apply(
        self, opts: dict[str, Any], shortfalls: list[float],
        phase: str | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Compute boiler state and call services. Return state for the sensors."""
        if not opts.get(OPT_BOILER_ENABLED, False):
            # Control is off: the user wants the boiler left to itself, so we
            # release it rather than forcing a state on the way out.
            _LOGGER.debug("Boiler control disabled, leaving the boiler alone")
            self._sw = None                   # timers start afresh when it returns
            return dict(EMPTY_STATE)

        if opts.get(OPT_BOILER_SUMMER, False):
            # Summer means no heating at all. Returning early used to leave the
            # boiler running at whatever it happened to be, forever.
            _LOGGER.debug("Summer mode, shutting the boiler down")
            self._sw = None
            await self._apply_switch(opts.get(OPT_BOILER_SWITCH_ENTITY), "off")
            await self._apply_pumps(opts.get(OPT_BOILER_PUMPS) or [], "off")
            return dict(EMPTY_STATE)

        if not shortfalls:
            # No room could be read. Running blind is worse than holding, so
            # hold -- but say so, because silence here looks like a stuck boiler.
            _LOGGER.warning(
                "No readable room temperature; boiler left as it is. Check that "
                "the tracked climate entities report current_temperature, or add "
                "a sensor-only zone for the rooms that do not."
            )
            return dict(EMPTY_STATE)

        max_diff = math.floor(max(shortfalls) * 100) / 100  # 2-decimal floor
        clamped = max(0.0, min(max_diff, 1.0))
        base_power = clamped * 99 + 1

        keep_on = bool(opts.get(OPT_BOILER_KEEP_ON, False))
        await self._async_load()
        if opts.get(OPT_BOILER_V3, False) and rows:
            return await self._evaluate_v3(opts, rows, phase, keep_on, max_diff)
        self._v3.sw = None                    # v3 starts afresh when switched on
        smart_rows = [r for r in rows or [] if r.get("pred") is not None]
        smart = bool(opts.get(OPT_BOILER_SMART, False)) and bool(smart_rows)
        mean: float | None = None
        short: int | None = None
        if smart:
            switch_target, mean, short = self._decide_smart(
                opts, smart_rows, keep_on,
                power_now=1 + self._opt_float(opts, OPT_BOILER_P_GAIN, 25)
                * min(sum(max(r["pred"], 0.0) for r in smart_rows) / len(smart_rows), 4.0)
                + self._integral,
            )
            gain = self._opt_float(opts, OPT_BOILER_P_GAIN, 25)
            base_power = 1 + gain * min(mean, 4.0)
            integral = self._pi(
                opts, phase, max_diff, base_power, switch_target == "on",
                signal=mean,
                band=self._opt_float(opts, OPT_BOILER_MEAN_BAND, 0.05),
            )
        else:
            switch_target = self._decide_switch(opts, max_diff, keep_on)
            integral = self._pi(
                opts, phase, max_diff, base_power, switch_target == "on"
            )
        power = int(round(max(1.0, min(100.0, base_power + integral))))

        _LOGGER.debug(
            "Boiler: rooms=%d max_diff=%.2f phase=%s integral=%.1f power=%d "
            "keep_on=%s -> %s",
            len(shortfalls),
            max_diff,
            phase,
            self._integral,
            power,
            keep_on,
            switch_target,
        )

        await self._apply_power(opts.get(OPT_BOILER_POWER_ENTITY), power)
        await self._apply_switch(opts.get(OPT_BOILER_SWITCH_ENTITY), switch_target)
        await self._apply_pumps(opts.get(OPT_BOILER_PUMPS) or [], switch_target)

        return {
            "max_diff": max_diff,
            "power": power,
            "integral": round(self._integral, 1),
            "max_diff_avg": (
                None if self._avg_diff is None else round(self._avg_diff, 2)
            ),
            "switch": switch_target,
            "keep_on": keep_on,
            "hold_min": round(self._hold_left_s / 60, 1),
            "algo": "smart" if smart else "worst",
            "mean": None if mean is None else round(mean, 2),
            "rooms_short": short,
            "rooms": len(shortfalls),
            "active": True,
        }

    def _read_float(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            v = float(state.state)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) else None

    async def _evaluate_v3(
        self, opts: dict[str, Any], rows: list[dict[str, Any]],
        phase: str | None, keep_on: bool, max_diff: float,
    ) -> dict[str, Any]:
        """Algorithm v3: see boiler_v3.py."""
        f = self._opt_float
        self._sw = None                       # the other algorithms start afresh
        switch_target, power, changed = self._v3.step(
            rows,
            phase,
            phase in _PI_LEARN_PHASES,
            self._read_float(opts.get(OPT_BOILER_GAS_FLOW_ENTITY)),
            self._read_float(opts.get(OPT_BOILER_FLOW_TEMP_ENTITY)),
            keep_on,
            f(opts, OPT_V3_MAX_GAS, 3.0),
            f(opts, OPT_V3_ZONE_FF, 0.2),
            f(opts, OPT_V3_STALE_MIN, 90) * 60,
            delta=max(0.0, min(0.5, f(opts, OPT_V3_COMFORT, 0.1))),
            ret=self._read_float(opts.get(OPT_BOILER_RETURN_TEMP_ENTITY)),
        )
        self._save(soon=changed)
        info = self._v3.info
        self._hold_left_s = info.get("hold_min", 0) * 60
        _LOGGER.debug("Boiler v3: %s -> %s %d%%", info, switch_target, power)
        await self._apply_power(opts.get(OPT_BOILER_POWER_ENTITY), power)
        await self._apply_switch(opts.get(OPT_BOILER_SWITCH_ENTITY), switch_target)
        await self._apply_pumps(opts.get(OPT_BOILER_PUMPS) or [], switch_target)
        return {
            "max_diff": max_diff,
            "power": power,
            "integral": round(self._integral, 1),
            "max_diff_avg": None,
            "switch": switch_target,
            "keep_on": keep_on,
            "rooms": len(rows),
            "active": True,
            **info,
        }

    async def _apply_power(self, power_entity: str | None, power: int) -> None:
        if not power_entity:
            return
        if self.hass.states.get(power_entity) is None:
            _LOGGER.debug("Boiler power entity %s not found, skipping", power_entity)
            return
        await self.hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": power_entity, "value": power},
            blocking=False,
        )

    async def _apply_switch(self, switch_entity: str | None, target: str) -> None:
        if not switch_entity:
            return
        if self.hass.states.get(switch_entity) is None:
            _LOGGER.warning(
                "Boiler switch entity %s does not exist, skipping", switch_entity
            )
            return
        service = "turn_on" if target == "on" else "turn_off"
        _LOGGER.debug("Boiler switch %s -> %s", switch_entity, service)
        await self.hass.services.async_call(
            "switch",
            service,
            {"entity_id": switch_entity},
            blocking=False,
        )

    async def _apply_pumps(self, pumps: list[str], target: str) -> None:
        """Mirror the boiler switch state on each configured pump."""
        valid = [p for p in pumps if p and self.hass.states.get(p) is not None]
        if not valid:
            return
        service = "turn_on" if target == "on" else "turn_off"
        _LOGGER.debug("Boiler pumps %s -> %s", valid, service)
        await self.hass.services.async_call(
            "switch",
            service,
            {"entity_id": valid},
            blocking=False,
        )
