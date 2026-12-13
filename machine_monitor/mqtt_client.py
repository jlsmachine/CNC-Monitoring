"""Minimal, zero-dependency MQTT 3.1.1 client (Python standard library only).

Supports plain TCP and TLS (with optional self-signed certificate bypass for LAN
brokers), CONNECT with username/password and Last Will & Testament (LWT),
CONNACK error reporting, PUBLISH (QoS 0 and QoS 1 with PUBACK), SUBSCRIBE /
SUBACK, keepalive PINGREQ / PINGRESP, incoming packet polling, and clean
DISCONNECT.
"""
from __future__ import annotations

import socket
import ssl
import struct
import time
from typing import Callable, Optional

CONNACK_ERRORS = {
    1: "unacceptable MQTT protocol version (broker does not support 3.1.1)",
    2: "client identifier rejected",
    3: "MQTT broker unavailable",
    4: "bad username or password",
    5: "not authorized by MQTT broker",
}

PKT_CONNECT = 1
PKT_CONNACK = 2
PKT_PUBLISH = 3
PKT_PUBACK = 4
PKT_SUBSCRIBE = 8
PKT_SUBACK = 9
PKT_PINGREQ = 12
PKT_PINGRESP = 13
PKT_DISCONNECT = 14

RAW_PINGREQ = b"\xC0\x00"
RAW_PINGRESP = b"\xD0\x00"
RAW_DISCONNECT = b"\xE0\x00"

MAX_REMAINING_LENGTH = 268_435_455
MAX_PACKET_BYTES = 4_194_304


class MqttError(Exception):
    """Raised on MQTT connection, protocol, or broker errors."""


class MqttConnAckError(MqttError):
    """Raised when the broker rejects CONNECT with a non-zero CONNACK code."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


# -------------------------------------------------------------------- wire codec
def encode_remaining_length(n: int) -> bytes:
    """Encode an MQTT 3.1.1 variable-length integer (0 .. 268,435,455)."""
    if n < 0 or n > MAX_REMAINING_LENGTH:
        raise ValueError(f"MQTT remaining length out of range: {n}")
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            return bytes(out)


def decode_remaining_length(data: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode remaining length from `data` at `offset` -> (value, new_offset)."""
    mul = 1
    value = 0
    pos = offset
    for _ in range(4):
        if pos >= len(data):
            raise MqttError("truncated MQTT remaining length")
        b = data[pos]
        pos += 1
        value += (b & 0x7F) * mul
        if not (b & 0x80):
            return value, pos
        mul *= 128
    raise MqttError("malformed MQTT remaining length (>4 bytes)")


def encode_string(s: str) -> bytes:
    """Encode a UTF-8 string with a 2-byte big-endian length prefix."""
    raw = s.encode("utf-8")
    if len(raw) > 0xFFFF:
        raise ValueError("MQTT string exceeds 65535 bytes")
    return struct.pack("!H", len(raw)) + raw


def encode_bytes(b: bytes) -> bytes:
    """Encode binary data with a 2-byte big-endian length prefix."""
    if len(b) > 0xFFFF:
        raise ValueError("MQTT binary field exceeds 65535 bytes")
    return struct.pack("!H", len(b)) + b


def pkt_connect(
    client_id: str,
    *,
    clean_session: bool = True,
    keepalive: int = 60,
    username: str = "",
    password: str = "",
    will_topic: str = "",
    will_payload: bytes | str = b"",
    will_qos: int = 0,
    will_retain: bool = False,
) -> bytes:
    """Build an MQTT 3.1.1 CONNECT packet."""
    if not (0 <= keepalive <= 0xFFFF):
        raise ValueError(f"keepalive out of range: {keepalive}")
    if will_qos not in (0, 1, 2):
        raise ValueError(f"invalid will_qos: {will_qos}")

    flags = 0x02 if clean_session else 0x00
    payload = bytearray(encode_string(client_id))

    if will_topic:
        flags |= 0x04 | ((will_qos & 0x03) << 3)
        if will_retain:
            flags |= 0x20
        wb = will_payload.encode("utf-8") if isinstance(will_payload, str) else bytes(will_payload)
        payload += encode_string(will_topic)
        payload += encode_bytes(wb)

    if username:
        flags |= 0x80
        payload += encode_string(username)
        if password:
            flags |= 0x40
            payload += encode_bytes(password.encode("utf-8"))

    vh = encode_string("MQTT") + bytes([0x04, flags]) + struct.pack("!H", keepalive)
    body = vh + bytes(payload)
    return bytes([0x10]) + encode_remaining_length(len(body)) + body


