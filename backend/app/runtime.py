"""Per-station runtime: wires a printer adapter, a plug adapter and StationLogic together.

One asyncio task per station owns all plug I/O, so commands are serialised. Printer callbacks
arrive on adapter threads and are marshalled onto the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .adapters.base import PlugAdapter, PlugStatus, PrinterAdapter
from .adapters.simulated import SimulatedPlug, SimulatedPrinter
from .db import DB
from .logic import ACTIVE, Demand, Settings, StationLogic, StationState, Telemetry, merge_report, observe

log = logging.getLogger(__name__)

TICK_S = 1.0
PLUG_POLL_S = 5.0
COUNTER_FLUSH_S = 60.0
MAX_BACKOFF_S = 60.0
# A real printer answers pushall within a second or two. Wait this long before acting on
# "state unknown at startup" (fan on), so a restart doesn't click the relay on and off.
STARTUP_GRACE_S = 10.0


class Clock:
    def time(self) -> float:
        return time.time()


@dataclass
class PlugView:
    reachable: bool | None = None  # None = not polled yet
    output: bool | None = None
    power_w: float | None = None
    error: str | None = None
    last_ok: float | None = None
    last_command: str | None = None
    failures: int = 0
    next_attempt: float = 0.0


@dataclass
class PrinterView:
    connected: bool = False
    error: str | None = None
    last_message: float | None = None
    has_snapshot: bool = False
    report: dict[str, Any] = field(default_factory=dict)


class StationRuntime:
    def __init__(self, station: dict[str, Any], db: DB, settings: Settings, clock: Clock,
                 printer: PrinterAdapter, plug: PlugAdapter, on_change: Callable[[], None] | None = None):
        self.id: int = station["id"]
        self.station = station
        self.db = db
        self.clock = clock
        self.printer_adapter = printer
        self.plug_adapter = plug
        self.logic = StationLogic(StationState.from_dict(db.get_state(self.id)), settings,
                                  station["automation_enabled"])
        self.printer = PrinterView()
        self.plug = PlugView()
        self.started_at = clock.time()
        self.demand: Demand = Demand(None, "Starting", "auto")
        self._persisted: dict[str, Any] = self.logic.state.to_dict()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_poll = 0.0
        self._last_tick = clock.time()
        self._unflushed_runtime = 0.0
        self._last_flush = clock.time()
        self._last_sim_advance = 0.0
        self._on_change = on_change

    # ---- lifecycle ----

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.printer_adapter.start(self._threadsafe(self._on_report), self._threadsafe(self._on_connection))
        self._task = asyncio.create_task(self._run(), name=f"station-{self.id}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await asyncio.to_thread(self.printer_adapter.stop)
        await self.plug_adapter.close()
        self._flush_runtime(force=True)
        self._persist()

    def _threadsafe(self, fn: Callable) -> Callable:
        def call(*args: Any) -> None:
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                fn(*args)
            else:
                loop.call_soon_threadsafe(fn, *args)
        return call

    def wake(self, poll_plug: bool = False) -> None:
        if poll_plug:
            self._last_poll = 0.0
        self._wake.set()

    # ---- printer input ----

    def _on_connection(self, ok: bool, err: str | None) -> None:
        was = self.printer.connected
        self.printer.connected = ok
        if ok:
            self.printer.error = None
            self.printer.has_snapshot = False  # wait for the pushall answer
            if not was:
                self._event("Printer connected")
        else:
            if was:
                self._event("Printer disconnected" + (f": {err}" if err else ""))
            elif err and err != self.printer.error:
                self._event(f"Printer connection failed: {err}")
            self.printer.error = err or self.printer.error
        self.wake()

    def _on_report(self, delta: dict[str, Any]) -> None:
        now = self.clock.time()
        merge_report(self.printer.report, delta)
        self.printer.last_message = now
        if "gcode_state" in delta:
            self.printer.has_snapshot = True
        if not self.printer.has_snapshot:
            return
        prev_phase = self.logic.phase
        for e in self.logic.on_observation(observe(self.printer.report), now):
            self._event(e)
        self._persist()
        if self.logic.phase != prev_phase:
            self.wake()

    def telemetry(self, now: float) -> Telemetry:
        p = self.printer
        stale = self.logic.settings.stale_timeout_s
        if p.connected and p.has_snapshot and p.last_message is not None and now - p.last_message <= stale:
            return Telemetry.OK
        if self.logic.phase.value == "unknown" and now - self.started_at < stale:
            return Telemetry.WAITING
        return Telemetry.LOST

    # ---- user input ----

    def set_override(self, mode: str, minutes: int | None) -> None:
        self._event(self.logic.set_override(mode, minutes, self.clock.time()))
        self._persist()
        self.wake()

    # ---- main loop ----

    async def _run(self) -> None:
        while True:
            try:
                await self._step()
            except asyncio.CancelledError:
                raise
            except Exception:  # keep the station alive; errors show up in the UI/logs
                log.exception("station %s step failed", self.id)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), TICK_S)
            except TimeoutError:
                pass

    async def _step(self) -> None:
        now = self.clock.time()
        for e in self.logic.tick(now):
            self._event(e)
        if isinstance(self.printer_adapter, SimulatedPrinter) and now - self._last_sim_advance >= 3:
            self._last_sim_advance = now
            self.printer_adapter.advance()

        tel = self.telemetry(now)
        self.demand = self.logic.demand(tel, now)

        if self.plug.reachable is None or now - self._last_poll >= PLUG_POLL_S:
            await self._poll_plug()
        await self._actuate(now)

        # Filter runtime counts while the relay is confirmed on.
        dt = max(0.0, min(now - self._last_tick, 10.0))
        self._last_tick = now
        if self.plug.reachable and self.plug.output:
            self._unflushed_runtime += dt
        self._flush_runtime()
        self._persist()
        if self._on_change:
            self._on_change()

    async def _poll_plug(self) -> None:
        self._last_poll = self.clock.time()
        try:
            st: PlugStatus = await self.plug_adapter.status()
        except Exception as e:  # noqa: BLE001 - any adapter failure means unreachable
            if self.plug.reachable is not False:
                self._event(f"Plug unreachable: {e}")
            self.plug.reachable = False
            self.plug.error = str(e)
            return
        if self.plug.reachable is False:
            self._event("Plug reachable again")
        if self.plug.output is not None and st.output != self.plug.output and self.plug.reachable:
            self._event(f"Relay turned {'on' if st.output else 'off'} outside the controller")
        self.plug.reachable = True
        self.plug.error = None
        self.plug.output = st.output
        self.plug.power_w = st.power_w
        self.plug.last_ok = self._last_poll

    async def _actuate(self, now: float) -> None:
        want = self.demand.on
        p = self.plug
        if want is None:
            return
        if self.telemetry(now) == Telemetry.WAITING and now - self.started_at < STARTUP_GRACE_S \
                and self.demand.source == "auto":
            return
        if p.reachable and p.output == want:
            p.failures, p.next_attempt = 0, 0.0
            return
        if p.reachable is None or now < p.next_attempt:
            return
        try:
            await self.plug_adapter.set(want)
        except Exception as e:  # noqa: BLE001
            p.failures += 1
            p.next_attempt = now + min(MAX_BACKOFF_S, 2 ** p.failures)
            p.error = f"Could not switch relay {'on' if want else 'off'}: {e}"
            if p.failures in (1, 5) or p.failures % 20 == 0:
                self._event(p.error + f" (retrying, attempt {p.failures})")
            return
        p.failures, p.next_attempt = 0, 0.0
        p.last_command = "on" if want else "off"
        p.output = want  # so the confirming poll doesn't mistake our own change for an outside one
        self._event(f"Relay switched {'on' if want else 'off'}: {self.demand.reason}")
        await self._poll_plug()  # confirm the actual state

    # ---- persistence ----

    def _persist(self) -> None:
        d = self.logic.state.to_dict()
        if d != self._persisted:
            self.db.put_state(self.id, d)
            self._persisted = d

    def _flush_runtime(self, force: bool = False) -> None:
        now = self.clock.time()
        if self._unflushed_runtime and (force or now - self._last_flush >= COUNTER_FLUSH_S):
            self.db.add_filter_runtime(self.id, self._unflushed_runtime)
            self._unflushed_runtime = 0.0
            self._last_flush = now

    def _event(self, message: str) -> None:
        log.info("[station %s] %s", self.id, message)
        self.db.add_event(self.id, self.clock.time(), message)

    # ---- view ----

    def view(self) -> dict[str, Any]:
        now = self.clock.time()
        s = self.logic.state
        obs = self.logic.obs
        tel = self.telemetry(now)
        p = self.plug
        threshold = self.logic.settings.power_on_threshold_w
        filters = self.db.filters(self.id)
        for f in filters:
            f["runtime_h"] = round((f.pop("runtime_s") + self._unflushed_runtime) / 3600, 2)
        printer_cfg = self.station["printer"]
        plug_cfg = self.station["plug"]
        return {
            "id": self.id,
            "name": self.station["name"],
            "automation_enabled": self.logic.automation_enabled,
            "printer": {
                "kind": printer_cfg["kind"], "name": printer_cfg.get("name") or "Printer",
                "host": printer_cfg.get("host"),
                "connected": self.printer.connected, "telemetry": tel.value, "error": self.printer.error,
                "phase": self.logic.phase.value, "gcode_state": obs.gcode_state if obs else None,
                "percent": obs.percent if obs else None, "remaining_min": obs.remaining_min if obs else None,
                "layer": obs.layer if obs else None, "total_layers": obs.total_layers if obs else None,
                "job_name": (obs.job_name if obs else None) or s.job_name,
                "material": obs.active_material if obs else None,
                "job_materials": s.job_materials, "print_active": s.job_active,
                "last_message_age_s": round(now - self.printer.last_message) if self.printer.last_message else None,
            },
            "plug": {
                "kind": plug_cfg["kind"], "name": plug_cfg.get("name") or "Filter fan",
                "host": plug_cfg.get("host"),
                "reachable": p.reachable, "relay_on": p.output, "power_w": p.power_w,
                "drawing_power": (p.power_w is not None and p.power_w >= threshold) if p.output else None,
                "error": p.error, "retrying": p.failures > 0,
                "next_retry_s": max(0, round(p.next_attempt - now)) if p.failures else None,
            },
            "control": {
                "mode": s.override_mode,
                "override_until": s.override_until,
                "override_remaining_s": max(0, round(s.override_until - now)) if s.override_until else None,
                "desired_on": self.demand.on, "reason": self.demand.reason, "source": self.demand.source,
            },
            "cooldown": {
                "active": s.cooldown_until is not None and now < s.cooldown_until,
                "until": s.cooldown_until, "remaining_s": max(0, round(s.cooldown_until - now)) if s.cooldown_until else None,
                "minutes": s.cooldown_minutes, "materials": s.cooldown_materials,
                "conservative": s.cooldown_conservative,
            },
            "filters": filters,
        }


def phase_is_active(phase: str) -> bool:
    return phase in {p.value for p in ACTIVE}
