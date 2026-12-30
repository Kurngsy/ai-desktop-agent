#!/usr/bin/env python3
"""Long-lived pixel capture and fingerprint verification workers for desktop-control."""

import argparse
import json
import math
import socket
import sys
import threading
import time

import numpy as np
from PIL import Image, ImageFilter

import desktop_control as BASE


def emit(payload):
    sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n")
    sys.stdout.flush()


def parse_csv_ints(value):
    parts = [int(p.strip()) for p in value.split(",")]
    if len(parts) != 2:
        raise ValueError("expected two comma-separated integers")
    return parts


def parse_region(value):
    if isinstance(value, str):
        parts = [int(p.strip()) for p in value.split(",")]
    else:
        parts = [int(v) for v in value]
    if len(parts) != 4:
        raise ValueError("region must be x,y,w,h")
    x, y, w, h = parts
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ValueError("region must be non-negative and non-empty")
    return [x, y, w, h]


def fingerprint(roi, grid):
    contiguous = np.ascontiguousarray(roi, dtype=np.uint8)
    image = Image.fromarray(contiguous, mode="RGB")
    gray = image.convert("L").resize((grid[0], grid[1]), Image.Resampling.BILINEAR)
    gray = gray.filter(ImageFilter.GaussianBlur(radius=0.7))
    return np.asarray(gray, dtype=np.uint8).reshape(-1).tolist()


def fingerprint_stats(reference, current):
    a = np.asarray(reference, dtype=np.float64).reshape(-1)
    b = np.asarray(current, dtype=np.float64).reshape(-1)
    if a.size == 0 or a.size != b.size:
        raise ValueError("fingerprint shape mismatch")
    mean_a = float(a.mean())
    mean_b = float(b.mean())
    centered_a = a - mean_a
    centered_b = b - mean_b
    var_a = float(np.dot(centered_a, centered_a))
    var_b = float(np.dot(centered_b, centered_b))
    if var_a == 0.0 or var_b == 0.0:
        corr = 1.0 if var_a == 0.0 and var_b == 0.0 and mean_a == mean_b else 0.0
    else:
        corr = float(np.dot(centered_a, centered_b) / math.sqrt(var_a * var_b))
    mae = float(np.abs(a - b).mean())
    return {
        "mae": round(mae, 3),
        "correlation": round(corr, 5),
        "similarity": round(1.0 - mae / 255.0, 5),
        "ref_mean": round(mean_a, 3),
        "cur_mean": round(mean_b, 3),
    }


