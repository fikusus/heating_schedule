"""Boiler algorithm v3 (0.14.0-0.14.4): a learned base load in gas units, no weather.

Why. The burner cannot go below ~1.65 m3/h (~14 kW). In a frost the house needs
more than that and a pause is only paid back later at high power; in a thaw it
needs less and the only way to give less is long cycles at minimum. The smart
algorithm (0.13.x) took the positive part of each room's shortfall, so noise
alone kept its average above the tolerance and the integral could only grow
(~+25 %/h with the house on target): power never came down to where a pause was
allowed. v3 replaces it:

    e_i   = target_i - T_i              signed, per room
    ē_i   = EMA(e_i)                    20 min for heads, 45 min for pump zones,
                                        clipped to -0.3..+0.5; a room whose
                                        sensor has been silent too long is left
                                        out
    E     = mean(ē_i)                   no rectification: on target reads ~0
    R     = Σ [ē_i >= 0.2] + [ē_i >= 0.4]

    B     learned base load, m3/h of gas: the gas that holds the targets.
          Every 10 min in a settled phase, not during/after a DHW draw:
            R >= 1, burner on, not at the knob's flow cap   B += 0.03·min(R,3)
            R == 0 and E <= 0                                B -= 0.02 (0.05 if
                                                                E <= -0.15)
            at minimum, flow at the cap for 15 min, E <= 0   B -= 0.05
            in PULSE                                         B -> duty·1.65
          A Heatronic self-cutoff (flame out on flow temperature)  B -= 0.15.
          A target change moves B by 0.08/°C and freezes it until the rooms
          have reached the new target.

    u     = B + clamp(E, -0.2, +0.3) + zone feed-forward + boost
            clamped to 1.65..max, slew +0.15/-0.30 per minute, -> HS % by a
            measured gas map. Held at its last value during a DHW draw.

    mode  B >= 1.05·1.65 -> CONT: burner kept on (a pause only once the house
                            is 0.2 over on average for 20 min)
          B <  0.95·1.65 -> PULSE: long cycles at minimum (>= 12 min on,
                            >= 15 min off, the off time from the duty B/1.65)

0.14.1: a comfort offset δ (0.1 °C by default) is taken off every room's
smoothed error -- the house is aimed a little below target, so the base stops
chasing one room's 0.1 °C. The knob's flow cap is learned (the highest flow of
the last hours while burning), not configured. After a gap (restart, control
off) the averages start afresh and learning waits 10 min; the command starts
at the base on every ignition.

0.14.3: a target change is a known step in a room's error, so the room's
average is moved by it at once instead of forgetting the old target over 20-45
min. The freeze after a change therefore really lasts until the rooms have
arrived, and after a drop the burner is paused as soon as the house reads 0.2
over the new targets (no 20 min wait): coasting down is not surplus, the base
is left alone.

0.14.4 (the night of 12-11/12, the first whole-house setback under v3):
PULSE no longer switches off on the averages alone -- the house must also be on
its aim right now and no room short right now (the zones' 45 min averages
remembered a warm hour while bedroom and 2F were 0.4 under) -- and a burn lasts
what the duty asks for with a 15 min pause, 900·d/(1-d) s (12 min..3 h), unless
the house is really over. The base that held the day's targets is remembered at
the evening drop and given back at the morning rise (the night's base is the
night's: the walls feed the rooms and it winds down). The boost after a rise
lasts until the rooms arrive (4 h at most), and one starved room can neither
re-arm it nor hold it. The flow cap is the highest flow of 24 h, not 6: a night
at minimum is not a lower knob.

The gas meter never feeds the power: it also serves DHW and the cooker. It is
only used to recognise when the boiler is not following the command (DHW draw,
soft start) -- then learning is frozen and the command held.
"""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any

GAS_MIN = 1.65                   # the command's floor (GAS_MAP); the real one is learned
GMIN_LO, GMIN_HI = 1.55, 2.0     # bounds of the learned burner minimum
LOW_ZONE = 0.25                  # this far above the minimum the command hardly moves the burner
ZONE_CALL_S = 3600               # a pump on this long without a break is calling for heat
GAS_ABS_MAX = 3.62
# (HS %, m3/h): the burner's ceiling for a command, measured on 2026-12-10/11
# with the flow below the knob's cap. The 1-2-4 input asks for power (Bosch FR 50
# manual: "geforderte Heizleistung" only over 1-2-4). Scale of the SmartTherm
# from 0.15.0: 1 % = PWM 0.26 (burner minimum), 100 % = PWM 0.70 (full power);
# before it, 100 % = PWM 1.00 and the burner was full at ~60 %.
GAS_MAP: list[tuple[float, float]] = [
    (1.0, 1.65), (28.0, 2.0), (43.0, 2.2), (63.0, 2.95), (83.0, 3.45),
    (100.0, 3.62),
]
# Commands up to this hardly move the burner off its minimum (old 13 %, new 21 %).
AT_MIN_GAS = 1.91

