"""Tests for stdlib MQTT 3.1.1 client and Home Assistant MQTT Auto-Discovery publisher."""
from __future__ import annotations

import datetime
import json
import os
import socket
import socketserver
import stat
import struct
import threading
import time

import pytest

from machine_monitor.engine import Cycle
from machine_monitor.home_assistant import HomeAssistantPublisher, safe_id
from machine_monitor.mqtt_client import (
    MqttClient,
    MqttConnAckError,
    MqttError,
    decode_remaining_length,
    encode_remaining_length,
    encode_string,
    parse_publish,
    pkt_connect,
    pkt_publish,
    pkt_subscribe,
)
from machine_monitor.store import Store


# -------------------------------------------------------------------- fake in-process MQTT 3.1.1 broker
def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("closed")
        buf += chunk
    return bytes(buf)


def _read_packet(sock: socket.socket) -> tuple[int, int, bytes]:
    hdr = _read_exact(sock, 1)[0]
    mul, rem = 1, 0
    for _ in range(4):
        b = _read_exact(sock, 1)[0]
        rem += (b & 0x7F) * mul
        if not (b & 0x80):
            break
        mul *= 128
    body = _read_exact(sock, rem) if rem else b""
    return hdr >> 4, hdr & 0x0F, body


def _read_str(buf: bytes, pos: int) -> tuple[str, int]:
    n = struct.unpack("!H", buf[pos:pos + 2])[0]
    return buf[pos + 2:pos + 2 + n].decode("utf-8"), pos + 2 + n


def _read_bytes(buf: bytes, pos: int) -> tuple[bytes, int]:
    n = struct.unpack("!H", buf[pos:pos + 2])[0]
    return buf[pos + 2:pos + 2 + n], pos + 2 + n


class FakeMqttBroker:
    """In-process TCP MQTT 3.1.1 broker for deterministic unit & integration tests."""

    def __init__(
        self,
        *,
        username: str = "",
        password: str = "",
        connack_rc: int = 0,
        refuse_subscribe: bool = False,
        malformed_connack: bool = False,
    ):
        self.expected_username = username
        self.expected_password = password
        self.connack_rc = connack_rc
        self.refuse_subscribe = refuse_subscribe
        self.malformed_connack = malformed_connack

        self.connects: list[dict] = []
        self.publishes: list[dict] = []
        self.retained: dict[str, bytes] = {}
        self.subscriptions: list[tuple[str, int]] = []
        self.pubacks_rx: list[int] = []
        self.pings: int = 0
        self.disconnects: int = 0

        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        self._event = threading.Event()
        broker = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                sock = self.request
                sock.settimeout(2.0)
                try:
                    ptype, _, body = _read_packet(sock)
                    if ptype != 1:
                        return
                    proto, pos = _read_str(body, 0)
                    level, flags, ka = struct.unpack("!BBH", body[pos:pos + 4])
                    pos += 4
                    cid, pos = _read_str(body, pos)

                    will_flag = bool(flags & 0x04)
                    will_qos = (flags >> 3) & 0x03
                    will_retain = bool(flags & 0x20)
                    will_topic = ""
                    will_payload = b""
                    if will_flag:
                        will_topic, pos = _read_str(body, pos)
                        will_payload, pos = _read_bytes(body, pos)

                    user = ""
                    pw = ""
                    if flags & 0x80:
                        user, pos = _read_str(body, pos)
                    if flags & 0x40:
                        pw_b, pos = _read_bytes(body, pos)
                        pw = pw_b.decode("utf-8", "replace")

                    conn_info = {
                        "proto": proto,
                        "level": level,
                        "clean_session": bool(flags & 0x02),
                        "keepalive": ka,
                        "client_id": cid,
                        "will_flag": will_flag,
                        "will_topic": will_topic,
                        "will_payload": will_payload,
                        "will_qos": will_qos,
                        "will_retain": will_retain,
                        "username": user,
                        "password": pw,
                    }
                    with broker._lock:
                        broker.connects.append(conn_info)

                    if broker.malformed_connack:
                        sock.sendall(b"\x20\x01\x00")
                        return

                    rc = broker.connack_rc
                    if rc == 0 and (broker.expected_username or broker.expected_password):
                        if user != broker.expected_username or pw != broker.expected_password:
                            rc = 4
                    sock.sendall(bytes([0x20, 2, 0, rc]))
                    if rc != 0:
                        return

                    with broker._lock:
                        broker._clients.append(sock)
                        broker._event.set()

                    while True:
                        try:
                            ptype, flags, body = _read_packet(sock)
                        except (socket.timeout, TimeoutError):
                            continue
                        except (EOFError, OSError):
                            break

                        if ptype == 3:  # PUBLISH
                            topic, payload, pkt_id = parse_publish(flags, body)
                            qos = (flags >> 1) & 0x03
                            retain = bool(flags & 0x01)
                            with broker._lock:
                                broker.publishes.append({
                                    "topic": topic,
                                    "payload": payload,
                                    "qos": qos,
                                    "retain": retain,
                                })
                                if retain:
                                    if payload == b"":
                                        broker.retained.pop(topic, None)
                                    else:
                                        broker.retained[topic] = payload
                                broker._event.set()
                            if qos == 1 and pkt_id is not None:
                                sock.sendall(struct.pack("!BBH", 0x40, 2, pkt_id))
                        elif ptype == 4:  # PUBACK
                            pid = struct.unpack("!H", body[:2])[0]
                            with broker._lock:
                                broker.pubacks_rx.append(pid)
                                broker._event.set()
                        elif ptype == 8:  # SUBSCRIBE
                            pid = struct.unpack("!H", body[:2])[0]
                            topic, pos = _read_str(body, 2)
                            req_qos = body[pos]
                            with broker._lock:
                                broker.subscriptions.append((topic, req_qos))
                                broker._event.set()
                            grant = 0x80 if broker.refuse_subscribe else req_qos
                            sock.sendall(struct.pack("!BBHB", 0x90, 3, pid, grant))
                        elif ptype == 12:  # PINGREQ
                            with broker._lock:
                                broker.pings += 1
                                broker._event.set()
                            sock.sendall(b"\xD0\x00")
                        elif ptype == 14:  # DISCONNECT
                            with broker._lock:
                                broker.disconnects += 1
                                broker._event.set()
                            break
                finally:
                    with broker._lock:
                        if sock in broker._clients:
                            broker._clients.remove(sock)

        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def push(self, topic: str, payload: bytes | str, *, qos: int = 0, retain: bool = False, pkt_id: int = 99) -> None:
        pkt = pkt_publish(topic, payload, qos=qos, retain=retain, pkt_id=(pkt_id if qos > 0 else None))
        with self._lock:
            for c in list(self._clients):
                try:
                    c.sendall(pkt)
                except OSError:
                    pass

    def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if predicate():
                    return True
                self._event.clear()
            self._event.wait(timeout=min(0.1, max(0.01, deadline - time.monotonic())))
        with self._lock:
            return bool(predicate())

    def close(self) -> None:
        with self._lock:
            for c in list(self._clients):
                try:
                    c.close()
                except OSError:
                    pass
        self.srv.shutdown()
        self.srv.server_close()


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return bool(predicate())


