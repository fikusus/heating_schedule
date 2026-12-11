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
    OPT_BOILER_MIN_OFF,
    OPT_BOILER_MIN_ON,
    OPT_BOILER_OFF_BELOW,
    OPT_BOILER_PI,
    OPT_BOILER_PI_BAND,
    OPT_BOILER_POWER_ENTITY,
    OPT_BOILER_PUMPS,
    OPT_BOILER_SUMMER,
    OPT_BOILER_SWITCH_ENTITY,
    PHASE_DAY,
    PHASE_NIGHT,
    PI_AVG_MIN_FILL_MIN,
    PI_AVG_WINDOW_MIN,
    PI_INTEGRAL_MAX,
    PI_INTEGRAL_MIN,
    PI_KI,
    PI_MAX_STEP_MIN,
)

# Phases in which the integral learns; it is applied in all of them.
_PI_LEARN_PHASES = (PHASE_DAY, PHASE_NIGHT)
_STORE_VERSION = 1
_SAVE_DELAY_S = 60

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

    @staticmethod
    def _opt_float(opts: dict[str, Any], key: str, default: float) -> float:
        try:
            return float(opts.get(key, default))
        except (TypeError, ValueError):
            return default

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

    def _pi(
        self, opts: dict[str, Any], phase: str | None, max_diff: float,
        base_power: float, boiler_on: bool,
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
        if phase != self._pi_phase:
            self._pi_phase = phase
            self._settled = False
            self._hist.clear()                # a new target: old shortfalls mean nothing
            self._prev_diff = None
        if max_diff >= 0:
            self._settled = True              # the worst room is at or below target
        avg = self._average(now, minutes, max_diff)
        self._avg_diff = avg

        if (
            phase in _PI_LEARN_PHASES and self._settled and minutes > 0
            and avg is not None
        ):
            try:
                band = float(opts.get(OPT_BOILER_PI_BAND, 0.25))
            except (TypeError, ValueError):
                band = 0.25
            err = max(-1.0, min(1.0, avg - band))
            total = base_power + self._integral
            # Anti-windup: no further push into a limit already reached.
            if not ((err > 0 and total >= 100) or (err < 0 and total <= 1)):
                step = PI_KI * err * min(minutes, PI_MAX_STEP_MIN)
                self._integral = max(
                    PI_INTEGRAL_MIN, min(PI_INTEGRAL_MAX, self._integral + step)
                )
                self._save()
        return self._integral

    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {"integral": round(self._integral, 2)}, _SAVE_DELAY_S
        )

    @property
    def integral(self) -> float:
        return self._integral

    async def evaluate_and_apply(
        self, opts: dict[str, Any], shortfalls: list[float],
        phase: str | None = None,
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
        switch_target = self._decide_switch(opts, max_diff, keep_on)

        await self._async_load()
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
            "rooms": len(shortfalls),
            "active": True,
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
