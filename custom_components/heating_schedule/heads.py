"""Tell thermostatic heads whether the boiler heats.

The custom TRV firmwares (BRT-100 0.8.6, TRV06 0.2.5, TRV801Z 0.8.5) hold
their controller while told the boiler is off: a valve moved without hot water
heats nothing, only spends the batteries, and lets the integral wind up during
the cold spell. Each head shows this as a `boiler` switch in Zigbee2MQTT.

    heating = not summer and boiler switch is not "off"

Only a clear "off" counts as off. A boiler switch that is missing, unknown or
unavailable counts as heating: a lost reading must never leave a room cold.

The heads drop an OFF that is not repeated within two hours, so OFF is sent
again every HEADS_REPEAT_S. ON is the heads' own default and goes out once, on
every change and at start-up.
"""

from __future__ import annotations

import logging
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
    HEADS_REPEAT_S,
    OPT_BOILER_HEADS,
    OPT_BOILER_SUMMER,
    OPT_BOILER_SWITCH_ENTITY,
)

_LOGGER = logging.getLogger(__name__)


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
        self._unsub_timer: Callable[[], None] | None = None
        self._unsub_options: Callable[[], None] | None = None
        self._sent: bool | None = None

    def _opts(self) -> dict[str, Any]:
        return {**DEFAULTS, **(self.entry.options or {})}

    async def async_setup(self) -> None:
        self._register()
        self._unsub_timer = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=HEADS_REPEAT_S)
        )
        self._unsub_options = self.entry.add_update_listener(self._on_options)
        await self.async_push(force=True)

    async def async_teardown(self) -> None:
        for unsub in (self._unsub_state, self._unsub_timer, self._unsub_options):
            if unsub:
                unsub()
        self._unsub_state = self._unsub_timer = self._unsub_options = None

    def _register(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        entity_id = self._opts().get(OPT_BOILER_SWITCH_ENTITY)
        if entity_id:
            self._unsub_state = async_track_state_change_event(
                self.hass, [entity_id], self._async_boiler_changed
            )

    @callback
    def _async_boiler_changed(self, _event) -> None:
        self.hass.async_create_task(self.async_push())

    async def _async_tick(self, _now) -> None:
        # Only OFF expires on the heads; ON needs no repeating.
        if self._sent is False:
            await self.async_push(force=True)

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
        if not heads:
            return
        service = "turn_on" if heating else "turn_off"
        _LOGGER.debug("Heads %s -> boiler %s", heads, service)
        await self.hass.services.async_call(
            "switch", service, {"entity_id": heads}, blocking=False
        )
