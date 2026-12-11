"""Boiler algorithm v3 (0.14.0): a learned base load in gas units, no weather.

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

    mode  B >= 1.05·1.65 -> CONT: burner kept on (a pause only if E <= -0.3 for
                            20 min)
          B <  0.95·1.65 -> PULSE: long cycles at minimum (>= 12 min on,
                            >= 15 min off, the off time from the duty B/1.65)

The gas meter never feeds the power: it also serves DHW and the cooker. It is
only used to recognise when the boiler is not following the command (DHW draw,
soft start) -- then learning is frozen and the command held.
"""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any

GAS_MIN = 1.65
GAS_ABS_MAX = 3.62
# (HS %, m3/h) measured on 2026-12-10/11 with the flow below the knob's cap.
GAS_MAP: list[tuple[float, float]] = [
    (1.0, 1.65), (17.0, 2.0), (26.0, 2.2), (38.0, 2.95), (50.0, 3.45),
    (60.0, 3.62),
]

TAU_HEAD_S = 20 * 60
TAU_ZONE_S = 45 * 60
TAU_DUTY_S = 2 * 3600
TAU_BURN_S = 3 * 3600
CLIP_LO, CLIP_HI = -0.3, 0.5
LEARN_EVERY_S = 600
B_MIN, B_MAX = 0.4, 3.2
FLOW_CAP = 52.0
EMERGENCY_DIFF = 1.0
EMERGENCY_TEMP = 17.0
FORCE_DIFF = 0.6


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
        self._last_t: float | None = None
        self._ema: dict[str, tuple[float, float]] = {}
        self._duty: dict[str, float] = {}
        self._burn = 0.5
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
        self._target_mean: float | None = None
        self._freeze_dir = 0
        self._freeze_until = 0.0
        self.info: dict[str, Any] = {}

    # ------------------------------------------------------------ persistence

    def dump(self) -> dict[str, Any]:
        return {
            "B": None if self.B is None else round(self.B, 3),
            "mode": self.mode,
            "sw": self.sw,
            "sw_since": self.sw_since,
            "last_on_s": round(self.last_on_s),
        }

    def load(self, data: dict[str, Any] | None) -> None:
        if not data:
            return
        self.B = _f(data.get("B"))
        if data.get("mode") in ("cont", "pulse"):
            self.mode = data["mode"]
        if data.get("sw") in ("on", "off"):
            self.sw = data["sw"]
            self.sw_since = _f(data.get("sw_since")) or 0.0
        self.last_on_s = _f(data.get("last_on_s")) or self.last_on_s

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
    ) -> tuple[str, int, bool]:
        """Return (switch, HS power %, state changed worth saving)."""
        now = time.time() if now is None else now
        dt = 0.0 if self._last_t is None else max(0.0, min(now - self._last_t, 600.0))
        self._last_t = now
        save = False
        max_gas = max(GAS_MIN, min(GAS_ABS_MAX, max_gas))

        # Rooms: signed, smoothed, the silent ones left out.
        fresh = [
            r for r in rows
            if not (stale_s > 0 and (r.get("age_s") or 0) > stale_s)
        ] or list(rows)
        ebar: list[float] = []
        for r in rows:
            key = r["key"]
            e = r["diff"]
            tau = TAU_ZONE_S if r.get("zone") else TAU_HEAD_S
            prev = self._ema.get(key)
            if prev is None or dt <= 0:
                val = e if prev is None else prev[1]
            else:
                a = 1 - math.exp(-dt / tau)
                val = prev[1] + a * (e - prev[1])
            self._ema[key] = (now, val)
            r["ema"] = round(val, 2)
            if r in fresh:
                ebar.append(max(CLIP_LO, min(CLIP_HI, val)))
        E = sum(ebar) / len(ebar) if ebar else 0.0
        R = sum((v >= 0.2) + (v >= 0.4) for v in ebar)
        hot_room = any(v >= 0.2 for v in ebar)
        force_now = any(r["diff"] >= FORCE_DIFF for r in fresh)
        # Smoothed, so one noisy reading cannot start it.
        emergency = any(
            (r.get("ema") is not None and r["ema"] >= EMERGENCY_DIFF)
            or (_f(r.get("current")) is not None and r["current"] < EMERGENCY_TEMP)
            for r in fresh
        )
        if force_now:
            if self._force_since is None:
                self._force_since = now
        else:
            self._force_since = None

        # Zone pumps: their duty over ~2 h, and the feed-forward on a flip.
        u_z = 0.0
        for r in rows:
            if not r.get("zone"):
                continue
            on = 1.0 if r.get("pump_on") else 0.0
            d = self._duty.get(r["key"], on)
            if dt > 0:
                d += (1 - math.exp(-dt / TAU_DUTY_S)) * (on - d)
            self._duty[r["key"]] = d
            u_z += zone_ff * (on - d)

        sw_on = self.sw == "on"
        if dt > 0:
            self._burn += (1 - math.exp(-dt / TAU_BURN_S)) * ((1.0 if sw_on else 0.0) - self._burn)

        # One sample a minute for the DHW / self-cutoff detector.
        if not self._samples or now - self._samples[-1][0] >= 55:
            self._samples.append((now, self.u, gas, flow, sw_on))
        abn, kind = self._detect(now, sw_on)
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
        recent_abn = abn or now - self._abn_last < 600

        if self.B is None:
            seed = gas if (gas is not None and gas > 1.2 and sw_on) else 2.2
            self.B = max(GAS_MIN, min(3.0, seed))
            save = True

        # Target changes (schedule phases): move B, freeze learning, boost up.
        targets = [r["target"] for r in rows if _f(r.get("target")) is not None]
        tmean = sum(targets) / len(targets) if targets else None
        if tmean is not None and self._target_mean is not None:
            dT = tmean - self._target_mean
            if abs(dT) >= 0.25:
                self.B = max(B_MIN, min(B_MAX, self.B + 0.08 * dT))
                self._freeze_dir = 1 if dT > 0 else -1
                self._freeze_until = now + 4 * 3600
                if dT > 0 and not recent_abn:
                    self._boost_until = now + 90 * 60
                save = True
        if tmean is not None:
            self._target_mean = tmean
        if self._freeze_dir and (
            now >= self._freeze_until
            or (self._freeze_dir > 0 and E <= 0.05)
            or (self._freeze_dir < 0 and E >= -0.05)
        ):
            self._freeze_dir = 0
        if (
            self._force_since is not None and now - self._force_since >= 600
            and not recent_abn and self._boost_until <= now
        ):
            self._boost_until = now + 90 * 60
        if self._boost_until > now and E <= 0.1 and not force_now:
            self._boost_until = 0.0
        boost = self._boost_until > now

        # Knob cap reached while at minimum: the house takes less than minimum.
        at_min = self.u <= pct_to_gas(13)
        if sw_on and at_min and flow is not None and flow >= FLOW_CAP:
            if self._hot_min_since is None:
                self._hot_min_since = now
        else:
            self._hot_min_since = None
        saturated = (
            flow is not None and gas is not None and flow >= FLOW_CAP
            and gas < self.u - 0.25
        )
        burning = sw_on and (gas is None or gas > 1.2)

        # Learning, every 10 min.
        if now - self._last_learn >= LEARN_EVERY_S:
            self._last_learn = now
            if (
                # A boost does not stop learning: a house that stays short
                # under it needs a higher base (a frost after a thaw).
                learn_phase and not recent_abn
                and not self._freeze_dir and not emergency
            ):
                B0 = self.B
                # One room short while the house as a whole is warm (a sensor
                # on an outside wall) must not push the base up for ever.
                if R >= 1 and E > -0.05 and burning and not saturated:
                    self.B += 0.03 * min(R, 3)
                elif R >= 1 and E <= -0.1:
                    self.B -= 0.02
                elif R == 0 and E <= 0:
                    self.B -= 0.05 if E <= -0.15 else 0.02
                if (
                    self._hot_min_since is not None
                    and now - self._hot_min_since >= 900 and E <= 0
                ):
                    self.B -= 0.05
                # In PULSE the base follows the real duty -- unless the burner
                # has hardly been off, then the house needs more than minimum.
                if self.mode == "pulse" and self._burn < 0.9:
                    self.B += 0.1 * (self._burn * GAS_MIN - self.B)
                self.B = max(B_MIN, min(B_MAX, self.B))
                save = save or abs(self.B - B0) > 1e-6

        # Heatronic switched itself off on flow temperature.
        cutoff = kind == "cutoff"
        if cutoff and not self._cutoff_seen:
            self.B = max(B_MIN, self.B - 0.15)
            save = True
        self._cutoff_seen = cutoff

        # Mode.
        if self.B >= 1.05 * GAS_MIN:
            self.mode = "cont"
        elif self.B < 0.95 * GAS_MIN:
            self.mode = "pulse"

        # Switch.
        held = now - self.sw_since if self.sw is not None else 1e9
        if E <= -0.3:
            if self._neg_since is None:
                self._neg_since = now
        else:
            self._neg_since = None
        target = self.sw or "on"
        why = self.mode
        if emergency:
            target, why = "on", "emergency"
        elif keep_on:
            target, why = "on", "keep_on"
        elif self.sw == "off":
            want = held >= 900 and (E >= 0.03 or hot_room)
            want = want or (force_now and held >= 480)
            if self.mode == "pulse":
                d = max(0.05, min(1.0, self.B / GAS_MIN))
                off_len = max(900.0, min(2700.0, self.last_on_s * (1 - d) / d))
                want = want or held >= off_len
            if want:
                target = "on"
            else:
                why = "pause"
        elif self.sw == "on":
            if self.mode == "pulse":
                if held >= 720 and E <= -0.02 and not hot_room:
                    target = "off"
            elif self._neg_since is not None and now - self._neg_since >= 1200:
                target = "off"
                self.B = max(B_MIN, self.B - 0.1)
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

        # Power.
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
        self.u = max(GAS_MIN, min(max_gas if not emergency else GAS_ABS_MAX, u))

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
            "hold_min": round(hold / 60, 1),
        }
        return target, gas_to_pct(self.u), save

    # -------------------------------------------------------------- detector

    def _detect(self, now: float, sw_on: bool) -> tuple[bool, str | None]:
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
        if gas > 1.2 and all(g is not None and g < 0.3 for g in prev_gas[-1:]):
            self._ign_at = now
        if gas < 0.3:
            self._ign_at = None
        sw_held = now - self.sw_since if self.sw is not None else 0.0

        if not on and sw_held >= 180 and gas >= 1.2:
            return True, "dhw"

        win = s[-6:]
        flows = [x[3] for x in win if x[3] is not None]
        drop = (flows[0] - flows[-1]) if len(flows) >= 2 else 0.0
        burn3 = all(x[2] is not None and x[2] > 1.2 for x in s[-3:])
        if on and sw_held >= 600 and burn3 and flow is not None and drop >= 1.0:
            cmds = [x[1] for x in win]
            if gas < min(cmds) - 0.35 and flow < FLOW_CAP:
                return True, "dhw"
            if gas > max(cmds) + 0.40:
                return True, "dhw"

        if (
            on and sw_held >= 600 and len(s) >= 5
            and all(x[2] is not None and x[2] < 0.3 for x in s[-2:])
            and all(x[2] is not None and x[2] > 1.2 for x in s[-5:-2])
        ):
            before = s[-3][3]
            if before is not None and before >= 51.5:
                return True, "cutoff"
            return True, "dhw"                # flow had been falling: end of a draw

        if self._ign_at is not None and now - self._ign_at < 480:
            return True, "soft"
        return False, None