# -------------------------------------------------------------------- MQTT client tests
def test_mqtt_remaining_length_codec():
    for val, expected in (
        (0, b"\x00"),
        (127, b"\x7f"),
        (128, b"\x80\x01"),
        (16383, b"\xff\x7f"),
        (16384, b"\x80\x80\x01"),
        (2_097_151, b"\xff\xff\x7f"),
        (2_097_152, b"\x80\x80\x80\x01"),
        (268_435_455, b"\xff\xff\xff\x7f"),
    ):
        enc = encode_remaining_length(val)
        assert enc == expected
        dec, pos = decode_remaining_length(enc)
        assert dec == val and pos == len(enc)

    with pytest.raises(ValueError):
        encode_remaining_length(-1)
    with pytest.raises(ValueError):
        encode_remaining_length(268_435_456)
    with pytest.raises(MqttError):
        decode_remaining_length(b"\x80\x80\x80\x80")
    with pytest.raises(MqttError):
        decode_remaining_length(b"\x80")


def test_mqtt_packet_builders():
    p = pkt_connect("cid-1", username="alice", password="secret",
                    will_topic="app/status", will_payload="offline", will_qos=1, will_retain=True)
    assert p[0] == 0x10
    pub0 = pkt_publish("a/b", b"hello", qos=0, retain=True)
    assert pub0[0] == 0x31
    t, pl, pid = parse_publish(pub0[0] & 0x0F, pub0[2:])
    assert (t, pl, pid) == ("a/b", b"hello", None)

    pub1 = pkt_publish("a/b", "world", qos=1, retain=False, pkt_id=17)
    assert pub1[0] == 0x32
    t1, pl1, pid1 = parse_publish(pub1[0] & 0x0F, pub1[2:])
    assert (t1, pl1, pid1) == ("a/b", b"world", 17)

    sub = pkt_subscribe(5, "homeassistant/status", qos=1)
    assert sub[0] == 0x82
    assert encode_string("abc") == b"\x00\x03abc"


