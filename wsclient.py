"""Minimal RFC 6455 websocket client, standard library only.

The project has no third-party dependencies and this keeps it that way. It
implements exactly what the Polymarket market channel needs: a client-side
handshake, masked text frames out, unmasked frames in, ping/pong, and close.
Not a general-purpose implementation -- no extensions, no compression.
"""

import base64
import json
import os
import socket
import ssl
import struct
import threading
import urllib.parse

OP_CONT, OP_TEXT, OP_BIN = 0x0, 0x1, 0x2
OP_CLOSE, OP_PING, OP_PONG = 0x8, 0x9, 0xA


_SSL_CTX = None


def _ssl_context():
    """A context with a real CA bundle.

    Homebrew's Python ships no root certificates, so the TLS handshake here
    fails verification even though `requests`-based libraries in the same venv
    work -- they carry certifi. poly_bot never hit this because it ran on
    /usr/bin/python3, which has the system roots. Borrow certifi's bundle when
    it is installed and fall back to the default otherwise.
    """
    global _SSL_CTX
    if _SSL_CTX is None:
        try:
            import certifi
            _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            _SSL_CTX = ssl.create_default_context()
    return _SSL_CTX


class WebSocketError(Exception):
    status = None       # HTTP status, when the handshake was refused


class WebSocket:
    def __init__(self, url, timeout=30, headers=None):
        u = urllib.parse.urlparse(url)
        secure = u.scheme == "wss"
        port = u.port or (443 if secure else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query

        raw = socket.create_connection((u.hostname, port), timeout=timeout)
        if secure:
            self.sock = _ssl_context().wrap_socket(raw, server_hostname=u.hostname)
        else:
            self.sock = raw

        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\n"
               f"Host: {u.hostname}\r\n"
               f"Upgrade: websocket\r\n"
               f"Connection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Version: 13\r\n"
               + "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
               + "\r\n")
        self.sock.sendall(req.encode())

        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("connection closed during handshake")
            resp += chunk
        status = resp.split(b"\r\n", 1)[0].decode(errors="replace")
        if "101" not in status:
            err = WebSocketError(f"handshake failed: {status}")
            parts = status.split()
            err.status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
            self.sock.close()
            raise err

        # The server may send its first frame along with the handshake.
        self._buf = resp.split(b"\r\n\r\n", 1)[1]
        self._out = threading.Lock()    # one thread may subscribe while another answers pings
        self.closed = False

    # ------------------------------------------------------------------ output

    def send_text(self, text):
        payload = text.encode()
        mask = os.urandom(4)
        n = len(payload)
        header = bytearray([0x80 | OP_TEXT])
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        header += mask
        header += bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._out:
            self.sock.sendall(bytes(header))

    def send_json(self, obj):
        self.send_text(json.dumps(obj))

    def _send_control(self, opcode, payload=b""):
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode, 0x80 | len(payload)])
        header += mask
        header += bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._out:
            self.sock.sendall(bytes(header))

    # ------------------------------------------------------------------- input

    def _recv_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WebSocketError("connection closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv(self):
        """Next application message as text, or None for control frames."""
        first = self._recv_exact(2)
        fin = bool(first[0] & 0x80)
        opcode = first[0] & 0x0F
        masked = bool(first[1] & 0x80)
        length = first[1] & 0x7F

        if length == 126:
            length = struct.unpack(">H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._recv_exact(8))[0]

        mask = self._recv_exact(4) if masked else None
        payload = self._recv_exact(length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

        if opcode == OP_PING:
            self._send_control(OP_PONG, payload)
            return None
        if opcode == OP_PONG:
            return None
        if opcode == OP_CLOSE:
            self.closed = True
            raise WebSocketError("server closed connection")

        # Reassemble continuation frames before returning.
        while not fin:
            nxt = self._recv_exact(2)
            op = nxt[0] & 0x0F
            ln = nxt[1] & 0x7F
            m2 = bool(nxt[1] & 0x80)
            if ln == 126:
                ln = struct.unpack(">H", self._recv_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._recv_exact(8))[0]
            mk = self._recv_exact(4) if m2 else None
            part = self._recv_exact(ln) if ln else b""
            if mk:
                part = bytes(b ^ mk[i % 4] for i, b in enumerate(part))
            if op >= OP_CLOSE:          # control frames may fall between fragments
                if op == OP_PING:
                    self._send_control(OP_PONG, part)
                elif op == OP_CLOSE:
                    self.closed = True
                    raise WebSocketError("server closed connection")
                continue
            fin = bool(nxt[0] & 0x80)
            payload += part

        if opcode in (OP_TEXT, OP_CONT):
            return payload.decode(errors="replace")
        return None

    def ping(self):
        self._send_control(OP_PING)

    def close(self):
        if not self.closed:
            try:
                self._send_control(OP_CLOSE)
            except Exception:
                pass
            self.closed = True
        try:
            self.sock.close()
        except Exception:
            pass
