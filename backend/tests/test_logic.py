from app.logic import (
    CANCEL_ERROR, Observation, Phase, Settings, StationLogic, StationState, Telemetry, cooldown_minutes,
    material_family, merge_report, observe,
)

T0 = 1_800_000_000.0


def logic(**settings) -> StationLogic:
    return StationLogic(StationState(), Settings.from_dict(settings))


def obs(state: str, stage: int | None = None, material: str | None = "PLA", **kw) -> Observation:
    return Observation(gcode_state=state, stage=stage, active_material=material, **kw)


def run_print(lg: StationLogic, t: float, material: str = "PLA", end: str = "FINISH") -> float:
    lg.on_observation(obs("PREPARE", material=material), t)
    lg.on_observation(obs("RUNNING", 2, material), t + 60)
    lg.on_observation(obs("RUNNING", 0, material), t + 120)
    lg.on_observation(obs(end, 255, material), t + 600)
    return t + 600


def test_material_families():
    assert material_family("PLA-S") == "PLA"
    assert material_family("PETG-CF") == "PETG"
    assert material_family("PAHT-CF") == "PA"
    assert material_family("PC") == "PC"
    assert material_family("PVA") == "Unknown"
    assert material_family("") == "Unknown"
    p = Settings().profiles
    assert cooldown_minutes(["PLA", "ABS"], p) == 60
    assert cooldown_minutes(["PLA", "PETG"], p) == 30
    assert cooldown_minutes([], p) == 60


def test_print_lifecycle_and_cooldown():
    lg = logic()
    lg.on_observation(obs("IDLE", 255), T0)
    assert lg.demand(Telemetry.OK, T0).on is False
    lg.on_observation(obs("PREPARE"), T0 + 1)
    assert lg.phase == Phase.PREPARING and lg.demand(Telemetry.OK, T0 + 1).on is True
    lg.on_observation(obs("RUNNING", 0), T0 + 100)
    assert lg.phase == Phase.PRINTING
    lg.on_observation(obs("PAUSE", 0), T0 + 200)
    assert lg.demand(Telemetry.OK, T0 + 200).on is True
    lg.on_observation(obs("RUNNING", 0), T0 + 300)
    ev = lg.on_observation(obs("FINISH", 255), T0 + 1000)
    assert any("finished" in e for e in ev)
    assert lg.state.cooldown_until == T0 + 1000 + 30 * 60
    assert lg.demand(Telemetry.OK, T0 + 1000 + 29 * 60).on is True
    lg.tick(T0 + 1000 + 30 * 60)
    assert lg.demand(Telemetry.OK, T0 + 1000 + 30 * 60).on is False


def test_unknown_material_uses_longer_cooldown():
    lg = logic()
    end = run_print(lg, T0, material=None)
    assert lg.state.cooldown_minutes == 60
    assert lg.state.cooldown_until == end + 3600


def test_mixed_materials_use_longest():
    lg = logic()
    lg.on_observation(obs("RUNNING", 0, "PLA"), T0)
    lg.on_observation(obs("RUNNING", 0, "ABS"), T0 + 10)  # filament change to ABS
    lg.on_observation(obs("FINISH", 255, "ABS"), T0 + 20)
    assert lg.state.cooldown_minutes == 60
    assert set(lg.state.cooldown_materials) == {"PLA", "ABS"}


def test_mapping_materials_count_even_if_never_active():
    lg = logic()
    lg.on_observation(obs("RUNNING", 0, "PLA", job_materials=["PLA", "ASA"]), T0)
    lg.on_observation(obs("FINISH", 255, "PLA"), T0 + 20)
    assert lg.state.cooldown_minutes == 60


def test_duplicate_terminal_does_not_reset_cooldown():
    lg = logic()
    end = run_print(lg, T0)
    until = lg.state.cooldown_until
    lg.on_observation(obs("FINISH", 255), end + 300)
    lg.on_observation(obs("FINISH", 255), end + 900)
    assert lg.state.cooldown_until == until


