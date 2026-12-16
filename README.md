# Heating Schedule

Home Assistant integration that drives a set of `climate` devices on a shared
day/night schedule, with smooth transitions, per-room offsets and optional
boiler control.

## Features

- Day and night target temperatures with a configurable transition ramp.
- Separate night temperature and schedule for bedrooms.
- Per-device temperature offset, adjustable at runtime.
- Boiler control driven by the climate entities themselves, so each room is
  assessed against the target it is actually held at, offset included.
- Zones: heating branches with their own valve and pump, interlocked so the pump
  cannot run against a closed valve, and sensor-only zones for rooms whose
  thermostatic head reports a poor temperature or none at all.
- A companion Lovelace card, distributed separately as
  [heating-schedule-card][card].

## Installation

### HACS

1. HACS → Integrations → ⋮ → Custom repositories.
2. Add `https://github.com/fikusus/heating_schedule`, category **Integration**.
3. Install "Heating Schedule", then restart Home Assistant.

### Manual

Copy `custom_components/heating_schedule` into your `<config>/custom_components/`
directory, keeping the `www/` and `translations/` subfolders, then restart
Home Assistant.

## Setup

Settings → Devices & Services → **Add Integration** → "Heating Schedule".
The entry is created with defaults and has no setup form; everything is
configured afterwards through **Configure**:

- **Globals** — day/night temperatures, bedroom night temperature, switch-over
  times and transition duration.
- **Devices** — the `climate` entities to drive, each with its own offset, a
  "bedroom" flag that selects the bedroom schedule, and "counts for the boiler
  power" (on by default; off = the device follows the schedule, but its shortfall
  does not raise the boiler — a small room on a head of its own, say), and
  "offset counts for the boiler power" (on by default; off = the head gets the
  offset, the boiler measures the room against the bare schedule target — for a
  head that regulates by itself and only reaches its set point from below, like
  Aqara E1: an offset lifts its swing around the real target).
- **Zones** — heating branches with a valve and pump, or sensor-only zones.
  Each carries its own sensors, offset and bedroom flag.
- **Boiler** — the power and switch entities, any pumps that follow the
  boiler directly, and thermostatic heads told whether it heats. There is no room list: demand comes from the devices and
  zones.

## Configuration overview

Settings are spread across seven steps of the **Configure** menu, so the menu
opens with a summary of the lot: the schedule temperatures and switch-over
times, every tracked climate device with its offset, each branch with its
sensors, actuator, pump and tuning, and the boiler with its entities, pumps and
rooms. Checking a value no longer means walking into the step that owns it.

Switches driven from more than one place are listed separately at the bottom.
Validation refuses new conflicts, but a configuration written before that
existed can still carry one. Sensors read by two sections are not flagged —
that is ordinary, and marking it would bury the conflicts that matter.


## Zones

A zone is a room or loop with its own temperature sensors, presented as a
climate entity. **Add it to the tracked devices like any thermostatic head** —
that is how it receives its target, its offset and its bedroom flag, and how its
shortfall reaches the boiler. A zone that is not listed there controls nothing
and contributes nothing.

Two kinds, both under **Configure**:

- **Heating branch** — owns a valve actuator and a circulation pump, and
  controls them with a hysteresis loop around its coldest sensor.
- **Sensor-only zone** — controls nothing. It exists to give the boiler an
  honest reading for a room, with that room's offset applied. Use it wherever a
  thermostatic head measures the air beside the radiator, or reports no
  temperature at all.

### The pump interlock

Under a branch's control loop sits one rule that is not part of it:

> the pump runs only while the actuator is confirmed open

It is re-asserted from three independent triggers — the control loop, the
actuator reporting a state change, and a watchdog every 60 seconds — because a
pump running against a closed valve destroys itself, and a missed state update
must not be enough to cause that. Starting up opens the valve, waits out the
actuator travel time, then starts the pump. Shutting down stops the pump first,
and is never delayed by anything.

Per branch you configure the actuator and pump switches, the hysteresis, the
actuator travel time (around 180 s for a thermoelectric head, 30 s for a
motorised one) and a minimum interval between pump starts, which guards against
short cycling. `hvac_action` reports `preheating` while heat is wanted but the
pump is still held back, so a waiting branch does not look idle.

