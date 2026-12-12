"""Constants for the heating_schedule integration."""

from __future__ import annotations

DOMAIN = "heating_schedule"

OPT_DAY_TEMP = "day_temp"
OPT_NIGHT_TEMP = "night_temp"
OPT_BED_NIGHT_TEMP = "bedroom_night_temp"
OPT_TRANSITION_MIN = "transition_duration_min"
OPT_DAY_TO_NIGHT = "day_to_night_time"
OPT_NIGHT_TO_DAY = "night_to_day_time"
OPT_BED_DAY_TO_NIGHT = "bedroom_day_to_night_time"
OPT_BED_NIGHT_TO_DAY = "bedroom_night_to_day_time"
OPT_DEVICES = "devices"
OPT_BRANCHES = "branches"

OPT_BOILER_ROOMS = "boiler_rooms"
OPT_BOILER_POWER_ENTITY = "boiler_power_entity"
OPT_BOILER_SWITCH_ENTITY = "boiler_switch_entity"
OPT_BOILER_PUMPS = "boiler_pumps"
OPT_BOILER_ENABLED = "boiler_enabled"
OPT_BOILER_SUMMER = "boiler_summer_mode"
OPT_BOILER_KEEP_ON = "boiler_keep_on"
OPT_BOILER_HEADS = "boiler_heads"
OPT_BOILER_PI = "boiler_pi"
# How far below its target the worst room may sit (hour average) before the
# integral counts it as short of heat. Rooms swing around their targets (heads,
# zone pumps with a 0.2 C hysteresis), so the worst one is always a little
# short; without this the integral only ever grew and pinned the boiler at 100 %
# while the heads were throttling the surplus away.
OPT_BOILER_PI_BAND = "boiler_pi_band"
# Boiler pauses (0.12.9). The boiler goes off once the worst room is less than
# OFF_BELOW short of its target (0.0 = every room on target, as before), and
# each state is held a minimum time: fewer ignitions, longer real pauses. A room
# that falls BOILER_FORCE_ON_DIFF short ends a pause early.
OPT_BOILER_OFF_BELOW = "boiler_off_below"
OPT_BOILER_MIN_OFF = "boiler_min_off_min"
OPT_BOILER_MIN_ON = "boiler_min_on_min"
BOILER_FORCE_ON_DIFF = 0.5
# Smart boiler algorithm (0.13.0): every room judged on where it will be in
# "lead" minutes (its trend), the boiler kept at minimum unless many rooms are
# short, switched off once every room is at target or on its way there.
OPT_BOILER_SMART = "boiler_smart"
OPT_BOILER_LEAD = "boiler_lead_min"
OPT_BOILER_P_GAIN = "boiler_p_gain"
OPT_BOILER_ROOM_SHORT = "boiler_room_short"
OPT_BOILER_ON_ROOMS = "boiler_on_rooms"
OPT_BOILER_ON_MEAN = "boiler_on_mean"
OPT_BOILER_OFF_ALLOW = "boiler_off_allow"
OPT_BOILER_FORCE = "boiler_force_on"
OPT_BOILER_MEAN_BAND = "boiler_mean_band"
# Pauses only pay off when the house needs less than the burner's minimum: in a
# frost a pause is made up afterwards at high power (0.13.2). The boiler goes
# off only once the computed power is down to this.
OPT_BOILER_PAUSE_BELOW = "boiler_pause_below"
# Algorithm v3 (0.14.0): a learned base load in gas units, signed smoothed room
# error, CONT/PULSE modes, DHW recognised from the gas meter and the flow pipe.
# Takes precedence over "Boiler Smart" while on.
OPT_BOILER_V3 = "boiler_v3"
OPT_V3_MAX_GAS = "boiler_v3_max_gas"
OPT_V3_ZONE_FF = "boiler_v3_zone_ff"
OPT_V3_STALE_MIN = "boiler_v3_stale_min"
# 0.14.1: the house is aimed this far below its targets (°C).
OPT_V3_COMFORT = "boiler_v3_comfort_offset"
OPT_BOILER_GAS_FLOW_ENTITY = "boiler_gas_flow_entity"
OPT_BOILER_FLOW_TEMP_ENTITY = "boiler_flow_temp_entity"
# 0.15.1: v3 tells a DHW draw from the boiler's own dip to minimum by it.
OPT_BOILER_RETURN_TEMP_ENTITY = "boiler_return_temp_entity"
# Zone pumps (0.13.0): flips of different zones kept apart, and a zone that was
# heating keeps its pump a while after the schedule pauses the boiler.
OPT_ZONE_STAGGER = "zone_pump_stagger_min"
OPT_ZONE_OVERRUN = "zone_pump_overrun_min"
DATA_ZONE_FLIP = "zone_pump_last_flip"
# Room trends for the smart algorithm.
ROOM_TREND_WINDOW_S = 1800
ROOM_TREND_MAX_SHIFT = 0.5
ROOM_TREND_JUMP = 0.6          # a step larger than this is a sensor coming back
ROOM_RISING_C_PER_H = 0.05
ROOM_SATISFIED = 0.0           # predicted shortfall at or below this = fed
# The mean over ~5 rooms is ~5x smaller than the worst shortfall the integral
# was tuned on; without this it moved ~1 %/h and kept whatever it had (0.13.1).
SMART_PI_SCALE = 5.0
# Ids of the branches whose hardware the schedule has let go of: such a branch
# runs as if it had no zone control at all, its pump following the boiler.
# Kept apart from OPT_BRANCHES so that flipping it does not rebuild anything.
OPT_BRANCHES_RELEASED = "branches_released"

