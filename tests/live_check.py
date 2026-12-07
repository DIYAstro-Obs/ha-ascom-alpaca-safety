"""Live check of the safety chain on the test Home Assistant: rule -> group -> master -> ASCOM Alpaca Server.

Not a pytest module (the name does not start with test_): it talks to a real system and changes it for a while.

  py -3.14 tests/live_check.py run        the whole check; puts everything back at the end
  py -3.14 tests/live_check.py cleanup    removes what an interrupted run left behind (group, helper state)

What it does:
  1. ASCOM Alpaca Server and Safety are loaded; Manual Safe and Force Unsafe are off (otherwise it stops: it does
     not change your overrides).
  2. Alpaca: the SafetyMonitor is registered, IsSafe agrees with the master sensor, a request from a web page
     (Origin header) is refused.
  3. Rule path: adds the group "Live Check" through the options flow, with a rule on the helper state
     sensor.live_check_rain (set by this script, no integration behind it). Raising it must make the group, the
     master, the reason sensor and Alpaca IsSafe unsafe; lowering it must make them safe again. Times are measured.
  4. Force Unsafe makes everything unsafe; Manual Safe and Skip Settle Time are refused with their messages.
  5. Dome, read only: the Alpaca ShutterStatus matches the cover. OpenShutter is never sent: if the guard failed,
     the roof would open.
  6. Puts everything back (group, helper state, Force Unsafe) and looks for new errors and warnings of the two
     integrations in the log.

The URL and token of Home Assistant come from deployconf.secrets (HA_URL, HA_TOKEN, not in git; another file with
--secrets) and are never printed. The Alpaca server is asked at the host of HA_URL on the port the server's
diagnostics report. The check only operates the entities of Safety and its own helper state; Safety reloads twice
(adding and removing the group), so IsSafe is briefly unavailable to astronomy software.
"""
import argparse
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAFETY = "ascom_alpaca_safety"
SERVER = "ascom_alpaca_server"
STRINGS = json.loads((ROOT / "custom_components" / SAFETY / "strings.json").read_text(encoding="utf-8"))
NAMES = STRINGS["entity"]
MESSAGES = {key: value["message"] for key, value in STRINGS["exceptions"].items()}

GROUP_NAME = "Live Check"
RAIN = "sensor.live_check_rain"
STATE_FILE = ROOT / "tests" / ".live_check_state.json"  # what a run created (not in git)
TIMEOUT = 30  # seconds a state may take to follow
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# What the check itself causes on purpose: the server's warning about the request with an Origin header
EXPECTED_LOG = ("Refused a request of a web page",)


class Refused(Exception):
    """A call that would touch something the check must not touch."""


