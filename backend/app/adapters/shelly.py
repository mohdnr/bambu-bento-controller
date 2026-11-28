"""Shelly Gen2+ (incl. Gen4) local HTTP RPC client.

Verified against a Shelly Plug US Gen4 (S4PL-00116US) on firmware 1.7.99 and 2.0.3:
- POST /rpc with a JSON-RPC body; replies {"id", "src", "result"} or {"id", "src", "error": {code, message}}.
- With auth enabled, requests get 401 + `WWW-Authenticate: Digest qop="auth", realm=<device id>,
  nonce=..., algorithm=SHA-256`. Username is always "admin". HA1 = sha256("admin:realm:password").
- An empty-body POST gets 400 instead of 401, so always send a body.
- GET /shelly answers without auth (model, gen, auth_en) and is used for tests and discovery.

Runs blocking stdlib HTTP in a worker thread; one request at a time per plug.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .base import PlugStatus

TIMEOUT = 4.0


class ShellyError(Exception):
    pass


class ShellyAuthError(ShellyError):
    pass


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    # Device traffic must go straight to the LAN address, never via an HTTP(S)_PROXY.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_OPENER = _no_proxy_opener()


def get_device_info(host: str, timeout: float = TIMEOUT) -> dict[str, Any]:
    """GET /shelly (no auth needed)."""
    try:
        with _OPENER.open(f"http://{host}/shelly", timeout=timeout) as r:
            return json.loads(r.read())
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ShellyError(f"No Shelly device answered at {host}") from e


@dataclass
class _Challenge:
    realm: str
    nonce: str
    nc: int = 0


class ShellyRpc:
    def __init__(self, host: str, password: str | None = None, timeout: float = TIMEOUT):
        self.host = host
        self.password = password
        self.timeout = timeout
        self._challenge: _Challenge | None = None
        self._id = 0
        self._lock = threading.Lock()

    def _auth_header(self) -> str | None:
        c = self._challenge
        if not c or self.password is None:
            return None
        c.nc += 1
        nc = f"{c.nc:08x}"
        cnonce = secrets.token_hex(8)
        ha1 = _sha256(f"admin:{c.realm}:{self.password}")
        ha2 = _sha256("POST:/rpc")
        resp = _sha256(f"{ha1}:{c.nonce}:{nc}:{cnonce}:auth:{ha2}")
        return (f'Digest username="admin", realm="{c.realm}", nonce="{c.nonce}", uri="/rpc", '
                f'algorithm=SHA-256, response="{resp}", qop=auth, nc={nc}, cnonce="{cnonce}"')

    def _post(self, body: bytes, auth: str | None) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(f"http://{self.host}/rpc", body, {"Content-Type": "application/json"})
        if auth:
            req.add_header("Authorization", auth)
        try:
            with _OPENER.open(req, timeout=self.timeout) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()
        except (urllib.error.URLError, OSError) as e:
            raise ShellyError(f"Plug at {self.host} is unreachable") from e

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        with self._lock:
            self._id += 1
            body = json.dumps({"id": self._id, "method": method, "params": params or {}}).encode()
            status, headers, data = self._post(body, self._auth_header())
            if status == 401:
                m = dict(re.findall(r'(\w+)="?([^",]+)"?', headers.get("WWW-Authenticate", "")))
                if "nonce" not in m:
                    raise ShellyError("Plug sent an unexpected authentication challenge")
                if self.password is None:
                    raise ShellyAuthError("Plug requires a password")
                self._challenge = _Challenge(m.get("realm", ""), m["nonce"])
                status, headers, data = self._post(body, self._auth_header())
                if status == 401:
                    self._challenge = None
                    raise ShellyAuthError("Plug rejected the password")
            try:
                payload = json.loads(data)
            except ValueError:
                raise ShellyError(f"Plug returned HTTP {status}") from None
            if "error" in payload:
                err = payload["error"]
                raise ShellyError(f"Plug error {err.get('code')}: {err.get('message')}")
            if status != 200:
                raise ShellyError(f"Plug returned HTTP {status}")
            return payload.get("result")


class ShellyPlug:
    """PlugAdapter for a Shelly Gen2+ switch (id 0)."""

    kind = "shelly"

    def __init__(self, host: str, password: str | None = None, switch_id: int = 0):
        self.rpc = ShellyRpc(host, password)
        self.switch_id = switch_id

    async def status(self) -> PlugStatus:
        r = await asyncio.to_thread(self.rpc.call, "Switch.GetStatus", {"id": self.switch_id})
        return PlugStatus(
            output=bool(r.get("output")),
            power_w=r.get("apower"),
            voltage=r.get("voltage"),
            temperature_c=(r.get("temperature") or {}).get("tC"),
            source=r.get("source"),
        )

    async def set(self, on: bool) -> None:
        await asyncio.to_thread(self.rpc.call, "Switch.Set", {"id": self.switch_id, "on": on})

    async def close(self) -> None:
        pass


def test_plug(host: str, password: str | None) -> dict[str, Any]:
    """Connection test for the setup UI. Blocking; run in a thread."""
    info = get_device_info(host)
    gen = info.get("gen") or 1
    if gen < 2:
        raise ShellyError("This is a Gen1 Shelly device; only Gen2 and newer are supported")
    if info.get("auth_en") and not password:
        raise ShellyAuthError("This plug has a password set; enter it to continue")
    rpc = ShellyRpc(host, password)
    st = rpc.call("Switch.GetStatus", {"id": 0})
    notes = []
    try:
        cfg = rpc.call("Switch.GetConfig", {"id": 0})
        if cfg.get("initial_state") == "off":
            notes.append("After a power cut this plug starts with the relay off until the controller turns it back on.")
    except ShellyError:
        pass
    return {
        "model": info.get("model"), "gen": gen, "firmware": info.get("ver"), "device_id": info.get("id"),
        "auth": bool(info.get("auth_en")), "relay_on": bool(st.get("output")), "power_w": st.get("apower"),
        "power_metering": "apower" in st, "notes": notes,
    }