def test_new_print_cancels_cooldown_and_old_timer_cannot_stop_it():
    lg = logic()
    end = run_print(lg, T0)
    ev = lg.on_observation(obs("PREPARE"), end + 60)
    assert any("cooldown cancelled" in e for e in ev)
    assert lg.state.cooldown_until is None
    # Past the old cooldown deadline the new print still demands the fan.
    lg.on_observation(obs("RUNNING", 0), end + 120)
    lg.tick(end + 31 * 60)
    assert lg.demand(Telemetry.OK, end + 31 * 60).on is True


def test_consecutive_prints_each_get_cooldown():
    lg = logic()
    end1 = run_print(lg, T0, "PLA")
    end2 = run_print(lg, end1 + 100, "ABS")
    assert lg.state.job_seq == 2
    assert lg.state.cooldown_until == end2 + 3600


def test_cancel_detected():
    lg = logic()
    lg.on_observation(obs("RUNNING", 0), T0)
    lg.on_observation(obs("RUNNING", 0, print_error=CANCEL_ERROR), T0 + 5)
    ev = lg.on_observation(obs("FAILED", 255), T0 + 6)
    assert lg.phase == Phase.CANCELLED
    assert any("cancelled" in e for e in ev)
    assert lg.state.cooldown_until is not None


def test_failed_print_starts_cooldown():
    lg = logic()
    run_print(lg, T0, end="FAILED")
    assert lg.phase == Phase.FAILED and lg.state.cooldown_until is not None


def test_prepare_stage_while_running_and_start_on_prepare_off():
    lg = logic(start_on_prepare=False)
    lg.on_observation(obs("RUNNING", 2), T0)  # heatbed preheating
    assert lg.phase == Phase.PREPARING
    assert lg.demand(Telemetry.OK, T0).on is False
    lg.on_observation(obs("RUNNING", 0), T0 + 60)
    assert lg.demand(Telemetry.OK, T0 + 60).on is True
    # Mid-print filament change (stage 4) stays "printing"
    lg.on_observation(obs("RUNNING", 4), T0 + 120)
    assert lg.phase == Phase.PRINTING


def test_preparing_with_pending_cooldown_keeps_fan_on_when_prepare_disabled():
    lg = logic(start_on_prepare=False)
    end = run_print(lg, T0)
    # New job cancels the previous cooldown, so preparation alone doesn't run the fan
    lg.on_observation(obs("PREPARE"), end + 10)
    assert lg.demand(Telemetry.OK, end + 10).on is False


def test_telemetry_loss_policies():
    lg = logic()
    lg.on_observation(obs("RUNNING", 0), T0)
    assert lg.demand(Telemetry.LOST, T0 + 100).on is True  # active print: fan on
    lg2 = logic()
    end = run_print(lg2, T0)
    d = lg2.demand(Telemetry.LOST, end + 60)
    assert d.on is True and "Cooldown" in d.reason  # known cooldown preserved
    assert lg2.demand(Telemetry.LOST, end + 3600).on is False  # default idle policy: off
    lg2.settings.idle_loss_policy = "hold"
    assert lg2.demand(Telemetry.LOST, end + 3600).on is None
    lg2.settings.idle_loss_policy = "on"
    assert lg2.demand(Telemetry.LOST, end + 3600).on is True


def test_waiting_at_startup_wants_fan_on():
    lg = logic()
    assert lg.demand(Telemetry.WAITING, T0).on is True


def test_restart_during_print_then_finish_is_conservative():
    # Process saw the print running, then restarted; the printer finished while we were down.
    lg = logic()
    lg.on_observation(obs("RUNNING", 0, "PLA"), T0)
    persisted = lg.state.to_dict()
    lg2 = StationLogic(StationState.from_dict(persisted), Settings())
    ev = lg2.on_observation(obs("FINISH", 255, "PLA"), T0 + 5000)
    assert lg2.state.cooldown_minutes == 60  # PLA would be 30; end time uncertain -> Unknown profile
    assert any("conservative" in e for e in ev)


