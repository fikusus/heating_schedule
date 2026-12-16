"""Boiler algorithm v3 (0.14.0-0.15.5): a learned base load in gas units, no weather.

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
          (Steps as of 0.14; from 0.15.2 see the end of this text.)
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

0.15.1 (a review on the data of 12-10..12-12):
The boiler's own dips to minimum (its flow regulator, 4-25 min at 1.6 m3/h under
a high command) were read as DHW. With a return sensor the two are told apart:
in a dip the heat still goes into the heating, flow - return stays ~4.3 K per
m3/h (learned); in a draw it collapses. A dip only stops the base and the
command from rising. Two minutes of no gas on the meter are a flame-out only if
the flow fell with them.
An emergency (full gas) needs two rooms 1 C short, or one with the house 0.25
short on average, not in the first 20 min after a restart, and lasts 15 min at
least; the 17 C floor is as before.
The house's shortfall is answered with 2 m3/h per C (up to +0.8) instead of 1
(up to +0.3), also in PULSE; the boost is a floor of +0.5 under that answer,
not on top (at most base + 0.8, as before). The base rises only while the
rooms are not getting closer (0.02 C in 10 min): no winding up on a recovery.
PULSE with the burner on for 95 % of the last hours and the house still under
its aim becomes CONT.
A target moved in less than half of the rooms (the bedroom's own schedule)
leaves those rooms out of the learning until they arrive instead of freezing
it. The averages, the boost, the command and the timers are saved and taken
back after a restart shorter than 10 min.

0.15.2 (the afternoon of 12-12: the base wound up 1.71 -> 2.40 in 2 h for two
rooms, then came down 0.02 per 10 min for 3 h with every room on target, the
heads closing and the boiler at the knob's flow plateau).
That was half a turn of a slow cycle: the base was an integrator driven by the
number of short rooms (0.03..0.09 per 10 min) with the rooms answering 40 min
and more later, so it ran through the whole recovery and then had to come all
the way back; a synthetic house showed the base swinging 0.5..0.65 m3/h with a
period of 4-5 h. A house is an integrator itself: the base on top of it has to
be slow and the quick part has to be in the command.
  The command answers at once and forgets at once: a surplus of the house's
mean takes 2 m3/h per C off it (up to 0.5; it was 1 and 0.2), and a room more
than 0.1 short of its aim puts 2 m3/h per C on it (up to 0.5) whatever the
mean says -- that is how a short room is answered now, not by the base.
  The base follows the house's mean: 0.10 m3/h per C per learning step, up
(0.03 at most; a room short counts as the house 0.2 short, so 0.02 a step; not
within 0.03 of the aim) and down (in proportion to the surplus, where the
rooms will be in an hour at their present trend, no more than the neediest
room's margin to "short" allows; 0.02 at most outside the guards below). Only
a house 0.25 short on average and not getting closer winds it up as before
(0.03 per short room): that is a frost, not a cycle.
While the rooms are coming down by themselves (0.01 C in 10 min) the base does
not fall, as it does not rise while they close in.
  The knob's plateau: ten steady minutes at the flow cap with the burner
giving 0.10 less than asked. What is asked above the burner there is not heat:
with no room short it is taken off the base (all but 0.05, 0.10 a step at
most; only with the burner on for 20 min, in CONT, no boost, no dip / draw /
soft start in the last 10 min, 20 min after a restart, and not below the dead
zone of the minimum); with rooms short the base rises one step in 30 min.

0.15.3 (the morning of 14-12: the bedroom's own schedule 20 -> 20.5 -> 21 at
05:00 / 05:30 put the full +0.5 on the command in the same minute, 5 % -> 55 %,
and the flow at the knob's cap from 05:25 with "limited" from 05:55).
A room whose own target has just been raised is short by decision, not by
failure -- it is already left out of the learning and of the emergency for
that. Now it is also given time before the command answers it: its shortfall
does not count for the answer to the neediest room in the first 45 min after
the rise and comes in over the next 45 (the rise is given RECOVER_S as it is
for the emergency), so a room that gets there at the base's power is not
boosted and one that does not is answered as before. Only that term waits: the
surplus is not taken off under such a room, the zone feed-forward, the boost
of a house-wide rise, the emergency and the catch-up after a draw are as they
were. Nothing new is saved (the time of the rise is in "room_fz").

0.15.4 (the evening of 14-12: the house 0.2-0.4 over, the command at the floor
from 18:45; from 19:15 the gym came down 1.1 C/h and the bedroom's pump came on
0.4 under, but the averages -- 20 min for heads, 45 for zones -- still said
"surplus" and the answer stayed negative until 19:49; then it stood at +0.5
until 20:55 with the gym already back within 0.2).
The answer to the rooms is confirmed by the averages and ended by the present
readings: what is taken off for a surplus, what is put on for the house's mean
shortfall and for the neediest room each count only as far as the reading of
this minute says the same. An answer therefore still starts as slowly as the
averages allow (one noisy reading starts nothing) and stops when its reason
has gone, not 20-45 min later. Only the command: the base is learned from the
averages as before, and so are the pause, PULSE, the boost and the emergency.
  The knob: "v3_knob_hint" says "up" after 45 min (net: the count runs down at
half speed without the sign) of the flow held flat at the knob's cap with the
burner 0.25 under the command while a room is short that is not within the 90
min given to a raised target. It stays until the cap is seen 1 K higher (the
knob was turned), or the count has run out; "up" is not said again within 24 h
of the last time. "down" is never said: the knob only caps the flow, v3 sets
the power, so a knob higher than needed costs nothing that v3 can see (the
learned cap is the highest flow of a day whatever the knob), and a lower one
would be under the 50 C this boiler wants and would make it cycle on its own
limit, which PULSE does better with long burns.

0.15.5 (the night of 15/16-12: a shower 22:27-22:41 and the morning's taps
06:08-07:33. Every stretch of the burner far under the command in 24 h of
records, eleven of them, 98 min, lies in those two windows; in the 195 min
outside them with a command of 2.1 m3/h or more the burner followed. The flow
was 41-49 C at their start, 3-10 K under the knob's plateau).
A draw and what the boiler does after it are one episode. The Heatronic goes
to its minimum for a draw within a minute and after it heats at the minimum
for 4-16 min more under any command, then ramps up by itself. Only the first
kind of draw was known (the heating flow collapsing, 1 K a minute); the other
-- the pipe sensors standing still, the return even rising: no circulation --
read as the boiler's own "dip", so the shower was a draw only after 9 min,
"limited" was shown for it, and the base went up 0.03 a step during it and
after it for rooms that were short of a boiler busy elsewhere, not of a base
too low.
  A draw is also: the burner down by 0.45 m3/h within two minutes to its
minimum under a command 0.6 over it, the return not falling with it, the flow
under the knob's cap (at the cap it stays the boiler's dip, as before).
  The episode lasts from the first sign until the burner has been clearly
off its minimum for three minutes (0.35 over it -- so a burner held by the
knob is not kept in it -- or the command itself not clearly above the dead
zone of the minimum) and no sign has been seen for ten; it is given up an
hour after the last sign. Through it nothing is learned and
nothing is counted (base, minimum, flow - return, plateau, "limited", the
knob's count stands still), and the command is not raised into a burner that
does not take it (it is held for ten minutes after each sign, as before).
  After it the rooms are short by what the episode took: for as long as it
lasted (10-60 min) the base does not rise -- the answer to the rooms repays
it -- unless the house is 0.25 short on average ("v3_repay_min").
  A room coasting down to its own lowered target (the bedroom at 21:00) is
over it by decision: until its reading has got down to the target, what it is
over is no surplus of the house and the command is not cut for it (0.15.3 in
reverse; it is left out of the learning as before, and for longer). Its
pump's feed-forward is as it was.

The gas meter never feeds the power: it also serves DHW and the cooker. It is
only used to recognise when the boiler is not following the command (DHW draw,
its own dip, soft start).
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
# ... but the burner's minimum is learned only under commands this low: with
# the same command the burner gave 1.62 on one day and 1.78 on another.
GMIN_LEARN_GAS = 1.80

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
KP_UP = 2.0                      # m3/h per C of the house's mean shortfall (1.0 for a surplus)
P_UP_MAX = 0.8
CLOSING = 0.02                   # C in 10 min: the rooms are getting there, the base waits
EMERGENCY_MEAN = 0.25            # one room far short is an emergency only with the house this short
EMERGENCY_HYST = 0.2
EMERGENCY_MIN_S = 900
EMERGENCY_GAP_S = 1200           # not in the first 20 min after a restart
DT_PER_GAS = 4.3                 # flow - return per m3/h of gas going into the heating, K (learned)
DT_LO, DT_HI = 3.0, 6.0
DHW_DT_SHARE = 0.8               # under this share of it the heat goes elsewhere: a DHW draw
DIP_CMD = 0.6                    # a command this far over the burner's minimum ...
DIP_GAS = 0.15                   # ... with the burner within this of it: the boiler's own dip
FLAMEOUT_DROP = 1.5              # K in 2 min: a flame-out, not the meter (a real stop: 1.7 K/min)
SAT_FORGET_S = 900               # "limited" survives this long without the sign of it
BURN_CONT = 0.95                 # PULSE with the burner on this share of the time is CONT
ROOM_STEP = 0.25                 # a room's own target step that takes it out of the learning
# 0.15.2
DN_MAX = 0.06
DN_LEAD = 6.0                    # steps (an hour): where the rooms will be at their present trend
SINKING = 0.01                   # C in 10 min: the rooms are coming down, the base waits
DN_SETTLE_S = 1200               # burner on / since a restart this long before the fast unwind
DN_QUIET_S = 600                 # ... and this long since a dip, a draw or a soft start
PLAT_GAP = 0.10                  # at the flow cap, the burner this far under the command: the knob's plateau
PLAT_KEEP = 0.05                 # of that, this much is left in the base
PLAT_MAX = 0.10                  # ... and no more than this is taken off in one step
PLAT_UP_EVERY_S = 1800           # the base rises this often at the plateau
KI_UP = 0.10                     # m3/h onto the base per C of the house's mean shortfall, each learning step
KI_DN = 0.10                     # ... and off it per C of surplus
UP_MAX = 0.03                    # the base's largest step up
ROOM_E = 0.2                     # a room short counts as the house this far short
KP_DN = 2.0                      # m3/h per C of the house's mean surplus
P_DN_MAX = 0.5
KP_ROOM = 2.0                    # m3/h per C of the neediest room over 0.1 short
P_ROOM_MAX = 0.5
FAR_E = 0.25                     # the house this far short on average and stuck: the base rises as before
SURPLUS_CLIP = 0.15              # a room counts as this far over its target at most (a head closing late is not the house)
UP_DEAD = 0.03                   # the house's mean this close to its aim: the base does not creep up
# 0.15.4
KNOB_GAP = 0.25                  # at the cap, the burner this far under the command: the knob limits
KNOB_FLAT = 0.5                  # ... with the flow no more than this above that of 10 min ago (held, not passing)
KNOB_UP_S = 2700.0               # this long (net) limited with a room short: "turn the knob up"
KNOB_DECAY = 0.5                 # the count runs down at this speed without the sign
KNOB_MAX_S = 2 * KNOB_UP_S       # ... from this at most (90 min, then 3 h to run out)
KNOB_MOVED = 1.0                 # the learned cap this much higher than when the hint was given: the knob was turned
KNOB_REPEAT_S = 24 * 3600.0      # the same hint is not given again sooner
# 0.15.5
DHW_STEP = 0.45                  # the burner down by this much in two minutes, to its minimum ...
DHW_STEP_RET = 0.3               # ... the return not falling by more than this with it: a draw, not the flow regulator
OFF_MIN = 0.35                   # the burner this far over its minimum: the boiler has let go of it
FOLLOW_N = 3                     # ... for this many minutes: the draw's episode is over
DHW_QUIET_S = 600.0              # ... and no sign of a draw for this long
AFTER_MAX_S = 3600.0             # an episode is given up this long after its last sign
REPAY_MIN_S, REPAY_MAX_S = 600.0, 3600.0   # after an episode the base does not rise for as long as it lasted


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
        self._samples: deque[
            tuple[float, float, float | None, float | None, bool, float | None]
        ] = deque(maxlen=20)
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
        # 0.15.1
        self.kdt = DT_PER_GAS                    # learned: flow - return per m3/h
        self._gap_at = 0.0                       # when the averages last started afresh
        self._emg_since: float | None = None
        self._sat_last = 0.0
        # room -> (direction, until): its own target was moved, it is left
        # out of the learning until it arrives.
        self._room_fz: dict[str, tuple[int, float]] = {}
        # 0.15.2
        self._plateau = False                    # as of the last learning step
        self._up_last = 0.0                      # when the base last rose
        self._dn_step = 0.0                      # what the last learning step took off
        # 0.15.4: the knob hint
        self._kn_s = 0.0                         # seconds (net) limited by the knob with a room short
        self._kn_hint: str | None = None
        self._kn_at = 0.0                        # when the hint was last given
        self._kn_cap = 0.0                       # the learned cap at that time
        self._kn_why = ""
        # 0.15.5: a draw's episode (first sign, last sign), and until when
        # the base waits for the answer to repay what it took.
        self._ep_since: float | None = None
        self._ep_last = 0.0
        self._repay_until = 0.0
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
            # 0.15.1: what a short restart must not lose. "t" is the last
            # step: older than GAP_S at the next one, the averages, the
            # command and the timers are dropped as before.
            "t": self._last_t,
            "u": round(self.u, 3),
            "kdt": round(self.kdt, 2),
            "ema": {k: [round(v[0]), round(v[1], 3)] for k, v in self._ema.items()},
            "duty": {k: [round(v[0]), round(v[1], 3)] for k, v in self._duty.items()},
            "targets": dict(self._prev_targets),
            "raised": {k: round(v) for k, v in self._raised.items()},
            "pump_since": {k: round(v) for k, v in self._pump_since.items()},
            "room_fz": {k: [v[0], round(v[1])] for k, v in self._room_fz.items()},
            "boost_until": round(self._boost_until),
            "boost_since": round(self._boost_since),
            "dhw_last": round(self._dhw_last),
            "catchup_until": round(self._catchup_until),
            "last_learn": round(self._last_learn),
            "fz_short": self._fz_short,
            "gap_at": round(self._gap_at),
            "emg_since": self._emg_since,
            # 0.15.5
            "ep_since": self._ep_since,
            "ep_last": round(self._ep_last),
            "repay_until": round(self._repay_until),
            # 0.15.4 (kept over any restart: the hint is about hours)
            "kn_s": round(self._kn_s),
            "kn_hint": self._kn_hint,
            "kn_at": round(self._kn_at),
            "kn_cap": round(self._kn_cap, 1),
            "kn_why": self._kn_why,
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
        k = _f(data.get("kdt"))
        if k is not None:
            self.kdt = max(DT_LO, min(DT_HI, k))
        self._kn_s = max(0.0, min(KNOB_MAX_S, _f(data.get("kn_s")) or 0.0))
        self._kn_hint = "up" if data.get("kn_hint") == "up" else None
        self._kn_at = _f(data.get("kn_at")) or 0.0
        self._kn_cap = _f(data.get("kn_cap")) or 0.0
        self._kn_why = str(data.get("kn_why") or "")
        # The running state (0.15.1). Whether it is still good is decided at
        # the next step, by the age of "t".
        t = _f(data.get("t"))
        if t is None:
            return
        self._last_t = t
        self.u = _f(data.get("u")) or self.u

        def pairs(name: str) -> dict[str, tuple[float, float]]:
            out: dict[str, tuple[float, float]] = {}
            for key, v in (data.get(name) or {}).items():
                try:
                    a, b = _f(v[0]), _f(v[1])
                except (TypeError, IndexError, KeyError):
                    continue
                if a is not None and b is not None:
                    out[str(key)] = (a, b)
            return out

        def floats(name: str) -> dict[str, float]:
            out = {str(k): _f(v) for k, v in (data.get(name) or {}).items()}
            return {k: v for k, v in out.items() if v is not None}

        self._ema = pairs("ema")
        self._duty = pairs("duty")
        self._prev_targets = floats("targets")
        self._raised = floats("raised")
        self._pump_since = floats("pump_since")
        self._room_fz = {
            k: (1 if v[0] > 0 else -2 if v[0] <= -2 else -1, v[1]) for k, v in pairs("room_fz").items()
        }
        self._boost_until = _f(data.get("boost_until")) or 0.0
        self._boost_since = _f(data.get("boost_since")) or 0.0
        self._dhw_last = _f(data.get("dhw_last")) or 0.0
        self._catchup_until = _f(data.get("catchup_until")) or 0.0
        self._last_learn = _f(data.get("last_learn")) or 0.0
        self._fz_short = _f(data.get("fz_short"))
        self._gap_at = _f(data.get("gap_at")) or 0.0
        self._emg_since = _f(data.get("emg_since"))
        self._ep_since = _f(data.get("ep_since"))
        self._ep_last = _f(data.get("ep_last")) or 0.0
        self._repay_until = _f(data.get("repay_until")) or 0.0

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
        ret: float | None = None,
    ) -> tuple[str, int, bool]:
        """Return (switch, HS power %, state changed worth saving).

        ret: the return temperature (pipe sensor), None without one -- then
        DHW is recognised as before 0.15.1, by gas against the command.
        """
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
            # (_raised is kept: times of target rises, they run out by themselves)
            self._gap_at = now
            self._emg_since = None
            self._room_fz = {}
            self._fz_short = None
            self._boost_until = 0.0           # what it was for is not known any more
            self._catchup_until = 0.0
            self._ep_since = None
            self._repay_until = 0.0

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
        ekeys: list[str] = []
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
                ekeys.append(key)
        E_raw = sum(ebar) / len(ebar) if ebar else 0.0
        # Unclipped, to see whether the rooms are getting anywhere.
        short = sum(self._ema[k][1] for k in fresh_keys) / len(fresh_keys) if fresh_keys else 0.0
        raw_now = [max(CLIP_LO, min(CLIP_HI, r["diff"])) for r in fresh]
        # The comfort offset: the house is aimed delta below its targets.
        E_now = (sum(raw_now) / len(raw_now) if raw_now else 0.0) - delta
        now_v = {r["key"]: v - delta for r, v in zip(fresh, raw_now)}
        ebar = [v - delta for v in ebar]
        E = E_raw - delta
        # The surplus the boiler answers (0.15.2): a room far over its target
        # is its head closing late or the sun, not the base; it counts as
        # SURPLUS_CLIP over at most, so it cannot starve the rooms on their aim.
        Es = (sum(max(-SURPLUS_CLIP - delta, v) for v in ebar) / len(ebar) if ebar else 0.0)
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
        # 0.15.1: full gas for a shortfall takes the house, as the boost does:
        # two rooms far short, or one with the house short on average (the gym
        # alone, starved by the 2F pump, took the boiler to full gas on 12-12
        # 10:17 and the boiler answered with dips at the knob's cap). Not in
        # the first 20 min after a restart (averages started from one
        # reading); once on, 15 min at least and until 0.2 under the entry.
        # Any single room under the floor is an emergency as before.
        emg_on = self._emg_since is not None
        far_at = EMERGENCY_DIFF - (EMERGENCY_HYST if emg_on else 0.0)
        far = sum(
            r.get("ema") is not None and r["ema"] >= far_at
            and now - self._raised.get(r["key"], -1e12) >= RECOVER_S
            for r in fresh
        )
        floor = any(
            _f(r.get("current")) is not None and _f(r.get("target")) is not None
            and r["current"] < min(EMERGENCY_TEMP, r["target"] - EMERGENCY_DIFF)
            for r in fresh
        )
        emergency = floor or (
            now - self._gap_at >= EMERGENCY_GAP_S
            and (far >= 2 or (far >= 1 and E >= EMERGENCY_MEAN - (0.1 if emg_on else 0.0)))
        )
        if emergency:
            if not emg_on:
                self._emg_since = now
                save = True
        elif emg_on:
            if now - self._emg_since < EMERGENCY_MIN_S:
                emergency = True
            else:
                self._emg_since = None
                save = True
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
            self._samples.append((now, self.u, gas, flow, sw_on, ret))
        abn, kind = self._detect(now, sw_on, cap)
        # 0.15.5: a draw known by the burner's step is a draw for everything
        # but the catch-up after it (that stays with the draws known before:
        # the answer to the rooms repays the rest).
        step_draw = kind == "draw"
        if step_draw:
            kind = "dhw"
        if abn:
            if self._abn_since is None:
                self._abn_since = now
                self._abn_dhw = False
            self._abn_dhw = self._abn_dhw or (kind == "dhw" and not step_draw)
            self._abn_last = now
            if kind == "dhw":
                self._dhw_last = now
        elif self._abn_since is not None:
            lasted = now - self._abn_since
            if self._abn_dhw and lasted >= 600:
                self._catchup_until = now + lasted
            self._abn_since = None
        # The boiler's own dip to minimum is not a draw: nothing is held or
        # frozen for it, the base and the command just do not rise (below).
        dip = kind == "dip"
        # 0.15.5: a draw and what the boiler does after it are one episode,
        # from the first sign until the burner follows the command again.
        after = self._episode(now, sw_on, abn and kind == "dhw")
        recent_dhw = (
            (abn and kind in ("dhw", "cutoff")) or now - self._dhw_last < 600 or after
        )

        # Target changes, room by room (a room dropping out is not a change).
        cur_t = {r["key"]: r["target"] for r in rows if _f(r.get("target")) is not None}
        common = [k for k in cur_t if k in self._prev_targets]
        dT = (
            sum(cur_t[k] - self._prev_targets[k] for k in common) / len(cur_t)
            if common else 0.0
        )
        moved = {
            k: cur_t[k] - self._prev_targets[k] for k in common
            if abs(cur_t[k] - self._prev_targets[k]) >= 0.05
        }
        self._prev_targets.update(cur_t)
        # A step in half of the rooms or more is the house's (the schedule);
        # in fewer it is those rooms' own (the bedroom's 20 at night): they
        # are left out of the learning until they arrive, the rest goes on
        # learning. (With five rooms the bedroom's 0.5 C used to freeze the
        # base for up to 4 h, twice a day.)
        house_step = 2 * len(moved) >= len(cur_t)
        if moved:
            self._fz_short = None
            if house_step:
                self._room_fz = {}
            else:
                for k, d in moved.items():
                    if abs(d) >= ROOM_STEP:
                        self._room_fz[k] = (1 if d > 0 else -1, now + FREEZE_S)
                save = True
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
            if house_step:
                self._freeze_dir = 1 if dT > 0 else -1
                self._freeze_until = now + FREEZE_S
            # (Also during a DHW draw: the command is held through it anyway,
            # and the step would otherwise never get its boost.)
            if dT >= 0.25:
                self._boost_until = now + BOOST_MAX_S     # ends when the rooms arrive
                self._boost_since = now
            save = True
        # A room left out comes back when it has arrived at its new target
        # (as the house does below), or after 4 h.
        diff_now = {r["key"]: r["diff"] for r in fresh}
        for k, (d, until) in list(self._room_fz.items()):
            x = self._ema[k][1] - delta if k in self._ema else None
            # 0.15.5: on its way down a room is "coasting" (-1) until its
            # reading has first got to the new target, then only "left out of
            # the learning" (-2) as before: what it is over after that is its
            # pump's hysteresis, and is judged as any room's.
            if d == -1 and diff_now.get(k, -9.0) >= -0.05:
                self._room_fz[k] = (-2, until)
                save = True
            if (
                now >= until or x is None or k not in cur_t
                or (d > 0 and x <= 0.05) or (d < 0 and x >= -0.05)
            ):
                del self._room_fz[k]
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

        if dip:
            saturated = True                  # at minimum by itself: more is not taken
        # (0.15.1: one minute without the sign no longer restarts the half
        # hour of "limited".)
        if saturated and R >= 1 and not after:    # (0.15.5: a draw is not the knob)
            if self._sat_since is None:
                self._sat_since = now
            self._sat_last = now
        elif self._sat_since is not None and now - self._sat_last >= SAT_FORGET_S:
            self._sat_since = None
        on_for = now - self.sw_since if sw_on else 0.0
        # 0.15.4: is it the knob, and is it worth a message.
        house_rise = (
            self._freeze_dir > 0 and now - (self._freeze_until - FREEZE_S) < RECOVER_S
        )
        kn_short = [] if house_rise else sorted(
            {k for k, v in zip(ekeys, ebar) if v >= 0.2 and self._patience(k, now) >= 1.0}
            | set(zone_call)
        )
        if self._knob(now, dt, cap, flow, gas, sw_on, w10, kn_short, emergency, recent_dhw, after):
            save = True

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
                and all(x[4] and x[1] <= GMIN_LEARN_GAS for x in win)
                and all(g is not None and g > 1.2 for g in gs)
                and max(gs) - min(gs) <= 0.08
            ):
                med = sorted(gs)[len(gs) // 2]
                if GMIN_LO - 0.1 <= med <= GMIN_HI + 0.1:
                    g0 = self.gmin
                    self.gmin += (0.5 if med < self.gmin else 0.15) * (med - self.gmin)
                    self.gmin = max(GMIN_LO, min(GMIN_HI, self.gmin))
                    save = save or abs(self.gmin - g0) >= 0.01
            # flow - return per m3/h while all the heat goes into the heating:
            # ten steady minutes. What a DHW draw is told from a dip by.
            if (
                len(win) >= 8 and not abn and not recent_dhw and on_for >= 1200
                and all(
                    x[4] and x[2] is not None and x[2] > 1.2
                    and x[3] is not None and x[5] is not None for x in win
                )
                and max(gs) - min(gs) <= 0.15
                and max(x[3] for x in win) - min(x[3] for x in win) <= 1.0
            ):
                ks = sorted((x[3] - x[5]) / x[2] for x in win)
                med = ks[len(ks) // 2]
                if DT_LO - 0.5 <= med <= DT_HI + 1.0:
                    k0 = self.kdt
                    self.kdt = max(DT_LO, min(DT_HI, k0 + 0.2 * (med - k0)))
                    save = save or abs(self.kdt - k0) >= 0.03
            # The rooms left out for their own target step do not count here.
            Eq, Eq_raw, Rq, callq = E, E_raw, R, bool(zone_call)
            lv = ebar
            Esq = Es
            # The knob's plateau (0.15.2): ten steady minutes with the flow at
            # the cap and the burner giving less than asked. More command buys
            # nothing there, and what is asked above the burner is not heat.
            us = sorted(x[1] for x in win)
            plat_over = 0.0
            if (
                len(win) >= 8 and not abn and not recent_dhw and on_for >= DN_SETTLE_S
                and all(
                    x[4] and x[2] is not None and x[2] > 1.2 and x[3] is not None
                    for x in win
                )
                and max(gs) - min(gs) <= 0.15
                and min(x[3] for x in win) >= cap
                and us[len(us) // 2] > self.gmin + LOW_ZONE
            ):
                plat_over = us[len(us) // 2] - sorted(gs)[len(gs) // 2]
            self._plateau = plat_over >= PLAT_GAP
            self._dn_step = 0.0
            if self._room_fz:
                lv = [v for k, v in zip(ekeys, ebar) if k not in self._room_fz]
                if lv:
                    Eq = sum(lv) / len(lv)
                    Esq = sum(max(-SURPLUS_CLIP - delta, v) for v in lv) / len(lv)
                    Eq_raw = Eq + delta
                    callq = any(k not in self._room_fz for k in zone_call)
                    Rq = sum((v >= 0.2) + (v >= 0.4) for v in lv) + sum(
                        k not in self._room_fz for k in zone_call
                    )
            # The rooms are getting closer to their targets by themselves
            # (0.02 C in 10 min on average): what is given is enough, the
            # base waits. With the stronger answer to a shortfall the base
            # would otherwise be wound up on every recovery.
            closing = self._fz_short is not None and short <= self._fz_short - CLOSING
            # ... and the same on the way down (0.15.2): the rooms are already
            # coming down, what was taken off is at work, the base waits.
            sinking = self._fz_short is not None and short >= self._fz_short + SINKING
            trend = 0.0 if self._fz_short is None else short - self._fz_short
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
                    and now - self._hot_min_since >= 900 and Eq_raw <= -0.05
                )
                up = Eq > -0.05 or (callq and Eq_raw > -0.05)
                down = 0.0
                # 0.15.5: what a draw's episode has left the rooms short of is
                # repaid by the answer; the base waits as long as the episode
                # lasted, unless the house is far short on average.
                if self._repay_until > now and Eq < FAR_E:
                    saturated = True
                if Rq >= 1 and up and burning and not saturated and not soft:
                    if self._plateau and now - self._up_last < PLAT_UP_EVERY_S:
                        pass                  # at the plateau: one step in 30 min
                    elif not closing:
                        if Eq >= FAR_E:
                            self.B += 0.03 * min(Rq, 1 if boost else 3)
                        else:
                            e_up = max(Eq, ROOM_E * min(Rq, 1 if boost else 2))
                            self.B += min(UP_MAX, KI_UP * e_up)
                        self._up_last = now
                elif Rq >= 1:
                    # A room really short: the base comes down only if the
                    # rest of the house is over target by more than that.
                    if Eq_raw <= -0.1:
                        down = 0.02
                elif low:
                    if Eq_raw <= -0.05:
                        down = 0.05 if Eq_raw <= -0.15 else 0.02
                elif Eq >= UP_DEAD:
                    # No room short, the house a little under its aim: the
                    # base takes over what the answer to the shortfall gives.
                    if burning and not saturated and not soft and not closing and not self._plateau:
                        self.B += min(UP_MAX, KI_UP * Eq)
                elif Eq <= 0:
                    down = min(0.02, KI_DN * max(0.0, -Esq))
                    # 0.15.2: in proportion to the surplus -- the house's mean
                    # over its aim, but no more than the neediest room is from
                    # "short" (0.2): one room at its aim with the rest warm is
                    # a house that can give up little. Only with the boiler
                    # followed and nothing else going on, and one step does
                    # not go below the dead zone of the minimum.
                    if (
                        burning and not abn and self.mode == "cont" and not boost
                        and on_for >= DN_SETTLE_S
                        and now - self._gap_at >= DN_SETTLE_S
                        and now - self._abn_last >= DN_QUIET_S
                        and self._catchup_until <= now
                    ):
                        margin = 0.2 - max(lv) if lv else 0.0
                        fast = min(DN_MAX, KI_DN * (min(-Esq, margin) - DN_LEAD * trend))
                        if self._plateau:
                            fast = max(fast, min(PLAT_MAX, plat_over - PLAT_KEEP))
                        fast = min(fast, self.B - (self.gmin + LOW_ZONE))
                        down = max(down, fast)
                if down > 0 and not sinking:
                    self.B -= down
                    self._dn_step = down
                if hot_min:
                    self.B -= 0.05
                # An hour of burning at minimum with no surplus: the house
                # takes at least the minimum, whatever the base wound down to.
                if (
                    on_for >= 3600 and burning and not hot_min and not soft
                    and Eq_raw >= -0.05 and self.B < self.gmin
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
        # By what the burner really does: on for an hour and for 95 % of the
        # last hours with the house still under its aim is not pulsing,
        # whatever the base says or the saved mode was ("pulse" stood for 8 h
        # of continuous burning on 12-12, the base in the dead band
        # 0.95..1.05 of the minimum). A house on its aim is left to PULSE:
        # its long burns are meant.
        if (
            self.mode == "pulse" and sw_on and on_for >= 3600
            and self._burn >= BURN_CONT and E >= 0.03
        ):
            self.mode = "cont"
            if self.B < self.gmin:
                self.B = self.gmin
            save = True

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
        answer = 0.0
        waiting: list[str] = []
        if target == "off":
            u = GAS_MIN
        elif emergency:
            u = max_gas
        elif now - self._dhw_last < 600:
            u = prev_u                        # boiler busy with DHW: hold
        elif self.mode == "pulse" and not boost and E <= 0:
            u = GAS_MIN
        else:
            # A surplus takes the command down as before (1 m3/h per C, 0.2
            # at most); a shortfall gets twice that, up to +0.8 -- 0.3 C of
            # mean shortfall was worth +0.3 and the base gave the rest at
            # 0.03 per 10 min. In PULSE a short house is fed from the
            # minimum up instead of being held at it.
            base = self.B
            if self.mode == "pulse" and E > 0:
                base = max(base, GAS_MIN)
            # A room short is answered at once by the command, not by winding
            # the base up (0.15.2). A surplus is taken off by the clipped
            # mean, and no further than the neediest room is from "short".
            worst = max(ebar) if ebar else 0.0
            # 0.15.5: a room coasting down to its own lowered target (not yet
            # there by its reading) is over it by decision, not by too much
            # heat: the house's mean, surplus and shortfall, is taken without
            # it (unless it is the only room).
            coast = {k for k, fz in self._room_fz.items() if fz[0] == -1}
            av = [(k, v) for k, v in zip(ekeys, ebar) if k not in coast]
            E_a, E_now_a, Es_a = E, E_now, Es
            if coast and av:
                E_a = sum(v for _, v in av) / len(av)
                E_now_a = sum(now_v.get(k, v) for k, v in av) / len(av)
                Es_a = sum(max(-SURPLUS_CLIP - delta, v) for _, v in av) / len(av)
            else:
                av = list(zip(ekeys, ebar))
            # 0.15.4: the averages confirm an answer, the present readings end
            # it. A surplus is taken off only as far as the house is over
            # right now as well, and no further than the neediest room is from
            # "short" right now (the gym 0.4 under and falling 1.1 C/h, the
            # bedroom's pump on 0.4 under, and the averages kept -0.3 on the
            # command for 25 min more); a shortfall, the house's or a room's,
            # is answered only as far as it is still there.
            nows = [now_v.get(k, v) for k, v in zip(ekeys, ebar)]
            nows_a = [now_v.get(k, v) for k, v in av]
            Es_now = (
                sum(max(-SURPLUS_CLIP - delta, v) for v in nows_a) / len(nows_a) if nows_a else 0.0
            )
            worst_now = max(nows) if nows else 0.0
            if E_a <= 0:
                prop = -min(P_DN_MAX, KP_DN * max(
                    0.0, min(-Es_a, 0.2 - worst, -Es_now, 0.2 - worst_now)
                ))
            else:
                prop = min(P_UP_MAX, KP_UP * max(0.0, min(E_a, E_now_a)))
            # 0.15.3: a room whose own target has just been raised (left out
            # of the learning until it arrives) is given time to get there at
            # the base's power: nothing of its shortfall in the first half of
            # RECOVER_S, all of it at the end. The surplus above is still not
            # taken off under it.
            worst_ans = max(
                (
                    min(v, now_v.get(k, v)) * self._patience(k, now)
                    for k, v in zip(ekeys, ebar)
                ),
                default=0.0,
            )
            waiting = sorted(
                k for k, v in zip(ekeys, ebar)
                if v > 0.1 and self._patience(k, now) < 1.0
            )
            if worst_ans > 0.1:
                prop = max(prop, min(P_ROOM_MAX, KP_ROOM * (worst_ans - 0.1)))
            answer = prop
            u = base + prop + u_z
            if boost:
                # The boost is a floor of +0.5 under the answer to the
                # shortfall, not on top of it: with the house 0.4 short the
                # command is base + 0.8 as it was (0.3 + 0.5), never more.
                u += max(0.0, 0.5 - max(0.0, prop))
            if self._catchup_until > now:
                u += 0.3
            u = max(GAS_MIN, min(max_gas, u))
            step = dt / 60.0
            u = max(prev_u - 0.30 * step, min(prev_u + 0.15 * step, u))
            if dip or after:
                u = min(u, prev_u)            # the boiler is not taking it: do not push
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
            "v3_dhw": now - self._dhw_last < 600 or after,
            "v3_abnormal": kind or ("after" if after else None),
            "v3_frozen": bool(self._freeze_dir),
            "v3_duty": round(self._burn, 2),
            "v3_flow_cap": round(cap, 1),
            "v3_gas_min": round(self.gmin, 2),
            "v3_zone_call": zone_call,
            # Rooms short while the boiler gives less than asked at the flow
            # cap for half an hour: only the knob can give more.
            "v3_limited": self._sat_since is not None and now - self._sat_since >= 1800,
            "v3_room_frozen": sorted(self._room_fz),
            "v3_dt_gas": round(self.kdt, 2),
            "v3_plateau": self._plateau,
            "v3_unwind": round(self._dn_step, 3),
            "v3_answer": round(answer, 2),
            # Rooms short after their own target's rise whose answer is still
            # being held back (0.15.3).
            "v3_patience": waiting,
            # 0.15.4: "up" when only the knob can give the short rooms more
            # (never "down", see the head of this file), and why.
            "v3_knob_hint": self._kn_hint,
            "v3_knob_reason": self._kn_why if self._kn_hint else None,
            "v3_knob_min": round(self._kn_s / 60),
            # 0.15.5: minutes for which the base still waits after a draw.
            "v3_repay_min": round(max(0.0, self._repay_until - now) / 60),
            "hold_min": round(hold / 60, 1),
        }
        return target, gas_to_pct(self.u), save

    def _episode(self, now: float, sw_on: bool, sign: bool) -> bool:
        """A draw and what the boiler does after it (0.15.5). Returns whether
        an episode is on.

        It starts with a sign of a draw and ends when no sign has been seen
        for DHW_QUIET_S and the boiler has let go of its minimum for FOLLOW_N
        minutes: the burner OFF_MIN over it (whatever the command: at the
        knob's cap it gives less than asked and that is not the draw), or the
        command itself not clearly above the dead zone of the minimum (then
        there is nothing to see). The base then waits for as long as the episode
        lasted (REPAY_MIN_S..REPAY_MAX_S). With the switch off, or
        AFTER_MAX_S after the last sign, it is given up: whatever holds the
        burner back then is not a draw."""
        if sign:
            if self._ep_since is None:
                self._ep_since = now
            self._ep_last = now
        if self._ep_since is None:
            return False
        if not sw_on or now - self._ep_last >= AFTER_MAX_S:
            self._ep_since = None
            return False
        last = list(self._samples)[-FOLLOW_N:]
        follows = len(last) == FOLLOW_N and all(
            x[4] and x[2] is not None and x[2] > 1.2
            and (x[1] < self.gmin + DIP_CMD or x[2] >= self.gmin + OFF_MIN)
            for x in last
        )
        if follows and now - self._ep_last >= DHW_QUIET_S:
            lasted = now - self._ep_since
            self._repay_until = now + max(REPAY_MIN_S, min(REPAY_MAX_S, lasted))
            self._ep_since = None
            return False
        return True

    def _knob(
        self, now: float, dt: float, cap: float, flow: float | None, gas: float | None,
        sw_on: bool, w10: list, short: list[str], emergency: bool, recent_dhw: bool,
        after: bool = False,
    ) -> bool:
        """The knob hint (0.15.4). Returns whether the state changed.

        A minute counts when the knob is what holds the burner back and a
        room is waiting for it: the flow has been at the learned cap within
        the last 10 min and is not above what it was 10 min ago by more than
        KNOB_FLAT (held there, or the boiler's dip from there -- a flow on its
        way up through an old maximum is not a cap), the burner gives
        KNOB_GAP less than the command, and a room is short (by its average,
        not one within RECOVER_S of its own or the house's target rise), or
        it is an emergency. Not during a DHW draw. The count runs down at
        half speed otherwise, so the boiler's dips do not restart it; through
        a draw's episode it stands still (0.15.5: a draw says nothing about
        the knob either way)."""
        changed = False
        # The knob was turned up: the flow went above what the cap was.
        if self._kn_hint and cap >= self._kn_cap + KNOB_MOVED:
            self._kn_hint, self._kn_s, self._kn_why = None, 0.0, ""
            changed = True
        fl = [x[3] for x in w10 if x[3] is not None]
        limited = (
            sw_on and not recent_dhw and flow is not None and gas is not None
            and len(fl) >= 8 and max(fl) >= cap and flow <= fl[0] + KNOB_FLAT
            and gas <= self.u - KNOB_GAP
        )
        if limited and (short or emergency):
            self._kn_s = min(KNOB_MAX_S, self._kn_s + dt)
        elif after:
            pass
        else:
            self._kn_s = max(0.0, self._kn_s - KNOB_DECAY * dt)
        if (
            self._kn_hint is None and self._kn_s >= KNOB_UP_S
            and now - self._kn_at >= KNOB_REPEAT_S
        ):
            self._kn_hint, self._kn_at, self._kn_cap = "up", now, cap
            self._kn_why = (
                f"flow held at the cap {cap:.1f} C for {self._kn_s / 60:.0f} min, "
                f"burner {max(0.0, self.u - (gas or 0.0)):.1f} m3/h under the command, "
                f"short: {', '.join(short) or 'emergency'}"
            )
            changed = True
        elif self._kn_hint and self._kn_s <= 0.0:
            self._kn_hint, self._kn_why = None, ""
            changed = True
        return changed

    def _patience(self, key: str, now: float) -> float:
        """How much of a room's shortfall the command answers, 0..1 (0.15.3).

        1 for every room but one whose own target was raised less than
        RECOVER_S ago and which has not arrived yet (_room_fz, direction up):
        0 in the first half of that time, then linear up to 1."""
        fz = self._room_fz.get(key)
        if fz is None or fz[0] <= 0:
            return 1.0
        age = now - (fz[1] - FREEZE_S)
        return max(0.0, min(1.0, 2.0 * age / RECOVER_S - 1.0))

    # -------------------------------------------------------------- detector

    def _detect(self, now: float, sw_on: bool, cap: float) -> tuple[bool, str | None]:
        """Is the boiler not following the command right now, and why.

        'dhw'    the heating flow falls and flow - return is under 0.8 of what
                 the gas would give the heating (the diverter sent the burner
                 to the hot water); without a return sensor: gas does not
                 match the command while the flow falls. Or gas with the
                 heating switched off
                 0.15.5: or the burner down by DHW_STEP within two minutes
                 to its minimum under a command well above it, the return not
                 falling with it and the flow under the knob's cap (the
                 diverter has shut the heating off: the pipe sensors stand
                 still, flow - return says nothing). Returned as 'draw',
                 shown as 'dhw'
        'dip'    (needs the return sensor) the burner at its minimum under a
                 command well above it, the heat still going into the heating:
                 the boiler's own flow regulator at the knob's cap
        'soft'   the first 8 min after an ignition (slow ramp)
        'cutoff' flame out at the flow cap with the switch on (Heatronic's own
                 anti-cycling)
        """
        s = list(self._samples)
        if len(s) < 3:
            return False, None
        t, u, gas, flow, on, ret = s[-1]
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
        following = on and sw_held >= 600 and burn3 and flow is not None
        cmds = [x[1] for x in win]
        # Heat that does not arrive in the heating: flow - return well under
        # what this much gas gives it (12-11 20:14: 5.5 K at 1.67 m3/h, 0.77
        # of it, and falling; in the boiler's own dips 0.89..1.0).
        starved = (
            flow is not None and ret is not None
            and flow - ret <= DHW_DT_SHARE * self.kdt * gas
        )
        if following and drop >= 1.0:
            if ret is None:
                if gas < min(cmds) - 0.35 and flow < cap:
                    return True, "dhw"
            elif starved:
                return True, "dhw"
            if gas > max(cmds) + 0.40:
                return True, "dhw"

        if (
            on and sw_held >= 600 and len(s) >= 5
            and all(x[2] is not None and x[2] < 0.3 for x in s[-2:])
            and all(x[2] is not None and x[2] > 1.2 for x in s[-5:-2])
        ):
            before = s[-3][3]
            # The meter alone is not believed: it showed 0 for 2-3 min with
            # the flow rising (12-11 23:08). A flame that is out takes the
            # flow down 1.7 K a minute.
            if before is not None and flow is not None and before - flow < FLAMEOUT_DROP:
                return False, None
            if before is not None and before >= cap - 0.5:
                return True, "cutoff"
            return True, "dhw"                # flow had been falling: end of a draw

        if self._ign_at is not None and now - self._ign_at < 480:
            return True, "soft"
        # 0.15.5: a draw with the heating shut off. The burner steps to its
        # minimum within a minute (the flow regulator at the knob's cap comes
        # down gradually and with the flow at the cap), and the return does
        # not fall with it (22:28 15-12: 2.31 -> 1.64 m3/h, return 35.8 ->
        # 37.3 in 3 min; 06:58, 07:08 16-12 the same). Two samples at the
        # minimum: one is the meter.
        if following and ret is not None and len(s) >= 4 and flow < cap:
            g1 = s[-2][2]
            high = [x for x in s[-4:-2] if x[2] is not None and x[5] is not None]
            if (
                g1 is not None and max(gas, g1) <= self.gmin + DIP_GAS
                and min(x[1] for x in s[-4:]) >= self.gmin + DIP_CMD
                and any(
                    x[2] >= max(gas, g1) + DHW_STEP and ret >= x[5] - DHW_STEP_RET
                    for x in high
                )
            ):
                return True, "draw"
        # The boiler's own dip: at its minimum for minutes under a command
        # that is well above the dead zone of the minimum.
        if (
            following and ret is not None
            and gas <= self.gmin + DIP_GAS and min(cmds) >= self.gmin + DIP_CMD
        ):
            return True, "dip"
        return False, None
