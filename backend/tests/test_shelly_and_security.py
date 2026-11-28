import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.adapters import shelly
from app.discovery import parse_ssdp
from app.security import AddressPolicy, SecretBox, hash_password, verify_password


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


class FakeShelly(BaseHTTPRequestHandler):
    """Mimics a Gen4 plug: digest SHA-256 auth, JSON-RPC over POST /rpc, open GET /shelly."""

    password: str | None = "secret"
    realm = "shellyplugusg4-aabbccddeeff"
    nonce = "n1"
    output = False

    def log_message(self, *a):
        pass

    def _send(self, code, body, headers=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/shelly":
            self._send(200, {"id": self.realm, "model": "S4PL-00116US", "gen": 4, "ver": "2.0.3",
                             "auth_en": self.password is not None})
        else:
            self._send(404, None)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        if n == 0:
            self._send(400, None)  # real device quirk
            return
        req = json.loads(self.rfile.read(n))
        if self.password is not None:
            auth = self.headers.get("Authorization", "")
            f = dict(re.findall(r'(\w+)="?([^",]+)"?', auth))
            ok = False
            if f.get("nonce") == FakeShelly.nonce:
                ha1 = sha(f"admin:{self.realm}:{self.password}")
                ha2 = sha(f"POST:{f.get('uri')}")
                ok = f.get("response") == sha(f"{ha1}:{f['nonce']}:{f['nc']}:{f['cnonce']}:auth:{ha2}")
            if not ok:
                self._send(401, None, {"WWW-Authenticate":
                           f'Digest qop="auth", realm="{self.realm}", nonce="{FakeShelly.nonce}", algorithm=SHA-256'})
                return
        m, p = req["method"], req.get("params", {})
        if m == "Switch.GetStatus":
            result = {"id": 0, "output": FakeShelly.output, "apower": 3.8 if FakeShelly.output else 0.0}
        elif m == "Switch.Set":
            result = {"was_on": FakeShelly.output}
            FakeShelly.output = bool(p["on"])
        elif m == "Switch.GetConfig":
            result = {"id": 0, "initial_state": "off"}
        else:
            self._send(404, {"id": req["id"], "error": {"code": 404, "message": f"No handler for {m}"}})
            return
        self._send(200, {"id": req["id"], "src": self.realm, "result": result})


@pytest.fixture
def fake_plug():
    FakeShelly.password, FakeShelly.output, FakeShelly.nonce = "secret", False, "n1"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeShelly)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_digest_auth_and_switching(fake_plug):
    rpc = shelly.ShellyRpc(fake_plug, "secret")
    assert rpc.call("Switch.GetStatus", {"id": 0})["output"] is False
    assert rpc.call("Switch.Set", {"id": 0, "on": True}) == {"was_on": False}
    assert rpc.call("Switch.GetStatus", {"id": 0})["apower"] == 3.8
    FakeShelly.nonce = "n2"  # nonce rotation -> client re-authenticates
    assert rpc.call("Switch.GetStatus", {"id": 0})["output"] is True


def test_wrong_or_missing_password(fake_plug):
    with pytest.raises(shelly.ShellyAuthError, match="rejected"):
        shelly.ShellyRpc(fake_plug, "nope").call("Switch.GetStatus", {"id": 0})
    with pytest.raises(shelly.ShellyAuthError, match="requires a password"):
        shelly.ShellyRpc(fake_plug, None).call("Switch.GetStatus", {"id": 0})


def test_rpc_error_surfaces(fake_plug):
    with pytest.raises(shelly.ShellyError, match="No handler"):
        shelly.ShellyRpc(fake_plug, "secret").call("Switch.Nope")


def test_plug_test_summary(fake_plug):
    info = shelly.test_plug(fake_plug, "secret")
    assert info["model"] == "S4PL-00116US" and info["auth"] and info["power_metering"]
    assert any("power cut" in n for n in info["notes"])
    with pytest.raises(shelly.ShellyAuthError):
        shelly.test_plug(fake_plug, None)


def test_unreachable_plug():
    with pytest.raises(shelly.ShellyError, match="unreachable"):
        shelly.ShellyRpc("127.0.0.1:9", None, timeout=0.5).call("Switch.GetStatus", {"id": 0})


def test_address_policy():
    p = AddressPolicy()
    assert p.check(" 192.168.1.50 ") == "192.168.1.50"
    for bad in ("http://192.168.1.5", "printer.local", "8.8.8.8", "127.0.0.1", "169.254.1.1", "::1",
                "192.168.1.5:80", "192.168.1.5/rpc", ""):
        with pytest.raises(ValueError):
            p.check(bad)
    assert AddressPolicy(("100.64.0.0/10",)).check("100.64.1.2") == "100.64.1.2"
    assert str(p.check_network("192.168.0.0/24")) == "192.168.0.0/24"
    for bad in ("192.168.0.0/16", "8.8.8.0/24", "nonsense"):
        with pytest.raises(ValueError):
            p.check_network(bad)


def test_password_hash(monkeypatch):
    monkeypatch.setattr("app.security._N", 2**10)
    h = hash_password("correct horse")
    assert verify_password("correct horse", h)
    assert not verify_password("wrong", h)
    assert not verify_password("x", "garbage")


def test_secret_box_roundtrip_and_key_file(tmp_path):
    box = SecretBox(tmp_path)
    tok = box.encrypt("12345678")
    assert "12345678" not in tok and box.decrypt(tok) == "12345678"
    assert (tmp_path / "secret.key").stat().st_mode & 0o777 == 0o600
    assert SecretBox(tmp_path).decrypt(tok) == "12345678"  # same key reloaded
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError):
        SecretBox(other).decrypt(tok)


def test_parse_ssdp():
    pkt = (b"NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nServer: Buildroot/2018.02-rc3 UPnP/1.0 ssdpd/1.8\r\n"
           b"Location: 192.168.1.40\r\nNT: urn:bambulab-com:device:3dprinter:1\r\nUSN: 01P00A000000000\r\n"
           b"DevModel.bambu.com: C12\r\nDevName.bambu.com: My P1S\r\nDevConnect.bambu.com: cloud\r\n\r\n")
    r = parse_ssdp(pkt, "192.168.1.40")
    assert r == {"host": "192.168.1.40", "serial": "01P00A000000000", "model": "P1S", "name": "My P1S",
                 "connection": "cloud"}
    assert parse_ssdp(b"NOTIFY * HTTP/1.1\r\nNT: upnp:rootdevice\r\n\r\n", "x") is None
