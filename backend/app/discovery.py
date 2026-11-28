"""User-initiated local discovery. Manual entry always works; discovery is a convenience.

- Shelly: unicast HTTP GET /shelly across a /24 the user picks. Works from a bridged container
  because it is ordinary unicast traffic.
- Bambu: listen for the printer's SSDP NOTIFY broadcasts (UDP 2021, also seen on 1990). Broadcasts
  do not reach a container on Docker's default bridge network, so this only finds printers when
  running with host networking or outside Docker.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .adapters.shelly import ShellyError, get_device_info

SSDP_PORTS = (2021, 1990)
BAMBU_NT = "urn:bambulab-com:device:3dprinter:1"
# Model codes as mapped in ha-bambulab pybambu/utils.py. Unknown codes are shown as-is.
BAMBU_MODELS = {"C11": "P1P", "C12": "P1S", "N2S": "A1", "N1": "A1 mini"}


def scan_shelly(net: ipaddress.IPv4Network, timeout: float = 0.8) -> list[dict[str, Any]]:
    hosts = [str(h) for h in net.hosts()]

    def probe(h: str) -> dict[str, Any] | None:
        try:
            info = get_device_info(h, timeout=timeout)
        except ShellyError:
            return None
        if not isinstance(info, dict) or "id" not in info:
            return None
        return {"host": h, "model": info.get("model"), "gen": info.get("gen") or 1, "id": info.get("id"),
                "name": info.get("name"), "auth": bool(info.get("auth_en")),
                "supported": (info.get("gen") or 1) >= 2}

    with ThreadPoolExecutor(max_workers=32) as pool:
        return [r for r in pool.map(probe, hosts) if r]


def parse_ssdp(data: bytes, sender: str) -> dict[str, Any] | None:
    try:
        text = data.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None
    headers = {}
    for line in text.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    if headers.get("nt") != BAMBU_NT:
        return None
    model = headers.get("devmodel.bambu.com", "")
    return {
        "host": headers.get("location") or sender,
        "serial": headers.get("usn"),
        "model": BAMBU_MODELS.get(model, model or None),
        "name": headers.get("devname.bambu.com"),
        "connection": headers.get("devconnect.bambu.com"),
    }


def listen_bambu(seconds: float = 6.0) -> tuple[list[dict[str, Any]], list[str]]:
    socks, notes = [], []
    for port in SSDP_PORTS:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("", port))
        except OSError as e:
            notes.append(f"Could not listen on UDP {port}: {e.strerror}")
            s.close()
            continue
        s.setblocking(False)
        socks.append(s)
    found: dict[str, dict[str, Any]] = {}
    end = time.monotonic() + seconds
    import select

    while socks and time.monotonic() < end:
        ready, _, _ = select.select(socks, [], [], max(0.0, end - time.monotonic()))
        for s in ready:
            try:
                data, (addr, _) = s.recvfrom(4096)
            except OSError:
                continue
            p = parse_ssdp(data, addr)
            if p and p["serial"]:
                found[p["serial"]] = p
    for s in socks:
        s.close()
    return list(found.values()), notes


async def discover_printers() -> dict[str, Any]:
    printers, notes = await asyncio.to_thread(listen_bambu)
    if not printers:
        notes.append("No printer broadcasts received. Printer discovery needs host networking when running "
                     "in Docker; otherwise enter the printer's IP and serial manually.")
    return {"printers": printers, "notes": notes}


async def discover_plugs(net: ipaddress.IPv4Network) -> dict[str, Any]:
    plugs = await asyncio.to_thread(scan_shelly, net)
    return {"plugs": plugs, "notes": [] if plugs else [f"No Shelly devices answered in {net}."]}
