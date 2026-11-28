"""Owns all station runtimes; applies configuration changes immediately."""

from __future__ import annotations

import asyncio
from typing import Any

from .adapters.bambu import BambuPrinter
from .adapters.shelly import ShellyPlug
from .adapters.simulated import SimulatedPlug, SimulatedPrinter
from .db import DB
from .logic import Settings
from .runtime import Clock, StationRuntime
from .security import SecretBox


class Manager:
    def __init__(self, db: DB, box: SecretBox, clock: Clock | None = None, demo_mode: bool = False):
        self.db = db
        self.box = box
        self.clock = clock or Clock()
        self.demo_mode = demo_mode
        self.settings = Settings.from_dict(db.get_settings())
        self.runtimes: dict[int, StationRuntime] = {}
        # Simulated devices outlive runtime restarts so a config edit doesn't reset the simulation.
        self.sim_printers: dict[int, SimulatedPrinter] = {}
        self.sim_plugs: dict[int, SimulatedPlug] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        for st in self.db.stations():
            await self._start(st)

    async def stop(self) -> None:
        async with self._lock:
            for rt in list(self.runtimes.values()):
                await rt.stop()
            self.runtimes.clear()

    def _printer(self, st: dict[str, Any]):  # noqa: ANN202
        p = st["printer"]
        if p["kind"] == "simulated":
            return self.sim_printers.setdefault(st["id"], SimulatedPrinter())
        return BambuPrinter(p["host"], p["serial"], self.box.decrypt(p.get("access_code")) or "")

    def _plug(self, st: dict[str, Any]):  # noqa: ANN202
        p = st["plug"]
        if p["kind"] == "simulated":
            return self.sim_plugs.setdefault(st["id"], SimulatedPlug())
        return ShellyPlug(p["host"], self.box.decrypt(p.get("password")))

    async def _start(self, st: dict[str, Any]) -> None:
        rt = StationRuntime(st, self.db, self.settings, self.clock, self._printer(st), self._plug(st))
        self.runtimes[st["id"]] = rt
        await rt.start()

    async def reload(self, sid: int, devices_changed: bool) -> None:
        """Apply an edited station. Device changes restart the runtime; persisted state is kept."""
        async with self._lock:
            st = self.db.station(sid)
            rt = self.runtimes.get(sid)
            if rt and st and not devices_changed:
                rt.station = st
                rt.logic.automation_enabled = st["automation_enabled"]
                rt.wake()
                return
            if rt:
                await rt.stop()
                del self.runtimes[sid]
            if st:
                await self._start(st)

    async def remove(self, sid: int) -> None:
        async with self._lock:
            rt = self.runtimes.pop(sid, None)
            if rt:
                await rt.stop()
            self.sim_printers.pop(sid, None)
            self.sim_plugs.pop(sid, None)

    def apply_settings(self, settings: Settings) -> None:
        self.settings = settings
        self.db.put_settings(settings.to_dict())
        for rt in self.runtimes.values():
            rt.logic.settings = settings
            rt.wake()

    def views(self) -> list[dict[str, Any]]:
        out = []
        for sid, rt in sorted(self.runtimes.items()):
            v = rt.view()
            if self.demo_mode:
                sim = {}
                if sid in self.sim_printers and rt.station["printer"]["kind"] == "simulated":
                    sim["printer"] = self.sim_printers[sid].view()
                if sid in self.sim_plugs and rt.station["plug"]["kind"] == "simulated":
                    sim["plug"] = self.sim_plugs[sid].view()
                v["simulation"] = sim
            out.append(v)
        return out
