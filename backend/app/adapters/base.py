"""Adapter interfaces. Printer adapters push reports; plug adapters are polled and commanded."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol


@dataclass
class PlugStatus:
    output: bool
    power_w: float | None = None
    voltage: float | None = None
    temperature_c: float | None = None
    source: str | None = None


class PlugAdapter(Protocol):
    kind: str

    async def status(self) -> PlugStatus: ...
    async def set(self, on: bool) -> None: ...
    async def close(self) -> None: ...


# Called from any thread; the runtime marshals onto its event loop.
ReportSink = Callable[[dict[str, Any]], None]  # receives a (partial) `print` object
ConnectionSink = Callable[[bool, str | None], None]  # (connected, error message)


class PrinterAdapter(Protocol):
    kind: str

    def start(self, on_report: ReportSink, on_connection: ConnectionSink) -> None: ...
    def stop(self) -> None: ...
    def request_snapshot(self) -> None: ...
