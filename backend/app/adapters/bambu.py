"""Bambu Lab printer local MQTT client (read-only).

- MQTT 3.1.1 over TLS on port 8883, username "bblp", password = LAN access code.
- Reports arrive on device/<serial>/report. P1-series printers send only changed fields, so a
  `pushall` request (non-mutating) is sent once per connection to get a full snapshot.
  OpenBambuAPI asks not to send pushall more often than every 5 minutes on P1 printers; we only
  send it on connect.
- TLS: the printer's certificate is issued to CN=<serial> by Bambu's own CA, with no IP in it.
  We verify the chain against the bundled Bambu CA certs and check that the certificate name
  matches the configured serial. Verification is never disabled.

This client never publishes anything except pushall.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from importlib import resources
from typing import Any

import paho.mqtt.client as mqtt

from .base import ConnectionSink, ReportSink

log = logging.getLogger(__name__)
PORT = 8883


class _SerialNameContext(ssl.SSLContext):
    """Checks the certificate against the printer serial instead of the IP we connect to."""

    expected_name: str = ""

    def wrap_socket(self, sock, *args, server_hostname=None, **kwargs):  # noqa: ANN001
        return super().wrap_socket(sock, *args, server_hostname=self.expected_name, **kwargs)


def tls_context(serial: str) -> ssl.SSLContext:
    ctx = _SerialNameContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.expected_name = serial
    ctx.check_hostname = True
    ctx.hostname_checks_common_name = True  # cert has CN=<serial> and no SAN
    ctx.verify_mode = ssl.CERT_REQUIRED
    # Printer certs lack extensions that Python 3.13+ strict mode requires (e.g. key usage).
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    ctx.load_verify_locations(cadata=resources.files("app.certs").joinpath("bambu_ca.pem").read_text())
    return ctx


def _describe_connect_error(rc: Any) -> str:
    s = str(rc)
    if "not authorized" in s.lower() or "bad user name or password" in s.lower():
        return "Printer rejected the access code"
    return f"MQTT connection refused: {s}"


class BambuPrinter:
    kind = "bambu"

    def __init__(self, host: str, serial: str, access_code: str):
        self.host, self.serial, self.access_code = host, serial, access_code
        self._client: mqtt.Client | None = None
        self._on_report: ReportSink | None = None
        self._on_connection: ConnectionSink | None = None

    def start(self, on_report: ReportSink, on_connection: ConnectionSink) -> None:
        self._on_report, self._on_connection = on_report, on_connection
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"filtration-{int(time.time())}",
                        protocol=mqtt.MQTTv311)
        c.username_pw_set("bblp", self.access_code)
        c.tls_set_context(tls_context(self.serial))
        c.reconnect_delay_set(min_delay=2, max_delay=60)
        c.on_connect = self._handle_connect
        c.on_disconnect = self._handle_disconnect
        c.on_message = self._handle_message
        c.on_connect_fail = self._handle_connect_fail
        self._client = c
        c.connect_async(self.host, PORT, keepalive=30)
        c.loop_start()

    def stop(self) -> None:
        c, self._client = self._client, None
        if c:
            c.disconnect()
            c.loop_stop()

    def request_snapshot(self) -> None:
        if self._client and self._client.is_connected():
            req = {"pushing": {"sequence_id": "0", "command": "pushall"}}
            self._client.publish(f"device/{self.serial}/request", json.dumps(req))

    # paho callbacks run on paho's network thread
    def _handle_connect(self, client, userdata, flags, rc, props=None):  # noqa: ANN001
        if rc.is_failure:
            self._emit_conn(False, _describe_connect_error(rc))
            return
        client.subscribe(f"device/{self.serial}/report")
        self._emit_conn(True, None)
        self.request_snapshot()

    def _handle_connect_fail(self, client, userdata):  # noqa: ANN001
        self._emit_conn(False, "Cannot connect to printer (check IP, serial and that it is powered on)")

    def _handle_disconnect(self, client, userdata, flags, rc, props=None):  # noqa: ANN001
        self._emit_conn(False, None if not rc.is_failure else f"Disconnected: {rc}")

    def _handle_message(self, client, userdata, msg):  # noqa: ANN001
        try:
            payload = json.loads(msg.payload)
        except ValueError:
            return
        p = payload.get("print")
        if isinstance(p, dict) and self._on_report:
            self._on_report(p)

    def _emit_conn(self, ok: bool, err: str | None) -> None:
        if self._on_connection:
            self._on_connection(ok, err)


def _check_tls(host: str, serial: str) -> None:
    """Fail early with a clear message for unreachable hosts and certificate problems."""
    import socket

    try:
        with socket.create_connection((host, PORT), timeout=5) as raw:
            with tls_context(serial).wrap_socket(raw):
                pass
    except ssl.SSLCertVerificationError as e:
        if "match" in str(e).lower() or "hostname" in str(e).lower():
            raise RuntimeError("The printer's certificate does not match this serial number. Check the serial.") from e
        raise RuntimeError(f"The printer's TLS certificate could not be verified: {e.verify_message}") from e
    except OSError as e:
        raise RuntimeError(f"Cannot reach a printer at {host}:{PORT}. Check the IP and that it is powered on.") from e


def test_printer(host: str, serial: str, access_code: str, timeout: float = 12.0) -> dict[str, Any]:
    """Connect, request a snapshot and return a summary. Blocking; run in a thread."""
    got: dict[str, Any] = {}
    errors: list[str] = []
    done = threading.Event()

    def on_report(p: dict[str, Any]) -> None:
        if "gcode_state" in p:
            got.update(p)
            done.set()

    def on_conn(ok: bool, err: str | None) -> None:
        if not ok and err:
            errors.append(err)
            done.set()

    _check_tls(host, serial)
    printer = BambuPrinter(host, serial, access_code)
    try:
        printer.start(on_report, on_conn)
        done.wait(timeout)
    finally:
        printer.stop()
    if not got:
        raise RuntimeError(errors[0] if errors else
                           "No answer from the printer. Check the IP address, serial number and access code.")
    from ..logic import observe

    obs = observe(got)
    trays = [t.get("tray_type") for u in (got.get("ams") or {}).get("ams") or [] for t in u.get("tray") or []
             if t.get("tray_type")]
    return {"state": obs.gcode_state, "materials_loaded": trays, "job": obs.job_name}
