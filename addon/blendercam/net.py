# SPDX-License-Identifier: GPL-3.0-or-later
"""TCP server for one phone. Pure Python, no bpy.

Every message is: uint32 BE length of what follows, uint8 kind, payload.
  1  JSON, both ways
  2  pose, phone to PC: little-endian double time, 3 floats position, 4 floats
     quaternion xyzw, uint8 tracking (0 none, 1 limited, 2 normal)
  3  JPEG, PC to phone; the phone answers each picture with {"t": "ack"}
  4  H.264 access unit in Annex B form, PC to phone, acknowledged the same way
  5  a piece of the video file announced by the last {"t": "clip", "size": ...}
"""
import collections
import hmac
import json
import math
import os
import re
import socket
import struct
import tempfile
import threading
import time

JSON, POSE, JPEG, H264, CLIP = 1, 2, 3, 4, 5
POSE_FMT = struct.Struct("<d7fB")
VERSION = 2
MAX_IN = 16 * 1024 * 1024
MAX_CLIP = 50 * 1024 ** 3
MAX_IN_FLIGHT = 3
TIMEOUT = 10.0


def pack(kind, payload):
    return struct.pack(">IB", len(payload) + 1, kind) + payload


def read_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        part = sock.recv(n - len(buf))
        if not part:
            raise ConnectionError("closed")
        buf += part
    return bytes(buf)


def read_message(sock, limit=MAX_IN):
    size, kind = struct.unpack(">IB", read_exact(sock, 5))
    if not 1 <= size <= limit:
        raise ConnectionError("bad message size")
    return kind, read_exact(sock, size - 1)


def lan_addresses():
    """This PC's IPv4 addresses, likely home-network ones first, VPN fakes dropped."""
    try:
        found = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        found = []
    found = [a for a in found if not re.match(r"127\.|169\.254\.|198\.1[89]\.", a)]

    def rank(a):
        if a.startswith("192.168."):
            return 0
        if a.startswith("10."):
            return 1
        return 2 if re.match(r"172\.(1[6-9]|2\d|3[01])\.", a) else 3
    return sorted(found, key=rank)


class _Client:
    def __init__(self, sock):
        self.sock = sock
        self.cond = threading.Condition()
        self.control = collections.deque()
        self.frame = None
        self.in_flight = 0
        self.closed = False
        self.h264 = False
        self.clip = None  # (meta, open file, its path, bytes left)

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def write_loop(self):
        try:
            while True:
                with self.cond:
                    self.cond.wait_for(lambda: self.closed or self.control or self.frame)
                    if self.closed:
                        return
                    if self.control:
                        data = self.control.popleft()
                    else:
                        data, self.frame = pack(*self.frame), None
                        self.in_flight += 1
                self.sock.sendall(data)
        except OSError:
            self.close()


class Server:
    """Events for the main thread collect in `inbox` as (kind, data) tuples:
    ("connected", name), ("disconnected", None), ("json", dict), ("pose", tuple),
    ("clip", (dict, path)).
    """

    def __init__(self, port, code, host="0.0.0.0"):
        self.code = code
        self.clip_dir = None  # where received videos go; None is the system temp folder
        self.inbox = collections.deque(maxlen=20000)
        self._client = None
        self._lock = threading.Lock()
        self._auth_lock = threading.Lock()
        self._stopping = False
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._listener.bind((host, port))
            self._listener.listen(4)
        except OSError:
            self._listener.close()
            raise
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()

    @property
    def connected(self):
        return self._client is not None

    @property
    def h264(self):
        client = self._client
        return client is not None and client.h264

    def stop(self):
        self._stopping = True
        self._listener.close()
        client = self._client
        if client:
            client.close()

    def send_json(self, message):
        client = self._client
        if client:
            with client.cond:
                client.control.append(pack(JSON, json.dumps(message).encode()))
                client.cond.notify_all()

    def wants_frame(self):
        """False while the phone is behind, so the picture never lags on a slow network."""
        client = self._client
        return client is not None and client.frame is None and client.in_flight < MAX_IN_FLIGHT

    def send_frame(self, kind, data):
        client = self._client
        if client:
            with client.cond:
                client.frame = kind, data
                client.cond.notify_all()

    def _accept_loop(self):
        while not self._stopping:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                if self._stopping:
                    return
                time.sleep(0.1)
                continue
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _handshake(self, sock, client):
        kind, data = read_message(sock, 4096)
        hello = json.loads(data) if kind == JSON else None
        if not isinstance(hello, dict) or hello.get("t") != "hello":
            raise ConnectionError("no hello")
        reason = None
        if hello.get("v") != VERSION:
            reason = "version"
        else:
            # One attempt at a time, and a wrong one costs a second: no fast guessing.
            with self._auth_lock:
                if not hmac.compare_digest(str(hello.get("code", "")).encode(), self.code.encode()):
                    reason = "code"
                    time.sleep(1.0)
        if reason:
            sock.sendall(pack(JSON, json.dumps({"t": "denied", "reason": reason}).encode()))
            return None
        client.h264 = "h264" in (hello.get("video") or ())
        return str(hello.get("name", "iPhone"))[:64]

    def _begin_clip(self, client, meta):
        self._drop_clip(client)
        size = int(meta["size"])
        if not 0 < size <= MAX_CLIP:
            raise ConnectionError("bad clip size")
        if self.clip_dir:
            os.makedirs(self.clip_dir, exist_ok=True)
        fd, path = tempfile.mkstemp(suffix=".part", prefix="blendercam_", dir=self.clip_dir)
        client.clip = meta, os.fdopen(fd, "wb"), path, size

    def _write_clip(self, client, data):
        if not client.clip:
            return
        meta, file, path, left = client.clip
        if len(data) > left:
            raise ConnectionError("clip is longer than announced")
        file.write(data)
        client.clip = meta, file, path, left - len(data)
        if len(data) == left:
            client.clip = None
            file.close()
            self.inbox.append(("clip", (meta, path)))

    @staticmethod
    def _drop_clip(client):
        if client.clip:
            _, file, path, _ = client.clip
            client.clip = None
            file.close()
            os.remove(path)

    def _serve(self, sock):
        client = _Client(sock)
        try:
            sock.settimeout(TIMEOUT)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            name = self._handshake(sock, client)
            if name is None:
                return
            with self._lock:
                old, self._client = self._client, client
                client.control.append(pack(JSON, b'{"t": "welcome"}'))
                self.inbox.append(("connected", name))
            if old:
                old.close()
            threading.Thread(target=client.write_loop, daemon=True).start()
            while not self._stopping:
                kind, data = read_message(sock)
                if self._client is not client:
                    return
                if kind == POSE and len(data) == POSE_FMT.size:
                    v = POSE_FMT.unpack(data)
                    if all(map(math.isfinite, v)) and any(v[4:8]):
                        # (time, position, quaternion wxyz, tracking)
                        self.inbox.append(("pose", (v[0], v[1:4], (v[7], *v[4:7]), v[8])))
                elif kind == CLIP:
                    self._write_clip(client, data)
                elif kind == JSON:
                    message = json.loads(data)
                    if not isinstance(message, dict):
                        continue
                    if message.get("t") == "ack":
                        with client.cond:
                            client.in_flight = max(0, client.in_flight - 1)
                    elif message.get("t") == "clip":
                        self._begin_clip(client, message)
                    elif message.get("t") != "ping":
                        self.inbox.append(("json", message))
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            pass
        finally:
            client.close()
            self._drop_clip(client)
            with self._lock:
                if self._client is client:
                    self._client = None
                    self.inbox.append(("disconnected", None))
