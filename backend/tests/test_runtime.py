import asyncio

import pytest

from app.adapters.simulated import SimulatedPlug, SimulatedPrinter
from app.db import DB
from app.logic import Settings
from app.runtime import STARTUP_GRACE_S, StationRuntime

T0 = 1_800_000_000.0


class FakeClock:
    def __init__(self, t: float = T0):
        self.t = t

    def time(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


class FlakyPlug(SimulatedPlug):
    def __init__(self):
        super().__init__()
        self.set_calls = 0
        self.fail_sets = 0

    async def set(self, on: bool) -> None:
        self.set_calls += 1
        if self.fail_sets > 0:
            self.fail_sets -= 1
            raise ConnectionError("timeout")
        await super().set(on)


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "t.db")
    d.insert_station("Test", {"kind": "simulated"}, {"kind": "simulated"}, "simulated:x", T0)
    yield d
    d.close()


def make(db, clock, printer=None, plug=None, settings=None):
    st = db.station(1)
    return StationRuntime(st, db, settings or Settings(), clock, printer or SimulatedPrinter(), plug or FlakyPlug())


def run(coro):
    return asyncio.run(coro)


async def started(rt):
    rt._loop = asyncio.get_running_loop()
    rt.printer_adapter.start(rt._on_report, rt._on_connection)


def test_print_cycle_switches_relay_and_counts_runtime(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        await rt._step()
        assert plug.output is False  # idle snapshot arrived immediately: off
        printer.action("prepare")
        await rt._step()
        assert plug.output is True
        printer.action("print")
        for _ in range(10):
            clock.advance(1)
            await rt._step()
        printer.action("finish")
        clock.advance(1)
        await rt._step()
        assert plug.output is True and rt.logic.state.cooldown_until is not None
        clock.advance(30 * 60)
        await rt._step()
        assert plug.output is False
        rt._flush_runtime(force=True)
        assert db.filters(1)[0]["runtime_s"] > 0
        # No redundant commands: the relay was switched exactly twice
        assert plug.set_calls == 2
    run(go())


def test_retry_with_backoff_then_recover(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        await rt._step()
        plug.fail_sets = 3
        printer.action("print")
        await rt._step()  # attempt 1 fails
        assert plug.set_calls == 1 and rt.plug.failures == 1
        await rt._step()  # within backoff: no new attempt
        assert plug.set_calls == 1
        clock.advance(2.1)
        await rt._step()  # attempt 2 fails
        clock.advance(4.1)
        await rt._step()  # attempt 3 fails
        assert rt.plug.failures == 3 and rt.view()["plug"]["retrying"]
        clock.advance(8.1)
        await rt._step()  # attempt 4 succeeds
        assert plug.output is True and rt.plug.failures == 0
    run(go())


def test_unreachable_plug_reported(db):
    async def go():
        clock = FakeClock()
        plug = FlakyPlug()
        plug.reachable = False
        rt = make(db, clock, plug=plug)
        await started(rt)
        await rt._step()
        v = rt.view()["plug"]
        assert v["reachable"] is False and "unreachable" in v["error"]
    run(go())


def test_stale_telemetry_during_print_keeps_fan_on(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        printer.action("print")
        await rt._step()
        assert plug.output is True
        printer.connected = False  # stops sending without a disconnect callback
        clock.advance(120)
        await rt._step()
        assert rt.view()["printer"]["telemetry"] == "lost"
        assert plug.output is True
    run(go())


def test_printer_disconnect_when_idle_turns_off(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        plug.output = True
        await rt._step()
        assert plug.output is False  # idle
        printer.action("disconnect")
        await rt._step()
        assert rt.telemetry(clock.time()).value == "lost" and plug.output is False
    run(go())


def test_startup_waits_then_fan_on_without_printer(db):
    async def go():
        clock = FakeClock()
        printer = SimulatedPrinter()
        printer.online = False  # printer never answers
        plug = FlakyPlug()
        rt = make(db, clock, printer, plug, Settings(stale_timeout_s=60))
        await started(rt)
        await rt._step()
        assert plug.output is False  # within startup grace
        clock.advance(STARTUP_GRACE_S + 1)
        await rt._step()
        assert plug.output is True  # still unknown: default on
        clock.advance(60)
        await rt._step()
        assert plug.output is False  # timed out with no history: idle-loss policy (off)
    run(go())


def test_restart_recovers_cooldown(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        printer.action("print")
        await rt._step()
        printer.action("finish")
        await rt._step()
        until = rt.logic.state.cooldown_until
        await rt.stop()
        # New process 10 minutes later; printer still reports FINISH
        clock.advance(600)
        rt2 = make(db, clock, printer, plug)
        await started(rt2)
        await rt2._step()
        assert rt2.logic.state.cooldown_until == until
        assert plug.output is True
        assert rt2.view()["cooldown"]["remaining_s"] == 20 * 60
    run(go())


def test_restart_during_print_with_finish_while_down(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        printer.action("print")
        await rt._step()
        await rt.stop()
        printer.action("finish")
        clock.advance(3600)
        rt2 = make(db, clock, printer, plug)
        await started(rt2)
        await rt2._step()
        assert rt2.logic.state.cooldown_minutes == 60  # conservative
        assert plug.output is True
    run(go())


def test_manual_relay_change_detected(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        await rt._step()
        plug.output = True  # someone pressed the plug's button
        clock.advance(6)
        await rt._step()
        assert any("outside the controller" in e["message"] for e in db.events(10))
        assert plug.output is False  # automation reasserts idle demand
    run(go())


def test_power_draw_indication(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        printer.action("print")
        await rt._step()
        assert rt.view()["plug"]["drawing_power"] is True
        plug.fan_connected = False
        clock.advance(6)
        await rt._step()
        assert rt.view()["plug"]["drawing_power"] is False
    run(go())


def test_own_command_not_reported_as_outside_change(db):
    async def go():
        clock = FakeClock()
        printer, plug = SimulatedPrinter(), FlakyPlug()
        rt = make(db, clock, printer, plug)
        await started(rt)
        await rt._step()
        printer.action("print")
        await rt._step()
        assert plug.output is True
        assert not any("outside the controller" in e["message"] for e in db.events(20))
    run(go())
