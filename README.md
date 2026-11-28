# Bambu Filtration Controller

Turns a printer enclosure filter fan on and off based on what a Bambu Lab printer is doing. The fan
(for example a Voxel Bento Box) is plugged into a Shelly smart plug. The controller reads the
printer's status over its local MQTT connection and switches the plug over local HTTP. No cloud,
no Home Assistant, no separate MQTT broker.

- Fan on while the printer prepares, prints or is paused.
- Keeps running after the print ends: 30 minutes for PLA, PETG and TPU; 60 minutes for ABS, ASA, PA,
  PC and unknown materials. Editable.
- Manual run (15/30/60/120 minutes, custom, or until stopped) and stop, with a clear override state.
- Shows relay state and power draw, so you can see whether the fan is actually drawing current.
- Filter runtime counters with optional replacement reminders.
- One Docker container, browser UI on port 8080, data in one volume.

> Filtration does not replace proper ventilation. The cooldown times are operating defaults, not
> validated air-clearance times. This project is not affiliated with Bambu Lab, Shelly or Voxel.

| Dashboard during a print | Cooldown after a print |
|---|---|
| ![Dashboard, dark theme](docs/screenshots/dashboard-dark.png) | ![Cooldown, light theme](docs/screenshots/cooldown-light.png) |

| Automation settings | Mobile |
|---|---|
| ![Settings](docs/screenshots/settings-light.png) | <img src="docs/screenshots/mobile-dark.png" alt="Mobile dashboard" width="260"> |

Screenshots are from demo mode with simulated devices.

## Hardware

| Device | Firmware | Status |
|---|---|---|
| Bambu Lab P1S (with AMS) | 01.10.00.00, LAN Only mode off | Tested: connection, TLS verification, status snapshot, print start and preparing state, relay switched on. Full print cycle with cooldown: in progress. |
| Shelly Plug US Gen4 (S4PL-00116US) | 1.7.99 and 2.0.3 | Tested: status, power reading, switching, password (digest) auth. |
| Other Bambu printers (P1P, X1, A1) | | Untested. They use the same local MQTT interface, so they will probably work. |
| Other Shelly Gen2+ plugs and relays (switch id 0) | | Untested. Same RPC API as the Gen4 plug. Gen1 devices are not supported. |

Reports for other hardware are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Quick start

You need Docker with Compose, the printer's IP address, serial number and LAN access code, and the
plug's IP address (plus its password if you set one).

```sh
git clone https://github.com/<owner>/bambu-filtration-controller.git
cd bambu-filtration-controller
docker compose up -d
```

Open `http://<host>:8080`:

1. **Create the admin password.** Do this straight away: until a password is set, anyone who can reach
   the page can set it.
2. **Add the printer.** Name, IP, serial number and access code, then *Test connection*. The serial
   and access code are on the printer's screen (the access code is on the network settings page).
   LAN Only mode is not needed; the cloud connection and the Bambu app keep working.
3. **Add the plug.** IP and optional password, then *Test connection*.
4. **Finish.** Automation is on from this point.

Give the printer and plug fixed IP addresses (DHCP reservations in your router) so they don't move.

Once a release is published you can use `image: ghcr.io/<owner>/bambu-filtration-controller:<version>`
in `compose.yaml` instead of building locally. Images are built for amd64 and arm64.

### Setting up a new Shelly plug

A new plug opens its own Wi-Fi network (`Shelly...`). Join it and open `http://192.168.33.1`. The web
UI is large and can take 20 seconds or more to load over the plug's access point, so wait. Under Wi-Fi
settings, join your home network. Then, from your home network:

- set an admin password (Settings, authentication; the username is always `admin`),
- turn off the plug's access point, Bluetooth control and Matter if you don't use them,
- update the firmware.

The plug starts with the relay off after a power cut (its default). The controller switches it back on
when needed once it can reach the plug again.

## How automation works

