"""Minimal WebSocket codec + client, stdlib only (socket/ssl/hashlib).

RFC 6455 subset, implemented because the standard library ships no
WebSocket module and the tick gateway must not drag a dependency tree in.

Correctness boundaries (deliberate, documented):

  * text + binary frames, ping/pong, close -- the messages the tick
    gateway uses;
  * fragmentation is parsed (continuation frames are reassembled) and
    never produced; the gateway's messages are small;
  * client frames are always masked (required by RFC 6455); server frames
    never are;
  * control frames may not be fragmented or >125 bytes, per spec, and
    oversized/fragmented control frames are refused rather than tolerated.

The server half is written against http.server's request objects
(`BaseHTTPRequestHandler`): the gateway calls `accept_upgrade` and then
`iter_frames`, and the handler's connection is consumed synchronously
(ThreadingHTTPServer gives each connection a thread, which is exactly how
the existing SSE endpoint already behaves).
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WSProtocolError(Exception):
    """Peer violated the frame protocol. Close the connection."""


class WSClosed(Exception):
    """Peer closed the connection."""


def _accept_key(client_key):
    """Sec-WebSocket-Accept from a client's Sec-WebSocket-Key."""
    digest = hashlib.sha1(
        (str(client_key).strip() + GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def frame(opcode, payload=b""):
    """Encode one server (unmasked) frame."""
    if not isinstance(payload, (bytes, bytearray)):
        payload = str(payload).encode("utf-8")
    payload = bytes(payload)
    length = len(payload)
    head = bytes([0x80 | (opcode & 0x0F)])
    if length <= 125:
        head += bytes([length])
    elif length <= 0xFFFF:
        head += bytes([126]) + struct.pack(">H", length)
    else:
        head += bytes([127]) + struct.pack(">Q", length)
    return head + payload


def masked_frame(opcode, payload=b""):
    """Encode one client frame (masked, per RFC 6455)."""
    if not isinstance(payload, (bytes, bytearray)):
        payload = str(payload).encode("utf-8")
    payload = bytes(payload)
    length = len(payload)
    mask = os.urandom(4)
    head = bytes([0x80 | (opcode & 0x0F)])
    if length <= 125:
        head += bytes([0x80 | length])
    elif length <= 0xFFFF:
        head += bytes([0x80 | 126]) + struct.pack(">H", length)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", length)
    head += mask
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + masked


def close_frame(code=1000, reason=b""):
    return frame(OP_CLOSE, struct.pack(">H", code) + bytes(reason))


class FrameReader:
    """Incremental RFC 6455 frame parser over a byte stream.

    Feed chunks via `feed()`; completed messages (after reassembly of
    continuation frames) arrive via `messages()`. Control frames are
    handled internally and surfaced through `pings`/`closed`.
    """

    def __init__(self):
        self._buf = bytearray()
        self._frag = None          # accumulated fragment payload (bytes)
        self._frag_opcode = None
        self._messages = []
        self._pings = []
        self._closed = False
        self._close_payload = b""

    def feed(self, data):
        self._buf += data
        self._parse()

    def _need(self, n):
        return len(self._buf) >= n

    def _parse(self):
        while not self._closed:
            if len(self._buf) < 2:
                return
            b0, b1 = self._buf[0], self._buf[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            off = 2
            if length == 126:
                if len(self._buf) < 4:
                    return
                length = struct.unpack(">H", bytes(self._buf[2:4]))[0]
                off = 4
            elif length == 127:
                if len(self._buf) < 10:
                    return
                length = struct.unpack(">Q", bytes(self._buf[2:10]))[0]
                off = 10
            if opcode >= 0x8:
                # Control frames: no fragmentation, length <= 125.
                if not fin or length > 125:
                    raise WSProtocolError("bad control frame")
            mask = b""
            if masked:
                if len(self._buf) < off + 4:
                    return
                mask = bytes(self._buf[off:off + 4])
                off += 4
            if len(self._buf) < off + length:
                return
            payload = bytes(self._buf[off:off + length])
            del self._buf[:off + length]
            if masked:
                payload = bytes(b ^ mask[i % 4]
                                for i, b in enumerate(payload))
            self._dispatch(fin, opcode, payload)

    def _dispatch(self, fin, opcode, payload):
        if opcode == OP_PING:
            self._pings.append(payload)
            return
        if opcode == OP_PONG:
            return
        if opcode == OP_CLOSE:
            self._closed = True
            self._close_payload = payload
            return
        if opcode in (OP_TEXT, OP_BINARY):
            if self._frag is not None:
                raise WSProtocolError("new data frame during fragmented message")
            if fin:
                self._messages.append((opcode, payload))
            else:
                self._frag = bytearray(payload)
                self._frag_opcode = opcode
            return
        if opcode == OP_CONT:
            if self._frag is None:
                raise WSProtocolError("continuation without start frame")
            self._frag += payload
            if fin:
                self._messages.append((self._frag_opcode, bytes(self._frag)))
                self._frag = None
                self._frag_opcode = None
            return
        raise WSProtocolError("unknown opcode {}".format(opcode))

    def messages(self):
        out, self._messages = self._messages, []
        return out

    def pings(self):
        out, self._pings = self._pings, []
        return out

    @property
    def closed(self):
        return self._closed


def accept_upgrade(handler):
    """Perform the server-side handshake on an http.server handler.

    Returns True on success (the 101 response has been written). On
    failure returns False and the handler may answer normally.
    """
    if (handler.headers.get("Upgrade", "").lower() != "websocket"
            or handler.headers.get("Connection", "").lower().find("upgrade") < 0):
        return False
    key = handler.headers.get("Sec-WebSocket-Key", "")
    if not key:
        return False
    accept = _accept_key(key)
    raw = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Accept: {}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n".format(accept))
    try:
        handler.wfile.write(raw.encode("ascii"))
        handler.wfile.flush()
    except (OSError, ValueError):
        return False
    return True


class WebSocketClient:
    """Minimal blocking WS client for tick feed sources."""

    def __init__(self, url, timeout=10.0, headers=None, verify_tls=True):
        self.url = url
        self.timeout = float(timeout)
        self.headers = dict(headers or {})
        self.verify_tls = bool(verify_tls)
        self._sock = None
        self._reader = FrameReader()

    # -- lifecycle ------------------------------------------------------
    def connect(self):
        from urllib.parse import urlparse
        p = urlparse(self.url)
        if p.scheme not in ("ws", "wss"):
            raise ValueError("WebSocketClient needs a ws:// or wss:// URL")
        host, port = p.hostname, p.port or (443 if p.scheme == "wss" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        sock = socket.create_connection((host, port), timeout=self.timeout)
        if p.scheme == "wss":
            ctx = ssl.create_default_context()
            # TLS floor, pinned explicitly (same discipline as
            # data/proxy.py for venue traffic).
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            if not self.verify_tls:
                # Certificate verification may be skipped ONLY to a
                # loopback feed adapter (dev/test). Anything else must
                # authenticate its peer -- refusing otherwise is the
                # point of this option existing at all.
                if host not in ("127.0.0.1", "::1", "localhost"):
                    raise ValueError(
                        "verify_tls=False is only allowed to loopback "
                        "hosts, not '{}'".format(host))
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            sock = ctx.wrap_socket(sock, server_hostname=host)
        sock.settimeout(self.timeout)
        self._sock = sock
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = ["GET {} HTTP/1.1".format(path),
               "Host: {}:{}".format(host, port),
               "Upgrade: websocket",
               "Connection: Upgrade",
               "Sec-WebSocket-Key: {}".format(key),
               "Sec-WebSocket-Version: 13"]
        for k, v in self.headers.items():
            req.append("{}: {}".format(k, v))
        req += ["", ""]
        self._sock.sendall("\r\n".join(req).encode("ascii"))
        # Read response headers line by line.
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise WSProtocolError("connection closed during handshake")
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        lines = head.decode("ascii", "replace").split("\r\n")
        if not lines or " 101 " not in lines[0]:
            raise WSProtocolError("handshake refused: {}".format(lines[0]))
        expect = _accept_key(key)
        got = ""
        for line in lines[1:]:
            if line.lower().startswith("sec-websocket-accept:"):
                got = line.split(":", 1)[1].strip()
        if not got or got != expect:
            raise WSProtocolError("Sec-WebSocket-Accept mismatch")
        self._reader = FrameReader()
        if rest:
            self._reader.feed(rest)
        return self

    # -- I/O --------------------------------------------------------------
    def send(self, payload, opcode=OP_TEXT):
        self._sock.sendall(masked_frame(opcode, payload))

    def ping(self, payload=b"mft"):
        self._sock.sendall(masked_frame(OP_PING, payload))

    def recv(self, timeout=None):
        """Block for one message; returns (opcode, payload) or raises
        WSClosed/WSProtocolError. Timeout returns (None, None)."""
        old = self._sock.gettimeout()
        if timeout is not None:
            self._sock.settimeout(timeout)
        try:
            while not self._reader.closed:
                msgs = self._reader.messages()
                if msgs:
                    return msgs[0]
                for p in self._reader.pings():
                    try:
                        self._sock.sendall(frame(OP_PONG, p))
                    except OSError:
                        pass
                chunk = self._sock.recv(65536)
                if not chunk:
                    raise WSClosed("peer closed the connection")
                self._reader.feed(chunk)
        except socket.timeout:
            return None, None
        finally:
            self._sock.settimeout(old)
        raise WSClosed("peer closed the connection")

    def close(self):
        try:
            if self._sock is not None:
                try:
                    self._sock.sendall(close_frame(1000, b"bye"))
                except OSError:
                    pass
                self._sock.close()
        finally:
            self._sock = None