TAU_HEAD_S = 20 * 60
TAU_ZONE_S = 45 * 60
TAU_DUTY_S = 2 * 3600
TAU_BURN_S = 3 * 3600
CLIP_LO, CLIP_HI = -0.3, 0.5
LEARN_EVERY_S = 600
B_MIN, B_MAX = 0.4, 3.2
FLOW_CAP_DEFAULT = 52.0          # pipe sensor at knob "3", until learned
FLOW_CAP_LO, FLOW_CAP_HI = 40.0, 75.0
FLOW_CAP_HOURS = 24              # a night at minimum must not pass for a lower knob
FLOW_CAP_MARGIN = 2.0
GAP_S = 600.0
EMERGENCY_DIFF = 1.0
EMERGENCY_TEMP = 17.0
FORCE_DIFF = 0.6
FREEZE_S = 4 * 3600              # a target change freezes the base this long at most
RECOVER_S = 90 * 60              # a raised target is given this long (the boost's length)
COAST_MIN_ON_S = 720             # the burner's shortest run before a coast pause
PULSE_ON_MIN_S, PULSE_ON_MAX_S = 720.0, 3 * 3600.0
PULSE_OFF_MIN_S = 900.0
BOOST_MAX_S = 4 * 3600           # a boost after a rise: until the rooms arrive, this at most
BDAY_MAX_AGE_S = 16 * 3600       # the day's base is given back within this long
BDAY_MIN_DROP = 0.45             # ... after a drop of at least this much on average (not one room's)
BDAY_SLACK = 0.1


def pct_to_gas(p: float) -> float:
    if p <= GAS_MAP[0][0]:
        return GAS_MAP[0][1]
    for (a, b), (c, d) in zip(GAS_MAP, GAS_MAP[1:]):
        if p <= c:
            return b + (d - b) * (p - a) / (c - a)
    return GAS_MAP[-1][1]


def gas_to_pct(u: float) -> int:
    if u <= GAS_MAP[0][1]:
        return 1
    for (a, b), (c, d) in zip(GAS_MAP, GAS_MAP[1:]):
        if u <= d:
            return int(round(a + (c - a) * (u - b) / (d - b)))
    return int(GAS_MAP[-1][0])


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


