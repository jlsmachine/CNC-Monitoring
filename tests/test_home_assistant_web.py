"""Web API, admin auth, Runtime reload, and end-to-end tests for Home Assistant (MQTT) integration."""
from __future__ import annotations

import json
import os
import socket
import socketserver
import threading
import urllib.error
import urllib.request

import pytest

from machine_monitor.admin import Admin
from machine_monitor.settings import SettingsService
from machine_monitor.store import Store
from machine_monitor.web import serve


class _StubHaPublisher:
    """In-memory stub matching the HomeAssistantPublisher interface."""

    def __init__(self):
        self._cfg = {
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
        self._status = {
            "connected": False,
            "last_publish_ts": None,
            "last_error": "",
            "published_machines": 0,
        }
        self.refreshed = 0
        self.test_calls = []

    def settings(self) -> dict:
        out = dict(self._cfg)
        out["password_set"] = bool(out["password"])
        out["password"] = ""
        out["status"] = dict(self._status)
        return out

    def save(self, raw: dict) -> dict:
        if raw.get("enabled") and not str(raw.get("host", self._cfg["host"])).strip():
            raise ValueError("host is required when enabled")
        port = raw.get("port", self._cfg["port"])
        if not isinstance(port, (int, float)) or not (1 <= int(port) <= 65535):
            raise ValueError("port must be between 1 and 65535")
        for k in ("enabled", "tls", "tls_insecure"):
            if k in raw:
                self._cfg[k] = bool(raw[k])
        for k in ("host", "username", "base_topic", "discovery_prefix", "shop_name", "dashboard_url"):
            if k in raw:
                self._cfg[k] = str(raw[k]).strip()
        if "port" in raw:
            self._cfg["port"] = int(raw["port"])
        if "publish_interval_s" in raw:
            iv = int(raw["publish_interval_s"])
            if iv < 1:
                raise ValueError("publish_interval_s must be >= 1")
            self._cfg["publish_interval_s"] = iv
        if raw.get("clear_password"):
            self._cfg["password"] = ""
        elif raw.get("password"):
            self._cfg["password"] = str(raw["password"])
        return self.settings()

    def test(self, raw: dict | None = None) -> dict:
        self.test_calls.append(raw)
        host = str((raw or {}).get("host", self._cfg["host"])).strip()
        if not host:
            raise ValueError("broker host is required")
        if host == "unreachable.invalid":
            raise ValueError("cannot connect to broker")
        return {"ok": True, "detail": f"Connected to {host}"}

    def refresh_machines(self) -> None:
        self.refreshed += 1


def _http(base_url: str, path: str, method: str = "GET", body=None, token: str | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["X-Admin-Token"] = token
    req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"raw": raw}
        return e.code, parsed


def _start_server(tmp_path, ha_pub):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[server]\nport = 8080\n', encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    store = Store(str(tmp_path / "monitor.db"))
    admin = Admin(str(data_dir))
    token = admin.setup("testpass123")
    settings = SettingsService(str(cfg), str(data_dir), admin)
    srv = serve(store, "127.0.0.1", 0, settings=settings, ha_pub=ha_pub)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_address[1]
    return srv, store, f"http://127.0.0.1:{port}", token


def test_home_assistant_requires_admin_auth(tmp_path):
    pub = _StubHaPublisher()
    srv, _store, url, _token = _start_server(tmp_path, pub)
    try:
        code, body = _http(url, "/api/home-assistant")
        assert code == 403 and "error" in body

        code, body = _http(url, "/api/home-assistant", token="wrong-token")
        assert code == 403 and "error" in body

        code, body = _http(url, "/api/settings/home-assistant", "POST", {"host": "127.0.0.1"})
        assert code == 403 and "error" in body

        code, body = _http(url, "/api/settings/home-assistant-test", "POST", {"host": "127.0.0.1"})
        assert code == 403 and "error" in body
    finally:
        srv.shutdown()
        srv.server_close()


def test_home_assistant_demo_mode_unavailable(tmp_path):
    srv, _store, url, token = _start_server(tmp_path, ha_pub=None)
    try:
        # Still requires admin auth even when unavailable
        code, _ = _http(url, "/api/home-assistant")
        assert code == 403
        code, _ = _http(url, "/api/settings/home-assistant", "POST", {"enabled": True})
        assert code == 403

        # With admin auth: GET reports available=False, POST returns 503
        code, body = _http(url, "/api/home-assistant", token=token)
        assert code == 200 and body == {"available": False}

        code, body = _http(url, "/api/settings/home-assistant", "POST", {"enabled": True}, token=token)
        assert code == 503 and "error" in body

        code, body = _http(url, "/api/settings/home-assistant-test", "POST", {"host": "127.0.0.1"}, token=token)
        assert code == 503 and "error" in body
    finally:
        srv.shutdown()
        srv.server_close()


def test_home_assistant_save_mask_validate_and_test(tmp_path):
    pub = _StubHaPublisher()
    srv, _store, url, token = _start_server(tmp_path, pub)
    try:
        code, body = _http(url, "/api/home-assistant", token=token)
        assert code == 200
        assert body["available"] is True
        assert body["password"] == ""
        assert body["password_set"] is False
        assert body["status"]["connected"] is False

        # Validation error -> 400
        code, body = _http(url, "/api/settings/home-assistant", "POST",
                           {"enabled": True, "host": ""}, token=token)
        assert code == 400 and "host" in body["error"]

        # Non-dict JSON -> 400
        code, body = _http(url, "/api/settings/home-assistant", "POST", ["bad"], token=token)
        assert code == 400 and "error" in body

        # Save with password -> masked in response
        code, body = _http(url, "/api/settings/home-assistant", "POST", {
            "enabled": True,
            "host": "broker.local",
            "port": 8883,
            "tls": True,
            "tls_insecure": True,
            "username": "cnc",
            "password": "top-secret-password",
            "base_topic": "shop_cnc",
            "discovery_prefix": "homeassistant",
            "publish_interval_s": 10,
            "shop_name": "Main Shop",
            "dashboard_url": "http://192.168.1.5:8080",
        }, token=token)
        assert code == 200
        assert body["available"] is True
        assert body["host"] == "broker.local"
        assert body["port"] == 8883
        assert body["tls"] is True
        assert body["tls_insecure"] is True
        assert body["password"] == ""
        assert body["password_set"] is True
        assert "top-secret-password" not in json.dumps(body)

        # GET also masks password
        code, body = _http(url, "/api/home-assistant", token=token)
        assert code == 200 and body["password"] == "" and body["password_set"] is True

        # Clear password
        code, body = _http(url, "/api/settings/home-assistant", "POST",
                           {"clear_password": True}, token=token)
        assert code == 200 and body["password"] == "" and body["password_set"] is False

        # Test endpoint: ok & error
        code, body = _http(url, "/api/settings/home-assistant-test", "POST",
                           {"host": "broker.local"}, token=token)
        assert code == 200 and body["ok"] is True and "broker.local" in body["detail"]

        code, body = _http(url, "/api/settings/home-assistant-test", "POST",
                           {"host": "unreachable.invalid"}, token=token)
        assert code == 400 and "cannot connect" in body["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_runtime_reload_calls_ha_refresh_machines(tmp_path):
    import run as run_mod

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[server]\nport = 8080\n', encoding="utf-8")
    store = Store(str(tmp_path / "monitor.db"))
    rt = run_mod.Runtime(str(cfg_path), {"server": {"port": 8080}, "machine": []}, store)
    pub = _StubHaPublisher()
    rt.ha_pub = pub
    rt.reload()
    assert pub.refreshed == 1


def test_index_html_has_home_assistant_settings_and_no_cdn():
    html_path = os.path.join(os.path.dirname(__file__), "..", "machine_monitor", "static", "index.html")
    with open(html_path, encoding="utf-8") as f:
        html = f.read()
    assert "Home Assistant (MQTT)" in html
    assert "api/home-assistant" in html
    assert "api/settings/home-assistant" in html
    assert "api/settings/home-assistant-test" in html
    assert "ha_tls_insecure" in html
    assert "clear_password" in html
    assert "read-only" in html.lower()
    # Ensure no external CDN scripts/stylesheets were introduced (ignore inline SVG xmlns)
    head_and_body = html.split("<script>")[0].replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in head_and_body
    assert "https://" not in head_and_body


class _FakeMqttBrokerHandler(socketserver.BaseRequestHandler):
    """Minimal MQTT 3.1.1 broker for end-to-end connection testing (CONNECT -> CONNACK)."""

    def handle(self):
        self.request.settimeout(3.0)
        try:
            data = self.request.recv(4096)
            if not data or (data[0] & 0xF0) != 0x10:  # CONNECT
                return
            self.server.connect_packets.append(data)
            self.request.sendall(b"\x20\x02\x00\x00")  # CONNACK: accepted
            # Wait briefly for DISCONNECT / publish packets then close cleanly
            try:
                more = self.request.recv(4096)
                if more:
                    self.server.extra_packets.append(more)
            except socket.timeout:
                pass
        except OSError:
            pass


def test_end_to_end_with_real_home_assistant_publisher(tmp_path):
    from machine_monitor.home_assistant import HomeAssistantPublisher

    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    cfg = tmp_path / "config.toml"
    cfg.write_text('[server]\nport = 8080\n', encoding="utf-8")
    store = Store(str(tmp_path / "monitor.db"))
    store.register_machine("m1", "Puma 2600", "fanuc")
    admin = Admin(str(data_dir))
    token = admin.setup("realpass123")
    settings = SettingsService(str(cfg), str(data_dir), admin)

    ha_pub = HomeAssistantPublisher(store, str(data_dir), active=lambda: ["m1"], version="0.2.0")
    srv = serve(store, "127.0.0.1", 0, settings=settings, ha_pub=ha_pub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"

    broker = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _FakeMqttBrokerHandler)
    broker.connect_packets = []
    broker.extra_packets = []
    threading.Thread(target=broker.serve_forever, daemon=True).start()
    broker_port = broker.server_address[1]

    try:
        # Initial GET
        code, body = _http(url, "/api/home-assistant", token=token)
        assert code == 200
        assert body["available"] is True
        assert body["enabled"] is False
        assert body["password"] == ""
        assert body["password_set"] is False
        assert isinstance(body["status"], dict)

        # Validation error -> 400
        code, body = _http(url, "/api/settings/home-assistant", "POST",
                           {"enabled": True, "host": ""}, token=token)
        assert code == 400 and "error" in body

        # Save settings (disabled so we don't spin up background reconnect noise) with password
        code, body = _http(url, "/api/settings/home-assistant", "POST", {
            "enabled": False,
            "host": "127.0.0.1",
            "port": broker_port,
            "tls": False,
            "tls_insecure": False,
            "username": "ha_user",
            "password": "ha_secret_password",
            "base_topic": "cnc_test",
            "discovery_prefix": "homeassistant",
            "publish_interval_s": 5,
            "shop_name": "Test Shop",
            "dashboard_url": "http://127.0.0.1:8080",
        }, token=token)
        assert code == 200
        assert body["available"] is True
        assert body["host"] == "127.0.0.1"
        assert body["port"] == broker_port
        assert body["password"] == ""
        assert body["password_set"] is True
        assert "ha_secret_password" not in json.dumps(body)
        assert os.path.exists(data_dir / "home_assistant.json")

        # Subsequent save without password preserves the stored password
        code, body = _http(url, "/api/settings/home-assistant", "POST", {
            "shop_name": "Updated Shop",
        }, token=token)
        assert code == 200
        assert body["shop_name"] == "Updated Shop"
        assert body["password"] == ""
        assert body["password_set"] is True

        # Test connection against local loopback MQTT broker -> 200 ok
        code, body = _http(url, "/api/settings/home-assistant-test", "POST", {
            "host": "127.0.0.1",
            "port": broker_port,
            "tls": False,
            "username": "ha_user",
        }, token=token)
        assert code == 200
        assert body["ok"] is True
        assert len(broker.connect_packets) >= 1
        assert b"ha_secret_password" in broker.connect_packets[-1]

        # Test connection with missing host -> 400
        code, body = _http(url, "/api/settings/home-assistant-test", "POST", {
            "host": "",
            "port": broker_port,
        }, token=token)
        assert code == 400 and "error" in body

        # Clear stored password -> password_set becomes False
        code, body = _http(url, "/api/settings/home-assistant", "POST",
                           {"clear_password": True}, token=token)
        assert code == 200 and body["password"] == "" and body["password_set"] is False
    finally:
        ha_pub.stop()
        broker.shutdown()
        broker.server_close()
        srv.shutdown()
        srv.server_close()