Two optional settings help a loop with no thermostatic heads, which keeps
coasting for minutes after its pump starts or stops:

- **Anticipation (min)**: the zone decides on where it will be that many
  minutes ahead, from the trend of its readings over the last 15 minutes,
  instead of where it is now. It stops before the overshoot and starts before
  the dip. 0 (default) decides on the present reading.
- **Minimum on/off time (s)**: how long the zone's call for heat holds before
  it may flip back, so anticipation cannot chatter the valve. Switching the
  zone off, summer mode and a boiler that is off still stop at once.

The zone's attributes show `trend_c_per_h` and `predicted_temperature`.

A branch may also have a pump and **no actuator**: a loop that heats while its
pump runs. There is no valve to wait for, so the pump simply follows the zone's
demand, still held to the minimum interval between starts. Such a loop needs a
non-return valve, otherwise the other pumps drive water backwards through it
while its own pump stands.

A branch heats only while the boiler's on/off switch is actually on, whoever
switched it: a boiler turned off by hand stops the zone pumps too, so no pump
moves cold water. An unavailable boiler switch counts as on.

Every branch with a pump or a valve gets a **`<zone> Zone Control`** switch. Off
lets the zone go: it heats whenever the boiler is on, valve open and pump
running, exactly as the loop did before it had a zone. It still reports its
temperature and still counts towards boiler demand. On hands it back to its
thermostat. Flipping it rebuilds nothing.

Summer mode stops zones outright rather than driving them to maximum the way it
does with ordinary climate devices.

### How the boiler reads demand

Each tracked device contributes one shortfall, `target - ambient`, measured
against the target it is actually driven to. The worst one sets the power level.
Every device supplies its own `current_temperature`; for a zone that is the
coldest of its sensors.

Because the target includes the offset, a room deliberately kept a degree warmer
now counts as such. Earlier versions compared against the bare schedule target,
so raising a room's offset quietly left the boiler under-reading demand in
exactly that room.

A room that stops reporting keeps its last shortfall for 15 minutes, marked
`stale` in the breakdown. Restarting a Zigbee2MQTT instance takes the rooms
behind it offline for half a minute; dropping them made the remaining rooms
decide alone, and the boiler went off and on again around every restart.

### Power level: proportional, optionally with an integral

By default the power level is proportional to the worst shortfall:
`1 + 99 × clamp(shortfall, 0…1 °C)`. That holds power only while a room stays
short of its target, so on a frosty day the house settles a fixed distance below
it: at −6 °C outside a house that needs ~77 % only gets it with a room 0.77 °C
short.

The **Boiler PI** switch adds an integral to that power. While the boiler is on
it grows by 1 % per °C of shortfall per minute (0.5 °C short adds 30 % an hour)
and shrinks the same way when the worst room is past its target, until the
power that actually holds the house has been learned; no outdoor sensor is
needed. It is applied day and night but learns only in the settled day and
night phases, never during a transition, whose moving target would wind it up.
Within a phase it starts learning once the worst room has reached its target,
and from then on it learns both ways -- also while the boiler is off because
every room is too warm, so a milder day unwinds what a frosty night built up.
The night set-back still lets the house coast: until the rooms are down at the
night target nothing is learned. Once they are, the integral holds them there
rather than letting them sag a degree below on a frosty night. It does not
push further into 100 % or 1 %, stays
within −50…+90 %, survives restarts, and is shown by
`sensor.*_boiler_power_integral`. Switching it off returns to the plain
proportional level and clears it.

### Algorithm v3 (0.14.0, switch "Boiler v3")

For a boiler that cannot modulate below a fixed minimum (here ~1.65 m³/h of
gas, ~14 kW). Takes precedence over "Boiler Smart" and the PI while on.

- Every room contributes its **signed** shortfall, smoothed (20 min for heads,
  45 min for pump zones) and clipped to −0.3…+0.5 °C; their mean is `E`. A room
  whose sensor has been silent longer than "Boiler v3 Sensor Silent" (90 min)
  is left out.
- A **base load** `B` in m³/h of gas is learned every 10 minutes in the day and
  night phases: up while rooms are short and the burner runs, slowly down while
  the house is on or above target (trim & respond). A schedule target change
  moves it by 0.08 m³/h per °C and freezes it until the rooms get there. No
  weather input.