def test_mqtt_client_connect_auth_lwt_publish_subscribe_ping_disconnect():
    broker = FakeMqttBroker(username="ha", password="pw")
    received = []
    try:
        cli = MqttClient(
            "127.0.0.1",
            broker.port,
            client_id="test-client",
            username="ha",
            password="pw",
            keepalive=1,
            will_topic="cnc/status",
            will_payload="offline",
            will_qos=1,
            will_retain=True,
            on_message=lambda t, p: received.append((t, p)),
        )
        assert cli.connect() == 0
        assert cli.connected

        assert len(broker.connects) == 1
        c = broker.connects[0]
        assert c["proto"] == "MQTT" and c["level"] == 4
        assert c["client_id"] == "test-client"
        assert c["username"] == "ha" and c["password"] == "pw"
        assert c["will_flag"] is True
        assert c["will_topic"] == "cnc/status"
        assert c["will_payload"] == b"offline"
        assert c["will_qos"] == 1 and c["will_retain"] is True

        # QoS 0 and QoS 1 publish (including multi-byte remaining length > 128 bytes)
        big_payload = "x" * 300
        cli.publish("cnc/test0", big_payload, qos=0, retain=True)
        cli.publish("cnc/test1", b"ackme", qos=1, retain=True)
        assert broker.wait_for(lambda: len(broker.publishes) >= 2)
        assert broker.retained["cnc/test0"] == big_payload.encode()
        assert broker.retained["cnc/test1"] == b"ackme"
        assert broker.publishes[1]["qos"] == 1

        # Subscribe & incoming PUBLISH (QoS 0 and QoS 1)
        granted = cli.subscribe("homeassistant/status", qos=0)
        assert granted == 0
        assert ("homeassistant/status", 0) in broker.subscriptions

        broker.push("homeassistant/status", b"online", qos=0)
        broker.push("homeassistant/status", b"online-q1", qos=1, pkt_id=42)
        assert _wait_until(lambda: (cli.poll(0.1), len(received) >= 2)[1], timeout=2.0)
        assert received == [("homeassistant/status", b"online"), ("homeassistant/status", b"online-q1")]
        assert broker.wait_for(lambda: 42 in broker.pubacks_rx)

        # Keepalive PINGREQ/PINGRESP (keepalive=1 -> ping after 1s idle)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and broker.pings < 1:
            cli.poll(0.15)
        assert broker.pings >= 1

        cli.disconnect()
        assert not cli.connected
        assert broker.wait_for(lambda: broker.disconnects == 1)
    finally:
        broker.close()


def test_mqtt_client_connack_and_suback_errors():
    # Bad username/password -> CONNACK rc=4
    broker = FakeMqttBroker(username="ha", password="good")
    try:
        cli = MqttClient("127.0.0.1", broker.port, username="ha", password="wrong")
        with pytest.raises(MqttConnAckError) as ei:
            cli.connect()
        assert ei.value.code == 4
        assert "username or password" in str(ei.value).lower()
    finally:
        broker.close()

    # Not authorized -> CONNACK rc=5
    broker5 = FakeMqttBroker(connack_rc=5)
    try:
        cli = MqttClient("127.0.0.1", broker5.port)
        with pytest.raises(MqttConnAckError) as ei:
            cli.connect()
        assert ei.value.code == 5
        assert "authorized" in str(ei.value).lower()
    finally:
        broker5.close()

    # Malformed CONNACK -> MqttError
    broker_bad = FakeMqttBroker(malformed_connack=True)
    try:
        cli = MqttClient("127.0.0.1", broker_bad.port)
        with pytest.raises(MqttError):
            cli.connect()
    finally:
        broker_bad.close()

    # Refused SUBSCRIBE (0x80) -> MqttError
    broker_sub = FakeMqttBroker(refuse_subscribe=True)
    try:
        cli = MqttClient("127.0.0.1", broker_sub.port)
        cli.connect()
        with pytest.raises(MqttError, match="refused subscription"):
            cli.subscribe("homeassistant/status")
    finally:
        broker_sub.close()


# -------------------------------------------------------------------- Home Assistant discovery & state tests
def _make_store(tmp_path) -> Store:
    st = Store(str(tmp_path / "monitor.db"))
    st.register_machine("m1", "Puma 2600", "fanuc")
    st.register_machine("b1", "X1 Carbon", "bambu")
    return st