DEV_ENTITY_ID = "entity_id"
DEV_OFFSET = "offset"
DEV_IS_BEDROOM = "is_bedroom"
# False: the device follows the schedule but its shortfall does not drive the boiler
# (a small room on a head of its own, say). Missing = True.
DEV_BOILER = "boiler_demand"
# False: the boiler measures the room's shortfall against the schedule target,
# offset left out. For a head that regulates on its own and only ever reaches
# its set point from below (Aqara E1): an offset lifts its swing up around the
# real target while the boiler still sees the real target. Missing = True.
DEV_BOILER_OFFSET = "boiler_offset"

ROOM_SENSOR = "sensor"
ROOM_IS_BEDROOM = "is_bedroom"

# A branch is a heating loop with its own valve and pump, presented to the rest
# of Home Assistant as a climate entity.
BRANCH_ID = "id"
BRANCH_NAME = "name"
BRANCH_SENSORS = "sensors"
BRANCH_ACTUATOR = "actuator"
BRANCH_PUMP = "pump"
BRANCH_HYSTERESIS = "hysteresis"
BRANCH_TRAVEL_S = "actuator_travel_s"
BRANCH_MIN_CYCLE_S = "min_cycle_s"
BRANCH_LEAD_MIN = "lead_min"
BRANCH_MIN_RUN_S = "min_run_s"

# hass.data key suffix holding the per-branch controllers.
DATA_BRANCHES = "branches"

PHASE_DAY = "day"
PHASE_TRANSITION_TO_NIGHT = "transition_to_night"
PHASE_NIGHT = "night"
PHASE_TRANSITION_TO_DAY = "transition_to_day"

TEMP_MIN = 10.0
TEMP_MAX = 30.0
TEMP_STEP = 0.5

OFFSET_MIN = -5.0
OFFSET_MAX = 5.0
OFFSET_STEP = 0.5

DURATION_MIN = 0
DURATION_MAX = 120
DURATION_STEP = 5

DEFAULTS: dict = {
    OPT_DAY_TEMP: 21.0,
    OPT_NIGHT_TEMP: 18.0,
    OPT_BED_NIGHT_TEMP: 19.0,
    OPT_TRANSITION_MIN: 30,
    OPT_DAY_TO_NIGHT: "22:00:00",
    OPT_NIGHT_TO_DAY: "07:00:00",
    OPT_BED_DAY_TO_NIGHT: "21:30:00",
    OPT_BED_NIGHT_TO_DAY: "07:00:00",
    OPT_DEVICES: [],
    OPT_BRANCHES: [],
    OPT_BOILER_POWER_ENTITY: None,
    OPT_BOILER_SWITCH_ENTITY: None,
    OPT_BOILER_PUMPS: [],
    OPT_BOILER_ENABLED: False,
    OPT_BOILER_SUMMER: False,
    OPT_BOILER_KEEP_ON: False,
    OPT_BOILER_HEADS: [],
    OPT_BOILER_PI: False,
    OPT_BOILER_PI_BAND: 0.25,
    OPT_BOILER_OFF_BELOW: 0.0,
    OPT_BOILER_MIN_OFF: 15,
    OPT_BOILER_MIN_ON: 10,
    OPT_BOILER_SMART: False,
    OPT_BOILER_LEAD: 30,
    OPT_BOILER_P_GAIN: 25,
    OPT_BOILER_ROOM_SHORT: 0.15,
    OPT_BOILER_ON_ROOMS: 2,
    OPT_BOILER_ON_MEAN: 0.1,
    OPT_BOILER_OFF_ALLOW: 0.3,
    OPT_BOILER_FORCE: 0.6,
    OPT_BOILER_MEAN_BAND: 0.05,
    OPT_BOILER_PAUSE_BELOW: 10,
    OPT_BOILER_V3: False,
    OPT_V3_MAX_GAS: 3.0,
    OPT_V3_ZONE_FF: 0.2,
    OPT_V3_STALE_MIN: 90,
    OPT_V3_COMFORT: 0.1,
    OPT_BOILER_GAS_FLOW_ENTITY: None,
    OPT_BOILER_FLOW_TEMP_ENTITY: None,
    OPT_BOILER_RETURN_TEMP_ENTITY: None,
    OPT_ZONE_STAGGER: 5,
    OPT_ZONE_OVERRUN: 5,
    OPT_BRANCHES_RELEASED: [],
}