- Asked gas `u = B + clamp(E, −0.2, +0.3) + zone feed-forward (+0.5 boost)`,
  limited to 1.65…"Boiler v3 Max Gas" and +0.15/−0.30 m³/h per minute, sent as
  HS % through a measured gas map.
- `B ≥ 1.05 × minimum`: **CONT**, the burner stays on. `B < 0.95 × minimum`:
  **PULSE**, long cycles at minimum (≥ 12 min on, 15–45 min off).
- With "Gas flow" and "Flow temperature" sensors set in the boiler settings the
  boiler not following its command is recognised (DHW draw, soft start,
  Heatronic's own cut-off on flow temperature): learning pauses and the command
  is held. The gas meter never sets the power, so DHW and a cooker on the same
  meter cannot mislead it.

- 0.14.1: "Boiler v3 Comfort Offset" (0.1 °C) aims the house that far below
  its targets, so the base stops chasing one room's last 0.1 °C. The knob's
  flow cap is learned (highest burning flow of the last 6 h less 2 K, after
  3 burning hours; 52 °C until then) -- turning the knob needs no setting.
  After a restart or a spell with control off the averages start afresh and
  the first learning step waits 10 min; every ignition starts at the base.

- 0.14.2: the burner's real minimum is learned from the meter (ten steady
  minutes at the minimum command; `v3_gas_min`). Near that minimum a lower base
  changes nothing in the boiler, so the base only comes down there on a real
  surplus (rooms over target without the comfort offset, a flame-out, a target
  drop); after an hour of burning without surplus it climbs back to the minimum.
  PULSE thus needs a house that is really too warm at minimum. A pump zone
  running an hour without a break while 0.15 °C short counts as a room short
  (`v3_zone_call`). If the boiler gives well under the command for 10 min the
  base stops rising; half an hour of that with rooms short sets `v3_limited`
  (only the knob can give more). A 0.14.1 state with a wound-down base is
  reseeded to 1.9 m³/h, CONT.

- 0.14.3: a target change shifts each room's smoothed error by that room's
  step, so v3 sees the new target at once instead of after 20-45 min. After a
  drop (night setback) the burner pauses as soon as the house is 0.2 °C over
  the new targets (12 min on at least), the base stays frozen through the
  coast and is not taken down; any room 0.2 °C + comfort offset short right
  now relights after the usual 15 min. The morning freeze holds until the
  rooms arrive (after 90 min of a stalled recovery the base may only rise);
  the shortfall emergency waits 90 min after a room's target was raised (the
  17 °C floor always acts). The mode sensor shows v3_gas_min, v3_zone_call
  and v3_limited.

- 0.14.4: PULSE no longer pauses on the averages alone: the house must also
  be on its aim right now with no room short, and a burn lasts as long as the
  duty asks for (12 min to 3 h) with a 15 min pause, so a night near the
  minimum has fewer starts and no sag in the pump zones. The base that held
  the day's targets is remembered at the evening drop and given back at the
  morning rise. The boost after a rise lasts until the rooms arrive (4 h at
  most), and one starved room can neither arm nor hold it. The flow cap is the
  highest flow of the last 24 h, so a night at minimum no longer reads as a
  lower knob.
- 0.15.0: the power command is in the SmartTherm's new scale, where 100 % is
  the burner's full power: calibrate_linear `1 -> 0.26`, `100 -> 0.70` (it was
  `100 -> 1.00`, and the burner was already full at ~60 %). The 1-2-4 input
  asks for power (Bosch FR 50: "geforderte Heizleistung" only over 1-2-4); the
  table of the burner's ceiling per command moved with the scale: 1 % 1.65,
  28 % 2.0, 43 % 2.2, 63 % 2.95, 83 % 3.45, 100 % 3.62 m3/h. Flash the
  SmartTherm with the new calibration together with this release. Nothing
  changes in m3/h: "V3 Max Gas" 3.0 is now about 65 %.