def test_discovery_payloads_cnc_bambu_and_shop(tmp_path):
    st = _make_store(tmp_path)
    pub = HomeAssistantPublisher(st, str(tmp_path / "data"), version="0.2.0")
    cfg = {
        **pub.cfg,
        "base_topic": "cnc_monitoring",
        "discovery_prefix": "homeassistant",
        "shop_name": "Acme Shop",
        "dashboard_url": "http://192.168.1.10:8080",
    }

    # Shop discovery
    shop_disc = dict(pub.build_shop_discovery(cfg))
    expected_shop_keys = {
        "machines_total", "machines_running", "machines_waiting", "machines_alarm",
        "machines_offline", "shop_parts_today", "week_running_hours", "week_record_hours",
        "week_record_beaten",
    }
    assert len(shop_disc) == len(expected_shop_keys)
    total_cfg = shop_disc["homeassistant/sensor/cnc_monitoring/shop_machines_total/config"]
    assert total_cfg["state_topic"] == "cnc_monitoring/shop/state"
    assert total_cfg["availability_topic"] == "cnc_monitoring/status"
    assert total_cfg["state_class"] == "measurement"
    assert total_cfg["device"] == {
        "identifiers": ["cnc_monitoring_shop"],
        "name": "Acme Shop",
        "manufacturer": "CNC-Monitoring",
        "model": "Shop Monitor",
        "sw_version": "0.2.0",
        "configuration_url": "http://192.168.1.10:8080",
    }
    beaten_cfg = shop_disc["homeassistant/binary_sensor/cnc_monitoring/shop_week_record_beaten/config"]
    assert beaten_cfg["payload_on"] == "ON" and beaten_cfg["payload_off"] == "OFF"
    wk_cfg = shop_disc["homeassistant/sensor/cnc_monitoring/shop_week_running_hours/config"]
    assert wk_cfg["device_class"] == "duration" and wk_cfg["unit_of_measurement"] == "h"

    # CNC machine discovery (FANUC) - must NOT have Bambu printer sensors
    cnc_m = {"id": "m1", "name": "Puma 2600", "control": "fanuc"}
    cnc_disc = dict(pub.build_machine_discovery(cfg, cnc_m))
    assert "homeassistant/sensor/cnc_monitoring/m1_state/config" in cnc_disc
    assert "homeassistant/binary_sensor/cnc_monitoring/m1_running/config" in cnc_disc
    assert "homeassistant/binary_sensor/cnc_monitoring/m1_waiting/config" in cnc_disc
    assert "homeassistant/sensor/cnc_monitoring/m1_nozzle_temp/config" not in cnc_disc
    assert "homeassistant/sensor/cnc_monitoring/m1_bed_temp/config" not in cnc_disc
    assert "homeassistant/sensor/cnc_monitoring/m1_print_progress/config" not in cnc_disc
    assert "homeassistant/sensor/cnc_monitoring/m1_current_layer/config" not in cnc_disc
    assert "homeassistant/sensor/cnc_monitoring/m1_total_layers/config" not in cnc_disc

    st_cfg = cnc_disc["homeassistant/sensor/cnc_monitoring/m1_state/config"]
    assert st_cfg["device"] == {
        "identifiers": ["cnc_monitoring_m1"],
        "via_device": "cnc_monitoring_shop",
        "name": "Puma 2600",
        "manufacturer": "FANUC",
        "model": "fanuc",
        "configuration_url": "http://192.168.1.10:8080/?machine=m1",
    }
    wait_cfg = cnc_disc["homeassistant/binary_sensor/cnc_monitoring/m1_waiting/config"]
    assert wait_cfg["device_class"] == "problem"
    assert wait_cfg["json_attributes_topic"] == "cnc_monitoring/machine/m1/state"
    assert "waiting_for" in wait_cfg["json_attributes_template"]

    # Bambu machine discovery - MUST include all 5 Bambu extras
    bambu_m = {"id": "b1", "name": "X1 Carbon", "control": "bambu"}
    bambu_disc = dict(pub.build_machine_discovery(cfg, bambu_m))
    for k in ("nozzle_temp", "bed_temp", "print_progress", "current_layer", "total_layers"):
        t = f"homeassistant/sensor/cnc_monitoring/b1_{k}/config"
        assert t in bambu_disc, f"missing Bambu discovery topic {t}"
    assert bambu_disc["homeassistant/sensor/cnc_monitoring/b1_nozzle_temp/config"]["device"]["manufacturer"] == "Bambu Lab"
    assert bambu_disc["homeassistant/sensor/cnc_monitoring/b1_nozzle_temp/config"]["device_class"] == "temperature"
    assert bambu_disc["homeassistant/sensor/cnc_monitoring/b1_nozzle_temp/config"]["unit_of_measurement"] == "°C"


