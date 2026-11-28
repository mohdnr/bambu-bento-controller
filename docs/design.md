# Design note

A small self-hosted service: one process, one SQLite file, one browser UI.

## Pieces

```
backend/app/
  logic.py        pure automation logic: report parsing, job tracking, cooldown, fan demand
  runtime.py      one asyncio task per printer/plug pair: wires adapters to the logic, owns plug I/O
  manager.py      starts/stops runtimes, applies config changes immediately
  adapters/
    bambu.py      read-only MQTT client (paho-mqtt), TLS verified against Bambu CA + serial
    shelly.py     Gen2+ JSON-RPC over HTTP (stdlib), SHA-256 digest auth
    simulated.py  simulated printer (emits Bambu-shaped reports) and plug
  db.py           SQLite: settings, stations, per-station state, filters, events, auth
  security.py     scrypt password hashing, sessions, Fernet credential encryption, address policy
  discovery.py    Shelly /24 scan, Bambu SSDP listener
  main.py         FastAPI routes and static UI
frontend/src/     React UI (polls /api/state every 2 s)
```

Adapters know nothing about automation, and `logic.py` knows nothing about I/O. There is no plugin
framework: one printer adapter, one plug adapter, plus simulated versions of each.

## Printer state

The P1S sends small partial updates (often only Wi-Fi signal strength). Updates are merged field by
field into one report; a `pushall` request on connect fills in the full picture. A report is only
trusted once it contains `gcode_state`. Classification:

| gcode_state | Phase |
|---|---|
| PREPARE, SLICING | preparing |
| RUNNING with a preparation stage (`stg_cur` heating/levelling/homing) before the job has printed | preparing |
| RUNNING otherwise | printing (mid-print filament changes stay "printing") |
| PAUSE | paused |
| FINISH | finished |
| FAILED | failed, or cancelled when `print_error` was 50348044 during the job |
| IDLE, INIT | idle |
| anything else | unknown (fan on) |

## Jobs and cooldown

`StationState` (persisted after every change) holds the override, cooldown deadline and current job.

- A job starts on the transition into preparing/printing/paused when no job is active.
- A job ends on finished/failed/cancelled, or idle while a job is active. Ending starts the cooldown:
  the longest profile among the job's materials (Unknown when none).
- Terminal states repeat until the next print. Because only the first one ends the job, duplicates
  can't restart the cooldown.
- A job that ends without being seen active in this process (restart or outage in between) gets a
  conservative cooldown: max(material profile, Unknown), counted from now.
- A new job clears any pending cooldown. Demand is recomputed every second from state, so there are no
  timer callbacks that could switch off a later print.

## Fan demand

Evaluated in order:

1. Manual override (on/off), unless expired. Expiry returns to Auto.
2. Automation disabled: no command at all.
3. Telemetry waiting (startup, no snapshot yet): on (after a 10 s grace period).
4. Telemetry lost (disconnected or stale): on if a job is active; on while a known cooldown runs;
   otherwise the idle-loss policy (off / on / leave as is).
5. Printing or paused: on. Preparing: on if "start while preparing".
6. Cooldown running: on. Otherwise off.

`None` (no opinion) means the controller leaves the relay alone.

## Plug control

The station task polls the plug every 5 s and compares the relay with the demand. It only sends a
command when they differ, then polls again to confirm. Failures back off 2, 4, 8 ... 60 s. All plug I/O
for a station happens in that one task, so commands are serialised. Relay changes not made by the
controller are logged; in Auto the next tick restores the demanded state.

Filter runtime counts seconds while the relay is confirmed on.

## Security choices

- IPv4 LAN addresses only for devices; no hostnames or URLs.
- Admin password (scrypt), hashed session tokens, SameSite=Strict cookies plus a custom header on
  writes.
- Device credentials encrypted with a key in the data volume (or from the environment). Limitation
  documented in the README.
- Printer TLS: chain verified against the bundled Bambu CA certs; hostname check done against the
  serial number (the certificate's CN) instead of the IP, by passing the serial as the TLS server name.

## Not done on purpose

Metrics, notifications, multi-user, cloud access, printer control. Discovery is a convenience only.