- 0.15.1 (after an independent review on the data of 12-10..12-12). The
  boiler's own dips to minimum (its flow regulator: 4-25 min at ~1.6 m3/h under
  a high command) were read as DHW draws. With the new option *Boiler return
  temperature sensor* they are told apart: in a dip flow - return stays at
  ~4.3 K per m3/h of gas (the ratio is learned, `v3_dt_gas`), in a draw it
  collapses. A dip (`v3_abnormal: dip`) only stops the base and the command
  from rising; nothing is frozen or held. Two minutes of zero gas on the meter
  count as a flame-out only if the flow fell 1.5 K with them. Without the
  return sensor DHW is recognised as before.
  An emergency (full gas) now needs two rooms 1 C short, or one with the house
  0.25 C short on average; never in the first 20 min after a restart; it lasts
  at least 15 min and ends 0.2 C below where it started. The 17 C floor is
  unchanged.
  A shortfall is answered with 2 m3/h per C of the mean (up to +0.8) instead of
  1 (up to +0.3), also in PULSE; the boost is a floor of +0.5 under that
  answer, so the command never exceeds base + 0.8 as before. The base rises
  only while the rooms are not getting closer (0.02 C per 10 min). PULSE with
  the burner on 95 % of the time and the house under its aim becomes CONT. The
  burner's minimum is learned only at commands <= 1.80.
  A target step in fewer than half of the rooms (the bedroom's own schedule) no
  longer freezes the base: those rooms are left out of the learning until they
  arrive (`v3_room_frozen`). A rise during a DHW draw gets its boost.
  `v3_limited` no longer restarts on a one-minute flicker.
  Room averages, boost, command, DHW hold and timers are saved and survive a
  restart shorter than 10 min. Targets are sent to the devices on change, again
  after 5 min if a device shows another one, and every 30 min - not every
  minute.
  Not changed: the gas map (the burner's ceiling for a command, not its steady
  gas), the flow-cap estimate, the zone feed-forward.
- 0.15.2 (the afternoon of 12-12: the base wound up 1.71 -> 2.40 in two hours
  for two rooms and took three more to come down, with the heads closing and
  the boiler at the knob's flow plateau). That was half a turn of a slow cycle:
  the base was driven by the number of short rooms (0.03-0.09 m3/h per 10 min)
  while the rooms answer 40 min later. Now the command answers at once and the
  base only follows:
  a surplus of the house's mean takes 2 m3/h per C off the command (up to 0.5;
  it was 1 and 0.2), never past the neediest room's margin; a room more than
  0.1 C short of its aim puts 2 m3/h per C on it (up to 0.5), whatever the mean
  says (`v3_answer` shows the sum). The base moves 0.10 m3/h per C of the
  mean's error per 10 min (a short room counts as the house 0.2 short: 0.02 a
  step; 0.03 at most), not while the rooms are already moving the right way.
  Only a house 0.25 C short on average and stuck winds it up as before.
  A room far over its target (a head that closes late, the sun) counts as 0.15
  over at most in that surplus: it cannot take the heat from rooms on their
  aim. The over-temperature pause still looks at the plain mean.
  The knob's plateau (`v3_plateau`): ten steady minutes at the flow cap with
  the burner 0.10 m3/h under the command. What is asked above the burner there
  is taken off the base (`v3_unwind` is the last step down), and with rooms
  short the base rises once in 30 min instead of every 10.
  No new options, nothing new in the saved state.
