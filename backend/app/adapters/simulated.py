"""Simulated printer and plug for demo mode and tests.

The simulated printer emits Bambu-shaped partial reports, so the same parsing and state logic
runs as with a real printer.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

from .base import ConnectionSink, PlugStatus, ReportSink

SIM_MATERIALS = ["PLA", "PETG", "TPU", "ABS", "ASA", "PA", "PC", "PVA"]


class SimulatedPrinter:
    kind = "simulated"

    def __init__(self) -> None:
        self.connected = False
        self.online = True
        self.gcode_state = "IDLE"
        self.stage = 255
        self.percent = 0
        self.layer = 0
        self.material = "PLA"
        self.print_error = 0
        self.job = None
        self._on_report: ReportSink | None = None
        self._on_connection: ConnectionSink | None = None

    def start(self, on_report: ReportSink, on_connection: ConnectionSink) -> None:
        self._on_report, self._on_connection = on_report, on_connection
        if self.online:
            self._connect()

    def stop(self) -> None:
        self._on_report = self._on_connection = None

    def request_snapshot(self) -> None:
        self._emit(self._full())

    def _connect(self) -> None:
        self.connected = True
        if self._on_connection:
            self._on_connection(True, None)
        self.request_snapshot()

    def _full(self) -> dict[str, Any]:
        return {
            "command": "push_status", "gcode_state": self.gcode_state, "stg_cur": self.stage,
            "mc_percent": self.percent, "mc_remaining_time": max(0, (100 - self.percent)) if self.job else 0,
            "layer_num": self.layer, "total_layer_num": 200 if self.job else 0, "print_error": self.print_error,
            "subtask_name": self.job or "", "print_type": "local" if self.job else "idle",
            "ams": {"tray_now": "0" if self.job else "255",
                    "ams": [{"id": "0", "tray": [{"id": "0", "tray_type": self.material}]}]},
            "vt_tray": {"tray_type": ""},
        }

    def _emit(self, delta: dict[str, Any]) -> None:
        if self.connected and self._on_report:
            self._on_report(dict(delta))

    def advance(self) -> None:
        """Called periodically by the runtime: progress and keep-alive deltas."""
        if not self.connected:
            return
        if self.gcode_state == "RUNNING" and self.stage == 0 and self.percent < 99:
            self.percent += 1
            self.layer = self.percent * 2
            self._emit({"mc_percent": self.percent, "layer_num": self.layer,
                        "mc_remaining_time": 100 - self.percent})
        else:
            self._emit({"wifi_signal": f"-{random.randint(40, 50)}dBm"})

    def action(self, action: str, material: str | None = None) -> None:
        if material:
            self.material = material
        if action == "idle":
            self.gcode_state, self.stage, self.job, self.percent, self.layer = "IDLE", 255, None, 0, 0
        elif action == "prepare":
            self.job = f"sim-{self.material.lower()}-part.3mf"
            self.gcode_state, self.stage, self.percent, self.layer, self.print_error = "RUNNING", 2, 0, 0, 0
        elif action == "print":
            if not self.job:
                self.job = f"sim-{self.material.lower()}-part.3mf"
            self.gcode_state, self.stage = "RUNNING", 0
        elif action == "pause":
            self.gcode_state = "PAUSE"
        elif action == "finish":
            self.gcode_state, self.stage, self.percent = "FINISH", 255, 100
        elif action == "fail":
            self.gcode_state, self.stage = "FAILED", 255
        elif action == "cancel":
            self.print_error = 50348044
            self._emit({"print_error": self.print_error})
            self.gcode_state, self.stage = "FAILED", 255
        elif action == "disconnect":
            self.online = self.connected = False
            if self._on_connection:
                self._on_connection(False, "Simulated printer disconnected")
            return
        elif action == "connect":
            self.online = True
            self._connect()
            return
        else:
            raise ValueError(f"unknown printer action {action}")
        self.request_snapshot()

    def view(self) -> dict[str, Any]:
        return {"online": self.online, "gcode_state": self.gcode_state, "material": self.material}


class SimulatedPlug:
    kind = "simulated"

    def __init__(self, fan_watts: float = 3.8) -> None:
        self.output = False
        self.reachable = True
        self.fan_connected = True
        self.fan_watts = fan_watts

    async def status(self) -> PlugStatus:
        await asyncio.sleep(0)
        if not self.reachable:
            raise ConnectionError("Simulated plug unreachable")
        p = round(self.fan_watts + random.uniform(-0.2, 0.2), 1) if self.output and self.fan_connected else 0.0
        return PlugStatus(output=self.output, power_w=p, voltage=120.0, temperature_c=38.0, source="sim")

    async def set(self, on: bool) -> None:
        await asyncio.sleep(0)
        if not self.reachable:
            raise ConnectionError("Simulated plug unreachable")
        self.output = on

    async def close(self) -> None:
        pass

    def action(self, action: str) -> None:
        if action == "unreachable":
            self.reachable = False
        elif action == "reachable":
            self.reachable = True
        elif action == "unplug_fan":
            self.fan_connected = False
        elif action == "plug_fan":
            self.fan_connected = True
        else:
            raise ValueError(f"unknown plug action {action}")

    def view(self) -> dict[str, Any]:
        return {"reachable": self.reachable, "fan_connected": self.fan_connected}
