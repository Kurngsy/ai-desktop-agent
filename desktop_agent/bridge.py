"""Persistent local RPC bridge for AI hosts.

This client keeps one authenticated socket open and separates binary images
from model-visible text, while the daemon's existing RPC contract is unchanged.
"""

import base64
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid


class BridgeError(RuntimeError):
    pass


class ModelObservation:
    def __init__(self, metadata, images=None):
        self.metadata = metadata
        self.images = list(images or [])

    def content_blocks(self):
        blocks = [{
            "type": "text",
            "text": json.dumps(self.metadata, ensure_ascii=False, separators=(",", ":")),
        }]
        for image in self.images:
            blocks.append({
                "type": "image",
                "mime_type": image["mime_type"],
                "data": bytes(image["data"]),
            })
        return blocks

    def __getitem__(self, key):
        return self.metadata[key]


class DesktopBridge:
    def __init__(self, runtime_dir=None, host="127.0.0.1", port=17832,
                 timeout=35.0):
        runtime = Path(runtime_dir or os.environ.get("DESKTOP_AGENT_RUNTIME_DIR") or (
            Path(__file__).resolve().parent.parent / "runtime"
        ))
        self.token = (runtime / "token.txt").read_text(encoding="utf-8").strip()
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.lock = threading.RLock()
        self.socket = None
        self.reader = None

    def connect(self):
        with self.lock:
            if self.socket is not None:
                return
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(self.timeout)
            self.socket = sock
            self.reader = sock.makefile("rb")

    def close(self):
        with self.lock:
            reader = self.reader
            sock = self.socket
            self.reader = None
            self.socket = None
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def call(self, method, params=None):
        request_id = "bridge-%s" % uuid.uuid4().hex
        payload = {
            "method": str(method),
            "params": params or {},
            "token": self.token,
            "request_id": request_id,
        }
        encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
        started = time.perf_counter()
        with self.lock:
            for attempt in range(2):
                try:
                    self.connect()
                    self.socket.sendall(encoded)
                    line = self.reader.readline()
                    if not line:
                        raise ConnectionError("daemon closed the persistent connection")
                    response = json.loads(line)
                    break
                except (OSError, ConnectionError):
                    self.close()
                    if attempt:
                        raise
        if isinstance(response, dict):
            timings = response.setdefault("timings_ms", {})
            if isinstance(timings, dict):
                timings.setdefault(
                    "client_roundtrip_ms",
                    round((time.perf_counter() - started) * 1000.0, 2),
                )
        return response

    @staticmethod
    def _extract_images(payload):
        images = []
        if isinstance(payload, dict):
            for key, value in list(payload.items()):
                if key == "image" and isinstance(value, str) and value.startswith("data:") and "," in value:
                    header, encoded = value.split(",", 1)
                    mime_type = header[5:].split(";", 1)[0] or "image/jpeg"
                    images.append({
                        "mime_type": mime_type,
                        "data": base64.b64decode(encoded),
                    })
                    payload[key] = {"transport": "native_image_content", "mime_type": mime_type}
                else:
                    images.extend(DesktopBridge._extract_images(value))
        elif isinstance(payload, list):
            for item in payload:
                images.extend(DesktopBridge._extract_images(item))
        return images

    def observe(self, method="snapshot", params=None):
        response = self.call(method, params or {})
        images = self._extract_images(response)
        return ModelObservation(response, images)

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


__all__ = ["DesktopBridge", "ModelObservation"]