def test_state_payloads_all_six_categories(tmp_path):
    st = _make_store(tmp_path)
    st.register_machine("m2", "DMG Mill", "siemens")
    # Fixed Wednesday 14:00 local time in the past so day_start / week_start are always deterministic
    now = time.mktime((2024, 6, 12, 14, 0, 0, 0, 0, -1))
    day0 = st.day_start(now)
    t_base = now - 3600

    # Prior weeks history so week_record_beaten becomes True (WEEK_MIN_HISTORY = 2)
    cur_week = st.week_start(now)
    for w_ago, run_h in ((2, 1.0), (1, 1.5)):
        ws = cur_week - w_ago * 7 * 86400 + 3600
        st.add_state("m1", "RUNNING", ws, "O1000")
        st.add_state("m1", "IDLE", ws + run_h * 3600, None)
    # Current week: 3.0 h running today (> 1.5 h record)
    st.add_state("m1", "RUNNING", now - 3 * 3600, "O1234")

    # Today's cycles for m1: 2 completed (3 parts total, median duration = 600s) + 1 aborted
    st.add_cycle(Cycle("m1", "O1234", None, "control", t_base, t_base + 600, run_s=580, result="COMPLETED", parts=2))
    st.add_cycle(Cycle("m1", "O1234", None, "control", t_base + 700, t_base + 1300, run_s=590, result="COMPLETED", parts=1))
    st.add_cycle(Cycle("m1", "O1234", None, "control", t_base + 1400, t_base + 1500, run_s=90, result="ABORTED", parts=0))

    # Tool life for FANUC group 1 on m1: 4 parts left (not expired)
    st.add_tool_life("m1", now - 60, {
        "grp": 1, "count_type": "cycles", "life": 50, "count": 46, "ntool": 1, "nfree": 0, "use_tool": 1,
        "tools": [{"num": 101, "status": 1}],
    })
    # Open alarm on m1
    st.alarm_open("m1", "1001", "Coolant low " + ("A" * 300), now - 30)

    # Live snapshot for m1 (running O1234, in subprogram O9001, 300s into a 600s typical cycle)
    st._live["m1"] = ({
        "state": "RUNNING",
        "state_since": now - 300,
        "online": True,
        "mode": "AUTO",
        "alarm": False,
        "program": "O1234",
        "current_program": "O9001",
        "cycle_start": now - 300,
        "cycle_wait_s": 0.0,
        "tool": "0101",
        "tool_name": None,
        "tool_group": 1,
        "extra": {},
    }, True, now)

    # Live snapshot for m2 (WAITING for operator + expired tool life)
    st.add_tool_life("m2", now - 60, {
        "grp": 2, "count_type": "cycles", "life": 10, "count": 10, "ntool": 1, "nfree": 0, "use_tool": 1,
        "tools": [{"num": 5, "status": 2}],
    })
    st._live["m2"] = ({
        "state": "WAITING",
        "state_since": now - 120,
        "online": True,
        "mode": "AUTO",
        "alarm": False,
        "program": "BRACKET.MPF",
        "current_program": "BRACKET.MPF",
        "tool": "5",
        "tool_name": "ENDMILL_12",
        "tool_group": 2,
        "extra": {"waiting_for": "pallet clearance"},
    }, True, now)

    # Live snapshot for Bambu printer b1
    st._live["b1"] = ({
        "state": "RUNNING",
        "state_since": now - 400,
        "online": True,
        "mode": "AUTO",
        "alarm": False,
        "program": "Bracket_PLA",
        "current_program": "Bracket_PLA",
        "cycle_start": now - 400,
        "cycle_wait_s": 0.0,
        "tool": "A1-2",
        "tool_name": None,
        "tool_group": None,
        "extra": {
            "nozzle_temp": 220.5,
            "bed_temp": 60.0,
            "progress": 64,
            "remaining_min": 25,
            "layer": "42/120",
        },
    }, True, now)

    pub = HomeAssistantPublisher(st, str(tmp_path / "data"), version="0.2.0")
    summ = st.summary(day0, now)
    machines = {m["id"]: m for m in st.machines()}

    # Verify CNC machine m1
    p1, eff1 = pub.build_machine_state(machines["m1"], summ.get("m1", {}), now)
    assert eff1 == "RUNNING"
    assert p1["state"] == "Running"
    assert p1["mode"] == "AUTO"
    assert p1["program"] == "O1234"
    assert p1["subprogram"] == "O9001"
    assert 299.0 <= p1["cycle_elapsed"] <= 301.0
    assert 49.5 <= p1["cycle_progress"] <= 50.5
    assert p1["cycle_eta"] is not None
    eta_dt = datetime.datetime.fromisoformat(p1["cycle_eta"])
    assert eta_dt.tzinfo is not None
    assert abs(eta_dt.timestamp() - (now + 300)) < 5.0
    assert p1["running"] == "ON"
    assert p1["online"] == "ON"
    assert p1["waiting"] == "OFF"
    assert p1["parts_today"] == 3
    assert p1["completed_today"] == 2
    assert p1["aborted_today"] == 1
    assert p1["utilization_today"] > 0
    assert p1["running_hours_today"] > 0
    assert p1["alarm"] == "ON"
    assert p1["alarm_count"] == 1
    assert p1["active_alarm"].startswith("1001 Coolant low ")
    assert len(p1["active_alarm"]) <= 250
    assert p1["tool"] == "T0101"
    assert p1["tool_life_left"] == 4
    assert p1["tool_life_expired"] == "OFF"
    assert "nozzle_temp" not in p1

    # Verify m2 (WAITING + tool_name + expired tool life + no alarms)
    p2, eff2 = pub.build_machine_state(machines["m2"], summ.get("m2", {}), now)
    assert eff2 == "WAITING"
    assert p2["state"] == "Waiting for operator"
    assert p2["waiting"] == "ON"
    assert p2["waiting_for"] == "pallet clearance"
    assert p2["subprogram"] is None  # current_program == program
    assert p2["alarm"] == "OFF"
    assert p2["alarm_count"] == 0
    assert p2["active_alarm"] == "None"
    assert p2["tool"] == "ENDMILL_12"
    assert p2["tool_life_left"] == 0
    assert p2["tool_life_expired"] == "ON"

    # Verify Bambu b1 (no T prefix, printer extras, progress/ETA from remaining_min)
    pb, effb = pub.build_machine_state(machines["b1"], summ.get("b1", {}), now)
    assert effb == "RUNNING"
    assert pb["tool"] == "A1-2"
    assert pb["nozzle_temp"] == 220.5
    assert pb["bed_temp"] == 60.0
    assert pb["print_progress"] == 64
    assert pb["current_layer"] == 42
    assert pb["total_layers"] == 120
    assert pb["cycle_progress"] == 64.0
    assert pb["cycle_eta"] is not None

    # Verify shop summary + week record
    shop = pub.build_shop_state(
        list(machines.values()),
        {"m1": eff1, "m2": eff2, "b1": effb},
        {"m1": p1, "m2": p2, "b1": pb},
        now,
    )
    assert shop["machines_total"] == 3
    assert shop["machines_running"] == 2
    assert shop["machines_waiting"] == 1
    assert shop["machines_alarm"] == 0
    assert shop["machines_offline"] == 0
    assert shop["shop_parts_today"] == 3
    assert shop["week_running_hours"] >= 2.9
    assert shop["week_record_hours"] == 1.5
    assert shop["week_record_beaten"] == "ON"