class BoilerV3:
    """State and decisions of algorithm v3. Pure: no Home Assistant calls."""

    def __init__(self) -> None:
        self.B: float | None = None
        self.mode = "cont"
        self.sw: str | None = None
        self.sw_since = 0.0             # wall clock
        self.last_on_s = 15 * 60.0
        self.u = GAS_MIN
        self.gmin = GAS_MIN             # learned: gas at the burner's minimum
        self._sat_since: float | None = None
        self._pump_since: dict[str, float] = {}
        self._last_t: float | None = None
        self._ema: dict[str, tuple[float, float]] = {}
        self._duty: dict[str, tuple[float, float]] = {}
        self._burn: float | None = None
        self._samples: deque[tuple[float, float, float | None, float | None, bool]] = deque(maxlen=20)
        self._ign_at: float | None = None
        self._abn_since: float | None = None
        self._abn_last = 0.0
        self._abn_dhw = False
        self._dhw_last = 0.0
        self._catchup_until = 0.0
        self._cutoff_seen = False
        self._last_learn = 0.0
        self._neg_since: float | None = None
        self._hot_min_since: float | None = None
        self._force_since: float | None = None
        self._boost_until = 0.0
        self._boost_since = 0.0
        self._prev_targets: dict[str, float] = {}
        self._raised: dict[str, float] = {}      # room -> when its target last went up
        self._fz_short: float | None = None      # the house's shortfall a learning step ago
        self._freeze_dir = 0
        self._freeze_until = 0.0
        # The base that held the day's targets, kept through the night: its
        # value, when it was taken, the targets' mean move since, the lowest.
        self.B_day: float | None = None
        self._bday_at = 0.0
        self._bday_dt = 0.0
        self._bday_low = 0.0
        # Highest burning flow per wall-clock hour: the knob's cap is learned.
        self._flow_max: dict[int, float] = {}
        self.info: dict[str, Any] = {}

    # ------------------------------------------------------------ persistence

    def dump(self) -> dict[str, Any]:
        return {
            "B": None if self.B is None else round(self.B, 3),
            "mode": self.mode,
            "sw": self.sw,
            "sw_since": self.sw_since,
            "last_on_s": round(self.last_on_s),
            "burn": None if self._burn is None else round(self._burn, 3),
            "gmin": round(self.gmin, 3),
            "freeze_dir": self._freeze_dir,
            "freeze_until": self._freeze_until,
            "flow_max": {str(k): v for k, v in self._flow_max.items()},
            "B_day": None if self.B_day is None else round(self.B_day, 3),
            "bday_at": self._bday_at,
            "bday_dt": round(self._bday_dt, 3),
            "bday_low": round(self._bday_low, 3),
        }

    def load(self, data: dict[str, Any] | None) -> None:
        if not data:
            return
        self.B = _f(data.get("B"))
        if "gmin" not in data and self.B is not None and self.B < GAS_MIN + LOW_ZONE:
            # Saved by 0.14.1, whose base wound down against the minimum.
            self.B = GAS_MIN + LOW_ZONE
            data = dict(data, mode="cont")
        if data.get("mode") in ("cont", "pulse"):
            self.mode = data["mode"]
        if data.get("sw") in ("on", "off"):
            self.sw = data["sw"]
            self.sw_since = _f(data.get("sw_since")) or 0.0
        self.last_on_s = _f(data.get("last_on_s")) or self.last_on_s
        b = _f(data.get("burn"))
        if b is not None:
            self._burn = max(0.0, min(1.0, b))
        g = _f(data.get("gmin"))
        if g is not None:
            self.gmin = max(GMIN_LO, min(GMIN_HI, g))
        try:
            self._freeze_dir = int(data.get("freeze_dir") or 0)
        except (TypeError, ValueError):
            self._freeze_dir = 0
        self._freeze_until = _f(data.get("freeze_until")) or 0.0
        self.B_day = _f(data.get("B_day"))
        self._bday_at = _f(data.get("bday_at")) or 0.0
        self._bday_dt = _f(data.get("bday_dt")) or 0.0
        self._bday_low = _f(data.get("bday_low")) or 0.0
        for k, v in (data.get("flow_max") or {}).items():
            fv = _f(v)
            try:
                hour = int(k)
            except (TypeError, ValueError):
                continue
            if fv is not None:
                self._flow_max[hour] = fv

    # -------------------------------------------------------------- flow cap

    def flow_cap(self, now: float) -> float:
        """The knob's cap as the pipe sensor sees it: the highest flow of the
        last FLOW_CAP_HOURS hours of burning (a day: over 6 h a night at
        minimum read as a cap of 41.5 C), less FLOW_CAP_MARGIN (the plateau
        sits ~1 K under the peaks, and "at the cap" must start a little below
        it). The default until a burning hours have been seen. Knob "3" gave
        peaks of 53.2-54.5 C -> ~52.3; knob 2.5 peaked at 50.6 -> 48.6."""
        hour = int(now // 3600)
        recent = [v for h, v in self._flow_max.items() if hour - h < FLOW_CAP_HOURS]
        if len(recent) < 3:                   # too little seen to tell
            return FLOW_CAP_DEFAULT
        return max(FLOW_CAP_LO, min(FLOW_CAP_HI, max(recent) - FLOW_CAP_MARGIN))

    def _note_flow(self, now: float, flow: float | None, burning: bool) -> bool:
        hour = int(now // 3600)
        changed = False
        for h in [h for h in self._flow_max if hour - h >= FLOW_CAP_HOURS]:
            del self._flow_max[h]             # also with the burner off
            changed = True
        if flow is None or not burning:
            return changed
        if flow > self._flow_max.get(hour, -1e9):
            self._flow_max[hour] = round(flow, 2)
            changed = True
        return changed

    # ------------------------------------------------------------------ step

    def step(
        self,
        rows: list[dict[str, Any]],
        phase: str | None,
        learn_phase: bool,
        gas: float | None,
        flow: float | None,
        keep_on: bool,
        max_gas: float,
        zone_ff: float,
        stale_s: float,
        now: float | None = None,
        delta: float = 0.1,
    ) -> tuple[str, int, bool]:
        """Return (switch, HS power %, state changed worth saving)."""
        now = time.time() if now is None else now
        gap = self._last_t is None or now - self._last_t > GAP_S
        dt = 0.0 if gap else max(0.0, now - self._last_t)
        self._last_t = now
        save = False
        max_gas = max(GAS_MIN, min(GAS_ABS_MAX, max_gas))
        if gap:
            # A restart or an hour with control off: old averages mean nothing.
            self._ema.clear()
            self._duty.clear()
            self._samples.clear()
            self._ign_at = None
            self._neg_since = self._hot_min_since = self._force_since = None
            self._abn_since = None
            self._sat_since = None
            self._last_learn = now            # first learning step in 10 min
            self._prev_targets = {}
            self._raised = {}

        if self.B is None:
            sw_on0 = self.sw == "on"
            seed = gas if (gas is not None and gas > 1.2 and sw_on0) else 2.2
            self.B = max(GAS_MIN, min(3.0, seed))
            save = True
        if self._burn is None:
            self._burn = min(1.0, self.B / self.gmin)
        cap = self.flow_cap(now)

        # Rooms: signed, smoothed, the silent ones left out.
        fresh = [
            r for r in rows
            if not r.get("stale")
            and not (stale_s > 0 and (r.get("age_s") or 0) > stale_s)
        ] or list(rows)
        fresh_keys = {r["key"] for r in fresh}
        ebar: list[float] = []
        for r in rows:
            key = r["key"]
            e = r["diff"]
            tau = TAU_ZONE_S if r.get("zone") else TAU_HEAD_S
            prev = self._ema.get(key)
            # A changed target is a known step in this room's error: the
            # average moves with it (it is then the average of "the present
            # target - temperature"), nothing is left to be forgotten.
            t_new, t_old = _f(r.get("target")), self._prev_targets.get(key)
            if prev is not None and t_new is not None and t_old is not None:
                if abs(t_new - t_old) >= 0.05:
                    prev = (prev[0], prev[1] + t_new - t_old)
                if t_new - t_old >= 0.25:
                    self._raised[key] = now
            age = None if prev is None else now - prev[0]
            if prev is None or age > GAP_S:
                val = e                       # back after an absence: afresh
            elif age <= 0:
                val = prev[1]
            else:
                val = prev[1] + (1 - math.exp(-age / tau)) * (e - prev[1])
            self._ema[key] = (now, val)
            r["ema"] = round(val, 2)
            if key in fresh_keys:
                ebar.append(max(CLIP_LO, min(CLIP_HI, val)))
        E_raw = sum(ebar) / len(ebar) if ebar else 0.0
        # Unclipped, to see whether the rooms are getting anywhere.
        short = sum(self._ema[k][1] for k in fresh_keys) / len(fresh_keys) if fresh_keys else 0.0
        raw_now = [max(CLIP_LO, min(CLIP_HI, r["diff"])) for r in fresh]
        # The comfort offset: the house is aimed delta below its targets.
        E_now = (sum(raw_now) / len(raw_now) if raw_now else 0.0) - delta
        ebar = [v - delta for v in ebar]
        E = E_raw - delta
        R = sum((v >= 0.2) + (v >= 0.4) for v in ebar)
        hot_room = any(v >= 0.2 for v in ebar)
        force_now = any(r["diff"] >= FORCE_DIFF for r in fresh)
        # The house wants a boost when it is far short -- two rooms, or one
        # with the average short as well. One starved room (a radiator with no
        # flow) is not the house: more gas does not reach it.
        force_house = force_now and (
            sum(r["diff"] >= FORCE_DIFF for r in fresh) >= 2 or E >= 0.15
        )
        # A room short right now by what "short" means for the averages: a
        # pause ends on it (a zone's 45 min average lags a cooling room by
        # 0.2-0.3 C), and a coast pause does not start.
        short_now = any(r["diff"] >= 0.2 + delta - 1e-9 for r in fresh)
        # Smoothed, so one noisy reading cannot start it; an absolute floor
        # only below a target that is not meant to be that low.
        # (A room whose target has just been raised is far below it by
        # decision, not by failure: the boost has it for the first 90 min.)
        emergency = any(
            (
                r.get("ema") is not None and r["ema"] >= EMERGENCY_DIFF
                and now - self._raised.get(r["key"], -1e12) >= RECOVER_S
            )
            or (
                _f(r.get("current")) is not None and _f(r.get("target")) is not None
                and r["current"] < min(EMERGENCY_TEMP, r["target"] - EMERGENCY_DIFF)
            )
            for r in fresh
        )
        if force_house:
            if self._force_since is None:
                self._force_since = now
        else:
            self._force_since = None

        # Zone pumps: their duty over ~2 h, and the feed-forward on a flip.
        u_z = 0.0
        zone_call: list[str] = []
        for r in rows:
            if not r.get("zone"):
                continue
            on = 1.0 if r.get("pump_on") else 0.0
            prev = self._duty.get(r["key"])
            if prev is None or now - prev[0] > GAP_S:
                d = on
            else:
                d = prev[1] + (1 - math.exp(-(now - prev[0]) / TAU_DUTY_S)) * (on - prev[1])
            self._duty[r["key"]] = (now, d)
            u_z += zone_ff * (on - d)
            # A pump that has run for an hour without a break while its zone
            # is still 0.15 short (raw: the comfort offset is not taken off)
            # is a room short, whatever the offset says.
            if not on or gap:
                self._pump_since.pop(r["key"], None)
            elif r["key"] not in self._pump_since:
                self._pump_since[r["key"]] = now
            raw = self._ema[r["key"]][1]
            if (
                on and now - self._pump_since.get(r["key"], now) >= ZONE_CALL_S
                and r["key"] in fresh_keys and 0.15 <= raw < 0.2 + delta
            ):
                R += 1
                hot_room = True
                zone_call.append(r["key"])

        sw_on = self.sw == "on"
        if dt > 0:
            self._burn += (1 - math.exp(-dt / TAU_BURN_S)) * ((1.0 if sw_on else 0.0) - self._burn)
        burning = sw_on and (gas is None or gas > 1.2)
        if self._note_flow(now, flow, burning and gas is not None):
            save = True

        # One sample a minute for the DHW / self-cutoff detector.
        if not self._samples or now - self._samples[-1][0] >= 55:
            self._samples.append((now, self.u, gas, flow, sw_on))
        abn, kind = self._detect(now, sw_on, cap)
        if abn:
            if self._abn_since is None:
                self._abn_since = now
                self._abn_dhw = False
            self._abn_dhw = self._abn_dhw or kind == "dhw"
            self._abn_last = now
            if kind == "dhw":
                self._dhw_last = now
        elif self._abn_since is not None:
            lasted = now - self._abn_since
            if self._abn_dhw and lasted >= 600:
                self._catchup_until = now + lasted
            self._abn_since = None
        recent_dhw = (abn and kind != "soft") or now - self._dhw_last < 600

        # Target changes, room by room (a room dropping out is not a change).
        cur_t = {r["key"]: r["target"] for r in rows if _f(r.get("target")) is not None}
        common = [k for k in cur_t if k in self._prev_targets]
        dT = (
            sum(cur_t[k] - self._prev_targets[k] for k in common) / len(cur_t)
            if common else 0.0
        )
        self._prev_targets.update(cur_t)
        if abs(dT) >= 0.09:
            # The day's base: taken at a drop (the first step of it), given
            # back as the targets come back. Through a night under lowered
            # targets the base winds down with the walls feeding the rooms;
            # what held the day's targets yesterday is the better start.
            if self.B_day is not None and now - self._bday_at > BDAY_MAX_AGE_S:
                self.B_day = None
            if dT < 0 and self.B_day is None:
                self.B_day = self.B
                self._bday_at = now
                self._bday_dt = self._bday_low = 0.0
            if self.B_day is not None:
                self._bday_dt += dT
                self._bday_low = min(self._bday_low, self._bday_dt)
            self.B = max(B_MIN, min(B_MAX, self.B + 0.08 * dT))
            if dT > 0 and self.B_day is not None:
                if self._bday_low <= -BDAY_MIN_DROP:
                    back = self.B_day - BDAY_SLACK + 0.08 * min(0.0, self._bday_dt)
                    self.B = max(self.B, min(B_MAX, back))
                if self._bday_dt >= -0.05:
                    self.B_day = None
            self._freeze_dir = 1 if dT > 0 else -1
            self._freeze_until = now + FREEZE_S
            self._fz_short = None
            if dT >= 0.25 and not recent_dhw:
                self._boost_until = now + BOOST_MAX_S     # ends when the rooms arrive
                self._boost_since = now
            save = True
        # The freeze ends when the rooms have arrived (the averages were moved
        # with the targets, so E is already that of the new ones) or after
        # 4 h. Up: no room may still be short. Down: not during the pause of
        # the coast -- the base is not to be learned from a house cooling
        # down to its new targets with the burner off.
        coasting = self._freeze_dir < 0 and self.sw == "off"
        if self._freeze_dir and not coasting and (
            now >= self._freeze_until
            or (self._freeze_dir > 0 and E <= 0.05 and not hot_room)
            or (self._freeze_dir < 0 and E >= -0.05)
        ):
            self._freeze_dir = 0
            save = True
        if (
            self._force_since is not None and now - self._force_since >= 600
            and not recent_dhw and self._boost_until <= now
        ):
            self._boost_until = now + 90 * 60
            self._boost_since = now
        if (
            self._boost_until > now and now - self._boost_since >= 600
            and max(E, E_now) <= 0.1 and not force_house
        ):
            self._boost_until = 0.0
        boost = self._boost_until > now

        # Knob cap reached while at minimum: the house takes less than minimum.
        at_min = self.u <= AT_MIN_GAS
        if sw_on and at_min and flow is not None and flow >= cap:
            if self._hot_min_since is None:
                self._hot_min_since = now
        else:
            self._hot_min_since = None
        saturated = (
            flow is not None and gas is not None and flow >= cap
            and gas < self.u - 0.25
        )

        # Not following upwards wherever the flow is: ten minutes with the gas
        # well under the command (the knob holds the flow, or the map is off).
        w10 = [x for x in self._samples if now - x[0] <= 630]
        if len(w10) >= 8 and all(
            x[4] and x[2] is not None and 1.2 < x[2] < x[1] - 0.45 for x in w10
        ):
            saturated = True

        if saturated and R >= 1:
            if self._sat_since is None:
                self._sat_since = now
        else:
            self._sat_since = None
        on_for = now - self.sw_since if sw_on else 0.0

        # Learning, every 10 min.
        if now - self._last_learn >= LEARN_EVERY_S:
            self._last_learn = now
            # The burner's real minimum: ten steady minutes with the command
            # at minimum and nothing else going on. Down fast, up slowly -- a
            # cooker ring only ever adds.
            win = w10
            gs = [x[2] for x in win]
            if (
                len(win) >= 8 and not abn and not recent_dhw and on_for >= 1200
                and all(x[4] and x[1] <= AT_MIN_GAS for x in win)
                and all(g is not None and g > 1.2 for g in gs)
                and max(gs) - min(gs) <= 0.08
            ):
                med = sorted(gs)[len(gs) // 2]
                if GMIN_LO - 0.1 <= med <= GMIN_HI + 0.1:
                    g0 = self.gmin
                    self.gmin += (0.5 if med < self.gmin else 0.15) * (med - self.gmin)
                    self.gmin = max(GMIN_LO, min(GMIN_HI, self.gmin))
                    save = save or abs(self.gmin - g0) >= 0.01
            # A raised target the rooms have not reached in 90 min and are
            # no longer approaching (less than 0.03 C in 10 min): the base is
            # too low (a frost came overnight); it may rise, not fall.
            up_only = (
                self._freeze_dir > 0
                and now - (self._freeze_until - FREEZE_S) >= RECOVER_S
                and self._fz_short is not None and short > self._fz_short - 0.03
            )
            self._fz_short = short
            if (
                learn_phase and not recent_dhw and not emergency
                and (not self._freeze_dir or up_only)
            ):
                B0 = self.B
                soft = kind == "soft"
                # One room short while the house as a whole is warm (a sensor
                # on an outside wall) must not push the base up for ever; a
                # boost may not wind it up faster than one step.
                # Near the burner's minimum a lower base changes nothing in
                # the boiler, so taking it down there needs a real surplus
                # (rooms over target without the comfort offset): otherwise
                # the base winds down against the stop and falls into PULSE.
                # (The learned flow cap is the last hours' highest flow less
                # 2 K, so any steady flow is "at the cap": at minimum it only
                # counts together with rooms over target. A real cap at
                # minimum ends in a flame-out, which is counted below.)
                low = self.B <= self.gmin + LOW_ZONE + 1e-9
                hot_min = (
                    self._hot_min_since is not None
                    and now - self._hot_min_since >= 900 and E_raw <= -0.05
                )
                up = E > -0.05 or (bool(zone_call) and E_raw > -0.05)
                if R >= 1 and up and burning and not saturated and not soft:
                    self.B += 0.03 * min(R, 1 if boost else 3)
                elif R >= 1:
                    # A room really short: the base comes down only if the
                    # rest of the house is over target by more than that.
                    if E_raw <= -0.1:
                        self.B -= 0.02
                elif low:
                    if E_raw <= -0.05:
                        self.B -= 0.05 if E_raw <= -0.15 else 0.02
                elif E <= 0:
                    self.B -= 0.05 if E <= -0.15 else 0.02
                if hot_min:
                    self.B -= 0.05
                # An hour of burning at minimum with no surplus: the house
                # takes at least the minimum, whatever the base wound down to.
                if (
                    on_for >= 3600 and burning and not hot_min and not soft
                    and E_raw >= -0.05 and self.B < self.gmin
                ):
                    self.B = min(self.gmin, self.B + 0.05)
                # In PULSE the base follows the real duty -- unless the burner
                # has hardly been off, then the house needs more than minimum.
                if self.mode == "pulse" and self._burn < 0.9:
                    self.B += 0.1 * (self._burn * self.gmin - self.B)
                if up_only:
                    self.B = max(B0, self.B)
                self.B = max(B_MIN, min(B_MAX, self.B))
                save = save or abs(self.B - B0) > 1e-6

        # Heatronic switched itself off on flow temperature.
        cutoff = kind == "cutoff"
        if cutoff and not self._cutoff_seen:
            self.B = max(B_MIN, self.B - 0.15)
            save = True
        self._cutoff_seen = cutoff

        # Mode.
        if self.B >= 1.05 * self.gmin:
            self.mode = "cont"
        elif self.B < 0.95 * self.gmin:
            self.mode = "pulse"

        # Switch. The over-temperature pause looks at the house without the
        # comfort offset: it is about real surplus.
        held = now - self.sw_since if self.sw is not None else 1e9
        if E_raw <= -0.2:
            if self._neg_since is None:
                self._neg_since = now
        else:
            self._neg_since = None
        prev_sw = self.sw
        target = self.sw or "on"
        why = self.mode
        if emergency:
            target, why = "on", "emergency"
        elif keep_on:
            target, why = "on", "keep_on"
        elif self.sw == "off":
            want = held >= 900 and (E >= 0.03 or hot_room or E_now >= 0.10 or short_now)
            want = want or (force_now and held >= 480)
            if self.mode == "pulse":
                d = max(0.05, min(1.0, self.B / self.gmin))
                off_len = max(900.0, min(2700.0, self.last_on_s * (1 - d) / d))
                want = want or held >= off_len
            if want:
                target = "on"
            else:
                why = "pause"
        elif self.sw == "on":
            if self.mode == "pulse":
                # A burn as long as the duty asks for with a 15 min pause,
                # and off only with the house on its aim by the averages and
                # right now, no room short right now. Really over (0.2, as
                # for the pause of CONT): after the shortest run.
                d = max(0.05, min(0.999, self.B / self.gmin))
                on_len = max(PULSE_ON_MIN_S, min(PULSE_ON_MAX_S, PULSE_OFF_MIN_S * d / (1 - d)))
                over = E_raw <= -0.2 and E_now + delta <= -0.2
                if (
                    held >= (PULSE_ON_MIN_S if over else on_len)
                    and E <= -0.02 and E_now <= -0.02
                    and not hot_room and not short_now
                ):
                    target = "off"
            elif (
                self._freeze_dir < 0 and held >= COAST_MIN_ON_S
                and E_raw <= -0.2 and E_now + delta <= -0.2
                and not hot_room and not short_now
            ):
                # The targets were lowered and the house is over the new ones,
                # by its averages and right now: nothing to wait for. Not
                # surplus -- the base stays.
                target = "off"
            elif self._neg_since is not None and now - self._neg_since >= 1200:
                target = "off"
                if self._freeze_dir >= 0:     # coasting down to a lower target
                    self.B = max(B_MIN, self.B - 0.1)   # is not surplus
            if cutoff and E <= 0:
                target = "off"
            if target == "off":
                why = "pause"
        if target != self.sw:
            if self.sw == "on":
                self.last_on_s = max(60.0, now - self.sw_since)
            self.sw = target
            self.sw_since = now
            self._neg_since = None
            save = True

        # Power. Every ignition and every return after a gap starts at the
        # base: the boiler ramps up by itself, a second ramp only delays.
        if gap or (target == "on" and prev_sw != "on"):
            self.u = max(GAS_MIN, min(max_gas, self.B))
        prev_u = self.u
        if target == "off":
            u = GAS_MIN
        elif emergency:
            u = max_gas
        elif now - self._dhw_last < 600:
            u = prev_u                        # boiler busy with DHW: hold
        elif self.mode == "pulse" and not boost:
            u = GAS_MIN
        else:
            u = self.B + max(-0.2, min(0.3, E)) + u_z
            if boost:
                u += 0.5
            if self._catchup_until > now:
                u += 0.3
            u = max(GAS_MIN, min(max_gas, u))
            step = dt / 60.0
            u = max(prev_u - 0.30 * step, min(prev_u + 0.15 * step, u))
        self.u = max(GAS_MIN, min(max_gas, u))

        hold = 0.0
        if self.sw == "off":
            hold = max(0.0, 900 - (now - self.sw_since))
        self.info = {
            "algo": "v3",
            "v3_base": round(self.B, 2),
            "v3_mode": why,
            "v3_gas": round(self.u, 2),
            "mean": round(E, 2),
            "rooms_short": R,
            "v3_zone_ff": round(u_z, 2),
            "v3_boost": boost,
            "v3_dhw": now - self._dhw_last < 600,
            "v3_abnormal": kind,
            "v3_frozen": bool(self._freeze_dir),
            "v3_duty": round(self._burn, 2),
            "v3_flow_cap": round(cap, 1),
            "v3_gas_min": round(self.gmin, 2),
            "v3_zone_call": zone_call,
            # Rooms short while the boiler gives less than asked at the flow
            # cap for half an hour: only the knob can give more.
            "v3_limited": self._sat_since is not None and now - self._sat_since >= 1800,
            "hold_min": round(hold / 60, 1),
        }
        return target, gas_to_pct(self.u), save

    # -------------------------------------------------------------- detector

    def _detect(self, now: float, sw_on: bool, cap: float) -> tuple[bool, str | None]:
        """Is the boiler not following the command right now, and why.

        'dhw'    gas does not match the command while the heating flow falls
                 (the diverter sent the burner to the hot water), or gas with
                 the heating switched off
        'soft'   the first 8 min after an ignition (slow ramp)
        'cutoff' flame out at the flow cap with the switch on (Heatronic's own
                 anti-cycling)
        """
        s = list(self._samples)
        if len(s) < 3:
            return False, None
        t, u, gas, flow, on = s[-1]
        if gas is None:
            return False, None
        prev_gas = [x[2] for x in s[-4:-1]]
        if (
            gas > 1.2 and self._ign_at is None
            and any(g is not None and g < 0.3 for g in prev_gas)
        ):
            self._ign_at = now
        if gas < 0.3:
            self._ign_at = None
        sw_held = now - self.sw_since if self.sw is not None else 0.0

        if not on and sw_held >= 180 and gas >= 1.2:
            return True, "dhw"

        win = [x for x in s if now - x[0] <= 330] or s[-2:]
        flows = [x[3] for x in win if x[3] is not None]
        drop = (flows[0] - flows[-1]) if len(flows) >= 2 else 0.0
        burn3 = all(x[2] is not None and x[2] > 1.2 for x in s[-3:])
        if on and sw_held >= 600 and burn3 and flow is not None and drop >= 1.0:
            cmds = [x[1] for x in win]
            if gas < min(cmds) - 0.35 and flow < cap:
                return True, "dhw"
            if gas > max(cmds) + 0.40:
                return True, "dhw"

        if (
            on and sw_held >= 600 and len(s) >= 5
            and all(x[2] is not None and x[2] < 0.3 for x in s[-2:])
            and all(x[2] is not None and x[2] > 1.2 for x in s[-5:-2])
        ):
            before = s[-3][3]
            if before is not None and before >= cap - 0.5:
                return True, "cutoff"
            return True, "dhw"                # flow had been falling: end of a draw

        if self._ign_at is not None and now - self._ign_at < 480:
            return True, "soft"
        return False, None