class LocalPublisher:
    def __init__(self, host, port):
        self.host = host
        self.port = int(port)
        self.clients = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((self.host, self.port))
        self.server.listen(4)
        self.server.settimeout(0.3)
        self.thread = threading.Thread(target=self._accept_loop, name="publisher-accept", daemon=True)
        self.thread.start()

    def _accept_loop(self):
        while not self.stop_event.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.5)
            with self.lock:
                self.clients.append(conn)

    def publish(self, payload):
        data = (json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
        dead = []
        with self.lock:
            for conn in self.clients:
                try:
                    conn.sendall(data)
                except OSError:
                    dead.append(conn)
            for conn in dead:
                try:
                    conn.close()
                except OSError:
                    pass
                if conn in self.clients:
                    self.clients.remove(conn)

    def client_count(self):
        with self.lock:
            return len(self.clients)

    def close(self):
        self.stop_event.set()
        try:
            self.server.close()
        except OSError:
            pass
        with self.lock:
            for conn in list(self.clients):
                try:
                    conn.close()
                except OSError:
                    pass
            self.clients.clear()


class CaptureRunner:
    def __init__(self, args):
        self.args = args
        self.publisher = LocalPublisher(args.host, args.port)
        self.config_lock = threading.Lock()
        self.config = {
            "region": parse_region(args.region),
            "interval": max(0.03, float(args.interval)),
            "grid": parse_csv_ints(args.grid),
        }
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._capture_loop, name="pixel-capture", daemon=True)
        self.seq = 0
        self.last_fp = None
        self.last_error = None
        self.last_event_ms = 0

    def _snapshot_config(self):
        with self.config_lock:
            return {
                "region": list(self.config["region"]),
                "interval": self.config["interval"],
                "grid": list(self.config["grid"]),
            }

    def _capture_loop(self):
        camera = None
        last_frame = None
        try:
            camera = BASE.make_camera(int(self.args.output_index))
            while not self.stop_event.is_set():
                started = time.perf_counter()
                cfg = self._snapshot_config()
                try:
                    frame = BASE.grab_dxgi_frame(camera, last_frame=last_frame, timeout=float(self.args.timeout))
                    last_frame = frame
                    x, y, w, h = cfg["region"]
                    sh, sw = frame.shape[:2]
                    if x + w > sw or y + h > sh:
                        raise ValueError("capture region lies outside %dx%d desktop" % (sw, sh))
                    roi = frame[y:y + h, x:x + w]
                    fp = fingerprint(roi, cfg["grid"])
                    mean = sum(fp) / len(fp)
                    if self.last_fp is None or len(self.last_fp) != len(fp):
                        motion = 0.0
                    else:
                        motion = sum(abs(a - b) for a, b in zip(fp, self.last_fp)) / len(fp)
                    self.last_fp = fp
                    self.seq += 1
                    cursor_x, cursor_y = BASE.cursor_position()
                    now_ms = int(time.time() * 1000)
                    payload = {
                        "type": "frame",
                        "seq": self.seq,
                        "t_ms": now_ms,
                        "region": cfg["region"],
                        "grid": cfg["grid"],
                        "mean": round(mean, 3),
                        "motion": round(motion, 3),
                        "pos": [int(cursor_x), int(cursor_y)],
                        "pixels": fp,
                    }
                    self.publisher.publish(payload)
                    if not self.args.quiet:
                        emit({
                            "t": "c",
                            "s": self.seq,
                            "u": payload["mean"],
                            "d": payload["motion"],
                            "p": payload["pos"],
                            "n": self.publisher.client_count(),
                        })
                    self.last_error = None
                    self.last_event_ms = now_ms
                except Exception as error:
                    self.last_error = "%s: %s" % (type(error).__name__, error)
                    emit({"type": "capture_error", "error": self.last_error})
                delay = cfg["interval"] - (time.perf_counter() - started)
                if delay > 0:
                    self.stop_event.wait(delay)
        except Exception as error:
            self.last_error = "%s: %s" % (type(error).__name__, error)
            emit({"type": "capture_fatal", "error": self.last_error})

    def start(self):
        self.thread.start()

    def command(self, request):
        cmd = request.get("cmd")
        request_id = request.get("id")
        if cmd == "set_region":
            region = parse_region(request["region"])
            with self.config_lock:
                self.config["region"] = region
                if "interval" in request:
                    self.config["interval"] = max(0.03, float(request["interval"]))
                if "grid" in request:
                    self.config["grid"] = parse_csv_ints(request["grid"]) if isinstance(request["grid"], str) else [int(v) for v in request["grid"]]
            emit({"id": request_id, "ok": True, "cmd": cmd, "region": region, "interval": self._snapshot_config()["interval"], "grid": self._snapshot_config()["grid"]})
            return True
        if cmd == "status":
            cfg = self._snapshot_config()
            emit({"id": request_id, "ok": True, "seq": self.seq, "clients": self.publisher.client_count(), "region": cfg["region"], "interval": cfg["interval"], "grid": cfg["grid"], "error": self.last_error})
            return True
        if cmd == "quit":
            self.stop_event.set()
            emit({"id": request_id, "ok": True, "bye": True})
            return False
        emit({"id": request_id, "ok": False, "error": "unknown command: %s" % cmd})
        return True


