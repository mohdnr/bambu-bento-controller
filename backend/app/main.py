"""HTTP API and static UI."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import discovery
from .adapters import bambu, shelly
from .config import Config, load_config
from .db import DB
from .logic import DEFAULT_PROFILES, Settings
from .manager import Manager
from .runtime import Clock
from .security import AddressPolicy, SecretBox, hash_password, new_session_token, token_hash, verify_password

log = logging.getLogger("app")
COOKIE = "filtration_session"
SESSION_DAYS = 30
SERIAL_RE = re.compile(r"^[A-Z0-9]{8,20}$")
CODE_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")


# ---------------------------------------------------------------- request models

class PasswordBody(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class PrinterIn(BaseModel):
    kind: Literal["bambu", "simulated"] = "bambu"
    name: str = Field(default="Printer", max_length=60)
    host: str | None = None
    serial: str | None = None
    access_code: str | None = None  # blank on edit = keep stored value


class PlugIn(BaseModel):
    kind: Literal["shelly", "simulated"] = "shelly"
    name: str = Field(default="Filter fan", max_length=60)
    host: str | None = None
    password: str | None = None  # blank on edit = keep stored value
    clear_password: bool = False


class StationIn(BaseModel):
    name: str = Field(default="", max_length=60)
    printer: PrinterIn
    plug: PlugIn
    automation_enabled: bool = True


class PrinterTest(PrinterIn):
    station_id: int | None = None


class PlugTest(PlugIn):
    station_id: int | None = None


class ControlIn(BaseModel):
    mode: Literal["auto", "on", "off"]
    minutes: int | None = Field(default=None, ge=1, le=24 * 60)
    confirm: bool = False


class SettingsIn(BaseModel):
    profiles: dict[str, int]
    start_on_prepare: bool
    stale_timeout_s: int = Field(ge=15, le=900)
    idle_loss_policy: Literal["off", "on", "hold"]
    power_on_threshold_w: float = Field(ge=0, le=100)


class FilterIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    threshold_h: float | None = Field(default=None, gt=0, le=100000)


class SimIn(BaseModel):
    target: Literal["printer", "plug"]
    action: str = Field(max_length=20)
    material: str | None = Field(default=None, max_length=10)


class ScanIn(BaseModel):
    network: str = Field(max_length=32)


# ---------------------------------------------------------------- app factory

def create_app(config: Config | None = None, clock: Clock | None = None) -> FastAPI:
    cfg = config or load_config()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("paho").setLevel(logging.WARNING)
    clk = clock or Clock()
    policy = AddressPolicy(cfg.allowed_networks)
    login_failures: dict[str, tuple[int, float]] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        db = DB(cfg.data_dir / "filtration.db")
        box = SecretBox(cfg.data_dir, cfg.secret_key)
        mgr = Manager(db, box, clk, cfg.demo_mode)
        app.state.db, app.state.box, app.state.mgr = db, box, mgr
        await mgr.start()
        log.info("started (demo mode: %s, data: %s)", cfg.demo_mode, cfg.data_dir)
        yield
        await mgr.stop()
        db.close()

    app = FastAPI(title="Bambu Filtration Controller", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)

    # Writes need a custom header. Browsers can't send it cross-site without CORS approval (which we
    # never give), so together with SameSite=Strict cookies this blocks CSRF.
    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):  # noqa: ANN001, ANN202
        if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("x-requested-with") != "filtration":
                return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
        return await call_next(request)

    def db_(request: Request) -> DB:
        return request.app.state.db

    def mgr_(request: Request) -> Manager:
        return request.app.state.mgr

    def authed(request: Request) -> None:
        tok = request.cookies.get(COOKIE)
        if not tok or not request.app.state.db.session_valid(token_hash(tok), clk.time()):
            raise HTTPException(401, "Not signed in")

    def set_session(resp: Response, db: DB) -> None:
        token, h = new_session_token()
        now = clk.time()
        db.add_session(h, now, now + SESSION_DAYS * 86400)
        resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=cfg.cookie_secure, path="/")

    # ------------------------------------------------------------ public

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        mgr: Manager = request.app.state.mgr
        return {"status": "ok", "stations": len(mgr.runtimes)}

    @app.get("/api/auth/status")
    async def auth_status(request: Request, db: DB = Depends(db_)) -> dict[str, Any]:
        tok = request.cookies.get(COOKIE)
        return {
            "setup_required": db.admin_hash() is None,
            "authenticated": bool(tok and db.session_valid(token_hash(tok), clk.time())),
            "demo_mode": cfg.demo_mode,
        }

    @app.post("/api/auth/setup")
    async def auth_setup(body: PasswordBody, response: Response, db: DB = Depends(db_)) -> dict[str, bool]:
        if len(body.password) < 8:
            raise HTTPException(400, "Use at least 8 characters")
        h = await asyncio.to_thread(hash_password, body.password)
        if not db.create_admin(h, clk.time()):
            raise HTTPException(409, "An admin password is already set")
        set_session(response, db)
        return {"ok": True}

    @app.post("/api/auth/login")
    async def auth_login(body: PasswordBody, request: Request, response: Response,
                         db: DB = Depends(db_)) -> dict[str, bool]:
        ip = request.client.host if request.client else "?"
        fails, until = login_failures.get(ip, (0, 0.0))
        if time.monotonic() < until:
            raise HTTPException(429, f"Too many attempts; try again in {int(until - time.monotonic()) + 1} s")
        stored = db.admin_hash()
        ok = bool(stored) and await asyncio.to_thread(verify_password, body.password, stored)
        if not ok:
            fails += 1
            login_failures[ip] = (fails, time.monotonic() + (min(300, 2 ** (fails - 4)) if fails >= 5 else 0))
            raise HTTPException(401, "Wrong password")
        login_failures.pop(ip, None)
        set_session(response, db)
        return {"ok": True}

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request, response: Response, db: DB = Depends(db_)) -> dict[str, bool]:
        tok = request.cookies.get(COOKIE)
        if tok:
            db.delete_session(token_hash(tok))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    # ------------------------------------------------------------ state

    def station_config_view(st: dict[str, Any]) -> dict[str, Any]:
        p, g = st["printer"], st["plug"]
        return {
            "id": st["id"], "name": st["name"], "automation_enabled": st["automation_enabled"],
            "printer": {"kind": p["kind"], "name": p.get("name"), "host": p.get("host"), "serial": p.get("serial"),
                        "has_access_code": bool(p.get("access_code"))},
            "plug": {"kind": g["kind"], "name": g.get("name"), "host": g.get("host"),
                     "has_password": bool(g.get("password"))},
        }

    @app.get("/api/state", dependencies=[Depends(authed)])
    async def state(db: DB = Depends(db_), mgr: Manager = Depends(mgr_)) -> dict[str, Any]:
        names = {s["id"]: s["name"] for s in db.stations()}
        events = [{"ts": e["ts"], "message": e["message"], "station": names.get(e["station_id"])}
                  for e in db.events(12)]
        return {"stations": mgr.views(), "events": events, "settings": mgr.settings.to_dict(),
                "demo_mode": cfg.demo_mode, "now": clk.time()}

    @app.get("/api/events", dependencies=[Depends(authed)])
    async def events(limit: int = 50, db: DB = Depends(db_)) -> list[dict[str, Any]]:
        return db.events(max(1, min(limit, 500)))

    @app.get("/api/stations", dependencies=[Depends(authed)])
    async def list_stations(db: DB = Depends(db_)) -> list[dict[str, Any]]:
        return [station_config_view(s) for s in db.stations()]

    # ------------------------------------------------------------ station config

    def build_station(body: StationIn, request: Request, existing: dict[str, Any] | None) -> tuple[dict, dict, str]:
        box: SecretBox = request.app.state.box
        if not cfg.demo_mode and (body.printer.kind == "simulated" or body.plug.kind == "simulated"):
            raise HTTPException(400, "Simulated devices are only available in demo mode")
        old_p = (existing or {}).get("printer", {})
        old_g = (existing or {}).get("plug", {})
        pin = body.printer
        if pin.kind == "bambu":
            try:
                host = policy.check(pin.host or "")
            except ValueError as e:
                raise HTTPException(400, f"Printer: {e}") from None
            serial = (pin.serial or "").strip().upper()
            if not SERIAL_RE.match(serial):
                raise HTTPException(400, "Printer: serial number should be 8-20 letters and digits")
            if pin.access_code:
                if not CODE_RE.match(pin.access_code.strip()):
                    raise HTTPException(400, "Printer: access code should be letters and digits")
                code_enc = box.encrypt(pin.access_code.strip())
            elif old_p.get("kind") == "bambu" and old_p.get("access_code"):
                code_enc = old_p["access_code"]
            else:
                raise HTTPException(400, "Printer: access code is required")
            printer = {"kind": "bambu", "name": pin.name.strip() or "Printer", "host": host, "serial": serial,
                       "access_code": code_enc}
        else:
            printer = {"kind": "simulated", "name": pin.name.strip() or "Simulated printer"}

        gin = body.plug
        if gin.kind == "shelly":
            try:
                host = policy.check(gin.host or "")
            except ValueError as e:
                raise HTTPException(400, f"Plug: {e}") from None
            if gin.password:
                pw = box.encrypt(gin.password)
            elif gin.clear_password:
                pw = None
            else:
                pw = old_g.get("password") if old_g.get("kind") == "shelly" else None
            plug = {"kind": "shelly", "name": gin.name.strip() or "Filter fan", "host": host, "password": pw}
            plug_key = f"shelly:{host}"
        else:
            plug = {"kind": "simulated", "name": gin.name.strip() or "Simulated plug"}
            old_key = (existing or {}).get("plug_key", "")
            plug_key = old_key if old_key.startswith("simulated:") else f"simulated:{uuid.uuid4().hex}"
        return printer, plug, plug_key

    @app.post("/api/stations", dependencies=[Depends(authed)])
    async def create_station(body: StationIn, request: Request, db: DB = Depends(db_),
                             mgr: Manager = Depends(mgr_)) -> dict[str, Any]:
        printer, plug, key = build_station(body, request, None)
        if db.plug_key_taken(key):
            raise HTTPException(409, "That plug is already assigned to another printer")
        name = body.name.strip() or printer["name"]
        sid = db.insert_station(name, printer, plug, key, clk.time())
        db.add_event(sid, clk.time(), f"Added {name}; automation enabled")
        await mgr.reload(sid, devices_changed=True)
        return station_config_view(db.station(sid))

    @app.put("/api/stations/{sid}", dependencies=[Depends(authed)])
    async def update_station(sid: int, body: StationIn, request: Request, db: DB = Depends(db_),
                             mgr: Manager = Depends(mgr_)) -> dict[str, Any]:
        existing = db.station(sid)
        if not existing:
            raise HTTPException(404, "No such station")
        printer, plug, key = build_station(body, request, existing)
        if db.plug_key_taken(key, exclude_id=sid):
            raise HTTPException(409, "That plug is already assigned to another printer")
        changed = printer != existing["printer"] or plug != existing["plug"]
        name = body.name.strip() or printer["name"]
        db.update_station(sid, name, printer, plug, key, body.automation_enabled)
        if body.automation_enabled != existing["automation_enabled"]:
            db.add_event(sid, clk.time(), f"Automation {'enabled' if body.automation_enabled else 'disabled'}")
        if changed:
            db.add_event(sid, clk.time(), "Device settings changed; reconnecting")
        await mgr.reload(sid, devices_changed=changed)
        return station_config_view(db.station(sid))

    @app.delete("/api/stations/{sid}", dependencies=[Depends(authed)])
    async def delete_station(sid: int, db: DB = Depends(db_), mgr: Manager = Depends(mgr_)) -> dict[str, bool]:
        if not db.station(sid):
            raise HTTPException(404, "No such station")
        await mgr.remove(sid)
        db.delete_station(sid)
        return {"ok": True}

    # ------------------------------------------------------------ connection tests

    def stored_station(sid: int | None, request: Request) -> dict[str, Any]:
        return (request.app.state.db.station(sid) if sid else None) or {}

    @app.post("/api/test/printer", dependencies=[Depends(authed)])
    async def test_printer(body: PrinterTest, request: Request) -> dict[str, Any]:
        if body.kind == "simulated":
            if not cfg.demo_mode:
                raise HTTPException(400, "Simulated devices are only available in demo mode")
            return {"ok": True, "message": "Simulated printer ready", "details": {}}
        try:
            host = policy.check(body.host or "")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        serial = (body.serial or "").strip().upper()
        if not SERIAL_RE.match(serial):
            raise HTTPException(400, "Serial number should be 8-20 letters and digits")
        code = (body.access_code or "").strip()
        if not code:
            old = stored_station(body.station_id, request).get("printer", {})
            code = request.app.state.box.decrypt(old.get("access_code")) or ""
        if not code:
            raise HTTPException(400, "Enter the printer's access code")
        try:
            info = await asyncio.to_thread(bambu.test_printer, host, serial, code)
        except RuntimeError as e:
            return {"ok": False, "message": str(e)}
        mats = ", ".join(info["materials_loaded"]) or "none reported"
        return {"ok": True, "message": f"Connected. Printer state: {info['state']}. Filament loaded: {mats}.",
                "details": info}

    @app.post("/api/test/plug", dependencies=[Depends(authed)])
    async def test_plug(body: PlugTest, request: Request) -> dict[str, Any]:
        if body.kind == "simulated":
            if not cfg.demo_mode:
                raise HTTPException(400, "Simulated devices are only available in demo mode")
            return {"ok": True, "message": "Simulated plug ready", "details": {"power_metering": True}}
        try:
            host = policy.check(body.host or "")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        pw = body.password or None
        if pw is None and not body.clear_password:
            old = stored_station(body.station_id, request).get("plug", {})
            pw = request.app.state.box.decrypt(old.get("password"))
        try:
            info = await asyncio.to_thread(shelly.test_plug, host, pw)
        except shelly.ShellyError as e:
            return {"ok": False, "message": str(e)}
        relay = "on" if info["relay_on"] else "off"
        msg = f"Connected to {info['model']} (firmware {info['firmware']}). Relay is {relay}."
        if not info["auth"]:
            msg += " No password is set on the plug; anyone on your network can switch it."
        return {"ok": True, "message": msg, "details": info}

    # ------------------------------------------------------------ control

    def runtime(mgr: Manager, sid: int):  # noqa: ANN202
        rt = mgr.runtimes.get(sid)
        if not rt:
            raise HTTPException(404, "No such station")
        return rt

    @app.post("/api/stations/{sid}/control", dependencies=[Depends(authed)])
    async def control(sid: int, body: ControlIn, mgr: Manager = Depends(mgr_)) -> dict[str, Any]:
        rt = runtime(mgr, sid)
        if body.mode == "off" and rt.logic.print_active() and not body.confirm:
            raise HTTPException(409, "confirm_required")
        rt.set_override(body.mode, body.minutes if body.mode == "on" else None)
        return rt.view()

    # ------------------------------------------------------------ settings and filters

    @app.put("/api/settings", dependencies=[Depends(authed)])
    async def put_settings(body: SettingsIn, db: DB = Depends(db_), mgr: Manager = Depends(mgr_)) -> dict[str, Any]:
        profiles = dict(DEFAULT_PROFILES)
        for k, v in body.profiles.items():
            if k not in DEFAULT_PROFILES:
                raise HTTPException(400, f"Unknown material {k}")
            if not 0 <= v <= 720:
                raise HTTPException(400, "Cooldown must be 0-720 minutes")
            profiles[k] = v
        s = Settings.from_dict({**body.model_dump(), "profiles": profiles})
        mgr.apply_settings(s)
        db.add_event(None, clk.time(), "Automation settings updated")
        return s.to_dict()

    @app.put("/api/stations/{sid}/filters/{fid}", dependencies=[Depends(authed)])
    async def put_filter(sid: int, fid: int, body: FilterIn, db: DB = Depends(db_)) -> dict[str, bool]:
        if not db.update_filter(sid, fid, body.name.strip(), body.threshold_h):
            raise HTTPException(404, "No such filter")
        return {"ok": True}

    @app.post("/api/stations/{sid}/filters/{fid}/reset", dependencies=[Depends(authed)])
    async def reset_filter(sid: int, fid: int, db: DB = Depends(db_)) -> dict[str, bool]:
        names = {f["id"]: f["name"] for f in db.filters(sid)}
        if not db.reset_filter(sid, fid, clk.time()):
            raise HTTPException(404, "No such filter")
        db.add_event(sid, clk.time(), f"{names.get(fid, 'Filter')} runtime reset")
        return {"ok": True}

    # ------------------------------------------------------------ discovery

    @app.post("/api/discover/printers", dependencies=[Depends(authed)])
    async def discover_printers() -> dict[str, Any]:
        return await discovery.discover_printers()

    @app.post("/api/discover/plugs", dependencies=[Depends(authed)])
    async def discover_plugs(body: ScanIn) -> dict[str, Any]:
        try:
            net = policy.check_network(body.network)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return await discovery.discover_plugs(net)

    # ------------------------------------------------------------ simulation (demo mode only)

    @app.post("/api/stations/{sid}/simulate", dependencies=[Depends(authed)])
    async def simulate(sid: int, body: SimIn, mgr: Manager = Depends(mgr_)) -> dict[str, Any]:
        if not cfg.demo_mode:
            raise HTTPException(404, "Simulation is only available in demo mode")
        rt = runtime(mgr, sid)
        try:
            if body.target == "printer":
                if rt.station["printer"]["kind"] != "simulated":
                    raise HTTPException(400, "This station uses a real printer")
                mgr.sim_printers[sid].action(body.action, body.material)
            else:
                if rt.station["plug"]["kind"] != "simulated":
                    raise HTTPException(400, "This station uses a real plug")
                mgr.sim_plugs[sid].action(body.action)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        rt.wake(poll_plug=body.target == "plug")
        await asyncio.sleep(0.05)  # let the station loop react before answering
        return rt.view()

    # ------------------------------------------------------------ UI

    if cfg.static_dir and cfg.static_dir.exists():
        static = cfg.static_dir
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(404)
            f = (static / path).resolve()
            if path and f.is_file() and f.is_relative_to(static):
                return FileResponse(f)
            return FileResponse(static / "index.html", headers={"Cache-Control": "no-cache"})

    return app