def test_end_to_end_birth_removal_change_and_clean_stop(tmp_path):
    broker = FakeMqttBroker()
    st = _make_store(tmp_path)
    now = time.time()
    st.update_live("m1", {"state": "IDLE", "online": True, "mode": "AUTO", "program": "P1", "extra": {}}, True)
    st.update_live("b1", {"state": "RUNNING", "online": True, "mode": "AUTO", "program": "Print1",
                          "extra": {"nozzle_temp": 210.0, "bed_temp": 60.0, "progress": 10, "layer": "5/50"}}, True)
    active_ids = ["m1", "b1"]
    pub = HomeAssistantPublisher(st, str(tmp_path / "data"), active=lambda: list(active_ids), version="0.2.0")

    try:
        pub.start()
        pub.save({
            "enabled": True,
            "host": "127.0.0.1",
            "port": broker.port,
            "publish_interval_s": 60,  # long interval so we prove immediate change detection works
            "base_topic": "cnc_mon",
            "discovery_prefix": "homeassistant",
        })

        # Connected, LWT set, online published, subscribed to HA birth, discovery & state published
        assert broker.wait_for(lambda: broker.retained.get("cnc_mon/status") == b"online")
        assert broker.wait_for(lambda: "cnc_mon/shop/state" in broker.retained)
        assert broker.wait_for(lambda: "homeassistant/sensor/cnc_monitoring/m1_state/config" in broker.retained)
        assert broker.wait_for(lambda: "homeassistant/sensor/cnc_monitoring/b1_nozzle_temp/config" in broker.retained)
        assert ("homeassistant/status", 0) in broker.subscriptions
        assert broker.connects[-1]["will_topic"] == "cnc_mon/status"
        assert broker.connects[-1]["will_payload"] == b"offline"
        assert broker.connects[-1]["will_retain"] is True

        assert _wait_until(lambda: pub.settings()["status"]["connected"], timeout=3.0)
        status = pub.settings()["status"]
        assert status["connected"] is True
        assert status["published_machines"] == 2
        assert status["last_publish_ts"] is not None
        assert status["last_error"] == ""

        # Immediate state change detection (with 60s periodic interval)
        st.update_live("m1", {"state": "RUNNING", "online": True, "mode": "AUTO", "program": "P2", "extra": {}}, True)
        assert broker.wait_for(
            lambda: json.loads(broker.retained.get("cnc_mon/machine/m1/state", b"{}")).get("program") == "P2",
            timeout=3.0,
        )
        m1_state = json.loads(broker.retained["cnc_mon/machine/m1/state"])
        assert m1_state["state"] == "Running" and m1_state["running"] == "ON"

        # Home Assistant birth message -> full republish of discovery & state
        pub_count_before = len(broker.publishes)
        broker.push("homeassistant/status", b"online", qos=0)
        assert broker.wait_for(
            lambda: any(
                p["topic"] == "homeassistant/sensor/cnc_monitoring/m1_state/config"
                for p in broker.publishes[pub_count_before:]
            ),
            timeout=3.0,
        )
        assert broker.wait_for(
            lambda: any(
                p["topic"] == "cnc_mon/shop/state"
                for p in broker.publishes[pub_count_before:]
            ),
            timeout=3.0,
        )

        # Disable / remove machine b1 -> clears all retained discovery topics for b1 with empty payload
        active_ids.remove("b1")
        pub.refresh_machines()
        assert broker.wait_for(
            lambda: "homeassistant/sensor/cnc_monitoring/b1_state/config" not in broker.retained
            and "homeassistant/sensor/cnc_monitoring/b1_nozzle_temp/config" not in broker.retained,
            timeout=3.0,
        )
        # Confirm empty payload was actually published with retain=True
        cleared = [p for p in broker.publishes if p["topic"] == "homeassistant/sensor/cnc_monitoring/b1_nozzle_temp/config"]
        assert cleared[-1]["payload"] == b"" and cleared[-1]["retain"] is True
        assert broker.wait_for(
            lambda: json.loads(broker.retained.get("cnc_mon/shop/state", b"{}")).get("machines_total") == 1,
            timeout=3.0,
        )
        assert pub.settings()["status"]["published_machines"] == 1

        # Rename machine m1 -> discovery payload updates with new device name
        st.register_machine("m1", "Puma 2600 Renamed", "fanuc")
        pub.refresh_machines()
        assert broker.wait_for(
            lambda: json.loads(broker.retained.get("homeassistant/sensor/cnc_monitoring/m1_state/config", b"{}")).get("device", {}).get("name") == "Puma 2600 Renamed",
            timeout=3.0,
        )

        # Clean stop -> publishes "offline" retained and sends DISCONNECT
        pub.stop()
        assert broker.wait_for(lambda: broker.retained.get("cnc_mon/status") == b"offline", timeout=3.0)
        assert broker.wait_for(lambda: broker.disconnects >= 1, timeout=3.0)
        assert pub.settings()["status"]["connected"] is False
    finally:
        pub.stop()
        broker.close()


