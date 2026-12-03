"""Tell thermostatic heads whether the boiler heats.

The custom TRV firmwares (BRT-100 0.8.6, TRV06 0.2.5, TRV801Z 0.8.5) hold
their controller while told the boiler is off: a valve moved without hot water
heats nothing, only spends the batteries, and lets the integral wind up during
the cold spell. Each head shows this as a `boiler` switch in Zigbee2MQTT.

    heating = not summer and boiler switch is not "off"

Only a clear "off" counts as off. A boiler switch that is missing, unknown or
unavailable counts as heating: a lost reading must never leave a room cold.

The heads drop an OFF that is not repeated within two hours, so OFF is sent
again every HEADS_REPEAT_S. ON is the heads' own default and goes out on every
change and at start-up.

A command sent while a head is offline is lost. A head that comes back online
is told the current state at once, and every HEADS_CHECK_S any head whose
switch disagrees is told again. A head that missed an "on" while its
Zigbee2MQTT restarted used to hold its valve until its own two-hour timeout.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from .const import (
    DEFAULTS,
    HEADS_CHECK_S,
    HEADS_REPEAT_S,
    OPT_BOILER_HEADS,
    OPT_BOILER_SUMMER,
    OPT_BOILER_SWITCH_ENTITY,
)

_LOGGER = logging.getLogger(__name__)

_UNUSABLE = ("unavailable", "unknown")


def boiler_heating(hass: HomeAssistant, opts: dict[str, Any]) -> bool:
    """True unless the boiler is known to be off (or summer is on)."""
    if opts.get(OPT_BOILER_SUMMER, False):
        return False
    entity_id = opts.get(OPT_BOILER_SWITCH_ENTITY)
    if not entity_id:
        return True
    state = hass.states.get(entity_id)
    return state is None or state.state != "off"


class HeadNotifier:
    """Mirrors the boiler's heating state onto the heads' `boiler` switches."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._unsub_state: Callable[[], None] | None = None
        self._unsub_heads: Callable[[], None] | None = None
        self._unsub_timer: Callable[[], None] | None = None
        self._unsub_options: Callable[[], None] | None = None
        self._sent: bool | None = None
        self._sent_at = 0.0  # monotonic time of the last push to every head

    def _opts(self) -> dict[str, Any]:
        return {**DEFAULTS, **(self.entry.options or {})}

    async def async_setup(self) -> None:
        self._register()
        self._unsub_timer = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=HEADS_CHECK_S)
        )
        self._unsub_options = self.entry.add_update_listener(self._on_options)
        await self.async_push(force=True)

    async def async_teardown(self) -> None:
        for unsub in (
            self._unsub_state,
            self._unsub_heads,
            self._unsub_timer,
            self._unsub_options,
        ):
            if unsub:
                unsub()
        self._unsub_state = self._unsub_heads = None
        self._unsub_timer = self._unsub_options = None

    def _register(self) -> None:
        for unsub in (self._unsub_state, self._unsub_heads):
            if unsub:
                unsub()
        self._unsub_state = self._unsub_heads = None
        opts = self._opts()
        entity_id = opts.get(OPT_BOILER_SWITCH_ENTITY)
        if entity_id:
            self._unsub_state = async_track_state_change_event(
                self.hass, [entity_id], self._async_boiler_changed
            )
        heads = [h for h in opts.get(OPT_BOILER_HEADS) or [] if h]
        if heads:
            self._unsub_heads = async_track_state_change_event(
                self.hass, heads, self._async_head_changed
            )

    @callback
    def _async_boiler_changed(self, _event) -> None:
        self.hass.async_create_task(self.async_push())

    @callback
    def _async_head_changed(self, event) -> None:
        old = event.data.get("old_state")
        new = event.data.get("new_state")
        if new is None or new.state in _UNUSABLE:
            return
        if old is None or old.state in _UNUSABLE:
            # Back online: whatever was sent meanwhile never reached it.
            self.hass.async_create_task(self._async_send([new.entity_id]))

    async def _async_tick(self, _now) -> None:
        # Only OFF expires on the heads, so it alone is repeated to all of them.
        if self._sent is False and time.monotonic() - self._sent_at >= HEADS_REPEAT_S:
            await self.async_push(force=True)
            return
        await self._async_send(self._disagreeing())

    def _disagreeing(self) -> list[str]:
        """Heads online whose switch differs from what they were last told."""
        if self._sent is None:
            return []
        want = "on" if self._sent else "off"
        out = []
        for h in self._opts().get(OPT_BOILER_HEADS) or []:
            state = self.hass.states.get(h) if h else None
            if state is not None and state.state in ("on", "off") and state.state != want:
                out.append(h)
        return out

    async def _on_options(self, _hass: HomeAssistant, _entry: ConfigEntry) -> None:
        # Summer mode, the boiler switch or the head list may have changed.
        self._register()
        await self.async_push(force=True)

    async def async_push(self, force: bool = False) -> None:
        opts = self._opts()
        heating = boiler_heating(self.hass, opts)
        if heating == self._sent and not force:
            return
        heads = [
            h for h in opts.get(OPT_BOILER_HEADS) or []
            if h and self.hass.states.get(h) is not None
        ]
        self._sent = heating
        self._sent_at = time.monotonic()
        await self._async_send(heads)

    async def _async_send(self, heads: list[str]) -> None:
        """Tell these heads the state last decided."""
        if not heads or self._sent is None:
            return
        service = "turn_on" if self._sent else "turn_off"
        _LOGGER.debug("Heads %s -> boiler %s", heads, service)
        await self.hass.services.async_call(
            "switch", service, {"entity_id": heads}, blocking=False
        )
