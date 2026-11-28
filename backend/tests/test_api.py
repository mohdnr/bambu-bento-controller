import time

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app

H = {"X-Requested-With": "filtration"}


def cfg(tmp_path, demo=True):
    return Config(data_dir=tmp_path, demo_mode=demo, cookie_secure=False, allowed_networks=(), static_dir=None,
                  secret_key=None, log_level="WARNING")


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    monkeypatch.setattr("app.security._N", 2**10)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(cfg(tmp_path))) as c:
        yield c


def login(c):
    r = c.post("/api/auth/setup", json={"password": "longenough"}, headers=H)
    assert r.status_code == 200, r.text


SIM = {"name": "Bench", "printer": {"kind": "simulated"}, "plug": {"kind": "simulated"}}


def wait_for(c, pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        st = c.get("/api/state").json()["stations"][0]
        if pred(st):
            return st
        time.sleep(0.1)
    raise AssertionError(f"condition not met: {st}")


def test_health_is_public(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_auth_flow(client):
    assert client.get("/api/auth/status").json() == {"setup_required": True, "authenticated": False,
                                                     "demo_mode": True}
    assert client.get("/api/state").status_code == 401
    assert client.post("/api/auth/setup", json={"password": "short"}, headers=H).status_code == 400
    login(client)
    assert client.get("/api/state").status_code == 200
    assert client.post("/api/auth/setup", json={"password": "another-one"}, headers=H).status_code == 409
    client.post("/api/auth/logout", headers=H)
    assert client.get("/api/state").status_code == 401
    assert client.post("/api/auth/login", json={"password": "wrong-pass"}, headers=H).status_code == 401
    assert client.post("/api/auth/login", json={"password": "longenough"}, headers=H).status_code == 200
    assert client.get("/api/auth/status").json()["authenticated"] is True


def test_login_throttle(client):
    login(client)
    client.post("/api/auth/logout", headers=H)
    codes = [client.post("/api/auth/login", json={"password": "bad"}, headers=H).status_code for _ in range(6)]
    assert codes[-1] == 429


def test_writes_require_header(client):
    login(client)
    assert client.post("/api/stations", json=SIM).status_code == 403


def test_simulated_end_to_end(client):
    login(client)
    r = client.post("/api/stations", json=SIM, headers=H)
    assert r.status_code == 200
    sid = r.json()["id"]
    st = wait_for(client, lambda s: s["printer"]["phase"] == "idle" and s["plug"]["relay_on"] is False)
    assert st["automation_enabled"] and st["control"]["mode"] == "auto"

    client.post(f"/api/stations/{sid}/simulate", json={"target": "printer", "action": "print",
                                                       "material": "ABS"}, headers=H)
    st = wait_for(client, lambda s: s["plug"]["relay_on"] is True)
    assert st["printer"]["phase"] == "printing" and st["plug"]["drawing_power"] is True

    # Stop during a print needs confirmation
    r = client.post(f"/api/stations/{sid}/control", json={"mode": "off"}, headers=H)
    assert r.status_code == 409
    r = client.post(f"/api/stations/{sid}/control", json={"mode": "off", "confirm": True}, headers=H)
    assert r.json()["control"]["mode"] == "off"
    wait_for(client, lambda s: s["plug"]["relay_on"] is False)
    client.post(f"/api/stations/{sid}/control", json={"mode": "auto"}, headers=H)
    wait_for(client, lambda s: s["plug"]["relay_on"] is True)

    client.post(f"/api/stations/{sid}/simulate", json={"target": "printer", "action": "finish"}, headers=H)
    st = wait_for(client, lambda s: s["cooldown"]["active"])
    assert st["cooldown"]["minutes"] == 60 and st["plug"]["relay_on"] is True

    events = [e["message"] for e in client.get("/api/events").json()]
    assert any("Print finished" in e for e in events)


def test_timed_manual_run(client):
    login(client)
    sid = client.post("/api/stations", json=SIM, headers=H).json()["id"]
    wait_for(client, lambda s: s["printer"]["phase"] == "idle")
    r = client.post(f"/api/stations/{sid}/control", json={"mode": "on", "minutes": 15}, headers=H).json()
    assert r["control"]["mode"] == "on" and 14 * 60 < r["control"]["override_remaining_s"] <= 15 * 60
    wait_for(client, lambda s: s["plug"]["relay_on"] is True)


def test_settings_apply_and_validate(client):
    login(client)
    s = client.get("/api/state").json()["settings"]
    s["profiles"]["PLA"] = 45
    s["start_on_prepare"] = False
    r = client.put("/api/settings", json=s, headers=H)
    assert r.status_code == 200 and r.json()["profiles"]["PLA"] == 45
    assert client.get("/api/state").json()["settings"]["start_on_prepare"] is False
    s["profiles"]["UNOBTAINIUM"] = 1
    assert client.put("/api/settings", json=s, headers=H).status_code == 400


def test_real_device_validation_and_secrets(client):
    login(client)
    base = {"name": "P1S", "printer": {"kind": "bambu", "host": "192.168.1.40", "serial": "01P00A000000000",
                                       "access_code": "12345678"},
            "plug": {"kind": "shelly", "host": "192.168.1.50", "password": "plugpass"}}
    for bad_host in ("http://192.168.1.40", "8.8.8.8", "printer.example.com"):
        b = {**base, "printer": {**base["printer"], "host": bad_host}}
        assert client.post("/api/stations", json=b, headers=H).status_code == 400
    r = client.post("/api/stations", json=base, headers=H)
    assert r.status_code == 200
    body = r.text
    assert "12345678" not in body and "plugpass" not in body
    assert r.json()["printer"]["has_access_code"] and r.json()["plug"]["has_password"]
    # Same plug on a second station is rejected
    second = {**base, "name": "Other", "printer": {**base["printer"], "host": "192.168.1.41"}}
    assert client.post("/api/stations", json=second, headers=H).status_code == 409
    # Edit without re-entering secrets keeps them
    sid = r.json()["id"]
    edit = {**base, "name": "Renamed", "printer": {**base["printer"], "access_code": ""},
            "plug": {**base["plug"], "password": ""}}
    r = client.put(f"/api/stations/{sid}", json=edit, headers=H)
    assert r.json()["name"] == "Renamed" and r.json()["printer"]["has_access_code"]
    assert r.json()["plug"]["has_password"]
    listing = client.get("/api/stations").text
    assert "12345678" not in listing and "plugpass" not in listing


def test_simulation_disabled_outside_demo(tmp_path):
    with TestClient(create_app(cfg(tmp_path, demo=False))) as c:
        login(c)
        assert c.post("/api/stations", json=SIM, headers=H).status_code == 400
        assert c.post("/api/stations/1/simulate", json={"target": "printer", "action": "print"},
                      headers=H).status_code == 404


def test_restart_keeps_config_and_override(tmp_path):
    with TestClient(create_app(cfg(tmp_path))) as c:
        login(c)
        sid = c.post("/api/stations", json=SIM, headers=H).json()["id"]
        c.post(f"/api/stations/{sid}/control", json={"mode": "on"}, headers=H)
    with TestClient(create_app(cfg(tmp_path))) as c:
        c.post("/api/auth/login", json={"password": "longenough"}, headers=H)
        st = c.get("/api/state").json()["stations"][0]
        assert st["name"] == "Bench" and st["control"]["mode"] == "on"


def test_filter_reset_and_threshold(client):
    login(client)
    sid = client.post("/api/stations", json=SIM, headers=H).json()["id"]
    f = client.get("/api/state").json()["stations"][0]["filters"][0]
    r = client.put(f"/api/stations/{sid}/filters/{f['id']}", json={"name": "HEPA", "threshold_h": 300}, headers=H)
    assert r.status_code == 200
    assert client.post(f"/api/stations/{sid}/filters/{f['id']}/reset", headers=H).status_code == 200
    f2 = client.get("/api/state").json()["stations"][0]["filters"][0]
    assert f2["name"] == "HEPA" and f2["threshold_h"] == 300


def test_reset_password_cli(tmp_path, monkeypatch, capsys):
    with TestClient(create_app(cfg(tmp_path))) as c:
        login(c)
    monkeypatch.setenv("FILTRATION_DATA_DIR", str(tmp_path))
    from app import reset_password
    reset_password.main()
    assert "removed" in capsys.readouterr().out
    with TestClient(create_app(cfg(tmp_path))) as c:
        assert c.get("/api/auth/status").json()["setup_required"] is True
