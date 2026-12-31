"""Concurrent, cache-backed non-model observation sources."""

import base64
import collections
import concurrent.futures
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
import time


UIA_POSITIVE_TTL_S = 1.0
UIA_NEGATIVE_TTL_S = 30.0
OCR_CACHE_TTL_S = 10.0
OCR_QUEUE_LIMIT = 4

_CJK_SPACE = re.compile(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")


def clean_ocr_text(value):
    return _CJK_SPACE.sub("", str(value or ""))


class LatencyTracker:
    def __init__(self, limit=512):
        self.limit = int(limit)
        self.lock = threading.Lock()
        self.samples = collections.defaultdict(lambda: collections.deque(maxlen=self.limit))

    def record(self, name, elapsed_ms):
        try:
            value = max(0.0, float(elapsed_ms))
        except (TypeError, ValueError):
            return
        with self.lock:
            self.samples[str(name)].append(value)

    @staticmethod
    def _percentile(sorted_values, percentile):
        if not sorted_values:
            return None
        index = int(round((len(sorted_values) - 1) * percentile))
        return round(sorted_values[index], 2)

    def snapshot(self):
        result = {}
        with self.lock:
            items = [(name, list(values)) for name, values in self.samples.items()]
        for name, values in items:
            values.sort()
            result[name] = {
                "count": len(values),
                "p50_ms": self._percentile(values, 0.50),
                "p95_ms": self._percentile(values, 0.95),
                "max_ms": round(values[-1], 2) if values else None,
            }
        return result


def _compact_uia_elements(elements, limit=24):
    compact = []
    for item in list(elements or [])[:limit]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        compact.append({
            "element_id": str(item.get("element_id") or ""),
            "name": name[:240] + ("..." if len(name) > 240 else ""),
            "role": str(item.get("role") or ""),
            "control_type": int(item.get("control_type") or 0),
            "automation_id": str(item.get("automation_id") or "")[:160],
            "class_name": str(item.get("class_name") or "")[:160],
            "rect": list(item.get("rect") or []),
            "center": list(item.get("center") or []),
            "coordinate_space": "screen_px",
            "interactive": bool(item.get("interactive", False)),
            "enabled": bool(item.get("enabled", False)),
            "focusable": bool(item.get("focusable", False)),
            "focused": bool(item.get("focused", False)),
            "offscreen": bool(item.get("offscreen", False)),
        })
    return compact


class UIASource:
    """One reusable UIA worker with positive and negative result caching."""

    def __init__(self, monotonic=None):
        self.monotonic = monotonic or time.monotonic
        self.condition = threading.Condition()
        self.jobs = collections.deque()
        self.pending = {}
        self.cache = collections.OrderedDict()
        self.stopped = False
        self.thread = threading.Thread(
            target=self._worker, name="observation-uia", daemon=True
        )
        self.thread.start()

    def _worker(self):
        inspector = None
        inspector_factory = None
        while True:
            with self.condition:
                while not self.jobs and not self.stopped:
                    self.condition.wait()
                if self.stopped:
                    return
                key, hwnd, factory = self.jobs.popleft()
            started = time.perf_counter()
            source_status = "ok"
            elements = []
            error = None
            try:
                if inspector is None or inspector_factory is not factory:
                    inspector = factory()
                    inspector_factory = factory
                tree = inspector.elements_for_hwnd(
                    int(hwnd),
                    max_elements=24,
                    interactive_only=True,
                    include_offscreen=False,
                )
                elements = _compact_uia_elements(tree.get("elements") or [])
                if not elements:
                    source_status = "empty"
            except Exception as caught:
                inspector = None
                inspector_factory = None
                source_status = "unavailable"
                error = "%s: %s" % (type(caught).__name__, caught)
            result = {
                "status": source_status,
                "elements": elements,
                "element_count": len(elements),
                "truncated": len(elements) >= 24,
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "error": error,
            }
            with self.condition:
                job = self.pending.pop(key, None)
                ttl = UIA_POSITIVE_TTL_S if elements else UIA_NEGATIVE_TTL_S
                self.cache[key] = {
                    "result": result,
                    "completed_monotonic": self.monotonic(),
                    "ttl_s": ttl,
                }
                while len(self.cache) > 24:
                    self.cache.popitem(last=False)
                if job is not None:
                    job["result"] = copy.deepcopy(result)
                    job["event"].set()
                self.condition.notify_all()

    def observe(self, inspector_factory, hwnd, soft_timeout_s=0.35):
        hwnd = int(hwnd)
        key = (hwnd, inspector_factory)
        now = self.monotonic()
        with self.condition:
            cached = self.cache.get(key)
            if cached is not None:
                age = now - cached["completed_monotonic"]
                if age <= cached["ttl_s"]:
                    result = copy.deepcopy(cached["result"])
                    result.update({
                        "cached": True,
                        "age_ms": round(age * 1000.0, 2),
                        "stale": False,
                    })
                    return result
                self.cache.pop(key, None)
            job = self.pending.get(key)
            if job is None:
                if len(self.jobs) >= 1:
                    return {
                        "status": "pending",
                        "elements": [],
                        "element_count": 0,
                        "cached": False,
                        "age_ms": None,
                        "stale": True,
                        "latency_ms": round(float(soft_timeout_s) * 1000.0, 2),
                    }
                job = {"event": threading.Event(), "result": None}
                self.pending[key] = job
                self.jobs.append((key, hwnd, inspector_factory))
                self.condition.notify_all()
        job["event"].wait(max(0.0, float(soft_timeout_s)))
        result = job.get("result")
        if result is None:
            return {
                "status": "pending",
                "elements": [],
                "element_count": 0,
                "cached": False,
                "age_ms": None,
                "stale": True,
                "latency_ms": round(float(soft_timeout_s) * 1000.0, 2),
            }
        result = copy.deepcopy(result)
        result.update({"cached": False, "age_ms": 0.0, "stale": False})
        return result

    def peek(self, inspector_factory, hwnd):
        key = (int(hwnd), inspector_factory)
        now = self.monotonic()
        with self.condition:
            cached = self.cache.get(key)
            if cached is not None:
                age = now - cached["completed_monotonic"]
                if age <= cached["ttl_s"]:
                    result = copy.deepcopy(cached["result"])
                    result.update({
                        "cached": True,
                        "age_ms": round(age * 1000.0, 2),
                        "stale": False,
                    })
                    return result
                self.cache.pop(key, None)
        return {
            "status": "pending", "reason": "uia_enrichment_pending",
            "elements": [], "element_count": 0,
            "cached": False, "age_ms": None, "stale": True,
            "latency_ms": 0.0,
        }

    def close(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()


class WindowsOCRSource:
    """Persistent local Windows OCR process with an asynchronous result cache."""

    def __init__(self, worker_script=None, monotonic=None):
        self.worker_script = Path(worker_script or (
            Path(__file__).resolve().parent / "windows_ocr_worker.ps1"
        ))
        self.monotonic = monotonic or time.monotonic
        self.condition = threading.Condition()
        self.queue = collections.deque()
        self.pending = {}
        self.cache = collections.OrderedDict()
        self.process = None
        self.ready = None
        self.stopped = False
        self.worker = threading.Thread(
            target=self._worker, name="observation-ocr", daemon=True
        )
        self.worker.start()

    @staticmethod
    def _normalize(payload):
        lines = []
        for item in payload.get("lines") or []:
            words = []
            xs, ys, x2s, y2s = [], [], [], []
            for word in item.get("words") or []:
                bbox = [float(value) for value in (word.get("bbox") or [])]
                if len(bbox) != 4:
                    continue
                x, y, width, height = bbox
                xs.append(x)
                ys.append(y)
                x2s.append(x + width)
                y2s.append(y + height)
                words.append({
                    "text": clean_ocr_text(word.get("text")),
                    "bbox": [round(value, 2) for value in bbox],
                })
            if xs:
                bbox = [
                    round(min(xs), 2), round(min(ys), 2),
                    round(max(x2s) - min(xs), 2), round(max(y2s) - min(ys), 2),
                ]
            else:
                bbox = []
            lines.append({
                "text": clean_ocr_text(item.get("text")),
                "bbox": bbox,
                "words": words,
            })
        return {
            "status": "ok" if lines else "empty",
            "language": payload.get("language"),
            "image_width": int(payload.get("image_width") or 0),
            "image_height": int(payload.get("image_height") or 0),
            "text": clean_ocr_text(payload.get("text")),
            "text_angle": float(payload.get("text_angle") or 0.0),
            "lines": lines,
            "line_count": len(lines),
            "coordinate_space": "image_px",
        }

    def _ensure_process(self):
        if self.process is not None and self.process.poll() is None:
            return
        self.process = subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(self.worker_script),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ready_line = self.process.stdout.readline()
        try:
            ready = json.loads(ready_line)
        except Exception:
            ready = {"ready": False, "error": "ocr_worker_start_failed"}
        self.ready = ready
        if not ready.get("ready"):
            raise RuntimeError(ready.get("error") or "ocr_worker_unavailable")

    def _worker(self):
        while True:
            with self.condition:
                while not self.queue and not self.stopped:
                    self.condition.wait()
                if self.stopped:
                    break
                job = self.queue.popleft()
            started = time.perf_counter()
            try:
                self._ensure_process()
                request = {
                    "id": job["id"],
                    "image_base64": base64.b64encode(job["image_bytes"]).decode("ascii"),
                }
                self.process.stdin.write(json.dumps(request) + "\n")
                self.process.stdin.flush()
                response_line = self.process.stdout.readline()
                response = json.loads(response_line)
                if not response.get("ok"):
                    raise RuntimeError(response.get("error") or "ocr_failed")
                result = self._normalize(response)
                result["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
            except Exception as error:
                self.process = None
                result = {
                    "status": "unavailable",
                    "error": "%s: %s" % (type(error).__name__, error),
                    "lines": [],
                    "line_count": 0,
                    "language": None,
                    "coordinate_space": "image_px",
                    "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                }
            with self.condition:
                self.cache[job["key"]] = {
                    "result": copy.deepcopy(result),
                    "completed_monotonic": self.monotonic(),
                }
                while len(self.cache) > 16:
                    self.cache.popitem(last=False)
                job["result"] = result
                self.pending.pop(job["key"], None)
                job["event"].set()
                self.condition.notify_all()

    def observe(self, image_bytes, soft_timeout_s=0.30):
        if not image_bytes:
            return {
                "status": "unavailable", "error": "image_unavailable",
                "lines": [], "line_count": 0, "coordinate_space": "image_px",
                "cached": False, "age_ms": None, "stale": True,
            }
        key = hashlib.sha256(image_bytes).hexdigest()
        with self.condition:
            cached = self.cache.get(key)
            now = self.monotonic()
            if cached is not None and now - cached["completed_monotonic"] <= OCR_CACHE_TTL_S:
                result = copy.deepcopy(cached["result"])
                result.update({
                    "cached": True,
                    "age_ms": round((now - cached["completed_monotonic"]) * 1000.0, 2),
                    "stale": False,
                })
                return result
            job = self.pending.get(key)
            if job is None:
                if len(self.queue) >= OCR_QUEUE_LIMIT:
                    return {
                        "status": "pending", "reason": "ocr_queue_busy",
                        "lines": [], "line_count": 0, "coordinate_space": "image_px",
                        "cached": False, "age_ms": None, "stale": True,
                        "latency_ms": round(float(soft_timeout_s) * 1000.0, 2),
                    }
                job = {
                    "id": "ocr-%d" % int(time.time() * 1000000),
                    "key": key,
                    "image_bytes": bytes(image_bytes),
                    "event": threading.Event(),
                    "result": None,
                }
                self.pending[key] = job
                self.queue.append(job)
                self.condition.notify_all()
        job["event"].wait(max(0.0, float(soft_timeout_s)))
        result = job.get("result")
        if result is None:
            return {
                "status": "pending", "reason": "ocr_soft_deadline",
                "lines": [], "line_count": 0, "coordinate_space": "image_px",
                "cached": False, "age_ms": None, "stale": True,
                "latency_ms": round(float(soft_timeout_s) * 1000.0, 2),
            }
        result = copy.deepcopy(result)
        result.update({"cached": False, "age_ms": 0.0, "stale": False})
        return result

    def peek(self, image_bytes):
        if not image_bytes:
            return {
                "status": "unavailable", "error": "image_unavailable",
                "lines": [], "line_count": 0, "coordinate_space": "image_px",
                "cached": False, "age_ms": None, "stale": True,
            }
        key = hashlib.sha256(image_bytes).hexdigest()
        with self.condition:
            cached = self.cache.get(key)
            now = self.monotonic()
            if cached is not None and now - cached["completed_monotonic"] <= OCR_CACHE_TTL_S:
                result = copy.deepcopy(cached["result"])
                result.update({
                    "cached": True,
                    "age_ms": round((now - cached["completed_monotonic"]) * 1000.0, 2),
                    "stale": False,
                })
                return result
        return {
            "status": "pending", "reason": "ocr_enrichment_pending",
            "lines": [], "line_count": 0, "coordinate_space": "image_px",
            "cached": False, "age_ms": None, "stale": True,
            "latency_ms": 0.0,
        }

    def close(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()
        process = self.process
        if process is not None and process.poll() is None:
            try:
                process.stdin.close()
            except Exception:
                pass
            try:
                if process.stdout is not None:
                    process.stdout.close()
            except Exception:
                pass
            try:
                process.terminate()
                process.wait(timeout=1.5)
            except Exception:
                pass


class ObservationCoordinator:
    def __init__(self, monotonic=None):
        self.monotonic = monotonic or time.monotonic
        self.uia = UIASource(monotonic=monotonic)
        self.ocr = WindowsOCRSource(monotonic=monotonic)
        self.latency = LatencyTracker()
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="observation-wait"
        )
        self.profiles = {}

    def _ocr_skipped(self):
        return {
            "status": "skipped", "reason": "uia_profile_covers_semantics",
            "language": None, "image_width": 0, "image_height": 0,
            "text": "", "text_angle": 0.0, "lines": [], "line_count": 0,
            "coordinate_space": "image_px",
            "cached": False, "age_ms": None, "stale": False, "latency_ms": 0.0,
        }

    def peek(self, image_bytes, inspector_factory=None, hwnd=None, profile_key=None):
        if hwnd is not None and inspector_factory is not None:
            uia = self.uia.peek(inspector_factory, int(hwnd))
        else:
            uia = {
                "status": "unavailable", "error": "target_window_unavailable",
                "elements": [], "element_count": 0,
                "cached": False, "age_ms": None, "stale": True, "latency_ms": 0.0,
            }
        profile = self.profiles.get(profile_key) if profile_key is not None else None
        if profile and profile.get("uia_rich"):
            ocr = self._ocr_skipped()
        else:
            ocr = self.ocr.peek(image_bytes)
        return {"uia": uia, "ocr": ocr, "wait_ms": 0.0}

    def observe(self, image_bytes, inspector_factory=None, hwnd=None,
                uia_budget_s=0.35, ocr_budget_s=0.25, profile_key=None):
        started = time.perf_counter()
        uia_future = None
        ocr_future = None
        if hwnd is not None and inspector_factory is not None:
            uia_future = self.executor.submit(
                self.uia.observe, inspector_factory, int(hwnd), uia_budget_s
            )
        else:
            uia_future = self.executor.submit(lambda: {
                "status": "unavailable", "error": "target_window_unavailable",
                "elements": [], "element_count": 0,
                "cached": False, "age_ms": None, "stale": True,
                "latency_ms": 0.0,
            })
        profile = self.profiles.get(profile_key) if profile_key is not None else None
        if profile and profile.get("uia_rich"):
            ocr_future = self.executor.submit(self._ocr_skipped)
        elif image_bytes:
            ocr_future = self.executor.submit(
                self.ocr.observe, image_bytes, ocr_budget_s
            )
        else:
            ocr_future = self.executor.submit(lambda: {
                "status": "unavailable", "error": "image_unavailable",
                "lines": [], "line_count": 0,
                "cached": False, "age_ms": None, "stale": True,
                "latency_ms": 0.0,
            })
        def take(future, name):
            try:
                return future.result(timeout=max(uia_budget_s, ocr_budget_s) + 0.15)
            except Exception as error:
                return {
                    "status": "pending", "reason": name + "_soft_deadline",
                    "cached": False, "age_ms": None, "stale": True,
                    "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    "error": str(error),
                }
        result = {"uia": take(uia_future, "uia"), "ocr": take(ocr_future, "ocr")}
        if profile_key is not None and result["uia"].get("status") in ("ok", "empty"):
            self.profiles[profile_key] = {
                "uia_rich": int(result["uia"].get("element_count") or 0) >= 6,
                "updated_monotonic": self.monotonic(),
            }
            while len(self.profiles) > 64:
                self.profiles.pop(next(iter(self.profiles)))
        elapsed = (time.perf_counter() - started) * 1000.0
        self.latency.record("observation.enrichment", elapsed)
        result["wait_ms"] = round(elapsed, 2)
        return result

    def close(self):
        self.uia.close()
        self.ocr.close()
        self.executor.shutdown(wait=False)


__all__ = [
    "LatencyTracker",
    "ObservationCoordinator",
    "UIASource",
    "WindowsOCRSource",
    "clean_ocr_text",
]