def test_settings_persistence_masking_validation_and_test_method(tmp_path):
    st = _make_store(tmp_path)
    data_dir = str(tmp_path / "data")
    pub = HomeAssistantPublisher(st, data_dir)

    # Defaults
    s0 = pub.settings()
    assert s0["enabled"] is False
    assert s0["password"] == ""
    assert s0["password_set"] is False
    assert s0["port"] == 1883
    assert s0["publish_interval_s"] == 5

    # Validation errors
    with pytest.raises(ValueError):
        pub.save({"enabled": True, "host": ""})
    with pytest.raises(ValueError):
        pub.save({"port": 0})
    with pytest.raises(ValueError):
        pub.save({"port": 70000})
    with pytest.raises(ValueError):
        pub.save({"port": True})
    with pytest.raises(ValueError):
        pub.save({"publish_interval_s": 0})
    with pytest.raises(ValueError):
        pub.save({"publish_interval_s": 301})
    for bad_topic in ("", "   ", "bad topic", "cnc/+/x", "cnc/#", "/"):
        with pytest.raises(ValueError):
            pub.save({"base_topic": bad_topic})
        with pytest.raises(ValueError):
            pub.save({"discovery_prefix": bad_topic})

    # Save with password -> masked in settings(), persisted to disk, preserved on blank update
    s1 = pub.save({"enabled": False, "host": "127.0.0.1", "username": "mqttuser", "password": "secret-password"})
    assert s1["password"] == ""
    assert s1["password_set"] is True
    cfg_file = os.path.join(data_dir, "home_assistant.json")
    assert os.path.isfile(cfg_file)
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(cfg_file).st_mode) == 0o600

    # Blank password in save preserves existing password
    s2 = pub.save({"shop_name": "My Shop", "password": ""})
    assert s2["shop_name"] == "My Shop"
    assert s2["password"] == ""
    assert s2["password_set"] is True

    # Reload from disk keeps secret
    pub2 = HomeAssistantPublisher(st, data_dir)
    assert pub2.settings()["password_set"] is True
    assert pub2.cfg["password"] == "secret-password"

    # test() uses saved password when blank, succeeds without writing retained messages
    broker = FakeMqttBroker(username="mqttuser", password="secret-password")
    try:
        res = pub2.test({"host": "127.0.0.1", "port": broker.port, "username": "mqttuser", "password": ""})
        assert res["ok"] is True
        assert f"127.0.0.1:{broker.port}" in res["detail"]
        assert broker.retained == {}
        assert broker.publishes == []
        assert broker.wait_for(lambda: broker.disconnects >= 1)

        # Wrong password -> ValueError
        with pytest.raises(ValueError, match="username or password"):
            pub2.test({"host": "127.0.0.1", "port": broker.port, "username": "mqttuser", "password": "wrong"})

        # clear_password clears saved password -> now auth fails when password blank
        s3 = pub2.save({"clear_password": True})
        assert s3["password"] == "" and s3["password_set"] is False
        with pytest.raises(ValueError):
            pub2.test({"host": "127.0.0.1", "port": broker.port})
    finally:
        broker.close()

    # test() with empty host -> ValueError
    with pytest.raises(ValueError):
        pub2.test({"host": ""})


