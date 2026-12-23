# BREADCRUMB: server/control > tuya_lan - self-contained Tuya v3.3 LAN client (AES-ECB frames over TCP 6668). Contract: ADR-0044.
# REUSE-WHEN: any Tuya WiFi device on protocol 3.3 must be read/controlled locally, without the vendor cloud.
"""Tuya LAN protocol 3.3 client — status, set, push updates over one persistent TCP connection (port 6668).

Self-contained on purpose: ha-2 is offline, and its venv already has `cryptography`; a new pip package would be
a gated install. Only 3.3 is implemented (3.4/3.5 negotiate a session key); another version is refused loudly.

Frame:  000055aa | seq u32 | cmd u32 | len u32 | [retcode u32, device->us only] | payload | crc32 | 0000aa55
Payload: AES-128-ECB(PKCS7(json)), key = the device's 16-char local key. Commands other than a query carry a
clear "3.3" + 12 zero bytes first; the device's pushes carry the same 15 bytes.

Not thread-safe: one owner per connection (server/ingest/tuya_bridge.py). The key never appears in an error.
"""
from __future__ import annotations

import json
import socket
import struct
import time
import zlib

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PORT = 6668
PREFIX, SUFFIX = 0x000055AA, 0x0000AA55
_PREFIX_B = struct.pack(">I", PREFIX)
CMD_CONTROL, CMD_STATUS, CMD_HEARTBEAT, CMD_QUERY, CMD_CONTROL_NEW = 0x07, 0x08, 0x09, 0x0A, 0x0D
VERSION_HEADER = b"3.3" + b"\0" * 12
MAX_FRAME = 8192


class TuyaError(OSError):
    """Unreachable, closed, or answering with something we can't decode. An OSError so callers catch one type."""


def _cipher(key: bytes):
    return Cipher(algorithms.AES(key), modes.ECB())


def encrypt(key: bytes, data: bytes) -> bytes:
    p = padding.PKCS7(128).padder()
    e = _cipher(key).encryptor()
    return e.update(p.update(data) + p.finalize()) + e.finalize()


def decrypt(key: bytes, data: bytes) -> bytes:
    d = _cipher(key).decryptor()
    u = padding.PKCS7(128).unpadder()
    return u.update(d.update(data) + d.finalize()) + u.finalize()


def pack(seq: int, cmd: int, payload: bytes) -> bytes:
    head = struct.pack(">IIII", PREFIX, seq, cmd, len(payload) + 8) + payload
    return head + struct.pack(">II", zlib.crc32(head) & 0xFFFFFFFF, SUFFIX)


def unpack(buf: bytes) -> tuple[list[tuple[int, int, bytes]], bytes]:
    """([(seq, cmd, body)...], remainder). `body` still includes a retcode if the device sent one."""
    out = []
    while True:
        i = buf.find(_PREFIX_B)
        if i < 0:
            return out, buf[-3:]                          # a prefix may be split across reads
        buf = buf[i:]
        if len(buf) < 16:
            return out, buf
        _, seq, cmd, n = struct.unpack(">IIII", buf[:16])
        if not 8 <= n <= MAX_FRAME:
            buf = buf[4:]                                 # not a real frame: resync past this prefix
            continue
        if len(buf) < 16 + n:
            return out, buf
        frame, buf = buf[:16 + n], buf[16 + n:]
        crc, suffix = struct.unpack(">II", frame[-8:])
        if suffix == SUFFIX and crc == (zlib.crc32(frame[:-8]) & 0xFFFFFFFF):
            out.append((seq, cmd, frame[16:-8]))


class TuyaClient:
    def __init__(self, host: str, dev_id: str, local_key: str, *, version: str = "3.3", port: int = PORT,
                 timeout: float = 4.0):
        if str(version) != "3.3":
            raise ValueError(f"tuya protocol {version} is not supported (3.3 only)")
        self._key = str(local_key).encode()
        if len(self._key) != 16:
            raise ValueError("tuya local key must be 16 characters")
        self.host, self.port, self.dev_id, self.timeout = host, port, dev_id, timeout
        self.sock: socket.socket | None = None
        self._buf, self._seq = b"", 0
        self._new_query = False                           # "device22" units want the query as CONTROL_NEW
        self.last_rx = 0.0

    # ── connection ──
    def connect(self) -> None:
        self.close()
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.last_rx = time.monotonic()

    def close(self) -> None:
        s, self.sock, self._buf = self.sock, None, b""
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    def _send(self, cmd: int, obj: dict | None, header: bool) -> None:
        if self.sock is None:
            raise TuyaError("not connected")
        body = encrypt(self._key, json.dumps(obj or {}, separators=(",", ":")).encode())
        self._seq += 1
        self.sock.settimeout(self.timeout)
        self.sock.sendall(pack(self._seq, cmd, (VERSION_HEADER if header else b"") + body))

    # ── requests (fire; the answer arrives through recv) ──
    def query(self) -> None:
        t = str(int(time.time()))
        if self._new_query:
            self._send(CMD_CONTROL_NEW, {"devId": self.dev_id, "uid": self.dev_id, "t": t,
                                         "dps": {"1": None, "2": None}}, True)
        else:
            self._send(CMD_QUERY, {"gwId": self.dev_id, "devId": self.dev_id, "uid": self.dev_id, "t": t}, False)

    def set_dps(self, dps: dict) -> None:
        self._send(CMD_CONTROL, {"devId": self.dev_id, "uid": self.dev_id, "t": str(int(time.time())),
                                 "dps": dps}, True)

    def heartbeat(self) -> None:
        self._send(CMD_HEARTBEAT, {}, False)

    # ── receive ──
    def recv(self, timeout: float) -> dict:
        """Wait up to `timeout` for data; return the merged {dp: value} it carried ({} = nothing/ack only)."""
        if self.sock is None:
            raise TuyaError("not connected")
        self.sock.settimeout(max(timeout, 0.001))
        try:
            data = self.sock.recv(4096)
        except (TimeoutError, socket.timeout):
            return {}
        if not data:
            raise TuyaError("connection closed by the device")
        frames, self._buf = unpack(self._buf + data)
        dps: dict = {}
        for _seq, cmd, body in frames:
            self.last_rx = time.monotonic()
            dps.update(self._decode(cmd, body))
        return dps

    def _decode(self, cmd: int, body: bytes) -> dict:
        if len(body) >= 4 and body[:3] == b"\0\0\0":      # retcode (0/1); ciphertext never starts this way in practice
            body = body[4:]
        if body.startswith(b"3.3"):
            body = body[len(VERSION_HEADER):]
        if not body or cmd == CMD_HEARTBEAT:
            return {}
        if b"data unvalid" in body:                       # sent in clear by some units
            return self._switch_query()
        if len(body) % 16:
            return {}
        try:
            text = decrypt(self._key, body)
        except ValueError:
            raise TuyaError("cannot decrypt the reply: wrong local key? (re-pairing replaces it)") from None
        if b"data unvalid" in text:
            return self._switch_query()
        try:
            dps = json.loads(text).get("dps")
        except (ValueError, AttributeError):
            return {}
        return {str(k): v for k, v in dps.items() if v is not None} if isinstance(dps, dict) else {}

    def _switch_query(self) -> dict:
        if not self._new_query:
            self._new_query = True
            self.query()
        return {}

    def status(self, wait: float | None = None) -> dict:
        """Query and collect until an answer with data points arrives (or TuyaError)."""
        self.query()
        end = time.monotonic() + (wait or self.timeout)
        while (left := end - time.monotonic()) > 0:
            if dps := self.recv(left):
                return dps
        raise TuyaError("no status reply")