def load_secrets(path: pathlib.Path) -> dict:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*([^#=\s]+)\s*=\s*(.*?)\s*$", line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


# --- Home Assistant ----------------------------------------------------------------------------------------------
class Ha:
    def __init__(self, secrets_path: pathlib.Path):
        secrets = load_secrets(secrets_path)
        missing = [key for key in ("HA_URL", "HA_TOKEN") if not secrets.get(key)]
        if missing:
            raise SystemExit(f"{secrets_path.name} has no {', '.join(missing)}")
        self.url = secrets["HA_URL"].rstrip("/")
        self._token = secrets["HA_TOKEN"]
        self.allowed: set[str] = set()  # entities the check may operate

    def request(self, method, path, body=None, timeout=60):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.url + path, data=data, method=method,
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                payload, status = response.read(), response.status
        except urllib.error.HTTPError as err:
            payload, status = err.read(), err.code
        text = payload.decode("utf-8", "replace")
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    def template(self, expression):
        status, value = self.request("POST", "/api/template", {"template": expression})
        if status != 200:
            raise RuntimeError(f"template failed: HTTP {status}")
        return value

    def state(self, entity_id):
        status, data = self.request("GET", f"/api/states/{entity_id}")
        return data if status == 200 else None

    def value(self, entity_id):
        state = self.state(entity_id)
        return None if state is None else state["state"]

    def entry(self, domain):
        status, entries = self.request("GET", "/api/config/config_entries/entry")
        if status != 200:
            raise SystemExit(f"cannot list the config entries: HTTP {status} (the token needs an admin user)")
        found = [e for e in entries if e["domain"] == domain]
        return found[0] if found else None

    def diagnostics(self, entry_id):
        status, data = self.request("GET", f"/api/diagnostics/config_entry/{entry_id}")
        return data.get("data") if status == 200 and isinstance(data, dict) else None

    def entities(self, domain):
        return self.template("{{ integration_entities('%s') | list | tojson }}" % domain)

    def service(self, domain, name, entity_id):
        if entity_id not in self.allowed:
            raise Refused(f"{entity_id} is not an entity this check may operate")
        return self.request("POST", f"/api/services/{domain}/{name}", {"entity_id": entity_id})

    def set_helper(self, value):
        """The helper state of the rule: a state without an integration, written by this script only."""
        return self.request("POST", f"/api/states/{RAIN}", {"state": str(value), "attributes": {"friendly_name": "Live check rain"}})

    def _core_log(self):
        """The recent lines of the Home Assistant log. Home Assistant OS writes it to the journal and has no
        /api/error_log: then the Supervisor's core log, through Home Assistant's proxy (admin token)."""
        status, text = self.request("GET", "/api/error_log")
        if status == 200 and isinstance(text, str):
            return text
        req = urllib.request.Request(
            self.url + "/api/hassio/core/logs",
            headers={"Authorization": f"Bearer {self._token}", "Accept": "text/plain", "Range": "entries=:-3000:"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError):
            return None

    def log_lines(self):
        """Errors and warnings logged by Safety and the Server (not the loader's note on custom integrations)."""
        text = self._core_log()
        if text is None:
            return None
        lines = set()
        for line in text.splitlines():
            line = ANSI.sub("", line)
            if (f"[custom_components.{SAFETY}" in line or f"[custom_components.{SERVER}" in line) and (
                " ERROR " in line or " WARNING " in line
            ) and not any(expected in line for expected in EXPECTED_LOG):
                lines.add(line)
        return lines


def wait(predicate, timeout=TIMEOUT, step=0.25):
    """Seconds until predicate() is true, or None."""
    start = time.time()
    while time.time() - start < timeout:
        if predicate():
            return time.time() - start
        time.sleep(step)
    return None


# --- Alpaca -------------------------------------------------------------------------------------------------------
class Alpaca:
    def __init__(self, host, port):
        self.base = f"http://{host}:{port}"
        self.transaction = 0

    def get(self, path, headers=None):
        self.transaction += 1
        sep = "&" if "?" in path else "?"
        req = urllib.request.Request(f"{self.base}{path}{sep}ClientID=4711&ClientTransactionID={self.transaction}", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, None
        except OSError as err:
            return None, str(err)

    def devices(self):
        status, data = self.get("/management/v1/configureddevices")
        return data.get("Value", []) if status == 200 and data else []

    def number_of(self, device_type, name=None):
        for device in self.devices():
            if device.get("DeviceType", "").lower() == device_type.lower() and (name is None or device.get("DeviceName") == name):
                return device.get("DeviceNumber")
        return None

    def value(self, device_type, number, prop):
        status, data = self.get(f"/api/v1/{device_type}/{number}/{prop}")
        if status == 200 and data and data.get("ErrorNumber") == 0:
            return data.get("Value")
        return None


# --- report --------------------------------------------------------------------------------------------------------
class Report:
    def __init__(self):
        self.rows = []

    def add(self, area, name, ok, detail=""):
        self.rows.append((area, name, ok))
        print(f"  [{'ok ' if ok else 'FAIL'}] {area}: {name}" + (f"  ({detail})" if detail else ""), flush=True)
        return ok

    def info(self, area, text):
        print(f"  [info] {area}: {text}", flush=True)

    def finish(self):
        failed = [r for r in self.rows if not r[2]]
        print(f"\n{len(self.rows) - len(failed)} ok, {len(failed)} failed")
        return 1 if failed else 0


def seconds(value):
    return "no change" if value is None else f"{value:.1f} s"


def by_name(ha, entities, platform, key, extra=None):
    """The entity of Safety whose friendly name ends with its translated name."""
    name = NAMES[platform][key]["name"].format(**(extra or {}))
    for entity_id in entities:
        if entity_id.startswith(platform + "."):
            state = ha.state(entity_id)
            if state and str(state["attributes"].get("friendly_name", "")).endswith(name):
                return entity_id
    return None


# --- the options flow of Safety ----------------------------------------------------------------------------------
class OptionsFlow:
    def __init__(self, ha, entry_id):
        self.ha = ha
        status, self.step = ha.request("POST", "/api/config/config_entries/options/flow", {"handler": entry_id})
        if status != 200:
            raise RuntimeError(f"cannot open the options flow: HTTP {status}")
        self.flow_id = self.step["flow_id"]

    def send(self, data):
        status, self.step = self.ha.request("POST", f"/api/config/config_entries/options/flow/{self.flow_id}", data)
        if status != 200:
            raise RuntimeError(f"options flow step failed: HTTP {status} {str(self.step)[:200]}")
        if self.step.get("errors"):
            raise RuntimeError(f"options flow refused the input: {self.step['errors']}")
        return self.step

    def abort(self):
        self.ha.request("DELETE", f"/api/config/config_entries/options/flow/{self.flow_id}")

    def menu_value(self, prefix_label):
        """The value of the menu option whose label starts with ``prefix_label`` (None if there is none)."""
        for field in self.step.get("data_schema", []):
            options = field.get("selector", {}).get("select", {}).get("options", [])
            for option in options:
                if isinstance(option, dict) and str(option.get("label", "")).startswith(prefix_label):
                    return option["value"]
        return None


def add_group(ha, entry_id):
    flow = OptionsFlow(ha, entry_id)
    try:
        flow.send({"menu": "add_group"})
        flow.send({"group_name": GROUP_NAME, "group_logic": "OR", "settle_time": 0})
        flow.send({"menu": "add_rule"})
        flow.send({"entity_id": RAIN})
        if flow.step.get("step_id") == "rule_source":
            flow.send({"attribute": "__state__"})
        flow.send({"operator": ">", "threshold": "0.5", "unsafe_delay": 0, "unavailable_delay": 0, "watchdog_timeout": 0})
        flow.send({"menu": "back"})
    except BaseException:
        flow.abort()
        raise
    return flow.step.get("type") == "create_entry"


def remove_group(ha, entry_id):
    """Delete the group "Live Check" if there is one. True when it is gone."""
    flow = OptionsFlow(ha, entry_id)
    try:
        value = flow.menu_value(f"\U0001f4cb {GROUP_NAME} (")
        if value is None:
            flow.abort()
            return True
        flow.send({"menu": value})
        flow.send({"menu": "delete_group"})
        flow.send({"confirm": True})
    except BaseException:
        flow.abort()
        raise
    return flow.step.get("type") == "create_entry"


def wait_loaded(ha, domain, timeout=60):
    return wait(lambda: (ha.entry(domain) or {}).get("state") == "loaded", timeout, 1)


# --- the check -------------------------------------------------------------------------------------------------------
def run(ha: Ha) -> int:
    report = Report()
    safety, server = ha.entry(SAFETY), ha.entry(SERVER)
    if not report.add("setup", "Safety is loaded", bool(safety) and safety["state"] == "loaded"):
        return report.finish()
    if not report.add("setup", "ASCOM Alpaca Server is loaded", bool(server) and server["state"] == "loaded"):
        return report.finish()

    safety_diag = ha.diagnostics(safety["entry_id"]) or {}
    server_diag = ha.diagnostics(server["entry_id"]) or {}
    report.add("setup", "diagnostics of both can be downloaded", bool(safety_diag) and bool(server_diag))
    state = safety_diag.get("state", {})
    if state.get("manual_safe") or state.get("force_unsafe"):
        print("\nManual Safe or Force Unsafe is on: switch it off for the check (it does not change your overrides).")
        return 2

    host = urllib.parse.urlparse(ha.url).hostname
    port = server_diag.get("server", {}).get("port")
    alpaca = Alpaca(host, port)
    number = alpaca.number_of("SafetyMonitor", "ASCOM Alpaca Safety")
    if not report.add("alpaca", "Safety is registered as a SafetyMonitor", number is not None, f"port {port}"):
        return report.finish()

    entities = ha.entities(SAFETY)
    master = by_name(ha, entities, "binary_sensor", "observatory_safety")
    reason = by_name(ha, entities, "sensor", "reason")
    force_unsafe = by_name(ha, entities, "switch", "force_unsafe")
    manual_safe = by_name(ha, entities, "switch", "manual_safe")
    skip_settle = by_name(ha, entities, "button", "skip_settle_time")
    found = all((master, reason, force_unsafe, manual_safe, skip_settle))
    if not report.add("setup", "the entities of Safety are found by their translated names", found):
        return report.finish()
    ha.allowed = {force_unsafe, manual_safe, skip_settle}

    def is_safe():
        return alpaca.value("safetymonitor", number, "issafe")

    master_safe_at_start = ha.value(master) == "off"
    report.add("alpaca", "IsSafe agrees with the master sensor", is_safe() == master_safe_at_start,
               f"master {ha.value(master)}, IsSafe {is_safe()}")
    if not master_safe_at_start:
        report.info("setup", "the master is unsafe now (real conditions): the check cannot see it turn safe")
    status, _ = alpaca.get(f"/api/v1/safetymonitor/{number}/issafe", headers={"Origin": "http://example.invalid"})
    report.add("alpaca", "a request from a web page (Origin) is refused", status == 403, f"HTTP {status}")

    # After a reload every group is unsafe until its settle time has passed: wait for the longest one
    settle = max((int(g.get("settle_time", 0)) for g in safety_diag.get("options", {}).get("groups", [])), default=0)

    log_before = ha.log_lines()
    STATE_FILE.write_text(json.dumps({"helper": RAIN, "group": GROUP_NAME}), encoding="utf-8")
    try:
        rule_path(ha, report, safety, alpaca, number, master, reason, master_safe_at_start, settle)
        overrides(ha, report, alpaca, number, master, force_unsafe, manual_safe, skip_settle, master_safe_at_start)
        dome(ha, report, alpaca, server_diag, master)
    finally:
        cleanup(ha, report, force_unsafe)

    log_after = ha.log_lines()
    if log_before is None or log_after is None:
        report.info("log", "the log cannot be read (neither /api/error_log nor the Supervisor's core log)")
    else:
        new = sorted(log_after - log_before)
        report.add("log", "no new errors or warnings of Safety and Server", not new, f"{len(new)} new")
        for line in new[:10]:
            print("      ", line[:200])
    return report.finish()


def rule_path(ha, report, safety, alpaca, number, master, reason, master_safe_at_start, settle=0):
    def is_safe():
        return alpaca.value("safetymonitor", number, "issafe")

    ha.set_helper(0)
    report.add("rule", "the group is added through the options flow", add_group(ha, safety["entry_id"]))
    report.add("rule", "Safety reloads", wait_loaded(ha, SAFETY) is not None)
    group = None

    def find_group():
        nonlocal group
        group = by_name(ha, ha.entities(SAFETY), "binary_sensor", "group", {"group_name": GROUP_NAME})
        return group

    report.add("rule", "the group sensor is there, with its translated name", wait(find_group, TIMEOUT, 1) is not None, group or "")
    if not group:
        return
    registered = wait(lambda: alpaca.number_of("SafetyMonitor", "ASCOM Alpaca Safety") is not None, TIMEOUT, 1)
    report.add("rule", "after the reload Safety is registered with the server again", registered is not None)
    report.add("rule", "the group is safe while the rule does not trigger", wait(lambda: ha.value(group) == "off") is not None)
    if master_safe_at_start:
        took = wait(lambda: ha.value(master) == "off", settle + TIMEOUT, 1)
        report.add("rule", "after the reload the other groups settle and the master is safe again", took is not None,
                   f"{seconds(took)}, longest settle time {settle} s")

    started = time.time()
    ha.set_helper(1)
    group_took = wait(lambda: ha.value(group) == "on")
    master_took = wait(lambda: ha.value(master) == "on")
    alpaca_took = wait(lambda: is_safe() is False)
    report.add("rule", "the rule makes the group unsafe", group_took is not None, seconds(group_took))
    report.add("rule", "the master follows", master_took is not None, seconds(master_took))
    report.add("rule", "Alpaca IsSafe is false", alpaca_took is not None, f"{time.time() - started:.1f} s after the change")
    report.add("rule", "the reason names the group", GROUP_NAME in str(ha.value(reason)), str(ha.value(reason)))

    started = time.time()
    ha.set_helper(0)
    report.add("rule", "the group turns safe again", wait(lambda: ha.value(group) == "off") is not None)
    if master_safe_at_start:
        report.add("rule", "the master turns safe again", wait(lambda: ha.value(master) == "off") is not None)
        took = wait(lambda: is_safe() is True)
        report.add("rule", "Alpaca IsSafe is true again", took is not None, f"{time.time() - started:.1f} s after the change")


def overrides(ha, report, alpaca, number, master, force_unsafe, manual_safe, skip_settle, master_safe_at_start):
    def is_safe():
        return alpaca.value("safetymonitor", number, "issafe")

    started = time.time()
    ha.service("switch", "turn_on", force_unsafe)
    report.add("override", "Force Unsafe makes the master unsafe", wait(lambda: ha.value(master) == "on") is not None)
    took = wait(lambda: is_safe() is False)
    report.add("override", "and Alpaca IsSafe false", took is not None, f"{time.time() - started:.1f} s")

    status, text = ha.service("switch", "turn_on", manual_safe)
    report.add("override", "Manual Safe is refused while Force Unsafe is on",
               status == 400 and MESSAGES["manual_safe_blocked"].rstrip(".") in str(text), f"HTTP {status}")
    report.add("override", "Manual Safe stays off", ha.value(manual_safe) == "off")
    status, text = ha.service("button", "press", skip_settle)
    report.add("override", "Skip Settle Time is refused while Force Unsafe is on",
               status == 400 and MESSAGES["skip_settle_blocked"].rstrip(".") in str(text), f"HTTP {status}")

    started = time.time()
    ha.service("switch", "turn_off", force_unsafe)
    if master_safe_at_start:
        report.add("override", "without Force Unsafe the master is safe again", wait(lambda: ha.value(master) == "off") is not None)
        took = wait(lambda: is_safe() is True)
        report.add("override", "and Alpaca IsSafe true", took is not None, f"{time.time() - started:.1f} s")


def expected_shutter(state):
    """ASCOM ShutterStatus the server should report for the cover, as the server derives it: the position decides,
    a cover between its limits is "error" (0 open, 1 closed, 2 opening, 3 closing, 4 error)."""
    if state is None or state["state"] in ("unavailable", "unknown"):
        return 4
    if state["state"] in ("opening", "closing"):
        return 2 if state["state"] == "opening" else 3
    position = state["attributes"].get("current_position")
    if position is not None:
        return 0 if float(position) >= 100 else 1 if float(position) <= 0 else 4
    return {"open": 0, "closed": 1}.get(state["state"], 4)


def dome(ha, report, alpaca, server_diag, master):
    options = server_diag.get("options", {})
    cover = options.get("dome_cover_entity")
    number = alpaca.number_of("Dome")
    if not cover or number is None:
        report.info("dome", "no dome configured in the server: skipped")
        return
    state = ha.state(cover)
    expected = expected_shutter(state)
    actual = alpaca.value("dome", number, "shutterstatus")
    position = (state or {}).get("attributes", {}).get("current_position")
    report.add("dome", "ShutterStatus matches the cover (read only)", actual == expected,
               f"{(state or {}).get('state')}, position {position} -> {actual}")
    guard = options.get("dome_safety_entity")
    if options.get("dome_read_only"):
        report.info("dome", "the dome is read only: OpenShutter is refused in any case")
    elif not guard:
        report.info("dome", "no safety entity for the dome: OpenShutter is not tied to Safety")
    elif guard != master:
        report.info("dome", f"OpenShutter follows {guard}, not the master {master}: Force Unsafe does not stop it")
    else:
        report.info("dome", "OpenShutter follows the master")


def cleanup(ha, report=None, force_unsafe=None):
    """Remove the group and the helper state; Force Unsafe off if this run switched it on."""
    def note(name, ok, detail=""):
        if report:
            report.add("cleanup", name, ok, detail)
        else:
            print(f"  [{'ok ' if ok else 'FAIL'}] cleanup: {name}" + (f"  ({detail})" if detail else ""))

    safety = ha.entry(SAFETY)
    if force_unsafe and ha.value(force_unsafe) == "on":
        ha.service("switch", "turn_off", force_unsafe)
    if safety:
        try:
            note("the group is removed", remove_group(ha, safety["entry_id"]))
            note("Safety reloads", wait_loaded(ha, SAFETY) is not None)
        except Exception as err:
            note("the group is removed", False, str(err)[:200])
    status, _ = ha.request("DELETE", f"/api/states/{RAIN}")
    note("the helper state is removed", status in (200, 404), f"HTTP {status}")
    if STATE_FILE.exists():
        STATE_FILE.unlink()


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["run", "cleanup"])
    parser.add_argument("--secrets", type=pathlib.Path, default=ROOT / "deployconf.secrets")
    args = parser.parse_args()
    ha = Ha(args.secrets)
    if args.what == "cleanup":
        cleanup(ha)
        return 0
    return run(ha)


if __name__ == "__main__":
    sys.exit(main())
