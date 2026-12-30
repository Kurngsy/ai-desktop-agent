"""Manual isolated live check for Visual Memory V2.

This script never sends desktop input. It starts a throwaway daemon on a random
loopback port with a temporary runtime directory, captures a small desktop ROI,
and exercises the visual RPC surface.
"""

import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path(sys.executable)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Client:
    def __init__(self, port, token):
        self.port = port
        self.token = token

    def call(self, method, params=None, timeout=10.0):
        payload = {
            "request_id": "smoke",
            "token": self.token,
            "method": method,
            "params": params or {},
        }
        raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
        with socket.create_connection(("127.0.0.1", self.port), timeout=min(5.0, timeout)) as sock:
            sock.settimeout(timeout)
            sock.sendall(raw)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        line = b"".join(chunks).split(b"\n", 1)[0]
        response = json.loads(line.decode("utf-8"))
        if response.get("ok") is not True:
            raise RuntimeError("%s failed: %s" % (method, response.get("error")))
        return response


def wait_until(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError("isolated visual daemon did not become ready")


def main():
    port = free_port()
    with tempfile.TemporaryDirectory(prefix="visual-v2-smoke-") as runtime:
        process = subprocess.Popen(
            [
                str(PYTHON), "-B", str(ROOT / "desktop_agent" / "daemon.py"),
                "--port", str(port), "--runtime-dir", runtime,
            ],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            token_path = Path(runtime) / "token.txt"
            token = wait_until(
                lambda: token_path.read_text(encoding="utf-8").strip()
                if token_path.exists() and token_path.read_text(encoding="utf-8").strip() else None
            )
            client = Client(port, token)
            wait_until(lambda: client.call("ping").get("version") == "0.5.0")

            started = client.call("visual_start", {
                "region": [0, 0, 480, 320],
                "interval_s": 0.08,
                "analysis_width": 320,
                "stable_ms": 80,
                "history": 16,
                "max_regions": 8,
                "max_watchers": 4,
            })
            world_id = started["visual_world"]["world_id"]
            wait_until(lambda: (client.call("visual_status")["visual_world"]["scene_rev"] or 0) >= 3)

            brief = client.call("visual_brief", {"max_regions": 8, "max_changes": 8})
            baseline = int(brief["scene_rev"])
            difference = client.call("visual_diff", {
                "since_rev": baseline,
                "include_images": False,
            })
            inspected = client.call("visual_inspect", {
                "bbox": [40, 40, 120, 90],
                "max_width": 120,
                "quality": 65,
                "include_image": True,
            })
            assert inspected["image"].startswith("data:image/jpeg;base64,")
            assert inspected["file_written"] is False

            watch = client.call("visual_watch_when", {
                "name": "smoke-next-scenes",
                "expr": {"scene_rev": {"gte": baseline + 2}},
                "once": True,
                "timeout_s": 4.0,
            })
            events = client.call("events", {"since": 0, "timeout": 4.0, "limit": 100})["events"]
            matching = [
                event for event in events
                if event.get("type") == "visual_condition" and event.get("watch_id") == watch["watch_id"]
            ]
            assert matching and matching[0]["state"] == "satisfied"

            final_status = client.call("visual_status")["visual_world"]
            stopped = client.call("visual_stop")
            assert stopped["visual_world"]["running"] is False
            summary = {
                "ok": True,
                "version": "0.5.0",
                "world_id": world_id,
                "scene_rev": final_status["scene_rev"],
                "baseline_rev": difference["baseline_rev"],
                "change_count": difference["change_count"],
                "regions": len(brief["regions"]),
                "image_bytes": len(inspected["image"]),
                "watch_state": matching[0]["state"],
                "input_methods_called": [],
            }
            print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
        finally:
            try:
                token_path = Path(runtime) / "token.txt"
                if token_path.exists():
                    Client(port, token_path.read_text(encoding="utf-8").strip()).call("shutdown", timeout=2.0)
            except Exception:
                pass
            try:
                process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=3.0)
        if process.returncode != 0:
            stderr = process.stderr.read().decode("utf-8", "replace")
            raise RuntimeError("smoke daemon exited %s: %s" % (process.returncode, stderr))


if __name__ == "__main__":
    main()