- 0.15.3 (the morning of 14-12: the bedroom's own schedule 20 -> 20.5 -> 21 put
  the full +0.5 on the command in the same minute, 5 % -> 55 %, and the flow
  sat at the knob's cap for over an hour). A room whose own target has just
  been raised is short by decision: its shortfall does not count for the
  answer to the neediest room in the first 45 min after the rise and comes in
  over the next 45, so a room that gets there at the base's power is not
  boosted and one that does not is answered as before (`v3_patience` lists the
  rooms being waited for). Rooms without heads of their own (a pump zone) are
  the ones this is for. Only that term waits: the surplus is not taken off
  under such a room, and the zone feed-forward, the boost of a house-wide rise,
  the emergency and the catch-up after a draw are unchanged. A manual raise of
  one room waits the same way. No new options, nothing new in the saved state.
- 0.15.4 (the evening of 14-12: a surplus put the command at the floor and
  the answer stayed negative for 25 min after the gym and the bedroom had gone
  short; on the way back the +0.5 stayed on for 10-15 min after the gym had
  arrived). The averages still start an answer, but each answer term (the
  surplus taken off, the house's mean shortfall, the neediest room's
  shortfall) counts only as far as this minute's readings still agree with its
  average, so it ends when its reason has gone. Readings that stand still are
  answered exactly as in 0.15.3.
  Knob hint (`v3_knob_hint`: `up` or none, with `v3_knob_reason` and
  `v3_knob_min`): after 45 counted minutes with the flow held flat at the
  learned cap, the burner 0.25 m3/h or more under the command, a room short by
  its average (rooms within 90 min of a target rise do not count) and no hot
  water draw. The count runs down at half speed without these signs; the hint
  clears when it runs out or when the learned cap rises 1 C (the knob was
  turned), and is not given again within 24 h. There is no "down": the knob
  only caps the flow, the power is set by v3. The hint's count is kept over a
  restart. No new options.
- 0.15.5 (the evening and morning of 15-16 Dec: a shower and morning taps
  looked like a heating dip, the boiler then held its minimum for 4-16 min
  more, and v3 raised its base and showed "limited" into power the boiler was
  not giving). A second draw signature: the burner steps down to its minimum
  with the return not falling and the flow under the cap (a long shower takes
  about the heating's own gas, so there is no spike); the shower of 15-12 is
  seen at 22:29 instead of 22:36. A draw episode lasts until the burner is off
  its minimum: nothing is learned, the command is not raised and the knob
  count stands still. Afterwards the base waits as long as the episode lasted
  (10-60 min, `v3_repay_min`) unless the house is 0.25 short; `v3_abnormal`
  can read `after`. A room coasting down to its own lowered target is no
  longer counted as the house's surplus. The zone feed-forward, the cap
  reference and the catch-up are unchanged. The episode is kept over a
  restart; a 0.15.4 state loads. No new options.

Sensors `*_boiler_v3_base`, `*_boiler_v3_gas`, `*_boiler_v3_mode` (with the
details, the learned flow cap among them, as attributes) show what it does.

### Seeing the breakdown

`sensor.*_boiler_max_diff` carries the whole calculation in a `demand`
attribute: one entry per room with its name, current temperature, target and
shortfall, worst first. The number itself is the largest shortfall and is **not**
clamped — it goes negative once every room is past its target, which is the
signal that the boiler has nothing left to do. Only the power level is floored,
at 1%.

The [card][card] renders that attribute behind a *Rooms* button.

### One owner per switch

A valve or a pump answers to exactly one part of this integration. The boiler
mirrors its own on/off state onto the switches in its pump list and knows
nothing about any actuator, so a switch listed both as a branch pump and as a
boiler pump would be driven by two controllers at once -- and the boiler would
happily start it against a closed valve. The options flow refuses that
combination, along with a switch serving as both actuator and pump.

The boiler pump list is for pumps with no valve of their own, such as a main
circulation pump, which cannot be run dry against anything.

The boiler head list takes the `boiler` switches of thermostatic heads running
the custom firmwares (BRT-100 0.8.6, TRV06 0.2.5, TRV801Z 0.8.5). They are
switched off while the boiler does not heat -- its on/off switch is off, or
summer mode is on -- and the heads then hold their valves instead of moving
them for nothing. Only a clear "off" counts: a missing or unavailable boiler
switch reads as heating, so a lost reading never leaves a room cold. The heads
drop an "off" that is not repeated within two hours, and the integration
repeats it every 30 minutes. A command sent while a head is offline is lost, so
a head that comes back online is told the current state at once, and every
5 minutes any head whose switch disagrees is told again.

## The card

The dashboard card lives in its own repository, [heating-schedule-card][card],
and installs as a separate HACS dashboard resource. It is optional — the
integration exposes ordinary entities and works without it.

Once installed, add it from the card picker ("Heating Schedule"), or by hand:

```yaml
type: custom:heating-schedule-card
```

## Upgrading from 0.2.0

Releases up to 0.2.0 bundled the card and registered a Lovelace resource
pointing at `/heating_schedule_static/heating-schedule-card.js`. The
integration no longer serves that URL, so:

1. Delete that resource under Settings → Dashboards → ⋮ → Resources.
2. Install [heating-schedule-card][card] through HACS.
3. Reload the browser.

## Requirements

Home Assistant 2024.6 or newer.

[card]: https://github.com/fikusus/heating-schedule-card