class VerificationRunner:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.reference = None
        self.reference_meta = None
        self.latest = None
        self.verify_enabled = False
        self.min_corr = float(args.min_corr)
        self.max_mae = float(args.max_mae)
        self.emit_every = max(0, int(args.emit_every))
        self.checked = 0
        self.last_match = None
        self.last_stats = None
        self.thread = threading.Thread(target=self._receive_loop, name="fingerprint-verify", daemon=True)

    def _connect(self):
        while not self.stop_event.is_set():
            try:
                sock = socket.create_connection((self.args.host, int(self.args.port)), timeout=1.0)
                sock.settimeout(0.5)
                return sock
            except OSError:
                time.sleep(0.15)
        return None

    def _receive_loop(self):
        sock = self._connect()
        if sock is None:
            return
        emit({"type": "verify_connected", "host": self.args.host, "port": int(self.args.port)})
        buffer = b""
        try:
            while not self.stop_event.is_set():
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if not line:
                        continue
                    try:
                        frame = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    self._handle_frame(frame)
        except OSError as error:
            emit({"type": "verify_error", "error": "%s: %s" % (type(error).__name__, error)})
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _handle_frame(self, frame):
        with self.lock:
            self.latest = frame
            if not self.verify_enabled or self.reference is None:
                return
            current = frame.get("pixels", [])
            if len(current) != len(self.reference):
                emit({"type": "verify_error", "error": "fingerprint shape mismatch"})
                return
            result = fingerprint_stats(self.reference, current)
            matched = result["correlation"] >= self.min_corr and result["mae"] <= self.max_mae
            self.checked += 1
            self.last_match = matched
            self.last_stats = result
            state_changed = matched != getattr(self, "_previous_match", None)
            periodic = self.emit_every > 0 and self.checked % self.emit_every == 0
            if state_changed or periodic:
                self._previous_match = matched
                emit({
                    "t": "v",
                    "s": int(frame.get("seq", 0)),
                    "p": frame.get("pos"),
                    "a": result["mae"],
                    "r": result["correlation"],
                    "m": 1 if matched else 0,
                    "k": self.checked,
                })

    def start(self):
        self.thread.start()

    def command(self, request):
        cmd = request.get("cmd")
        request_id = request.get("id")
        with self.lock:
            if cmd == "set_reference":
                if self.latest is None:
                    emit({"id": request_id, "ok": False, "error": "no captured frame yet"})
                    return True
                self.reference = list(self.latest["pixels"])
                self.reference_meta = {
                    "seq": self.latest.get("seq"),
                    "t_ms": self.latest.get("t_ms"),
                    "pos": self.latest.get("pos"),
                    "mean": self.latest.get("mean"),
                    "region": self.latest.get("region"),
                    "grid": self.latest.get("grid"),
                }
                emit({"id": request_id, "ok": True, "cmd": cmd, "reference": self.reference_meta})
                return True
            if cmd == "verify_start":
                if self.reference is None:
                    emit({"id": request_id, "ok": False, "error": "no reference saved"})
                    return True
                self.verify_enabled = True
                self.min_corr = float(request.get("min_corr", self.min_corr))
                self.max_mae = float(request.get("max_mae", self.max_mae))
                self.emit_every = max(0, int(request.get("emit_every", self.emit_every)))
                self.checked = 0
                self._previous_match = None
                emit({"id": request_id, "ok": True, "cmd": cmd, "min_corr": self.min_corr, "max_mae": self.max_mae, "emit_every": self.emit_every})
                return True
            if cmd == "verify_stop":
                self.verify_enabled = False
                emit({"id": request_id, "ok": True, "cmd": cmd, "checks": self.checked})
                return True
            if cmd == "status":
                latest = self.latest or {}
                emit({"id": request_id, "ok": True, "verify_enabled": self.verify_enabled, "reference": self.reference_meta, "latest": {"seq": latest.get("seq"), "t_ms": latest.get("t_ms"), "pos": latest.get("pos"), "mean": latest.get("mean"), "motion": latest.get("motion")}, "last": self.last_stats, "checks": self.checked, "last_match": self.last_match})
                return True
            if cmd == "quit":
                self.stop_event.set()
                emit({"id": request_id, "ok": True, "bye": True})
                return False
        emit({"id": request_id, "ok": False, "error": "unknown command: %s" % cmd})
        return True


def build_parser():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="mode", required=True)
    capture = sub.add_parser("capture")
    capture.add_argument("--host", default="127.0.0.1")
    capture.add_argument("--port", type=int, default=17831)
    capture.add_argument("--region", required=True)
    capture.add_argument("--interval", type=float, default=0.2)
    capture.add_argument("--grid", default="16,10")
    capture.add_argument("--output-index", type=int, default=0)
    capture.add_argument("--timeout", type=float, default=1.5)
    capture.add_argument("--quiet", action="store_true")
    verify = sub.add_parser("verify")
    verify.add_argument("--host", default="127.0.0.1")
    verify.add_argument("--port", type=int, default=17831)
    verify.add_argument("--min-corr", type=float, default=0.45)
    verify.add_argument("--max-mae", type=float, default=24.0)
    verify.add_argument("--emit-every", type=int, default=0)
    return parser


def run_capture(args):
    runner = CaptureRunner(args)
    emit({"type": "capture_ready", "host": args.host, "port": int(args.port), "region": parse_region(args.region), "interval": float(args.interval), "grid": parse_csv_ints(args.grid)})
    runner.start()
    keep_running = True
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            keep_running = runner.command(request)
        except Exception as error:
            emit({"ok": False, "error": "%s: %s" % (type(error).__name__, error)})
        if not keep_running:
            break
    runner.stop_event.set()
    runner.publisher.close()


def run_verify(args):
    runner = VerificationRunner(args)
    emit({"type": "verify_ready", "host": args.host, "port": int(args.port), "min_corr": float(args.min_corr), "max_mae": float(args.max_mae)})
    runner.start()
    keep_running = True
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            keep_running = runner.command(request)
        except Exception as error:
            emit({"ok": False, "error": "%s: %s" % (type(error).__name__, error)})
        if not keep_running:
            break
    runner.stop_event.set()
    runner.thread.join(timeout=1.0)


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.mode == "capture":
        run_capture(args)
    else:
        run_verify(args)


if __name__ == "__main__":
    main()