The controller tracks each print from start to end:

| Printer state | Fan |
|---|---|
| Preparing (heating, levelling, homing) | On, unless "start while preparing" is off |
| Printing, paused | On |
| Finished, failed or cancelled | On for the cooldown time, then off |
| Idle | Off (unless a cooldown is still running) |

- **Cooldown length** comes from the filament used. For prints with several materials the longest
  cooldown applies. Materials come from the active AMS tray or external spool, and from the printer's
  filament mapping when it reports one. If nothing is known, the "Unknown" profile (60 minutes) is used.
- **A new print cancels a pending cooldown.** Repeated "finished" messages do not restart it.
- **Manual overrides win** until they expire or you select Auto. A timed run returns to Auto and the
  fan follows the printer again. *Stop* during a print asks for confirmation and stays in effect until
  you select *Resume Auto*.
- **If printer status is lost** (no update for 60 seconds by default, or the connection drops):
  during a print the fan is turned on; a running cooldown continues until it ends; when idle the fan
  follows the "offline and idle" setting (off by default).
- **At startup** the fan is turned on if the printer state is still unknown after 10 seconds. A
  running printer answers within a second or two, so normally nothing switches.
- **After a restart** saved cooldowns and overrides continue. If a print ended while the controller
  was down, the end time is uncertain, so the longer "Unknown" cooldown is used from the moment it
  notices.
- **Plug commands** are sent one at a time, only when the relay is not already in the wanted state,
  and retried with growing delays (up to one minute) when the plug does not answer. Errors are shown
  on the dashboard.
- **Power draw** is an indication. "Drawing power" means the plug measures more than the threshold
  (1 W by default); it does not prove air is moving through the filter.

There is no fail-safe if the controller or the plug is unreachable: nothing can switch the fan then.
The dashboard shows the error.

The controller only reads printer status. It sends one request type to the printer, `pushall`, which
asks for a full status report once per connection. It never sends print, motion, temperature or
configuration commands.

## Network and Docker

- The default bridge network works. Devices are added by IP address.
- **Discovery** is optional. *Scan for plugs* checks every address in a /24 network you choose with a
  plain HTTP request, which works from a bridged container. *Find printers* listens for the printers'
  SSDP broadcasts (UDP 2021 and 1990). Broadcasts do not reach a container on Docker's bridge network,
  so printer discovery only works with `network_mode: host` or when running outside Docker. Manual
  entry always works.
- Device addresses must be IPv4 addresses in 10.0.0.0/8, 172.16.0.0/12 or 192.168.0.0/16. Hostnames
  and URLs are rejected so the server can't be pointed at other targets. Add more ranges (a VPN subnet,
  for example) with `FILTRATION_ALLOWED_NETWORKS=100.64.0.0/10`.

## Security

This is a LAN tool. Treat anything that can reach port 8080 as able to try the admin password.

- **Admin password:** hashed with scrypt. Sessions are random tokens stored hashed, in `HttpOnly`,
  `SameSite=Strict` cookies; writes also need a custom request header. Failed logins are slowed down.
- **Device credentials** (printer access code, plug password) are encrypted at rest with a key in
  `/data/secret.key`, created on first start, mode 0600. The key sits in the same volume, so this protects
  copies of the database (backups, bug reports), not someone with access to the whole volume. To keep the
  key elsewhere, set `FILTRATION_SECRET_KEY` (a Fernet key) from a secret store. Credentials are never
  returned by the API or written to logs.
- **Printer TLS:** the printer's certificate is checked against Bambu's CA certificates and must be
  issued to the configured serial number. Verification is never turned off.
- **Plug traffic** is plain HTTP on your LAN (Shelly local API); the password uses digest auth and is not
  sent in clear.
- **HTTPS:** put the UI behind a reverse proxy (Caddy, nginx, Traefik) for HTTPS and set
  `FILTRATION_COOKIE_SECURE=1`. Login throttling then sees the proxy's address for all clients.