def pkt_publish(
    topic: str,
    payload: bytes | str,
    *,
    qos: int = 0,
    retain: bool = False,
    dup: bool = False,
    pkt_id: Optional[int] = None,
) -> bytes:
    """Build an MQTT 3.1.1 PUBLISH packet (QoS 0 or 1)."""
    if qos not in (0, 1):
        raise ValueError(f"unsupported QoS: {qos}")
    if qos > 0 and pkt_id is None:
        raise ValueError("pkt_id is required for QoS > 0")
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    hdr = 0x30 | ((1 if dup else 0) << 3) | ((qos & 0x03) << 1) | (1 if retain else 0)
    vh = encode_string(topic) + (struct.pack("!H", pkt_id) if qos > 0 else b"")
    body = vh + raw
    return bytes([hdr]) + encode_remaining_length(len(body)) + body


def pkt_puback(pkt_id: int) -> bytes:
    """Build an MQTT 3.1.1 PUBACK packet."""
    return struct.pack("!BBH", 0x40, 2, pkt_id & 0xFFFF)


def pkt_subscribe(pkt_id: int, topic: str, qos: int = 0) -> bytes:
    """Build an MQTT 3.1.1 SUBSCRIBE packet for a single topic filter."""
    if qos not in (0, 1, 2):
        raise ValueError(f"invalid subscribe QoS: {qos}")
    body = struct.pack("!H", pkt_id & 0xFFFF) + encode_string(topic) + bytes([qos])
    return bytes([0x82]) + encode_remaining_length(len(body)) + body


def parse_publish(flags: int, body: bytes) -> tuple[str, bytes, Optional[int]]:
    """Decode a PUBLISH packet body -> (topic, payload, pkt_id_or_None)."""
    if len(body) < 2:
        raise MqttError("truncated PUBLISH packet")
    qos = (flags >> 1) & 0x03
    tlen = struct.unpack("!H", body[:2])[0]
    pos = 2 + tlen
    if pos > len(body):
        raise MqttError("truncated PUBLISH topic")
    topic = body[2:pos].decode("utf-8", "replace")
    pkt_id: Optional[int] = None
    if qos > 0:
        if pos + 2 > len(body):
            raise MqttError("truncated PUBLISH packet identifier")
        pkt_id = struct.unpack("!H", body[pos:pos + 2])[0]
        pos += 2
    return topic, body[pos:], pkt_id