def test_safe_id():
    assert safe_id("m1") == "m1"
    assert safe_id("puma-2600_a") == "puma-2600_a"
    assert safe_id("mill 1/a#b") == "mill_1_a_b"
    assert safe_id("///") == "machine"


def test_dashboard_url_validation_and_defense_in_depth(tmp_path):
    st = _make_store(tmp_path)
    pub = HomeAssistantPublisher(st, str(tmp_path / "data"), version="0.2.0")

    for bad in ("192.168.1.10:8080", "ftp://192.168.1.10", "http://", "https://", "http://my host:8080"):
        with pytest.raises(ValueError, match="dashboard_url"):
            pub.save({"dashboard_url": bad})

    saved = pub.save({"dashboard_url": "http://192.168.1.10:8080/"})
    assert saved["dashboard_url"] == "http://192.168.1.10:8080"
    saved_https = pub.save({"dashboard_url": "https://cnc.local/dash/"})
    assert saved_https["dashboard_url"] == "https://cnc.local/dash"
    saved_empty = pub.save({"dashboard_url": "   "})
    assert saved_empty["dashboard_url"] == ""

    # Defense-in-depth: hand-edited invalid dashboard_url must not emit configuration_url in discovery
    bad_cfg = {**pub.cfg, "dashboard_url": "192.168.1.10:8080"}
    shop_disc = dict(pub.build_shop_discovery(bad_cfg))
    first_shop = next(iter(shop_disc.values()))
    assert "configuration_url" not in first_shop["device"]
    mach_disc = dict(pub.build_machine_discovery(bad_cfg, {"id": "m1", "name": "Puma 2600", "control": "fanuc"}))
    first_mach = next(iter(mach_disc.values()))
    assert "configuration_url" not in first_mach["device"]


def test_mqtt_client_mid_packet_timeout_closes_connection():
    hold = threading.Event()

    class TruncatedPacketHandler(socketserver.BaseRequestHandler):
        def handle(self):
            sock = self.request
            sock.settimeout(2.0)
            try:
                ptype, _, _ = _read_packet(sock)
                if ptype != 1:
                    return
                sock.sendall(b"\x20\x02\x00\x00")       # CONNACK OK
                # Send header + remaining length (10 bytes) + only 4 bytes of body, then stall
                sock.sendall(b"\x30\x0a\x00\x02ab")
                hold.wait(timeout=3.0)
            except (EOFError, OSError):
                pass

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), TruncatedPacketHandler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cli = MqttClient("127.0.0.1", port, timeout=0.3)
        cli.connect()
        assert cli.connected
        with pytest.raises(MqttError, match="mid-packet"):
            cli.poll(timeout=0.1)
        assert not cli.connected
    finally:
        hold.set()
        srv.shutdown()
        srv.server_close()
