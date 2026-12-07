# ASCOM Alpaca Safety

@docs/ha-integration-guidelines.md

## This project

- **Domain:** `ascom_alpaca_safety` · `integration_type: hub` · `iot_class: local_push`
- **Purpose:** Observatory safety monitor. Rules on any HA entity (state or attribute, numeric or state comparison)
  are combined in groups (`AND` / `OR`) with unsafe delay, settle time and a watchdog for stale or unavailable data.
  Manual overrides: "Force Unsafe" (survives restarts) and "Manual Safe" (time-limited).
- **Alpaca:** registers itself as a `SafetyMonitor` with **ASCOM Alpaca Server** through
  `hass.data["ascom_alpaca_server_api"]["async_register_device"]` (`ALPACA_SERVER_API_KEY` in `const.py`,
  `after_dependencies: ["ascom_alpaca_server"]`). Without the server it runs standalone (HA entities only).
- **Platforms:** binary_sensor, sensor, switch, button, number (`PLATFORMS` in `const.py`).
- **Key files:** `rules.py` (rule and group evaluation), `coordinator.py` (state, timers, watchdog, events),
  `diagnostics.py` (why safe or unsafe), `entity.py` (base class: one device, pushed state, no polling),
  `data.py` (`entry.runtime_data`: coordinator and the registration with the Server).
- **Minimum HA:** 2026.2.0 (`hacs.json`) · **Python:** 3.14
- **Safety-critical:** a wrong "safe" can damage equipment. When in doubt, the code must report **unsafe**. Every
  change to rule evaluation, timers or the watchdog needs tests for the unsafe path.

## Commands

```powershell
py -3.14 -m pytest           # unit tests (stubs, no HA needed)
.\deploy.ps1 -DryRun         # show the deploy, change nothing
.\deploy.ps1                 # deploy to the test HA and restart it (only when asked)
py -3.14 tests/live_check.py run      # safety chain on the test HA (changes it for a while; only when asked)
py -3.14 tests/live_check.py cleanup  # removes what an interrupted live check left behind
```

## Interface to ASCOM Alpaca Server

Safety uses the registration API of the server (see the server's README, "For Integration Developers"). A change to
how Safety calls it must stay compatible with released server versions, or be agreed with the author and released
together with the server.

## Deviations from the guidelines

- `SAFETY_DRIVER_VERSION` in `const.py` repeats the version: bump it with `manifest.json`.

## Open modernization

- [ ] GitHub releases (none yet; the author publishes them). Needed before any Marketplace distribution.