- **Container:** runs as a non-root user with a read-only root filesystem, no capabilities and
  `no-new-privileges`. No telemetry.

Forgot the admin password? `docker compose exec filtration python -m app.reset_password`, then open
the UI and set a new one. Device settings and history are kept.

## Settings reference

All device and automation settings are edited in the browser and apply immediately. Environment
variables (all optional):

| Variable | Default | Purpose |
|---|---|---|
| `TZ` | `UTC` | Time zone for log timestamps |
| `FILTRATION_DEMO_MODE` | `0` | `1` enables simulated devices and the simulation panel |
| `FILTRATION_COOKIE_SECURE` | `0` | `1` when served over HTTPS |
| `FILTRATION_ALLOWED_NETWORKS` | | Extra device address ranges, comma separated |
| `FILTRATION_SECRET_KEY` | | Credential encryption key instead of `/data/secret.key` |
| `FILTRATION_LOG_LEVEL` | `INFO` | Log level |

## Backup

Everything lives in the `filtration-data` volume (`filtration.db` and `secret.key`):

```sh
docker compose stop
docker compose cp filtration:/data ./filtration-backup
docker compose start
```

Restore by copying the files back into the volume with the container stopped. Keep `secret.key` with
the database; without it the saved device credentials can't be decrypted and need to be entered again.

## Troubleshooting

| Symptom | Check |
|---|---|
| "Printer rejected the access code" | Re-read the access code on the printer screen; it can change, for example after changing network settings. |
| "Certificate does not match this serial number" | The serial is wrong, or the IP belongs to a different printer. |
| "Cannot reach a printer" | IP address, printer powered on, same network. Port 8883 must be reachable from the Docker host. |
| Printer shows Offline although it is on | Printer Wi-Fi signal. If other tools connect to the printer locally at the same time (Home Assistant, scripts), try closing them; the number of simultaneous local connections may be limited. |
| "Plug requires a password" / "rejected the password" | Enter or fix the password in Settings. The username is always `admin`. |
| "Relay on" but "No load detected" | Fan unplugged or switched off, or its own switch needs a button press after power returns. Lower the power threshold for fans that draw under 1 W. |
| "Relay turned on/off outside the controller" | Someone pressed the plug button or used the Shelly app. In Auto mode the controller switches it back. |
| Find printers finds nothing | Expected on Docker's bridge network; enter the IP and serial manually. |

Logs: `docker compose logs -f filtration`. Health check: `GET /api/health`.

## Demo mode

`FILTRATION_DEMO_MODE=1 docker compose up -d` adds simulated printers and plugs to the setup screen
and a simulation panel on the dashboard (prepare, print, pause, finish, fail, cancel, disconnect,
unreachable plug, no load). A real printer can be paired with a simulated plug, which is useful for
testing before the plug arrives. Real devices are never controlled by the simulation panel.

## Development

```sh
# Backend (Python 3.14, uv)
cd backend && uv sync && uv run pytest
FILTRATION_DEMO_MODE=1 uv run uvicorn app.main:create_app --factory --port 8000

# Frontend (Node 24)
cd frontend && npm ci && npm run dev        # http://localhost:5173, proxies /api to :8000
npm run build && npx playwright test        # end-to-end tests against demo mode
```

See [docs/design.md](docs/design.md) for how the pieces fit together.

## Credits

- [ha-bambulab](https://github.com/greghesp/ha-bambulab) (MIT) for the Bambu CA certificates bundled
  in `backend/app/certs/bambu_ca.pem`, printer stage ids and model codes, and its documentation of
  printer behaviour.
- [OpenBambuAPI](https://github.com/Doridian/OpenBambuAPI) for documentation of the local MQTT protocol.
- [Shelly Gen2+ API documentation](https://shelly-api-docs.shelly.cloud/gen2/).

## License

MIT. See [LICENSE](LICENSE).