PLATFORMS = ["number", "time", "sensor", "switch", "climate"]

HYSTERESIS_MIN = 0.2
HYSTERESIS_MAX = 5.0
HYSTERESIS_STEP = 0.1
DEFAULT_HYSTERESIS = 0.5

# Thermoelectric actuators need minutes to travel; motorised ones seconds.
TRAVEL_MIN = 0
TRAVEL_MAX = 600
TRAVEL_STEP = 10
DEFAULT_TRAVEL_S = 180

# Guards the pump against short cycling. It only ever delays a start, never a
# stop -- a stop is a safety action and must not wait for anything.
MIN_CYCLE_MIN = 0
MIN_CYCLE_MAX = 3600
MIN_CYCLE_STEP = 30
DEFAULT_MIN_CYCLE_S = 300

# Anticipation: decide on where the zone will be in `lead` minutes, from its
# recent trend, instead of where it is now. A loop with no heads coasts for
# minutes after its pump stops or starts; deciding on the present reading is
# what makes it overshoot both ways. 0 = off (decide on the present reading).
LEAD_MIN = 0
LEAD_MAX = 30
LEAD_STEP = 1
DEFAULT_LEAD_MIN = 0
# Trend is fitted over this window of readings (plus the held reading now).
TREND_WINDOW_S = 900
# The anticipated change is clamped: a jumpy sensor must not flip the zone.
LEAD_MAX_SHIFT = 0.5

# Minimum time the zone's call for heat holds before it may flip back. Policy,
# not safety: switching the zone off for summer, by hand or with the boiler
# still stops at once. 0 = no hold.
MIN_RUN_MIN = 0
MIN_RUN_MAX = 3600
MIN_RUN_STEP = 60
DEFAULT_MIN_RUN_S = 0

# The interlock is re-asserted on this interval regardless of events, so a
# missed state update cannot leave the pump running against a closed valve.
WATCHDOG_INTERVAL_S = 60

# The heads drop a "boiler off" that is not repeated within two hours, so a
# lost Home Assistant can never leave a room cold. Repeat it well inside that.
HEADS_REPEAT_S = 1800

# A head that missed a change -- it was offline while its Zigbee2MQTT restarted,
# say -- is put right on this interval, and at once when it comes back online.
HEADS_CHECK_S = 300

# A room that stops reporting keeps its last shortfall this long. Restarting a
# Zigbee2MQTT instance takes the rooms behind it offline for half a minute, and
# dropping them from demand switched the boiler off for exactly that long.
DEMAND_GRACE_S = 900

BOILER_POWER_MIN = 1
BOILER_POWER_MAX = 100

# Integral part of the boiler controller (switch "Boiler PI"). The proportional
# part alone needs a lasting shortfall to hold any power: at -6 C outside the
# house wants ~77 %, which it only got with a room 0.77 C short of its target.
# The integral learns that power instead. Rate: % per (C x minute) -- a 0.5 C
# shortfall adds 30 % an hour. It is applied in every phase and learns by day
# and by night, both ways, once the worst room has reached its target in that
# phase; it is frozen through the transitions, whose moving target would wind
# it up.
PI_KI = 1.0
PI_INTEGRAL_MIN = -50.0
PI_INTEGRAL_MAX = 90.0
PI_MAX_STEP_MIN = 10.0
# The integral learns from the worst shortfall averaged over this window, not
# from its instant value: with several rooms each swinging around its target,
# one of them is nearly always in a trough, so the instant max is above zero
# almost all the time even when every room averages on target, and the
# integral could never unwind (2026-12-08: <0 only 4 % of a mild day).
PI_AVG_WINDOW_MIN = 60.0
# No learning until the window holds this much (after a restart or a phase change).
PI_AVG_MIN_FILL_MIN = 20.0   # a longer gap between evaluations counts as this much

DEVICE_NAME = "Heating Schedule"
DEVICE_MANUFACTURER = "heating_schedule"
DEVICE_MODEL = "Schedule Controller"