# -------------------------------------------------------------------- client
class MqttClient:
    """Synchronous/pollable MQTT 3.1.1 client over TCP or TLS."""

    def __init__(
        self,
        host: str,
        port: int = 1883,
        client_id: str = "",
        *,
        username: str = "",
        password: str = "",
        keepalive: int = 60,
        clean_session: bool = True,
        tls: bool = False,
        tls_insecure: bool = False,
        timeout: float = 10.0,
        will_topic: str = "",
        will_payload: bytes | str = b"",
        will_qos: int = 0,
        will_retain: bool = False,
        on_message: Optional[Callable[[str, bytes], None]] = None,
    ):
        self.host = host
        self.port = int(port)
        self.client_id = client_id or f"cncmon-{int(time.time()) & 0xFFFF:04x}"
        self.username = username
        self.password = password
        self.keepalive = int(keepalive)
        self.clean_session = bool(clean_session)
        self.tls = bool(tls)
        self.tls_insecure = bool(tls_insecure)
        self.timeout = float(timeout)
        self.will_topic = will_topic
        self.will_payload = will_payload
        self.will_qos = int(will_qos)
        self.will_retain = bool(will_retain)
        self.on_message = on_message

        self._sock: Optional[socket.socket] = None
        self._pkt_id = 0
        self._last_tx = 0.0
        self._last_rx = 0.0
        self._ping_sent_at: Optional[float] = None
        self._pending_messages: list[tuple[str, bytes]] = []

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def __enter__(self) -> "MqttClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.disconnect()
        else:
            self.close()

    def _next_pkt_id(self) -> int:
        self._pkt_id = (self._pkt_id % 0xFFFF) + 1
        return self._pkt_id

    # ---- low-level socket I/O
    def _send(self, data: bytes) -> None:
        if self._sock is None:
            raise MqttError("not connected to MQTT broker")
        try:
            self._sock.settimeout(self.timeout)
            self._sock.sendall(data)
            self._last_tx = time.monotonic()
        except OSError as e:
            self.close()
            raise MqttError(f"MQTT send failed: {e}") from e

    def _recv_exact(self, n: int, deadline: Optional[float]) -> bytes:
        if self._sock is None:
            raise MqttError("not connected to MQTT broker")
        buf = bytearray()
        while len(buf) < n:
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("MQTT read timed out")
                self._sock.settimeout(min(1.0, left))
            try:
                chunk = self._sock.recv(n - len(buf))
            except (socket.timeout, TimeoutError, ssl.SSLWantReadError):
                if deadline is not None:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("MQTT read timed out")
                    continue
                if not buf:
                    raise
                continue
            except OSError as e:
                raise MqttError(f"MQTT connection lost: {e}") from e
            if not chunk:
                raise MqttError("MQTT broker closed the connection")
            buf += chunk
        return bytes(buf)

    def _read_packet(self, wait_timeout: Optional[float], deadline: Optional[float] = None) -> tuple[int, int, bytes]:
        """Read one MQTT packet.

        When `deadline` is given, raises TimeoutError if the packet is not complete
        by `deadline`. When `deadline` is None, waits up to `wait_timeout` for the
        first header byte (raising TimeoutError if idle) and then finishes reading
        the rest of the packet within `self.timeout`.
        """
        if self._sock is None:
            raise MqttError("not connected to MQTT broker")
        if deadline is None:
            self._sock.settimeout(wait_timeout)
            hdr = self._recv_exact(1, None)[0]
            pkt_deadline = time.monotonic() + max(0.2, self.timeout)
        else:
            hdr = self._recv_exact(1, deadline)[0]
            pkt_deadline = deadline

        try:
            mul, rem_len = 1, 0
            for _ in range(4):
                b = self._recv_exact(1, pkt_deadline)[0]
                rem_len += (b & 0x7F) * mul
                if not (b & 0x80):
                    break
                mul *= 128
            else:
                raise MqttError("malformed MQTT remaining length")
            if rem_len > MAX_PACKET_BYTES:
                raise MqttError(f"MQTT packet too large ({rem_len} bytes)")
            body = self._recv_exact(rem_len, pkt_deadline) if rem_len else b""
        except (socket.timeout, TimeoutError, ssl.SSLWantReadError) as e:
            if deadline is None:
                raise MqttError("MQTT read timed out mid-packet") from e
            raise
        self._last_rx = time.monotonic()
        return hdr >> 4, hdr & 0x0F, body

    def _handle_incoming(self, ptype: int, flags: int, body: bytes) -> None:
        if ptype == PKT_PUBLISH:
            topic, payload, pkt_id = parse_publish(flags, body)
            qos = (flags >> 1) & 0x03
            if qos == 1 and pkt_id is not None:
                self._send(pkt_puback(pkt_id))
            self._pending_messages.append((topic, payload))
        elif ptype == PKT_PINGRESP:
            self._ping_sent_at = None
        elif ptype == PKT_DISCONNECT:
            raise MqttError("MQTT broker disconnected")

    def _flush_messages(self) -> None:
        while self._pending_messages:
            topic, payload = self._pending_messages.pop(0)
            if self.on_message is not None:
                self.on_message(topic, payload)

    # ---- public lifecycle & operations
    def connect(self) -> int:
        """Open TCP/TLS connection, send CONNECT, and verify CONNACK."""
        self.close()
        try:
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise MqttError(f"Cannot connect to MQTT broker {self.host}:{self.port}: {e}") from e

        sock: socket.socket = raw
        if self.tls:
            try:
                ctx = ssl.create_default_context()
                if self.tls_insecure:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                sock = ctx.wrap_socket(raw, server_hostname=self.host)
                sock.settimeout(self.timeout)
            except OSError as e:
                try:
                    raw.close()
                except OSError:
                    pass
                raise MqttError(f"TLS handshake failed with {self.host}:{self.port}: {e}") from e

        self._sock = sock
        self._ping_sent_at = None
        self._pending_messages.clear()
        now = time.monotonic()
        self._last_tx = now
        self._last_rx = now

        try:
            deadline = time.monotonic() + self.timeout
            self._send(pkt_connect(
                self.client_id,
                clean_session=self.clean_session,
                keepalive=self.keepalive,
                username=self.username,
                password=self.password,
                will_topic=self.will_topic,
                will_payload=self.will_payload,
                will_qos=self.will_qos,
                will_retain=self.will_retain,
            ))
            ptype, _, body = self._read_packet(None, deadline=deadline)
            if ptype != PKT_CONNACK or len(body) != 2:
                raise MqttError(f"Expected CONNACK from broker, got packet type {ptype} (len={len(body)})")
            rc = body[1]
            if rc != 0:
                msg = CONNACK_ERRORS.get(rc, f"connection refused (CONNACK code {rc})")
                raise MqttConnAckError(rc, f"MQTT broker rejected connection: {msg}")
            return rc
        except TimeoutError as e:
            self.close()
            raise MqttError(f"Timed out waiting for CONNACK from {self.host}:{self.port}") from e
        except Exception:
            self.close()
            raise

    def publish(self, topic: str, payload: bytes | str, qos: int = 0, retain: bool = False) -> None:
        """Publish a message (QoS 0 or QoS 1). For QoS 1, waits for matching PUBACK."""
        pkt_id = self._next_pkt_id() if qos > 0 else None
        self._send(pkt_publish(topic, payload, qos=qos, retain=retain, pkt_id=pkt_id))
        if qos == 1:
            deadline = time.monotonic() + self.timeout
            try:
                while True:
                    ptype, flags, body = self._read_packet(None, deadline=deadline)
                    if ptype == PKT_PUBACK:
                        if len(body) != 2:
                            raise MqttError("malformed PUBACK packet")
                        ack_id = struct.unpack("!H", body)[0]
                        if ack_id == pkt_id:
                            break
                        continue
                    self._handle_incoming(ptype, flags, body)
            except TimeoutError as e:
                self.close()
                raise MqttError(f"Timed out waiting for PUBACK (packet {pkt_id})") from e
            except MqttError:
                self.close()
                raise
            self._flush_messages()

    def subscribe(self, topic: str, qos: int = 0) -> int:
        """Subscribe to a topic filter and wait for SUBACK. Returns granted QoS."""
        pkt_id = self._next_pkt_id()
        self._send(pkt_subscribe(pkt_id, topic, qos=qos))
        deadline = time.monotonic() + self.timeout
        granted = 0
        try:
            while True:
                ptype, flags, body = self._read_packet(None, deadline=deadline)
                if ptype == PKT_SUBACK:
                    if len(body) < 3:
                        raise MqttError("malformed SUBACK packet")
                    ack_id = struct.unpack("!H", body[:2])[0]
                    if ack_id != pkt_id:
                        continue
                    granted = body[2]
                    if granted == 0x80:
                        raise MqttError(f"MQTT broker refused subscription to '{topic}'")
                    break
                self._handle_incoming(ptype, flags, body)
        except TimeoutError as e:
            self.close()
            raise MqttError(f"Timed out waiting for SUBACK for '{topic}'") from e
        except MqttError:
            self.close()
            raise
        self._flush_messages()
        return granted

    def poll(self, timeout: float = 0.5) -> int:
        """Poll for incoming packets and maintain keepalive PINGREQ/PINGRESP.

        Returns the number of packets processed during this call.
        """
        if self._sock is None:
            raise MqttError("not connected to MQTT broker")
        count = 0
        wait = max(0.01, float(timeout))
        try:
            while True:
                try:
                    ptype, flags, body = self._read_packet(wait_timeout=wait, deadline=None)
                except (socket.timeout, TimeoutError, ssl.SSLWantReadError):
                    break
                count += 1
                self._handle_incoming(ptype, flags, body)
                # After handling one packet, drain any already-queued packets quickly
                wait = 0.01
        except MqttError:
            self.close()
            raise

        self._flush_messages()

        # Keepalive management
        if self.keepalive > 0 and self._sock is not None:
            now = time.monotonic()
            if self._ping_sent_at is not None and (now - self._ping_sent_at) > max(5.0, self.keepalive * 0.5 + 5.0):
                self.close()
                raise MqttError("MQTT broker stopped responding (PINGRESP timeout)")
            ping_interval = max(1.0, self.keepalive * 0.5)
            if self._ping_sent_at is None and (now - self._last_tx >= ping_interval or now - self._last_rx >= self.keepalive):
                self._send(RAW_PINGREQ)
                self._ping_sent_at = now
        return count

    def disconnect(self) -> None:
        """Send MQTT DISCONNECT cleanly and close the socket."""
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.settimeout(1.0)
                sock.sendall(RAW_DISCONNECT)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def close(self) -> None:
        """Close the underlying socket immediately without sending DISCONNECT."""
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
