"""Automation logic: printer state interpretation, job tracking, cooldown and fan demand.

Everything here is pure (no I/O, no wall clock). Callers pass `now` (epoch seconds) in,
so tests can drive it with a fake clock. Persistent state lives in `StationState`, which
the runtime serialises to SQLite after every change.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

# Stage ids (stg_cur) that mean the printer is still getting ready (heating, levelling,
# homing, ...). Source: ha-bambulab const.py CURRENT_STAGE_IDS. 0 = printing, 255/-1 = idle.
PREP_STAGES = {1, 2, 3, 4, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 18, 19, 29, 51, 54}
CANCEL_ERROR = 50348044  # print_error sent when the user cancels (0x0300400C)

DEFAULT_PROFILES: dict[str, int] = {
    "PLA": 30, "PETG": 30, "TPU": 30,
    "ABS": 60, "ASA": 60, "PA": 60, "PC": 60,
    "Unknown": 60,
}

# Prefix -> profile family. Checked longest prefix first, so "PETG" wins over "PET", "PA6" maps to PA.
_FAMILIES = [
    ("PLA", "PLA"), ("PETG", "PETG"), ("PET", "PETG"), ("TPU", "TPU"), ("ABS", "ABS"),
    ("ASA", "ASA"), ("PAHT", "PA"), ("PPA", "PA"), ("PA", "PA"), ("PC", "PC"),
]


def material_family(tray_type: str | None) -> str:
    t = (tray_type or "").strip().upper()
    if not t:
        return "Unknown"
    for prefix, family in _FAMILIES:
        if t.startswith(prefix):
            return family
    return "Unknown"


def cooldown_minutes(materials: list[str] | set[str], profiles: dict[str, int]) -> int:
    """Longest cooldown among the materials used; Unknown when nothing is known."""
    fams = {material_family(m) for m in materials} or {"Unknown"}
    return max(profiles.get(f, profiles.get("Unknown", 60)) for f in fams)


class Phase(StrEnum):
    UNKNOWN = "unknown"
    IDLE = "idle"
    PREPARING = "preparing"
    PRINTING = "printing"
    PAUSED = "paused"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE = {Phase.PREPARING, Phase.PRINTING, Phase.PAUSED}
TERMINAL = {Phase.FINISHED, Phase.FAILED, Phase.CANCELLED}


def merge_report(state: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    """Merge a partial `print` payload into the accumulated state (deltas omit unchanged keys)."""
    for k, v in delta.items():
        if isinstance(v, dict) and isinstance(state.get(k), dict):
            merge_report(state[k], v)
        else:
            state[k] = v
    return state


@dataclass
class Observation:
    """What the logic needs from a merged printer report."""

    gcode_state: str | None
    stage: int | None = None
    print_error: int = 0
    percent: int | None = None
    remaining_min: int | None = None
    layer: int | None = None
    total_layers: int | None = None
    job_name: str | None = None
    active_material: str | None = None
    job_materials: list[str] = field(default_factory=list)  # from `mapping`, when present


def _tray_type(report: dict[str, Any], unit: int, tray: int) -> str | None:
    for u in (report.get("ams") or {}).get("ams") or []:
        if str(u.get("id")) == str(unit):
            for t in u.get("tray") or []:
                if str(t.get("id")) == str(tray):
                    return t.get("tray_type") or None
    return None


def _external_type(report: dict[str, Any]) -> str | None:
    return (report.get("vt_tray") or {}).get("tray_type") or None


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def observe(report: dict[str, Any]) -> Observation:
    """Extract an Observation from the merged `print` object of a Bambu report."""
    obs = Observation(
        gcode_state=(report.get("gcode_state") or None),
        stage=_int(report.get("stg_cur")),
        print_error=_int(report.get("print_error")) or 0,
        percent=_int(report.get("mc_percent")),
        remaining_min=_int(report.get("mc_remaining_time")),
        layer=_int(report.get("layer_num")),
        total_layers=_int(report.get("total_layer_num")),
        job_name=report.get("subtask_name") or None,
    )
    # Filament currently feeding: tray_now 0-15 = AMS unit n>>2 tray n&3, 254 = external spool,
    # 255 = none. P1 without AMS can report 255 while printing from the external spool.
    tray_now = _int((report.get("ams") or {}).get("tray_now"))
    if tray_now is not None and 0 <= tray_now < 128:
        obs.active_material = _tray_type(report, tray_now >> 2, tray_now & 3)
    elif tray_now == 254 or (tray_now == 255 and not (report.get("ams") or {}).get("ams")):
        obs.active_material = _external_type(report)
    # Newer firmware reports `mapping`: one entry per slicer filament, unit<<8|tray, 0xFFFF unused.
    mats = []
    for m in report.get("mapping") or []:
        m = _int(m)
        if m is None or m == 0xFFFF:
            continue
        unit, tray = m >> 8, m & 0xFF
        t = _external_type(report) if unit in (254, 255) else _tray_type(report, unit, tray)
        if t:
            mats.append(t)
    obs.job_materials = mats
    return obs


@dataclass
class Settings:
    profiles: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_PROFILES))
    start_on_prepare: bool = True
    stale_timeout_s: int = 60
    idle_loss_policy: str = "off"  # what to do when telemetry is lost while idle: off | on | hold
    power_on_threshold_w: float = 1.0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Settings:
        s = cls()
        for k, v in d.items():
            if hasattr(s, k):
                setattr(s, k, v)
        merged = dict(DEFAULT_PROFILES)
        merged.update({k: int(v) for k, v in (s.profiles or {}).items()})
        s.profiles = merged
        return s

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StationState:
    """Persisted per-station automation state."""

    override_mode: str = "auto"  # auto | on | off
    override_until: float | None = None  # None with mode on/off = until cancelled
    cooldown_until: float | None = None
    cooldown_minutes: int | None = None
    cooldown_materials: list[str] = field(default_factory=list)
    cooldown_conservative: bool = False
    job_seq: int = 0
    job_active: bool = False
    job_reached_printing: bool = False
    job_cancelled: bool = False
    job_name: str | None = None
    job_materials: list[str] = field(default_factory=list)
    last_phase: str = Phase.UNKNOWN.value

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> StationState:
        s = cls()
        for k, v in (d or {}).items():
            if hasattr(s, k):
                setattr(s, k, v)
        return s

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Telemetry(StrEnum):
    WAITING = "waiting"  # just started, no trustworthy snapshot yet
    OK = "ok"
    LOST = "lost"  # disconnected or stale


@dataclass
class Demand:
    on: bool | None  # None = automation does not want to command the plug
    reason: str
    source: str  # manual | auto | disabled


class StationLogic:
    """Job tracking, cooldown and fan demand for one printer/plug pair."""

    def __init__(self, state: StationState, settings: Settings, automation_enabled: bool = True):
        self.state = state
        self.settings = settings
        self.automation_enabled = automation_enabled
        self.phase = Phase.UNKNOWN
        self.obs: Observation | None = None
        # True once we have seen this job active in this process. When False, a terminal
        # state found after startup means the transition happened while we were down.
        self._seen_active_live = False

    # ---- printer input -------------------------------------------------------------

    def classify(self, obs: Observation) -> Phase:
        g = (obs.gcode_state or "").upper()
        if g in ("PREPARE", "SLICING"):
            return Phase.PREPARING
        if g == "RUNNING":
            # A job that has already printed stays "printing" through mid-print stages
            # such as filament changes.
            if obs.stage in PREP_STAGES and not self.state.job_reached_printing and not (obs.layer or 0) > 0:
                return Phase.PREPARING
            return Phase.PRINTING
        if g == "PAUSE":
            return Phase.PAUSED
        if g == "FINISH":
            return Phase.FINISHED
        if g == "FAILED":
            cancelled = obs.print_error == CANCEL_ERROR or (self.state.job_active and self.state.job_cancelled)
            return Phase.CANCELLED if cancelled else Phase.FAILED
        if g in ("IDLE", "INIT"):
            return Phase.IDLE
        # Unrecognised or missing state: treat as unknown (demand logic keeps the fan on).
        return Phase.UNKNOWN

    def on_observation(self, obs: Observation, now: float) -> list[str]:
        """Feed a merged snapshot. Returns human-readable events."""
        events: list[str] = []
        s = self.state
        self.obs = obs
        if obs.print_error == CANCEL_ERROR and s.job_active:
            s.job_cancelled = True
        phase = self.classify(obs)
        self.phase = phase
        if phase in ACTIVE:
            new_job = not s.job_active or (
                obs.job_name and s.job_name and obs.job_name != s.job_name and not self._seen_active_live
            )
            if new_job:
                s.job_seq += 1
                s.job_active = True
                s.job_reached_printing = False
                s.job_cancelled = False
                s.job_materials = []
                s.job_name = obs.job_name
                if s.cooldown_until is not None:
                    events.append("New print started; pending cooldown cancelled")
                    s.cooldown_until = None
                    s.cooldown_minutes = None
                    s.cooldown_materials = []
                events.append(f"Print started{': ' + obs.job_name if obs.job_name else ''}")
            self._seen_active_live = True
            if obs.job_name:
                s.job_name = obs.job_name
            if phase in (Phase.PRINTING, Phase.PAUSED):
                s.job_reached_printing = True
            for m in [obs.active_material, *obs.job_materials]:
                if m and m not in s.job_materials:
                    s.job_materials.append(m)
            if phase.value != s.last_phase and s.last_phase in {p.value for p in ACTIVE}:
                events.append({Phase.PREPARING: "Printer preparing", Phase.PRINTING: "Printing",
                               Phase.PAUSED: "Print paused"}[phase])
        elif phase in TERMINAL or phase == Phase.IDLE:
            if s.job_active:
                # Job ended. If we did not watch it end live (restart/outage), the end time is
                # unknown, so use the longer of the material and Unknown profiles from now.
                ambiguous = not self._seen_active_live or phase == Phase.IDLE
                self._start_cooldown(now, conservative=ambiguous)
                label = {Phase.FINISHED: "Print finished", Phase.FAILED: "Print failed",
                         Phase.CANCELLED: "Print cancelled", Phase.IDLE: "Printer went idle during a print"}[phase]
                events.append(f"{label}; cooldown {s.cooldown_minutes} min"
                              + (" (conservative: end time uncertain)" if ambiguous else ""))
                s.job_active = False
                self._seen_active_live = False
            # A repeated FINISH/FAILED for a job that already ended does nothing.
        s.last_phase = phase.value
        return events

    def _start_cooldown(self, now: float, conservative: bool) -> None:
        s = self.state
        minutes = cooldown_minutes(s.job_materials, self.settings.profiles)
        if conservative:
            minutes = max(minutes, self.settings.profiles.get("Unknown", 60))
        s.cooldown_minutes = minutes
        s.cooldown_materials = list(s.job_materials)
        s.cooldown_conservative = conservative
        s.cooldown_until = now + minutes * 60

    # ---- user input ----------------------------------------------------------------

    def set_override(self, mode: str, minutes: int | None, now: float) -> str:
        s = self.state
        if mode == "auto":
            s.override_mode, s.override_until = "auto", None
            return "Automatic mode resumed"
        if mode not in ("on", "off"):
            raise ValueError("mode must be auto, on or off")
        s.override_mode = mode
        s.override_until = now + minutes * 60 if minutes else None
        if mode == "on":
            return f"Manual run: {minutes} min" if minutes else "Manual run: until stopped"
        return "Manual stop: automation overridden until resumed"

    # ---- periodic ------------------------------------------------------------------

    def tick(self, now: float) -> list[str]:
        """Expire timers. Returns events."""
        events = []
        s = self.state
        if s.override_mode != "auto" and s.override_until is not None and now >= s.override_until:
            s.override_mode, s.override_until = "auto", None
            events.append("Timed manual run ended; back to Auto")
        if s.cooldown_until is not None and now >= s.cooldown_until:
            s.cooldown_until = None
            events.append("Cooldown finished")
        return events

    def print_active(self) -> bool:
        return self.state.job_active

    def demand(self, telemetry: Telemetry, now: float) -> Demand:
        s = self.state
        if s.override_mode != "auto" and (s.override_until is None or now < s.override_until):
            if s.override_mode == "on":
                return Demand(True, "Manual run", "manual")
            return Demand(False, "Manual stop" + (" during an active print" if s.job_active else ""), "manual")
        if not self.automation_enabled:
            return Demand(None, "Automation disabled", "disabled")
        cooling = s.cooldown_until is not None and now < s.cooldown_until
        if telemetry == Telemetry.WAITING:
            return Demand(True, "Waiting for printer status", "auto")
        if telemetry == Telemetry.LOST:
            if s.job_active:
                return Demand(True, "Printer telemetry lost during a print", "auto")
            if cooling:
                return Demand(True, "Cooldown (printer offline)", "auto")
            policy = self.settings.idle_loss_policy
            if policy == "on":
                return Demand(True, "Printer offline (policy: fan on)", "auto")
            if policy == "hold":
                return Demand(None, "Printer offline (policy: leave as is)", "auto")
            return Demand(False, "Printer offline", "auto")
        p = self.phase
        if p == Phase.UNKNOWN:
            return Demand(True, "Printer state not recognised", "auto")
        if p in (Phase.PRINTING, Phase.PAUSED):
            return Demand(True, "Printing" if p == Phase.PRINTING else "Print paused", "auto")
        if p == Phase.PREPARING and self.settings.start_on_prepare:
            return Demand(True, "Printer preparing", "auto")
        if cooling:
            return Demand(True, "Cooldown", "auto")
        if p == Phase.PREPARING:
            return Demand(False, "Preparing (fan starts when printing begins)", "auto")
        return Demand(False, "Idle", "auto")
