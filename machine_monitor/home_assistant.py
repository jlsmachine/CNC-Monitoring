"""Home Assistant MQTT Auto-Discovery publisher (strictly read-only, stdlib only).

Publishes machine live state, active cycle progress/ETA, daily production and
utilization, alarms, tool life, Bambu Lab printer metrics, and shop-wide
totals/weekly record to an MQTT broker using Home Assistant MQTT Discovery.

Settings live in `<data_dir>/home_assistant.json` (0600 permissions on POSIX),
never in `config.toml` or Git. This module only reads from `Store` and never
touches machine drivers or controls.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Optional

from .mqtt_client import MqttClient, MqttError

log = logging.getLogger("home_assistant")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "host": "",
    "port": 1883,
    "tls": False,
    "tls_insecure": False,
    "username": "",
    "password": "",
    "base_topic": "cnc_monitoring",
    "discovery_prefix": "homeassistant",
    "publish_interval_s": 5,
    "shop_name": "CNC Shop",
    "dashboard_url": "",
}

STATE_LABELS: dict[str, str] = {
    "RUNNING": "Running",
    "SETUP": "Setup / MDI",
    "WARMUP": "Warm-up",
    "PAUSED": "Paused",
    "WAITING": "Waiting for operator",
    "WAIT_ROBOT": "Waiting for robot",
    "IDLE": "Stationary",
    "ALARM": "Alarm",
    "OFFLINE": "Offline",
}

MAX_STATE_STR_LEN = 250
STALE_AFTER_S = 30.0
MIN_BACKOFF_S = 2.0
MAX_BACKOFF_S = 60.0

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")


def safe_id(mid: str) -> str:
    """Sanitize a machine ID for MQTT topic segments and HA identifiers."""
    cleaned = _SAFE_ID_RE.sub("_", str(mid or "")).strip("_")
    return cleaned or "machine"


def _trunc(val: Optional[str], limit: int = MAX_STATE_STR_LEN) -> Optional[str]:
    if val is None:
        return None
    s = str(val)
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 3)] + "..."


def _is_bambu(control: Optional[str]) -> bool:
    c = str(control or "").strip().lower()
    return c in ("bambu", "bambulab") or c.startswith("bambu ") or c.startswith("bambu·") or c.startswith("bambu-")


def _manufacturer(control: Optional[str]) -> str:
    c = str(control or "").strip().lower()
    if c.startswith(("fanuc", "focas")):
        return "FANUC"
    if c.startswith(("siemens", "sinumerik", "opcua")):
        return "SIEMENS"
    if c.startswith(("heidenhain", "tnc", "lsv2", "dnc")):
        return "HEIDENHAIN"
    if c.startswith(("dmgmdc", "dmg", "mdc")):
        return "DMG MORI"
    if c.startswith("haas"):
        return "Haas"
    if c.startswith(("mtconnect", "mtc")):
        return "MTConnect"
    if _is_bambu(c):
        return "Bambu Lab"
    return "CNC-Monitoring"


def _parse_int(name: str, val: Any, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"{name} must be an integer between {lo} and {hi}")
    if isinstance(val, float) and not val.is_integer():
        raise ValueError(f"{name} must be an integer between {lo} and {hi}")
    try:
        iv = int(val)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer between {lo} and {hi}")
    if not (lo <= iv <= hi):
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return iv


def _validate_topic(name: str, val: Any) -> str:
    if not isinstance(val, str):
        val = "" if val is None else str(val)
    if not val or any(ch.isspace() for ch in val):
        raise ValueError(f"{name} must not be empty or contain whitespace")
    if "+" in val or "#" in val:
        raise ValueError(f"{name} must not contain MQTT wildcards (+ or #)")
    cleaned = val.strip("/")
    if not cleaned or "//" in cleaned:
        raise ValueError(f"{name} must be a valid MQTT topic prefix")
    return cleaned


def _validate_host(host: str, required: bool) -> str:
    if any(ch.isspace() for ch in host):
        raise ValueError("host must not contain whitespace")
    if required and not host:
        raise ValueError("MQTT broker host is required")
    return host


def _is_valid_http_url(url: str) -> bool:
    if not url or any(ch.isspace() for ch in url):
        return False
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _validate_dashboard_url(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if not _is_valid_http_url(s):
        raise ValueError("dashboard_url must be a valid http:// or https:// URL")
    return s.rstrip("/")


def _parse_layer(extra: dict) -> tuple[Optional[int], Optional[int]]:
    """Extract (current_layer, total_layers) from Bambu extra dict."""
    cur = extra.get("current_layer")
    tot = extra.get("total_layers")
    if cur is not None or tot is not None:
        try:
            cur_i = int(cur) if cur is not None else None
        except (TypeError, ValueError):
            cur_i = None
        try:
            tot_i = int(tot) if tot is not None else None
        except (TypeError, ValueError):
            tot_i = None
        return cur_i, tot_i
    raw = extra.get("layer")
    if isinstance(raw, str) and "/" in raw:
        parts = raw.split("/", 1)
        try:
            return int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            return None, None
    return None, None


def _iso_utc(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()


def _discovery_topic(discovery_prefix: str, component: str, object_id: str) -> str:
    return f"{discovery_prefix}/{component}/cnc_monitoring/{object_id}/config"


# -------------------------------------------------------------------- publisher
class HomeAssistantPublisher:
    """Background MQTT Auto-Discovery publisher for Home Assistant."""

    def __init__(
        self,
        store,
        data_dir: str,
        active: Optional[Callable[[], Any]] = None,
        version: str = "",
    ):
        self.store = store
        self.data_dir = data_dir
        self.active = active
        self.version = str(version or "")
        self.path = os.path.join(data_dir, "home_assistant.json")

        self.lock = threading.Lock()
        self.cfg: dict[str, Any] = self._load()
        self._status: dict[str, Any] = {
            "connected": False,
            "last_publish_ts": None,
            "last_error": "",
            "published_machines": 0,
        }

        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._config_version = 0
        self._applied_config_version = -1
        self._need_reconcile = False
        self._need_rediscover = False

        # Worker-thread-owned runtime state
        self._client: Optional[MqttClient] = None
        self._connected_base_topic: str = self.cfg["base_topic"]
        self._published_discovery: dict[str, set[str]] = {}
        self._published_state_topics: dict[str, str] = {}
        self._machine_meta: dict[str, tuple[str, str]] = {}
        self._last_change_key: dict[str, tuple] = {}
        self._last_periodic_publish: float = 0.0
        self._last_change_check: float = 0.0
        self._backoff_s: float = MIN_BACKOFF_S

    # ------------------------------------------------------------------ settings
    def _load(self) -> dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                return {**DEFAULTS, **loaded}
        except (OSError, ValueError):
            pass
        return dict(DEFAULTS)

    def _merge_and_validate(self, raw: Optional[dict], *, require_host_always: bool = False) -> dict[str, Any]:
        if raw is not None and not isinstance(raw, dict):
            raise ValueError("settings payload must be a JSON object")
        inp = raw or {}
        with self.lock:
            c = dict(self.cfg)

        for k in ("enabled", "tls", "tls_insecure"):
            if k in inp:
                c[k] = bool(inp[k])

        if "host" in inp:
            c["host"] = str(inp["host"] or "").strip()
        if "port" in inp:
            c["port"] = _parse_int("port", inp["port"], 1, 65535)
        else:
            c["port"] = _parse_int("port", c["port"], 1, 65535)

        if "publish_interval_s" in inp:
            c["publish_interval_s"] = _parse_int("publish_interval_s", inp["publish_interval_s"], 1, 300)
        else:
            c["publish_interval_s"] = _parse_int("publish_interval_s", c["publish_interval_s"], 1, 300)

        if "username" in inp:
            c["username"] = str(inp["username"] or "").strip()

        if inp.get("clear_password") or inp.get("password_clear"):
            c["password"] = ""
        elif inp.get("password"):
            c["password"] = str(inp["password"])

        if "base_topic" in inp:
            c["base_topic"] = _validate_topic("base_topic", inp["base_topic"])
        else:
            c["base_topic"] = _validate_topic("base_topic", c["base_topic"])

        if "discovery_prefix" in inp:
            c["discovery_prefix"] = _validate_topic("discovery_prefix", inp["discovery_prefix"])
        else:
            c["discovery_prefix"] = _validate_topic("discovery_prefix", c["discovery_prefix"])

        if "shop_name" in inp:
            c["shop_name"] = str(inp["shop_name"] or "").strip() or DEFAULTS["shop_name"]
        elif not c.get("shop_name"):
            c["shop_name"] = DEFAULTS["shop_name"]

        if "dashboard_url" in inp:
            c["dashboard_url"] = _validate_dashboard_url(inp["dashboard_url"])
        else:
            c["dashboard_url"] = _validate_dashboard_url(c.get("dashboard_url"))

        c["host"] = _validate_host(c["host"], required=(require_host_always or bool(c["enabled"])))
        return c

    def _write_cfg(self, c: dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(c, f, indent=1)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    def settings(self) -> dict[str, Any]:
        """Return config copy with password masked, plus live status dict."""
        with self.lock:
            c = dict(self.cfg)
            st = dict(self._status)
        pwd_set = bool(c.get("password"))
        c["password"] = ""
        c["password_set"] = pwd_set
        c["status"] = st
        return c

    def save(self, raw: dict) -> dict[str, Any]:
        """Validate, persist, and immediately apply new Home Assistant settings."""
        c = self._merge_and_validate(raw, require_host_always=False)
        with self.lock:
            self._write_cfg(c)
            self.cfg = c
            self._config_version += 1
            if not c["enabled"]:
                self._status["last_error"] = ""
        self._wake.set()
        return self.settings()

    def test(self, raw: Optional[dict] = None) -> dict[str, Any]:
        """Test connectivity to the MQTT broker without writing any retained state."""
        c = self._merge_and_validate(raw, require_host_always=True)
        host, port = c["host"], c["port"]
        cid = f"cnc-monitoring-test-{os.getpid()}-{int(time.time()) & 0xFFFF:04x}"
        client = MqttClient(
            host,
            port,
            client_id=cid,
            username=c["username"],
            password=c["password"],
            keepalive=30,
            clean_session=True,
            tls=c["tls"],
            tls_insecure=c["tls_insecure"],
            timeout=8.0,
        )
        try:
            client.connect()
            client.disconnect()
        except MqttError as e:
            raise ValueError(str(e)) from e
        except Exception as e:
            raise ValueError(f"Connection test failed for {host}:{port}: {e}") from e
        return {"ok": True, "detail": f"Connected to {host}:{port}"}

    def refresh_machines(self) -> None:
        """Wake worker thread to immediately reconcile machine discovery configs."""
        with self.lock:
            self._need_reconcile = True
        self._wake.set()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Start the background publisher thread (idempotent)."""
        with self.lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            th = threading.Thread(target=self._run, daemon=True, name="home-assistant")
            self._thread = th
        th.start()

    def stop(self) -> None:
        """Publish offline availability, disconnect cleanly, and stop worker thread."""
        self._stop.set()
        self._wake.set()
        with self.lock:
            th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=5.0)
        with self.lock:
            self._thread = None
            self._status["connected"] = False

    # ------------------------------------------------------------------ discovery builders
    def _shop_device(self, cfg: dict[str, Any]) -> dict[str, Any]:
        dev: dict[str, Any] = {
            "identifiers": ["cnc_monitoring_shop"],
            "name": cfg.get("shop_name") or DEFAULTS["shop_name"],
            "manufacturer": "CNC-Monitoring",
            "model": "Shop Monitor",
        }
        if self.version:
            dev["sw_version"] = self.version
        url = str(cfg.get("dashboard_url") or "").strip().rstrip("/")
        if _is_valid_http_url(url):
            dev["configuration_url"] = url
        return dev

    def _machine_device(self, cfg: dict[str, Any], m: dict[str, Any]) -> dict[str, Any]:
        mid = m["id"]
        sid = safe_id(mid)
        control = m.get("control") or "CNC"
        dev: dict[str, Any] = {
            "identifiers": [f"cnc_monitoring_{sid}"],
            "via_device": "cnc_monitoring_shop",
            "name": m.get("name") or mid,
            "manufacturer": _manufacturer(control),
            "model": control,
        }
        url = str(cfg.get("dashboard_url") or "").strip().rstrip("/")
        if _is_valid_http_url(url):
            dev["configuration_url"] = f"{url}/?machine={urllib.parse.quote(mid, safe='')}"
        return dev

    def build_shop_discovery(self, cfg: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        """Build (discovery_topic, payload_dict) pairs for the Shop/Hub device."""
        base = cfg["base_topic"]
        prefix = cfg["discovery_prefix"]
        state_topic = f"{base}/shop/state"
        avail_topic = f"{base}/status"
        device = self._shop_device(cfg)

        specs = [
            ("sensor", "machines_total", "Machines Total",
             {"state_class": "measurement", "icon": "mdi:factory"}),
            ("sensor", "machines_running", "Machines Running",
             {"state_class": "measurement", "icon": "mdi:play-circle"}),
            ("sensor", "machines_waiting", "Machines Waiting",
             {"state_class": "measurement", "icon": "mdi:clock-alert"}),
            ("sensor", "machines_alarm", "Machines in Alarm",
             {"state_class": "measurement", "icon": "mdi:alert-circle"}),
            ("sensor", "machines_offline", "Machines Offline",
             {"state_class": "measurement", "icon": "mdi:lan-disconnect"}),
            ("sensor", "shop_parts_today", "Parts Today",
             {"state_class": "total_increasing", "unit_of_measurement": "parts", "icon": "mdi:counter"}),
            ("sensor", "week_running_hours", "Week Running Hours",
             {"device_class": "duration", "state_class": "total_increasing", "unit_of_measurement": "h",
              "icon": "mdi:timer-outline"}),
            ("sensor", "week_record_hours", "Week Record Hours",
             {"device_class": "duration", "unit_of_measurement": "h", "icon": "mdi:trophy-outline"}),
            ("binary_sensor", "week_record_beaten", "Week Record Beaten",
             {"payload_on": "ON", "payload_off": "OFF", "icon": "mdi:trophy"}),
        ]

        out: list[tuple[str, dict[str, Any]]] = []
        for comp, key, label, extra in specs:
            obj_id = f"shop_{key}"
            topic = _discovery_topic(prefix, comp, obj_id)
            payload: dict[str, Any] = {
                "name": label,
                "unique_id": f"cnc_monitoring_{obj_id}",
                "state_topic": state_topic,
                "value_template": f"{{{{ value_json.{key} }}}}",
                "availability_topic": avail_topic,
                "payload_available": "online",
                "payload_not_available": "offline",
                "device": device,
                **extra,
            }
            out.append((topic, payload))
        return out

    def build_machine_discovery(self, cfg: dict[str, Any], m: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        """Build (discovery_topic, payload_dict) pairs for a single machine."""
        base = cfg["base_topic"]
        prefix = cfg["discovery_prefix"]
        sid = safe_id(m["id"])
        state_topic = f"{base}/machine/{sid}/state"
        avail_topic = f"{base}/status"
        device = self._machine_device(cfg, m)

        specs: list[tuple[str, str, str, dict[str, Any]]] = [
            # 1. Live status & cycle
            ("sensor", "state", "State", {"icon": "mdi:state-machine"}),
            ("sensor", "mode", "Mode", {"icon": "mdi:cog-outline"}),
            ("sensor", "program", "Program", {"icon": "mdi:file-code-outline"}),
            ("sensor", "subprogram", "Subprogram", {"icon": "mdi:file-tree-outline"}),
            ("sensor", "cycle_elapsed", "Cycle Elapsed",
             {"device_class": "duration", "unit_of_measurement": "s", "state_class": "measurement",
              "icon": "mdi:timer-sand"}),
            ("sensor", "cycle_progress", "Cycle Progress",
             {"unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:progress-clock"}),
            ("sensor", "cycle_eta", "Cycle ETA",
             {"device_class": "timestamp", "icon": "mdi:clock-check-outline"}),
            ("binary_sensor", "running", "Running",
             {"device_class": "running", "payload_on": "ON", "payload_off": "OFF"}),
            ("binary_sensor", "online", "Online",
             {"device_class": "connectivity", "payload_on": "ON", "payload_off": "OFF"}),
            ("binary_sensor", "waiting", "Waiting",
             {"device_class": "problem", "payload_on": "ON", "payload_off": "OFF",
              "json_attributes_topic": state_topic,
              "json_attributes_template": "{{ {'waiting_for': value_json.waiting_for} | tojson }}"}),
            # 2. Production & utilization (today local midnight..now)
            ("sensor", "parts_today", "Parts Today",
             {"state_class": "total_increasing", "unit_of_measurement": "parts", "icon": "mdi:counter"}),
            ("sensor", "completed_today", "Completed Cycles Today",
             {"state_class": "total_increasing", "unit_of_measurement": "cycles",
              "icon": "mdi:check-circle-outline"}),
            ("sensor", "aborted_today", "Aborted Cycles Today",
             {"state_class": "total_increasing", "unit_of_measurement": "cycles",
              "icon": "mdi:close-circle-outline"}),
            ("sensor", "utilization_today", "Utilization Today",
             {"state_class": "measurement", "unit_of_measurement": "%", "icon": "mdi:gauge"}),
            ("sensor", "running_hours_today", "Running Hours Today",
             {"device_class": "duration", "state_class": "total_increasing", "unit_of_measurement": "h",
              "icon": "mdi:clock-outline"}),
            # 3. Alarms
            ("binary_sensor", "alarm", "Alarm",
             {"device_class": "problem", "payload_on": "ON", "payload_off": "OFF"}),
            ("sensor", "alarm_count", "Active Alarms",
             {"state_class": "measurement", "icon": "mdi:alert-outline"}),
            ("sensor", "active_alarm", "Active Alarm", {"icon": "mdi:alert-box-outline"}),
            # 4. Tools & tool life
            ("sensor", "tool", "Tool", {"icon": "mdi:tools"}),
            ("sensor", "tool_life_left", "Tool Life Left",
             {"state_class": "measurement", "unit_of_measurement": "parts", "icon": "mdi:wrench-clock"}),
            ("binary_sensor", "tool_life_expired", "Tool Life Expired",
             {"device_class": "problem", "payload_on": "ON", "payload_off": "OFF"}),
        ]

        # 5. Bambu Lab extras (ONLY when control == "bambu")
        if _is_bambu(m.get("control")):
            specs.extend([
                ("sensor", "nozzle_temp", "Nozzle Temperature",
                 {"device_class": "temperature", "state_class": "measurement", "unit_of_measurement": "°C"}),
                ("sensor", "bed_temp", "Bed Temperature",
                 {"device_class": "temperature", "state_class": "measurement", "unit_of_measurement": "°C"}),
                ("sensor", "print_progress", "Print Progress",
                 {"state_class": "measurement", "unit_of_measurement": "%", "icon": "mdi:percent"}),
                ("sensor", "current_layer", "Current Layer",
                 {"state_class": "measurement", "icon": "mdi:layers-outline"}),
                ("sensor", "total_layers", "Total Layers",
                 {"state_class": "measurement", "icon": "mdi:layers"}),
            ])

        out: list[tuple[str, dict[str, Any]]] = []
        for comp, key, label, extra in specs:
            obj_id = f"{sid}_{key}"
            topic = _discovery_topic(prefix, comp, obj_id)
            payload: dict[str, Any] = {
                "name": label,
                "unique_id": f"cnc_monitoring_{obj_id}",
                "state_topic": state_topic,
                "value_template": f"{{{{ value_json.{key} }}}}",
                "availability_topic": avail_topic,
                "payload_available": "online",
                "payload_not_available": "offline",
                "device": device,
                **extra,
            }
            out.append((topic, payload))
        return out

    # ------------------------------------------------------------------ state builders
    def _active_machines(self) -> list[dict[str, Any]]:
        machines = self.store.machines()
        if self.active is not None:
            watched = set(self.active())
            machines = [m for m in machines if m["id"] in watched]
        return machines

    def build_machine_state(
        self,
        m: dict[str, Any],
        sm: dict[str, Any],
        now: float,
    ) -> tuple[dict[str, Any], str]:
        """Build state payload dict for a machine and return (payload, effective_state_code)."""
        mid = m["id"]
        control = m.get("control") or ""
        bambu = _is_bambu(control)
        live = m.get("live") or {}
        extra = live.get("extra") if isinstance(live.get("extra"), dict) else {}

        updated_ts = m.get("updated_ts") or 0
        stale = (now - updated_ts) > STALE_AFTER_S if updated_ts else True
        raw_state = live.get("state")
        eff_state = "OFFLINE" if (stale or not raw_state) else str(raw_state)
        is_online = eff_state != "OFFLINE" and bool(live.get("online", True))
        if not is_online:
            eff_state = "OFFLINE"

        # 1. Live status & cycle
        state_label = _trunc(STATE_LABELS.get(eff_state, eff_state.title()))
        mode = _trunc(live.get("mode") or "UNKNOWN") if is_online else None
        program = _trunc(live.get("program")) if (is_online and live.get("program")) else None
        cur_prog = live.get("current_program")
        subprogram = _trunc(cur_prog) if (is_online and cur_prog and cur_prog != live.get("program")) else None

        in_cycle = bool(is_online and live.get("cycle_start"))
        cycle_elapsed: Optional[float] = None
        cycle_progress: Optional[float] = None
        cycle_eta: Optional[str] = None
        if in_cycle:
            elapsed = max(0.0, now - float(live["cycle_start"]) - float(live.get("cycle_wait_s") or 0.0))
            cycle_elapsed = round(elapsed, 1)
            try:
                typ = self.store.typical(mid, live.get("program")) if live.get("program") else {}
            except Exception:
                typ = {}
            typical_s = typ.get("typical_s")
            if typical_s and typical_s > 0:
                cycle_progress = round(min(100.0, max(0.0, 100.0 * elapsed / float(typical_s))), 1)
                if elapsed <= float(typical_s):
                    cycle_eta = _iso_utc(now + (float(typical_s) - elapsed))
            elif extra.get("progress") is not None:
                try:
                    cycle_progress = round(min(100.0, max(0.0, float(extra["progress"]))), 1)
                except (TypeError, ValueError):
                    cycle_progress = None
                rem_min = extra.get("remaining_min")
                try:
                    if rem_min is not None and float(rem_min) > 0:
                        cycle_eta = _iso_utc(now + float(rem_min) * 60.0)
                except (TypeError, ValueError):
                    pass

        waiting_on = eff_state in ("WAITING", "WAIT_ROBOT")
        if waiting_on:
            why = extra.get("waiting_for") or ("robot" if eff_state == "WAIT_ROBOT" else (live.get("wait_reason") or "operator"))
            waiting_for = _trunc(str(why))
        else:
            waiting_for = None

        # 2. Production & utilization (today local midnight..now)
        util = sm.get("utilization") or {}
        running_s = float(util.get("RUNNING", 0.0))
        total_s = sum(float(v) for v in util.values())
        utilization_today = round(100.0 * running_s / total_s, 1) if total_s > 0 else 0.0
        running_hours_today = round(running_s / 3600.0, 2)
        parts_today = int(sm.get("parts", 0))
        completed_today = int(sm.get("completed", 0))
        aborted_today = int(sm.get("aborted", 0))

        # 3. Alarms (read-only from Store)
        try:
            alarm_data = self.store.alarms(mid, now, now, limit=1)
            active_alarms = alarm_data.get("active") or []
        except Exception:
            active_alarms = []
        alarm_count = len(active_alarms)
        if active_alarms:
            top = active_alarms[0]
            txt = " ".join(f"{top.get('code') or ''} {top.get('text') or ''}".split())
            active_alarm = _trunc(txt) if txt else "None"
        else:
            active_alarm = "None"
        alarm_on = (is_online and (eff_state == "ALARM" or bool(live.get("alarm")))) or (alarm_count > 0)

        # 4. Tools & tool life
        tool_label: Optional[str] = None
        if is_online:
            tn = live.get("tool_name")
            t = live.get("tool")
            if tn:
                tool_label = _trunc(str(tn))
            elif t:
                tool_label = _trunc(str(t) if bambu else f"T{t}")

        tstat: dict[str, Any] = {}
        if is_online:
            try:
                tstat = self.store.tool_status(mid, live.get("program"), live) or {}
            except Exception:
                tstat = {}
        tool_life_left: Optional[int] = None
        if tstat.get("tool_left") is not None and tstat.get("tool_left_unit") == "parts":
            tool_life_left = int(tstat["tool_left"])
        tool_life_expired = bool(tstat.get("tool_left_expired"))

        payload: dict[str, Any] = {
            "state": state_label,
            "mode": mode,
            "program": program,
            "subprogram": subprogram,
            "cycle_elapsed": cycle_elapsed,
            "cycle_progress": cycle_progress,
            "cycle_eta": cycle_eta,
            "running": "ON" if eff_state == "RUNNING" else "OFF",
            "online": "ON" if is_online else "OFF",
            "waiting": "ON" if waiting_on else "OFF",
            "waiting_for": waiting_for,
            "parts_today": parts_today,
            "completed_today": completed_today,
            "aborted_today": aborted_today,
            "utilization_today": utilization_today,
            "running_hours_today": running_hours_today,
            "alarm": "ON" if alarm_on else "OFF",
            "alarm_count": alarm_count,
            "active_alarm": active_alarm,
            "tool": tool_label,
            "tool_life_left": tool_life_left,
            "tool_life_expired": "ON" if tool_life_expired else "OFF",
        }

        # 5. Bambu Lab extras
        if bambu:
            if is_online:
                cur_layer, tot_layers = _parse_layer(extra)
                payload["nozzle_temp"] = extra.get("nozzle_temp")
                payload["bed_temp"] = extra.get("bed_temp")
                payload["print_progress"] = extra.get("progress")
                payload["current_layer"] = cur_layer
                payload["total_layers"] = tot_layers
            else:
                payload["nozzle_temp"] = None
                payload["bed_temp"] = None
                payload["print_progress"] = None
                payload["current_layer"] = None
                payload["total_layers"] = None

        return payload, eff_state

    def build_shop_state(
        self,
        machines: list[dict[str, Any]],
        eff_states: dict[str, str],
        machine_payloads: dict[str, dict[str, Any]],
        now: float,
    ) -> dict[str, Any]:
        """Build shop-wide summary state payload."""
        total = len(machines)
        running = sum(1 for st in eff_states.values() if st == "RUNNING")
        waiting = sum(1 for st in eff_states.values() if st in ("WAITING", "WAIT_ROBOT"))
        alarm = sum(1 for st in eff_states.values() if st == "ALARM")
        offline = sum(1 for st in eff_states.values() if st == "OFFLINE")
        parts_today = sum(int(p.get("parts_today") or 0) for p in machine_payloads.values())

        try:
            week = self.store.week_record(now) or {}
        except Exception:
            week = {}
        week_hours = round(float(week.get("hours") or 0.0), 1)
        best = week.get("best")
        record_hours = round(float(best["hours"]), 1) if isinstance(best, dict) and best.get("hours") is not None else None
        record_beaten = "ON" if week.get("record") else "OFF"

        return {
            "machines_total": total,
            "machines_running": running,
            "machines_waiting": waiting,
            "machines_alarm": alarm,
            "machines_offline": offline,
            "shop_parts_today": parts_today,
            "week_running_hours": week_hours,
            "week_record_hours": record_hours,
            "week_record_beaten": record_beaten,
        }

    # ------------------------------------------------------------------ worker internals
    def _snapshot_cfg(self) -> tuple[dict[str, Any], int]:
        with self.lock:
            return dict(self.cfg), self._config_version

    def _set_status(self, **updates) -> None:
        with self.lock:
            self._status.update(updates)

    def _consume_flags(self) -> tuple[bool, bool]:
        with self.lock:
            rediscover = self._need_rediscover
            reconcile = self._need_reconcile
            self._need_rediscover = False
            self._need_reconcile = False
            return rediscover, reconcile

    def _on_mqtt_message(self, topic: str, payload: bytes) -> None:
        cfg, _ = self._snapshot_cfg()
        birth_topic = f"{cfg['discovery_prefix']}/status"
        if topic == birth_topic:
            text = payload.decode("utf-8", "replace").strip().lower()
            if text == "online":
                log.info("Home Assistant birth message received on %s; republishing discovery", topic)
                with self.lock:
                    self._need_rediscover = True
                self._wake.set()

    def _publish_availability(self, base_topic: str, status: str) -> None:
        if self._client is not None:
            self._client.publish(f"{base_topic}/status", status, qos=1, retain=True)

    def _disconnect_clean(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                client.publish(f"{self._connected_base_topic}/status", "offline", qos=1, retain=True)
            except Exception as e:
                log.debug("Home Assistant offline availability publish failed: %s", e)
            try:
                client.disconnect()
            except Exception:
                pass
        self._published_discovery.clear()
        self._published_state_topics.clear()
        self._machine_meta.clear()
        self._last_change_key.clear()
        self._set_status(connected=False, published_machines=0)

    def _close_abrupt(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            client.close()
        self._published_discovery.clear()
        self._published_state_topics.clear()
        self._machine_meta.clear()
        self._last_change_key.clear()

    def _connect_and_init(self, cfg: dict[str, Any], cfg_ver: int) -> None:
        base = cfg["base_topic"]
        cid = f"cnc-monitoring-{os.getpid()}-{int(time.time()) & 0xFFFF:04x}"
        client = MqttClient(
            cfg["host"],
            cfg["port"],
            client_id=cid,
            username=cfg["username"],
            password=cfg["password"],
            keepalive=60,
            clean_session=True,
            tls=cfg["tls"],
            tls_insecure=cfg["tls_insecure"],
            timeout=10.0,
            will_topic=f"{base}/status",
            will_payload=b"offline",
            will_qos=1,
            will_retain=True,
            on_message=self._on_mqtt_message,
        )
        client.connect()
        try:
            client.subscribe(f"{cfg['discovery_prefix']}/status", qos=0)
            client.publish(f"{base}/status", "online", qos=1, retain=True)
        except Exception:
            client.close()
            raise

        self._client = client
        self._connected_base_topic = base
        self._applied_config_version = cfg_ver
        self._published_discovery.clear()
        self._published_state_topics.clear()
        self._machine_meta.clear()
        self._last_change_key.clear()
        # Clear any birth flag that arrived from a retained birth message on subscribe,
        # because we are about to perform a full discovery + state publish right now.
        with self.lock:
            self._need_rediscover = False
            self._need_reconcile = False

        self._reconcile_discovery(cfg, force_all=True)
        self._publish_states(cfg, force_all=True)
        now_mono = time.monotonic()
        self._last_periodic_publish = now_mono
        self._last_change_check = now_mono
        self._set_status(connected=True, last_error="")
        log.info("Home Assistant MQTT connected to %s:%d (topic %s)", cfg["host"], cfg["port"], base)

    def _machines_changed_quick(self) -> bool:
        machines = self._active_machines()
        cur_meta = {m["id"]: (m.get("name") or m["id"], m.get("control") or "") for m in machines}
        return cur_meta != self._machine_meta

    def _reconcile_discovery(self, cfg: dict[str, Any], *, force_all: bool = False) -> bool:
        """Publish discovery for new/changed machines and clear removed/disabled ones.

        Returns True if the machine set changed (so caller can publish states immediately).
        """
        if self._client is None:
            return False
        changed = False
        machines = self._active_machines()
        by_id = {m["id"]: m for m in machines}

        # Shop device discovery
        if force_all or "__shop__" not in self._published_discovery:
            shop_entries = self.build_shop_discovery(cfg)
            new_topics = set()
            for topic, payload in shop_entries:
                self._client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=0, retain=True)
                new_topics.add(topic)
            self._published_discovery["__shop__"] = new_topics

        # Clear removed or disabled machines
        removed_ids = [mid for mid in list(self._published_discovery) if mid != "__shop__" and mid not in by_id]
        for mid in removed_ids:
            for topic in self._published_discovery.pop(mid, set()):
                self._client.publish(topic, b"", qos=0, retain=True)
            old_state_topic = self._published_state_topics.pop(mid, None)
            if old_state_topic:
                self._client.publish(old_state_topic, b"", qos=0, retain=True)
            self._machine_meta.pop(mid, None)
            self._last_change_key.pop(mid, None)
            changed = True

        # Add or update active machines
        base = cfg["base_topic"]
        for mid, m in by_id.items():
            meta = (m.get("name") or mid, m.get("control") or "")
            prev_meta = self._machine_meta.get(mid)
            if force_all or prev_meta != meta or mid not in self._published_discovery:
                entries = self.build_machine_discovery(cfg, m)
                new_topics = set()
                for topic, payload in entries:
                    self._client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=0, retain=True)
                    new_topics.add(topic)
                # Clear any stale discovery topics for this machine (e.g. control changed from bambu)
                old_topics = self._published_discovery.get(mid, set())
                for stale_topic in old_topics - new_topics:
                    self._client.publish(stale_topic, b"", qos=0, retain=True)
                self._published_discovery[mid] = new_topics
                self._published_state_topics[mid] = f"{base}/machine/{safe_id(mid)}/state"
                self._machine_meta[mid] = meta
                changed = True

        self._set_status(published_machines=len(machines))
        return changed

    @staticmethod
    def _change_key(payload: dict[str, Any]) -> tuple:
        return (
            payload.get("state"),
            payload.get("program"),
            payload.get("alarm"),
            payload.get("active_alarm"),
            payload.get("parts_today"),
            payload.get("waiting"),
        )

    def _publish_states(self, cfg: dict[str, Any], *, force_all: bool = False) -> None:
        if self._client is None:
            return
        now = time.time()
        machines = self._active_machines()
        day_start = self.store.day_start(now)
        try:
            summ = self.store.summary(day_start, now)
        except Exception:
            summ = {}

        base = cfg["base_topic"]
        eff_states: dict[str, str] = {}
        machine_payloads: dict[str, dict[str, Any]] = {}
        any_published = False

        for m in machines:
            mid = m["id"]
            payload, eff = self.build_machine_state(m, summ.get(mid, {}), now)
            eff_states[mid] = eff
            machine_payloads[mid] = payload
            ckey = self._change_key(payload)
            if force_all or self._last_change_key.get(mid) != ckey:
                topic = f"{base}/machine/{safe_id(mid)}/state"
                self._client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=0, retain=True)
                self._last_change_key[mid] = ckey
                any_published = True

        if force_all or any_published:
            shop_payload = self.build_shop_state(machines, eff_states, machine_payloads, now)
            self._client.publish(f"{base}/shop/state", json.dumps(shop_payload, separators=(",", ":")), qos=0, retain=True)
            self._set_status(last_publish_ts=now, published_machines=len(machines))

    def _wait_interruptible(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self._stop.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return
            if self._wake.wait(timeout=min(0.5, left)):
                self._wake.clear()
                return

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                cfg, cfg_ver = self._snapshot_cfg()
                if not cfg["enabled"] or not cfg["host"]:
                    if self._client is not None:
                        self._disconnect_clean()
                    self._applied_config_version = cfg_ver
                    self._backoff_s = MIN_BACKOFF_S
                    self._set_status(connected=False, published_machines=0)
                    self._wake.wait(timeout=1.0)
                    self._wake.clear()
                    continue

                if cfg_ver != self._applied_config_version:
                    self._backoff_s = MIN_BACKOFF_S
                    if self._client is not None:
                        self._disconnect_clean()

                if self._client is None:
                    try:
                        self._connect_and_init(cfg, cfg_ver)
                        self._backoff_s = MIN_BACKOFF_S
                    except Exception as e:
                        err = str(e)
                        log.warning(
                            "Home Assistant MQTT connect failed (%s:%s): %s (retry in %.0fs)",
                            cfg["host"], cfg["port"], err, self._backoff_s,
                        )
                        self._set_status(connected=False, last_error=err, published_machines=0)
                        wait_s = self._backoff_s
                        self._backoff_s = min(MAX_BACKOFF_S, self._backoff_s * 2.0)
                        self._wait_interruptible(wait_s)
                    continue

                try:
                    self._client.poll(timeout=0.25)
                    if self._stop.is_set():
                        break
                    _, cur_ver = self._snapshot_cfg()
                    if cur_ver != self._applied_config_version:
                        continue

                    rediscover, reconcile = self._consume_flags()
                    now_mono = time.monotonic()
                    interval = max(1, int(cfg.get("publish_interval_s", 5)))
                    periodic_due = (now_mono - self._last_periodic_publish) >= interval

                    if rediscover:
                        self._publish_availability(cfg["base_topic"], "online")
                        self._reconcile_discovery(cfg, force_all=True)
                        self._publish_states(cfg, force_all=True)
                        self._last_periodic_publish = now_mono
                        self._last_change_check = now_mono
                    else:
                        disc_changed = False
                        if reconcile or periodic_due or self._machines_changed_quick():
                            disc_changed = self._reconcile_discovery(cfg, force_all=False)
                        if periodic_due or disc_changed or reconcile:
                            self._publish_states(cfg, force_all=True)
                            self._last_periodic_publish = now_mono
                            self._last_change_check = now_mono
                        elif (now_mono - self._last_change_check) >= 1.0:
                            self._publish_states(cfg, force_all=False)
                            self._last_change_check = now_mono

                    if self._wake.is_set():
                        self._wake.clear()
                except Exception as e:
                    err = str(e)
                    log.warning("Home Assistant MQTT error: %s (reconnecting in %.0fs)", err, self._backoff_s)
                    self._close_abrupt()
                    self._set_status(connected=False, last_error=err, published_machines=0)
                    wait_s = self._backoff_s
                    self._backoff_s = min(MAX_BACKOFF_S, self._backoff_s * 2.0)
                    self._wait_interruptible(wait_s)
        finally:
            if self._client is not None:
                self._disconnect_clean()