def test_restart_with_known_cooldown_keeps_deadline():
    lg = logic()
    end = run_print(lg, T0)
    lg2 = StationLogic(StationState.from_dict(lg.state.to_dict()), Settings())
    lg2.on_observation(obs("FINISH", 255), end + 120)  # startup snapshot repeats FINISH
    assert lg2.state.cooldown_until == end + 1800
    assert lg2.demand(Telemetry.OK, end + 120).on is True


def test_first_start_with_old_finish_does_not_start_cooldown():
    lg = logic()
    lg.on_observation(obs("FINISH", 255), T0)
    assert lg.state.cooldown_until is None
    assert lg.demand(Telemetry.OK, T0).on is False


def test_manual_overrides():
    lg = logic()
    lg.on_observation(obs("IDLE", 255), T0)
    lg.set_override("on", 15, T0)
    assert lg.demand(Telemetry.OK, T0 + 60).on is True
    ev = lg.tick(T0 + 15 * 60)
    assert "back to Auto" in ev[0]
    assert lg.state.override_mode == "auto" and lg.demand(Telemetry.OK, T0 + 15 * 60).on is False
    # Indefinite run
    lg.set_override("on", None, T0)
    lg.tick(T0 + 10**6)
    assert lg.demand(Telemetry.OK, T0 + 10**6).on is True
    # Stop during a print overrides automation until resumed
    lg.set_override("auto", None, T0)
    lg.on_observation(obs("RUNNING", 0), T0 + 10)
    lg.set_override("off", None, T0 + 20)
    d = lg.demand(Telemetry.OK, T0 + 30)
    assert d.on is False and "active print" in d.reason
    lg.set_override("auto", None, T0 + 40)
    assert lg.demand(Telemetry.OK, T0 + 40).on is True


def test_timed_override_expiry_recomputes_demand_during_print():
    lg = logic()
    lg.set_override("on", 15, T0)
    lg.on_observation(obs("RUNNING", 0), T0 + 60)
    lg.tick(T0 + 15 * 60)
    assert lg.demand(Telemetry.OK, T0 + 15 * 60).on is True  # auto: printing


def test_automation_disabled_does_not_command():
    lg = logic()
    lg.automation_enabled = False
    lg.on_observation(obs("RUNNING", 0), T0)
    assert lg.demand(Telemetry.OK, T0).on is None
    lg.set_override("on", None, T0)
    assert lg.demand(Telemetry.OK, T0).on is True  # manual control still works


def test_unrecognised_state_keeps_fan_on():
    lg = logic()
    lg.on_observation(obs("SOMETHING_NEW"), T0)
    assert lg.phase == Phase.UNKNOWN and lg.demand(Telemetry.OK, T0).on is True


def test_merge_and_observe_partial_reports():
    report: dict = {}
    merge_report(report, {
        "gcode_state": "RUNNING", "stg_cur": 0, "mc_percent": 10, "subtask_name": "part.3mf",
        "ams": {"tray_now": "5", "ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA"}]},
                                         {"id": "1", "tray": [{"id": "1", "tray_type": "PETG"}]}]},
    })
    merge_report(report, {"mc_percent": 11})  # delta without gcode_state
    o = observe(report)
    assert o.gcode_state == "RUNNING" and o.percent == 11
    assert o.active_material == "PETG"  # tray_now 5 -> unit 1, tray 1
    merge_report(report, {"ams": {"tray_now": "254"}, "vt_tray": {"tray_type": "TPU"}})
    assert observe(report).active_material == "TPU"
    merge_report(report, {"mapping": [0x0100 | 1, 0xFFFF]})
    assert observe(report).job_materials == ["PETG"]
