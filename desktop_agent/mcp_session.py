"""Stateful MCP desktop session with cheap background change detection."""

from io import BytesIO
import collections
import copy
import hashlib
import json
import math
import secrets
import threading
import time

from PIL import Image, ImageChops

try:
    from desktop_agent.errors import AgentRequestError
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from errors import AgentRequestError


IDLE_LEASE_S = 120.0
MATERIAL_MOTION_THRESHOLD = 1.0
IDLE_FULL_COOLDOWN_S = 10.0
PENDING_FALLBACK_S = 0.8
MAX_IDLE_POLL_S = 3.0
WATCH_INTERVAL_S = 0.20
WATCH_COLLECT_INTERVAL_S = 0.12
DETAIL_MAX_WIDTH = 2000
DETAIL_QUALITY = 85
DETAIL_WIDTH_LIMIT = 3840
DETAIL_QUALITY_LIMIT = 95
MAX_OBSERVE_SERIES_COUNT = 8
MAX_OBSERVE_SERIES_INTERVAL_MS = 5000.0
MAX_OBSERVE_SERIES_TOTAL_MS = 30000.0
MAX_RETAINED_OBSERVATION_SERIES = 8


class DesktopMCPSession:
    def __init__(self, bridge_factory, notify=None, access_check=None):
        self.bridge_factory = bridge_factory
        self.notify = notify or (lambda *_args, **_kwargs: None)
        self.access_check = access_check
        self.lock = threading.RLock()
        self.foreground = None
        self.background = None
        self.session_id = None
        self.target_hwnd = None
        self.agent_hwnd = None
        self.initialization = {}
        self.blockers_active = False
        self.region = None
        self.max_width = 1100
        self.quality = 62
        self.revision = 0
        self.base_revision = 0
        self.enrichment_revision = 0
        self.latest_observation_id = None
        self.enrichment_polling = False
        self.latest = None
        self.latest_digest = None
        self.latest_captured_ms = None
        self.latest_received_monotonic = None
        self.latest_image_diff = None
        self.latest_image_changed = False
        self.latest_enrichment_only = False
        self.latest_refresh_reason = None
        self.last_draft_revision = None
        self.last_draft_pending = None
        self.pending_actions = []
        self.action_sequence = 0
        self.observation_series = collections.OrderedDict()
        self.observation_series_threads = []
        self.observation_series_sequence = 0
        self.stop_event = threading.Event()
        self.thread = None
        self.watcher_id = None
        self.watcher_last_seq = 0
        self.watcher_last_motion = 0.0
        self.window_rect = None
        self.geometry_revision = 0
        self.observed_geometry_revision = 0
        self.dirty_change = False
        self.last_material_change = 0.0
        self.last_automatic_refresh = 0.0
        self.last_tool_monotonic = time.monotonic()
        self.idle_delay_s = 0.5
        self.background_sleeping = False
        self.stats = {
            "light_checks": 0,
            "full_observations": 0,
            "enrichment_polls": 0,
            "enrichment_completions": 0,
            "background_full_observations": 0,
            "explicit_full_observations": 0,
            "detail_observations": 0,
            "ocr_runs": 0,
            "uia_runs": 0,
            "changes_detected": 0,
            "action_changes_observed": 0,
            "action_change_ms_total": 0.0,
            "stale_coordinate_rejections": 0,
            "idle_expirations": 0,
            "foreground_recoveries": 0,
        }

    def _log(self, data, level="info"):
        try:
            self.notify("notifications/message", {
                "level": level,
                "logger": "ai-desktop-agent",
                "data": data,
            })
        except Exception:
            pass

    def _snapshot_params(self):
        params = {
            "window_hwnd": int(self.target_hwnd),
            "max_width": int(self.max_width),
            "quality": int(self.quality),
            "exclude_occluders": True,
            "defer_enrichment": True,
        }
        if self.region:
            params["region"] = list(self.region)
        return params

    @staticmethod
    def _digest(observation):
        images = observation.images or []
        hasher = hashlib.sha256()
        for image in images:
            hasher.update(image["data"])
        metadata = json.loads(json.dumps(observation.metadata))
        metadata.pop("timings_ms", None)
        snapshot = metadata.get("snapshot") or {}
        snapshot.pop("captured_ms", None)
        sources = (snapshot.get("observation") or {}).get("sources") or {}
        for source in (sources.get("ocr"), sources.get("uia")):
            if isinstance(source, dict):
                source.pop("age_ms", None)
                source.pop("cached", None)
                source.pop("latency_ms", None)
        hasher.update(json.dumps(metadata, ensure_ascii=True, sort_keys=True).encode("utf-8"))
        return hasher.hexdigest()

    @staticmethod
    def _target_rect(observation):
        snapshot = observation.metadata.get("snapshot") or {}
        target = snapshot.get("target_window") or {}
        rect = target.get("rect") or snapshot.get("window_rect")
        return list(rect) if isinstance(rect, list) and len(rect) == 4 else None

    @staticmethod
    def _image_diff_bbox(previous, current):
        if not previous or not current:
            return None
        try:
            before = Image.open(BytesIO(previous)).convert("RGB")
            after = Image.open(BytesIO(current)).convert("RGB")
            if before.size != after.size:
                return {"bbox": [0, 0, after.width, after.height], "coverage_ratio": 1.0}
            difference = ImageChops.difference(before, after).convert("L")
            mask = difference.point(lambda value: 255 if value >= 32 else 0)
            bbox = mask.getbbox()
            count = mask.histogram()[255]
            area = after.width * after.height
            ratio = float(count) / float(max(1, area))
            if bbox is None or ratio < 0.0005:
                return None
            padding = 6
            x1 = max(0, bbox[0] - padding)
            y1 = max(0, bbox[1] - padding)
            x2 = min(after.width, bbox[2] + padding)
            y2 = min(after.height, bbox[3] + padding)
            return {
                "bbox": [x1, y1, x2 - x1, y2 - y1],
                "coverage_ratio": round(ratio, 6),
            }
        except Exception:
            return None

    @staticmethod
    def _crop_image(image, bbox):
        try:
            source = Image.open(BytesIO(image["data"])).convert("RGB")
            x, y, width, height = [int(value) for value in bbox]
            crop = source.crop((x, y, min(source.width, x + width), min(source.height, y + height)))
            buffer = BytesIO()
            crop.save(buffer, format="JPEG", quality=85, optimize=False)
            return {"mime_type": "image/jpeg", "data": buffer.getvalue()}
        except Exception:
            return image

    @staticmethod
    def _detail_options(arguments):
        raw_width = arguments.get("max_width", DETAIL_MAX_WIDTH)
        raw_quality = arguments.get("quality", DETAIL_QUALITY)
        try:
            max_width = int(raw_width)
            quality = int(raw_quality)
        except (TypeError, ValueError):
            raise AgentRequestError(
                "detail max_width and quality must be integers",
                kind="invalid_observation_options",
                hint="Use max_width 320..3840 and quality 20..95.",
            )
        if max_width < 320 or max_width > DETAIL_WIDTH_LIMIT:
            raise AgentRequestError(
                "detail max_width must be between 320 and %d" % DETAIL_WIDTH_LIMIT,
                kind="invalid_observation_options",
                details={"max_width": max_width},
            )
        if quality < 20 or quality > DETAIL_QUALITY_LIMIT:
            raise AgentRequestError(
                "detail quality must be between 20 and %d" % DETAIL_QUALITY_LIMIT,
                kind="invalid_observation_options",
                details={"quality": quality},
            )
        region = arguments.get("region")
        if region is not None:
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise AgentRequestError(
                    "detail region must be [x, y, width, height]",
                    kind="invalid_observation_options",
                )
            try:
                region = [int(value) for value in region]
            except (TypeError, ValueError):
                raise AgentRequestError(
                    "detail region values must be integers",
                    kind="invalid_observation_options",
                )
            if region[2] <= 0 or region[3] <= 0:
                raise AgentRequestError(
                    "detail region width and height must be positive",
                    kind="invalid_observation_options",
                    details={"region": region},
                )
        return max_width, quality, region

    @staticmethod
    def _project_draft_status(response):
        status = response.get("draft_monitor") if isinstance(response, dict) else None
        if not isinstance(status, dict):
            error = response.get("error") if isinstance(response, dict) else None
            return {
                "available": False,
                "error": (error or {}).get("message") if isinstance(error, dict) else error,
            }
        current = status.get("current")
        projected = None
        if isinstance(current, dict):
            projected = {
                key: current.get(key)
                for key in ("revision", "value", "length", "focused", "truncated")
            }
        return {
            "available": True,
            "enabled": bool(status.get("enabled")),
            "running": bool(status.get("running")),
            "revision": int(status.get("revision", 0) or 0),
            "acknowledged_revision": int(status.get("acknowledged_revision", 0) or 0),
            "pending_intervention": bool(status.get("pending_intervention")),
            "polling_mode": status.get("polling_mode"),
            "current_interval": status.get("current_interval"),
            "foreground_active": bool(status.get("foreground_active")),
            "pointer_takeover_active": bool(
                status.get("pointer_takeover_active")
            ),
            "current": projected,
            "last_error": status.get("last_error"),
        }

    def _read_draft_status(self, bridge):
        try:
            return self._project_draft_status(bridge.call("draft_status", {}))
        except Exception as error:
            return {"available": False, "error": "%s: %s" % (type(error).__name__, error)}

    def _draft_event_locked(self, draft):
        revision = draft.get("revision") if draft.get("available") else None
        pending = draft.get("pending_intervention") if draft.get("available") else None
        if revision is None or (revision == self.last_draft_revision and pending == self.last_draft_pending):
            return None
        self.last_draft_revision = revision
        self.last_draft_pending = pending
        return dict(draft)

    def _apply_draft_to_latest_locked(self, draft):
        event = self._draft_event_locked(draft)
        if event is not None and self.latest is not None:
            self.latest.metadata["draft_monitor"] = dict(draft)
            self.revision += 1
        return event

    def _update_geometry_locked(self, rect):
        if not isinstance(rect, list) or len(rect) != 4:
            return False
        rect = [int(value) for value in rect]
        if rect == self.window_rect:
            return False
        self.window_rect = rect
        self.geometry_revision += 1
        self.dirty_change = True
        return self.geometry_revision > 1

    def _accept_observation_locked(self, observation):
        previous_image = None
        if self.latest is not None and self.latest.images:
            previous_image = self.latest.images[0]["data"]
        current_image = observation.images[0]["data"] if observation.images else None
        digest = self._digest(observation)
        changed = digest != self.latest_digest
        image_diff = self._image_diff_bbox(previous_image, current_image) if changed else None
        geometry_changed = self._update_geometry_locked(self._target_rect(observation))
        if changed:
            self.revision += 1
            if previous_image is None or current_image != previous_image:
                self.base_revision += 1
            self.latest_digest = digest
            self.latest_image_diff = image_diff
            self.latest_image_changed = bool(previous_image is not None and current_image != previous_image)
            self.latest_enrichment_only = False
            self.dirty_change = False
        self.latest = observation
        snapshot = observation.metadata.get("snapshot") or {}
        obs_meta = snapshot.get("observation") or {}
        self.latest_observation_id = obs_meta.get("observation_id")
        self.enrichment_polling = bool(obs_meta.get("enrichment_pending"))
        self.latest_captured_ms = snapshot.get("captured_ms")
        self.latest_received_monotonic = time.monotonic()
        completed = []
        for pending in self.pending_actions:
            if (changed or geometry_changed) and self.revision >= pending["before_revision"]:
                pending["after_revision"] = self.revision
                pending["observed_change"] = bool(changed or geometry_changed)
                pending["observed_after_ms"] = round(
                    (time.monotonic() - pending["dispatch_monotonic"]) * 1000.0, 2
                )
                completed.append(dict(pending))
        self.pending_actions = [
            item for item in self.pending_actions if item.get("after_revision") is None
        ]
        draft = observation.metadata.get("draft_monitor") or {}
        draft_event = self._draft_event_locked(draft)
        return changed, geometry_changed, completed, draft_event

    def _refresh(self, bridge, reason):
        observation = bridge.observe("snapshot", self._snapshot_params())
        observation.metadata["draft_monitor"] = self._read_draft_status(bridge)
        sources = ((observation.metadata.get("snapshot") or {}).get("observation") or {}).get("sources") or {}
        with self.lock:
            changed, geometry_changed, completed, draft_event = self._accept_observation_locked(observation)
            self.latest_refresh_reason = reason
            self.observed_geometry_revision = self.geometry_revision
            self.stats["full_observations"] += 1
            if reason.startswith("background"):
                self.stats["background_full_observations"] += 1
            elif reason == "explicit_observe":
                self.stats["explicit_full_observations"] += 1
            ocr = sources.get("ocr") or {}
            uia = sources.get("uia") or {}
            if ocr.get("status") in ("ok", "empty") and not ocr.get("cached"):
                self.stats["ocr_runs"] += 1
            if uia.get("status") in ("ok", "empty", "unavailable") and not uia.get("cached"):
                self.stats["uia_runs"] += 1
            revision = self.revision
        if changed or geometry_changed:
            self._log({
                "type": "desktop_observation",
                "revision": revision,
                "change_bbox": self.latest_image_diff,
                "geometry_changed": geometry_changed,
            })
        if draft_event is not None:
            self._log({"type": "desktop_draft", "draft_monitor": draft_event})
        for action in completed:
            with self.lock:
                self.stats["action_changes_observed"] += 1
                self.stats["action_change_ms_total"] += float(action.get("observed_after_ms") or 0.0)
            self._log({"type": "desktop_action_observed", **action})
        return observation

    def _poll_enrichment(self, bridge):
        with self.lock:
            observation_id = self.latest_observation_id
            if not observation_id or not self.enrichment_polling or self.latest is None:
                return False, True
        try:
            response = bridge.call("snapshot", {
                "observation_id": observation_id,
                "include_image": False,
            })
        except Exception:
            return False, False
        snapshot = response.get("snapshot") or {}
        incoming = snapshot.get("observation") or {}
        if not incoming:
            return False, False
        with self.lock:
            if self.latest is None or self.latest_observation_id != observation_id:
                return False, True
            target_observation = (self.latest.metadata.get("snapshot") or {}).setdefault("observation", {})
            for key in ("sources", "coverage", "missing", "enrichment_pending", "enrichment_complete", "enrichment_error", "timings_ms"):
                if key in incoming:
                    target_observation[key] = copy.deepcopy(incoming[key])
            self.latest.metadata.setdefault("timings_ms", {})["deferred_enrichment_ms"] = (
                (incoming.get("timings_ms") or {}).get("deferred_enrichment_ms")
            )
            digest = self._digest(self.latest)
            changed = digest != self.latest_digest
            if changed:
                self.latest_digest = digest
                self.revision += 1
                self.enrichment_revision += 1
                self.latest_image_changed = False
                self.latest_enrichment_only = True
            complete = not bool(incoming.get("enrichment_pending"))
            self.enrichment_polling = not complete
            self.stats["enrichment_polls"] += 1
            if changed and complete:
                self.stats["enrichment_completions"] += 1
                sources = incoming.get("sources") or {}
                for name, stat in (("uia", "uia_runs"), ("ocr", "ocr_runs")):
                    source = sources.get(name) or {}
                    if source.get("status") in ("ok", "empty", "unavailable") and not source.get("cached"):
                        self.stats[stat] += 1
            revision = self.revision
        if changed:
            self._log({
                "type": "desktop_enrichment",
                "revision": revision,
                "complete": complete,
            })
        return changed, complete

    def _watcher_params(self):
        if self.region:
            region = list(self.region)
        elif self.window_rect:
            region = [0, 0, self.window_rect[2] - self.window_rect[0], self.window_rect[3] - self.window_rect[1]]
        else:
            return None
        return {
            "window_hwnd": int(self.target_hwnd),
            "region": region,
            "follow_window": True,
            "interval": WATCH_INTERVAL_S,
            "ttl_s": max(180.0, IDLE_LEASE_S + 60.0),
            "grid": [32, 20],
            "emit_every": 0,
        }

    def _ensure_watcher(self, bridge):
        with self.lock:
            if self.watcher_id is not None or self.session_id is None:
                return
            params = self._watcher_params()
        if params is None:
            return
        try:
            response = bridge.call("watch_start", params)
            if response.get("ok") and response.get("watch_id"):
                with self.lock:
                    self.watcher_id = str(response["watch_id"])
                    self.watcher_last_seq = 0
                    self.watcher_last_motion = 0.0
        except Exception:
            pass

    def _stop_watcher(self):
        with self.lock:
            watcher_id = self.watcher_id
            self.watcher_id = None
        bridge = self.background or self.foreground
        if watcher_id and bridge is not None:
            try:
                bridge.call("watch_stop", {"id": watcher_id})
            except Exception:
                pass

    def _light_check(self, bridge):
        material = False
        geometry_changed = False
        draft = self._read_draft_status(bridge)
        with self.lock:
            self.stats["light_checks"] += 1
            draft_event = self._apply_draft_to_latest_locked(draft)
            watcher_id = self.watcher_id
        if watcher_id:
            try:
                response = bridge.call("watch_status", {"id": watcher_id})
                watcher = response.get("watcher") or {}
                last = watcher.get("last") or {}
                motion = float(last.get("motion") or 0.0)
                seq = int(last.get("seq") or 0)
                target = watcher.get("target_window") or {}
                with self.lock:
                    self.watcher_last_seq = max(self.watcher_last_seq, seq)
                    self.watcher_last_motion = motion
                    geometry_changed = self._update_geometry_locked(target.get("rect"))
                    material = motion >= MATERIAL_MOTION_THRESHOLD
            except Exception:
                with self.lock:
                    self.watcher_id = None
        else:
            try:
                window = bridge.call("window_status", {"window_hwnd": int(self.target_hwnd)})
                with self.lock:
                    geometry_changed = self._update_geometry_locked((window.get("target") or {}).get("rect"))
                status = bridge.call("status", {})
                scene_rev = (status.get("visual_world") or {}).get("scene_rev")
                with self.lock:
                    previous = getattr(self, "_visual_scene_rev", None)
                    self._visual_scene_rev = scene_rev
                    material = previous is not None and scene_rev != previous
            except Exception:
                material = False
        with self.lock:
            if draft.get("available") and draft.get("pending_intervention") and draft.get("revision") != self.last_draft_revision:
                material = True
            if geometry_changed or material:
                self.dirty_change = True
                self.stats["changes_detected"] += int(material)
        return material, geometry_changed, draft, draft_event

    def _pending_fallback_due(self):
        with self.lock:
            return any(
                time.monotonic() - item["dispatch_monotonic"] >= PENDING_FALLBACK_S
                for item in self.pending_actions
            )

    def _finish_unchanged_pending(self):
        now = time.monotonic()
        finished = []
        with self.lock:
            keep = []
            for item in self.pending_actions:
                if now - item["dispatch_monotonic"] >= PENDING_FALLBACK_S:
                    item["after_revision"] = self.revision
                    item["observed_change"] = False
                    item["observed_after_ms"] = round((now - item["dispatch_monotonic"]) * 1000.0, 2)
                    finished.append(dict(item))
                else:
                    keep.append(item)
            self.pending_actions = keep
        for item in finished:
            self._log({"type": "desktop_action_no_change", **item})

    def _background_loop(self):
        while not self.stop_event.is_set():
            if self.access_check is not None and not self.access_check():
                self._stop_watcher()
                self._restore_initialized_blockers("desktop_control_disabled")
                with self.lock:
                    self.background_sleeping = True
                    if self.thread is threading.current_thread():
                        self.thread = None
                self._log({"type": "desktop_control_disabled"})
                return
            idle_expired = False
            with self.lock:
                if time.monotonic() - self.last_tool_monotonic > IDLE_LEASE_S:
                    self.stats["idle_expirations"] += 1
                    self.background_sleeping = True
                    self.thread = None
                    idle_expired = True
                else:
                    active = bool(self.pending_actions or self.enrichment_polling)
                    delay = WATCH_COLLECT_INTERVAL_S if active else self.idle_delay_s
            if idle_expired:
                self._restore_initialized_blockers("idle_expiration")
                self._stop_watcher()
                self._log({"type": "desktop_session_idle", "stats": dict(self.stats)})
                return
            if self.stop_event.wait(delay):
                return
            try:
                self._poll_enrichment(self.background)
                material, geometry_changed, draft, draft_event = self._light_check(self.background)
                if draft_event is not None:
                    self._log({"type": "desktop_draft", "draft_monitor": dict(draft_event)})
                with self.lock:
                    active = bool(self.pending_actions)
                if active:
                    if material or geometry_changed:
                        self._refresh(self.background, "background_action_change")
                        self._finish_unchanged_pending()
                    elif self._pending_fallback_due():
                        self._refresh(self.background, "background_action_fallback")
                        self._finish_unchanged_pending()
                    continue
                if material or geometry_changed:
                    now = time.monotonic()
                    with self.lock:
                        cooldown_ok = now - self.last_automatic_refresh >= IDLE_FULL_COOLDOWN_S
                    if cooldown_ok:
                        self._refresh(self.background, "background_material_change")
                        with self.lock:
                            self.last_automatic_refresh = time.monotonic()
                            self.idle_delay_s = 0.5
                    else:
                        self._log({"type": "desktop_change_detected", "geometry_changed": geometry_changed})
                with self.lock:
                    self.idle_delay_s = min(MAX_IDLE_POLL_S, max(0.5, self.idle_delay_s * 1.5))
            except Exception as error:
                self._log({"type": "desktop_observation_error", "error": str(error)}, "warning")

    def _touch_activity(self):
        with self.lock:
            self.last_tool_monotonic = time.monotonic()
            self.background_sleeping = False

    def _ensure_background(self):
        with self.lock:
            if self.session_id is None:
                return
            thread_alive = self.thread is not None and self.thread.is_alive()
        if not thread_alive:
            self.stop_event.clear()
            with self.lock:
                self.thread = threading.Thread(
                    target=self._background_loop,
                    name="mcp-desktop-background",
                    daemon=True,
                )
                self.thread.start()
        self._ensure_watcher(self.background)

    @staticmethod
    def _project_initialization(response):
        target = response.get("target") or {}
        agent = response.get("agent") or {}
        layout = response.get("layout_before") or {}
        repair = response.get("layout_repair") or {}
        focus = response.get("focus") or {}
        foreground_before = response.get("foreground_before") or {}
        foreground_after = response.get("foreground_after") or {}
        return {
            "ok": bool(response.get("ok")),
            "target": {
                "hwnd": target.get("hwnd"),
                "title": target.get("title"),
                "rect": target.get("rect"),
            },
            "agent": {
                "hwnd": agent.get("hwnd"),
                "title": agent.get("title"),
            } if agent else None,
            "layout": {
                "kind": layout.get("kind"),
                "valid": bool(layout.get("valid")),
                "repaired": bool(repair.get("ok")) if repair else False,
                "repair_reason": repair.get("reason") if repair else None,
            },
            "foreground_before": {
                "role": foreground_before.get("role"),
                "hwnd": foreground_before.get("hwnd"),
                "title": foreground_before.get("title"),
            },
            "focus": {
                "ok": bool(focus.get("ok")),
                "focused": bool(focus.get("focused")),
                "deferred": bool(focus.get("deferred")),
                "method": focus.get("method"),
                "reason": focus.get("reason"),
            },
            "foreground_after": {
                "role": foreground_after.get("role"),
                "hwnd": foreground_after.get("hwnd"),
                "title": foreground_after.get("title"),
            },
            "managed_blockers": list(response.get("managed_blockers") or []),
            "blockers": [
                {
                    "hwnd": item.get("hwnd"),
                    "title": item.get("title"),
                    "status": item.get("status"),
                    "overlap_ratio": item.get("overlap_ratio"),
                    "covers_target_centre": item.get("covers_target_centre"),
                }
                for item in (response.get("blockers") or [])
            ],
            "restoration_owner": response.get("restoration_owner"),
            "superseded_session_id": response.get("superseded_session_id"),
        }

    def _initialize_target(self, bridge, arguments, session_id):
        hwnd = arguments.get("window_hwnd")
        title = arguments.get("window_title_contains")
        if (hwnd is None) == (not str(title or "").strip()):
            raise AgentRequestError(
                "desktop_session requires exactly one of window_hwnd or window_title_contains",
                kind="invalid_window_matcher",
                hint="Provide a stable window_hwnd or one unique window title fragment.",
            )
        params = {"session_id": session_id}
        if hwnd is not None:
            params["window_hwnd"] = int(hwnd)
        else:
            params["window_title_contains"] = str(title)
        if arguments.get("agent_title_contains"):
            params["agent_title_contains"] = str(arguments["agent_title_contains"])
        if arguments.get("exact_title"):
            params["exact_title"] = str(arguments["exact_title"])
        if arguments.get("min_overlap_ratio") is not None:
            params["min_overlap_ratio"] = float(arguments["min_overlap_ratio"])
        response = bridge.call("initialize_session", params)
        if response.get("ok") is not True:
            error = response.get("error") or {}
            raise AgentRequestError(
                error.get("message") or "desktop session initialization failed",
                kind=error.get("kind") or "session_initialization_failed",
                details={"response": response},
                hint=error.get("hint"),
            )
        target = response.get("target") or {}
        agent = response.get("agent") or {}
        return int(target["hwnd"]), (int(agent["hwnd"]) if agent.get("hwnd") else None), response

    def _restore_initialized_blockers(self, reason):
        with self.lock:
            session_id = self.session_id
            bridge = self.foreground
            previous = (
                dict(self.initialization.get("restoration"))
                if self.initialization.get("restoration") else None
            )
        if not session_id or bridge is None:
            return previous or {
                "ok": True,
                "session_id": session_id,
                "reason": reason,
                "restored": 0,
                "skipped": 0,
                "failed": 0,
                "windows": [],
            }
        try:
            response = bridge.call("restore_session", {
                "session_id": session_id,
                "reason": reason,
            })
        except Exception as error:
            response = {
                "ok": False,
                "session_id": session_id,
                "reason": reason,
                "error": "%s: %s" % (type(error).__name__, error),
            }
        with self.lock:
            self.blockers_active = False
            if self.initialization:
                self.initialization["restoration"] = response
        return response

    def start(self, arguments):
        region = arguments.get("region")
        created = False
        with self.lock:
            if self.session_id is None:
                self.session_id = "desktop-session-%s" % secrets.token_hex(4)
                self.foreground = self.bridge_factory()
                self.background = self.bridge_factory()
                self.foreground.connect()
                self.background.connect()
                created = True
                self.stop_event.clear()
                self.geometry_revision = 0
                self.observed_geometry_revision = 0
                self.window_rect = None
                self.initialization = {}
                self.blockers_active = False
            session_id = self.session_id
            bridge = self.foreground
        try:
            hwnd, agent_hwnd, initialization = self._initialize_target(
                bridge,
                arguments,
                session_id,
            )
        except Exception:
            if created:
                try:
                    bridge.call("restore_session", {
                        "session_id": session_id,
                        "reason": "initialization_failed",
                    })
                except Exception:
                    pass
                self.release()
            raise
        with self.lock:
            self.target_hwnd = hwnd
            self.agent_hwnd = agent_hwnd
            self.initialization = self._project_initialization(initialization)
            self.blockers_active = bool(self.initialization.get("managed_blockers"))
            self.region = list(region) if region else None
            self.max_width = int(arguments.get("max_width", 1100))
            self.quality = int(arguments.get("quality", 62))
        self._touch_activity()
        self._refresh(self.foreground, "session_start")
        self._ensure_background()
        with self.lock:
            return self._summary_locked()

    def _action_change_average(self):
        count = int(self.stats.get("action_changes_observed") or 0)
        return round(float(self.stats.get("action_change_ms_total") or 0.0) / count, 2) if count else None

    def _summary_locked(self):
        draft = (self.latest.metadata.get("draft_monitor") if self.latest is not None else None) or {}
        return {
            "session_id": self.session_id,
            "window_hwnd": self.target_hwnd,
            "region": list(self.region) if self.region else None,
            "revision": self.revision,
            "base_revision": self.base_revision,
            "enrichment_revision": self.enrichment_revision,
            "geometry_revision": self.geometry_revision,
            "observed_geometry_revision": self.observed_geometry_revision,
            "window_rect": list(self.window_rect) if self.window_rect else None,
            "age_ms": round((time.monotonic() - self.latest_received_monotonic) * 1000.0, 2) if self.latest_received_monotonic is not None else None,
            "pending_actions": [dict(item) for item in self.pending_actions],
            "draft_revision": draft.get("revision"),
            "draft_pending": draft.get("pending_intervention"),
            "background_sleeping": self.background_sleeping,
            "watcher_active": self.watcher_id is not None,
            "initialization": dict(self.initialization) if self.initialization else None,
        }

    @staticmethod
    def _intersects(line_bbox, bbox):
        if not line_bbox or not bbox:
            return True
        x, y, width, height = line_bbox
        bx, by, bw, bh = bbox
        return x + width >= bx and y + height >= by and x <= bx + bw and y <= by + bh

    def _compact_metadata(self, metadata, *, revision, age_ms, since_revision, unchanged, image_info):
        snapshot = metadata.get("snapshot") or {}
        observation = snapshot.get("observation") or {}
        sources = observation.get("sources") or {}
        uia = sources.get("uia") or {}
        ocr = sources.get("ocr") or {}
        target = snapshot.get("target_window") or {}
        foreground = snapshot.get("foreground") or {}
        changed_bbox = (self.latest_image_diff or {}).get("bbox") if image_info.get("mode") == "change_crop" else None
        lines = ocr.get("lines") or []
        if changed_bbox:
            lines = [line for line in lines if self._intersects(line.get("bbox"), changed_bbox)]
        compact = {
            "ok": bool(metadata.get("ok")),
            "snapshot": {
                "target_window": {key: target.get(key) for key in ("hwnd", "title", "rect", "class_name")},
                "window_rect": snapshot.get("window_rect"),
                "cursor": snapshot.get("cursor"),
                "foreground": {
                    key: foreground.get(key)
                    for key in (
                        "hwnd", "title", "rect", "foreground", "pid",
                        "owner", "popup_like",
                    )
                },
                "foreground_relation": snapshot.get("foreground_relation"),
                "observation": {
                    "coverage": observation.get("coverage"),
                    "missing": observation.get("missing"),
                    "occlusion": observation.get("occlusion"),
                    "observation_id": observation.get("observation_id"),
                    "enrichment_pending": observation.get("enrichment_pending"),
                    "enrichment_complete": observation.get("enrichment_complete"),
                    "sources": {
                        "uia": {key: uia.get(key) for key in ("status", "element_count", "cached", "age_ms", "latency_ms")},
                        "ocr": {
                            **{key: ocr.get(key) for key in ("status", "language", "line_count", "cached", "age_ms", "latency_ms")},
                            "lines": lines if image_info.get("mode") != "none" else [],
                        },
                    },
                },
                "visual_context": snapshot.get("visual_context"),
            },
            "draft_monitor": metadata.get("draft_monitor"),
            "image": image_info,
            "session": {
                "session_id": self.session_id,
                "revision": revision,
                "base_revision": self.base_revision,
                "enrichment_revision": self.enrichment_revision,
                "geometry_revision": self.geometry_revision,
                "age_ms": age_ms,
                "unchanged": bool(unchanged),
                "newer_than_requested": None if since_revision is None else int(revision) > int(since_revision),
                "pending_actions": [dict(item) for item in self.pending_actions],
            },
        }
        return compact

    def _detail_snapshot(self, arguments, since_revision=None, bridge=None):
        bridge = bridge or self.foreground
        max_width, quality, requested_region = self._detail_options(arguments)
        with self.lock:
            target_hwnd = int(self.target_hwnd)
            session_region = list(self.region) if self.region else None
        region = requested_region if requested_region is not None else session_region
        params = {
            "window_hwnd": target_hwnd,
            "max_width": max_width,
            "quality": quality,
            "exclude_occluders": True,
            "defer_enrichment": False,
        }
        if region is not None:
            params["region"] = list(region)
        try:
            observation = bridge.observe("snapshot", params)
        except Exception as error:
            raise AgentRequestError(
                "detail observation failed: %s" % error,
                kind="detail_observation_failed",
            )
        observation.metadata["draft_monitor"] = self._read_draft_status(bridge)
        raw_snapshot = observation.metadata.get("snapshot") or {}
        images = observation.images or []
        if images:
            image_info = {
                "mode": "detail",
                "fresh": True,
                "requested_max_width": max_width,
                "quality": quality,
                "requested_region": list(region) if region is not None else None,
                "region": raw_snapshot.get("region"),
                "source_width": raw_snapshot.get("source_width"),
                "source_height": raw_snapshot.get("source_height"),
                "width": raw_snapshot.get("image_width"),
                "height": raw_snapshot.get("image_height"),
            }
        else:
            image_info = {
                "mode": "none",
                "fresh": True,
                "requested_mode": "detail",
                "requested_max_width": max_width,
                "quality": quality,
            }
        with self.lock:
            self.stats["detail_observations"] += 1
            revision = self.revision
        metadata = self._compact_metadata(
            observation.metadata,
            revision=revision,
            age_ms=0.0,
            since_revision=since_revision,
            unchanged=False,
            image_info=image_info,
        )
        return metadata, images

    def _prepare_action_readback(self, readback):
        if readback is None or readback is False:
            return None
        if readback is True:
            readback = {}
        if not isinstance(readback, dict):
            raise AgentRequestError(
                "readback must be an object",
                kind="invalid_observation_options",
                hint="Use readback:{region:[x,y,w,h],delay_ms:250,max_width:1600,quality:90} and optionally expect_color:{rgb:[r,g,b],tolerance:35}.",
            )
        try:
            delay_ms = float(readback.get("delay_ms", 250))
        except (TypeError, ValueError):
            raise AgentRequestError(
                "readback delay_ms must be a number",
                kind="invalid_observation_options",
            )
        if delay_ms < 0 or delay_ms > 5000:
            raise AgentRequestError(
                "readback delay_ms must be between 0 and 5000",
                kind="invalid_observation_options",
            )
        expected_color = self._prepare_color_expectation(
            readback.get("expect_color")
        )
        detail_arguments = {
            key: value for key, value in readback.items()
            if key not in ("delay_ms", "expect_color")
        }
        detail_arguments["image_mode"] = "detail"
        self._detail_options(detail_arguments)
        return {
            "delay_ms": delay_ms,
            "detail_arguments": detail_arguments,
            "expect_color": expected_color,
        }

    @staticmethod
    def _prepare_color_expectation(raw):
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise AgentRequestError(
                "readback expect_color must be an object",
                kind="invalid_observation_options",
                hint="Use expect_color:{rgb:[r,g,b],tolerance:35}.",
            )
        rgb = raw.get("rgb")
        if (
            not isinstance(rgb, list)
            or len(rgb) != 3
            or any(isinstance(value, bool) or not isinstance(value, int) for value in rgb)
            or any(value < 0 or value > 255 for value in rgb)
        ):
            raise AgentRequestError(
                "expect_color rgb must contain three integers from 0 to 255",
                kind="invalid_observation_options",
            )
        tolerance = raw.get("tolerance", 35)
        if (
            isinstance(tolerance, bool)
            or not isinstance(tolerance, (int, float))
            or not math.isfinite(float(tolerance))
            or tolerance < 0
            or tolerance > 255
        ):
            raise AgentRequestError(
                "expect_color tolerance must be between 0 and 255",
                kind="invalid_observation_options",
            )
        return {"rgb": list(rgb), "tolerance": float(tolerance)}

    @staticmethod
    def _evaluate_color_expectation(expected, images):
        if expected is None:
            return None
        if not images:
            return {
                "status": "unverified",
                "expected_rgb": list(expected["rgb"]),
                "tolerance": expected["tolerance"],
                "reason": "readback_image_missing",
            }
        try:
            image = Image.open(BytesIO(images[0]["data"])).convert("RGB")
            resampling = getattr(Image, "Resampling", Image).BILINEAR
            pixels = list(image.resize((64, 64), resampling).getdata())
            actual = [
                int(round(sum(pixel[channel] for pixel in pixels) / float(len(pixels))))
                for channel in range(3)
            ]
        except Exception as error:
            return {
                "status": "unverified",
                "expected_rgb": list(expected["rgb"]),
                "tolerance": expected["tolerance"],
                "reason": "readback_image_decode_failed",
                "error": "%s: %s" % (type(error).__name__, error),
            }
        distance = math.sqrt(
            sum((actual[index] - expected["rgb"][index]) ** 2 for index in range(3))
            / 3.0
        )
        passed = distance <= expected["tolerance"]
        return {
            "status": "confirmed" if passed else "failed",
            "expected_rgb": list(expected["rgb"]),
            "actual_rgb": actual,
            "tolerance": expected["tolerance"],
            "distance": round(distance, 3),
            "method": "mean_rgb_64x64",
        }

    def _attach_action_readback(self, result, prepared):
        if prepared is None:
            return result, []
        delay_ms = float(prepared["delay_ms"])
        deadline = time.monotonic() + delay_ms / 1000.0
        while not self.stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.stop_event.wait(min(0.05, remaining))
        metadata, images = self._detail_snapshot(prepared["detail_arguments"])
        result = dict(result)
        result["readback"] = {
            "delay_ms": round(delay_ms, 2),
            "observation": metadata,
        }
        color_check = self._evaluate_color_expectation(
            prepared.get("expect_color"), images
        )
        if color_check is not None:
            result["readback"]["expect_color"] = color_check
            result["verification"] = {
                "status": color_check["status"],
                "kind": "color_readback",
                "expect_color": color_check,
            }
        return result, images

    @staticmethod
    def _prepare_observe_series(arguments):
        count = arguments.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int):
            raise AgentRequestError(
                "desktop_observe count must be an integer",
                kind="invalid_observation_options",
            )
        if count < 1 or count > MAX_OBSERVE_SERIES_COUNT:
            raise AgentRequestError(
                "desktop_observe count must be between 1 and %d" % MAX_OBSERVE_SERIES_COUNT,
                kind="invalid_observation_options",
                details={"count": count, "maximum": MAX_OBSERVE_SERIES_COUNT},
            )
        raw_interval = arguments.get(
            "interval_ms",
            250.0 if count > 1 else 0.0,
        )
        if isinstance(raw_interval, bool) or not isinstance(raw_interval, (int, float)):
            raise AgentRequestError(
                "desktop_observe interval_ms must be a number",
                kind="invalid_observation_options",
            )
        interval_ms = float(raw_interval)
        if (
            not math.isfinite(interval_ms)
            or interval_ms < 0
            or interval_ms > MAX_OBSERVE_SERIES_INTERVAL_MS
        ):
            raise AgentRequestError(
                "desktop_observe interval_ms must be between 0 and %d"
                % int(MAX_OBSERVE_SERIES_INTERVAL_MS),
                kind="invalid_observation_options",
            )
        total_ms = max(0, count - 1) * interval_ms
        if total_ms > MAX_OBSERVE_SERIES_TOTAL_MS:
            raise AgentRequestError(
                "desktop_observe observation series exceeds the %d ms budget"
                % int(MAX_OBSERVE_SERIES_TOTAL_MS),
                kind="invalid_observation_options",
                details={
                    "count": count,
                    "interval_ms": interval_ms,
                    "total_ms": total_ms,
                    "maximum_total_ms": MAX_OBSERVE_SERIES_TOTAL_MS,
                },
            )
        return count, interval_ms

    def _series_view_locked(self, series):
        observations = copy.deepcopy(series["observations"])
        images = [dict(item) for item in series["images"]]
        requested = int(series["requested_count"])
        finished = series.get("finished") or time.monotonic()
        return {
            "ok": True,
            "session_id": self.session_id,
            "series_id": series["series_id"],
            "requested_count": requested,
            "count": len(observations),
            "remaining": max(0, requested - len(observations)),
            "interval_ms": round(float(series["interval_ms"]), 2),
            "elapsed_ms": round((finished - series["started"]) * 1000.0, 2),
            "image_count": len(images),
            "complete": bool(series["complete"]),
            "cancelled": bool(series["cancelled"]),
            "error": series["error"],
            "observations": observations,
        }, images

    @staticmethod
    def _append_series_sample_locked(series, sample, sample_images):
        first_image = len(series["images"])
        series["images"].extend(sample_images)
        sample["image_indices"] = list(range(first_image, len(series["images"])))
        series["observations"].append(sample)

    def _run_observation_series(self, series_id, sample_arguments, count,
                                interval_ms, started, next_at):
        interval_s = interval_ms / 1000.0
        try:
            for index in range(1, count):
                next_at += interval_s
                remaining = next_at - time.monotonic()
                if remaining > 0 and self.stop_event.wait(remaining):
                    return
                if self.stop_event.is_set():
                    return
                if self.access_check is not None and not self.access_check():
                    return
                with self.lock:
                    if series_id not in self.observation_series:
                        return
                    bridge = self.background or self.foreground
                    if bridge is None or self.session_id is None:
                        return
                metadata, sample_images = self._observe_once(
                    dict(sample_arguments), bridge=bridge
                )
                sample = dict(metadata)
                sample["sample_index"] = index
                sample["offset_ms"] = round((time.monotonic() - started) * 1000.0, 2)
                with self.lock:
                    series = self.observation_series.get(series_id)
                    if series is None:
                        return
                    self._append_series_sample_locked(series, sample, sample_images)
                    if index + 1 >= count:
                        series["complete"] = True
                        series["finished"] = time.monotonic()
        except Exception as error:
            with self.lock:
                series = self.observation_series.get(series_id)
                if series is not None:
                    series["error"] = "%s: %s" % (type(error).__name__, error)
                    series["complete"] = True
                    series["finished"] = time.monotonic()
        finally:
            with self.lock:
                series = self.observation_series.get(series_id)
                if series is not None:
                    if not series.get("complete"):
                        series["cancelled"] = True
                    series["complete"] = True
                    if series.get("finished") is None:
                        series["finished"] = time.monotonic()

    def _get_observation_series(self, series_id):
        self._touch_activity()
        with self.lock:
            series = self.observation_series.get(str(series_id))
            if series is None:
                raise AgentRequestError(
                    "observation series was not found or expired",
                    kind="observation_series_not_found",
                    details={"series_id": str(series_id)},
                )
            return self._series_view_locked(series)

    def observe(self, arguments):
        if self.session_id is None:
            raise AgentRequestError("desktop session is not active", kind="desktop_session_required", hint="Call desktop_session first.")
        series_id = str(arguments.get("series_id") or "").strip()
        if series_id:
            return self._get_observation_series(series_id)
        count, interval_ms = self._prepare_observe_series(arguments)
        sample_arguments = {
            key: value for key, value in arguments.items()
            if key not in ("count", "interval_ms")
        }
        if count == 1:
            return self._observe_once(sample_arguments)
        started = time.monotonic()
        metadata, first_images = self._observe_once(dict(sample_arguments))
        first = dict(metadata)
        first["sample_index"] = 0
        first["offset_ms"] = 0.0
        with self.lock:
            self.observation_series_sequence += 1
            series_id = "obs-series-%d-%s" % (
                self.observation_series_sequence,
                secrets.token_hex(3),
            )
            while len(self.observation_series) >= MAX_RETAINED_OBSERVATION_SERIES:
                self.observation_series.popitem(last=False)
            series = {
                "series_id": series_id,
                "requested_count": count,
                "interval_ms": interval_ms,
                "started": started,
                "observations": [],
                "images": [],
                "complete": False,
                "cancelled": False,
                "error": None,
                "finished": None,
            }
            self._append_series_sample_locked(series, first, first_images)
            self.observation_series[series_id] = series
            first_view, first_view_images = self._series_view_locked(series)
            thread = threading.Thread(
                target=self._run_observation_series,
                args=(series_id, dict(sample_arguments), count, interval_ms, started, time.monotonic()),
                name="observe-series-%d" % self.observation_series_sequence,
                daemon=True,
            )
            self.observation_series_threads = [
                item for item in self.observation_series_threads if item.is_alive()
            ]
            self.observation_series_threads.append(thread)
        thread.start()
        return first_view, first_view_images

    def _observe_once(self, arguments, bridge=None):
        if self.session_id is None:
            raise AgentRequestError("desktop session is not active", kind="desktop_session_required", hint="Call desktop_session first.")
        bridge = bridge or self.foreground
        self._touch_activity()
        self._ensure_background()
        mode = str(arguments.get("image_mode") or "auto").lower()
        if arguments.get("include_image") is False:
            mode = "none"
        since = arguments.get("since_revision")
        if mode not in ("auto", "detail", "full", "none"):
            raise AgentRequestError("image_mode must be auto, detail, full or none", kind="invalid_image_mode")
        detail_requested = mode != "none" and (
            mode == "detail"
            or any(arguments.get(key) is not None for key in ("max_width", "quality", "region"))
        )
        if detail_requested:
            return self._detail_snapshot(arguments, since_revision=since, bridge=bridge)
        self._poll_enrichment(bridge)
        with self.lock:
            age_ms = round((time.monotonic() - self.latest_received_monotonic) * 1000.0, 2) if self.latest_received_monotonic is not None else None
            needs_refresh = self.latest is None or self.dirty_change or (since is None and (age_ms is None or age_ms > 1500.0))
        if needs_refresh:
            self._refresh(bridge, "explicit_observe")
            with self.lock:
                age_ms = 0.0
        with self.lock:
            latest = self.latest
            revision = self.revision
            unchanged = since is not None and int(since) >= revision
            images = latest.images if latest is not None else []
            image_info = {"mode": "none"}
            selected_images = []
            snapshot_meta = latest.metadata.get("snapshot") or {}
            modal_foreground = snapshot_meta.get("foreground_relation") not in (
                None, "target"
            )
            if mode == "full" or (mode == "auto" and not unchanged and not self.latest_enrichment_only and (self.latest_image_changed or self.latest_image_diff is None)):
                if (
                    mode == "auto"
                    and self.latest_image_changed
                    and self.latest_image_diff
                    and self.latest_image_diff.get("coverage_ratio", 0.0) <= 0.55
                    and not modal_foreground
                ):
                    bbox = self.latest_image_diff["bbox"]
                    selected = self._crop_image(images[0], bbox) if images else None
                    if selected:
                        selected_images = [selected]
                        image_info = {"mode": "change_crop", "bbox": bbox, "coverage_ratio": self.latest_image_diff.get("coverage_ratio")}
                elif images:
                    selected_images = images
                    image_info = {"mode": "full", "width": latest.metadata.get("snapshot", {}).get("image_width"), "height": latest.metadata.get("snapshot", {}).get("image_height")}
            metadata = self._compact_metadata(
                latest.metadata,
                revision=revision,
                age_ms=age_ms,
                since_revision=since,
                unchanged=unchanged,
                image_info=image_info,
            )
            return metadata, selected_images

    def _cache_draft_response(self, response):
        draft = self._project_draft_status(response)
        with self.lock:
            if self.latest is None:
                return
            self.latest.metadata["draft_monitor"] = draft
            digest = self._digest(self.latest)
            if digest == self.latest_digest:
                return
            self.latest_digest = digest
            self.revision += 1
            self._draft_event_locked(draft)
            revision = self.revision
        self._log({"type": "desktop_observation", "revision": revision})
        if draft.get("available"):
            self._log({"type": "desktop_draft", "draft_monitor": draft})

    @staticmethod
    def _uses_absolute_coordinates(op, params):
        if op not in ("move", "click", "drag", "scroll"):
            return False
        relative_keys = (
            "fx", "fy", "x_fx", "y_fy", "x_from_left", "y_from_top",
            "x_from_right", "y_from_bottom", "fx1", "fy1", "fx2", "fy2",
            "x1_fx", "y1_fy", "x2_fx", "y2_fy",
        )
        if any(params.get(key) is not None for key in relative_keys):
            return False
        if params.get("center_of") is not None and params.get("center_of_relative", True):
            return False
        if op == "drag" and any(params.get(key) is not None for key in (
            "x1_from_left", "x1_from_right", "y1_from_top", "y1_from_bottom",
            "x2_from_left", "x2_from_right", "y2_from_top", "y2_from_bottom",
        )):
            return False
        return any(params.get(key) is not None for key in ("x", "y", "x1", "y1", "x2", "y2", "center_of"))

    def _sync_geometry(self, bridge, op, params):
        try:
            response = bridge.call("window_status", {"window_hwnd": int(self.target_hwnd)})
        except Exception:
            return None
        rect = (response.get("target") or {}).get("rect")
        with self.lock:
            self._update_geometry_locked(rect)
            stale = self.geometry_revision > self.observed_geometry_revision
            if stale and self._uses_absolute_coordinates(op, params):
                self.stats["stale_coordinate_rejections"] += 1
                raise AgentRequestError(
                    "window geometry changed; absolute coordinates are stale",
                    kind="stale_coordinates",
                    details={
                        "geometry_revision": self.geometry_revision,
                        "observed_geometry_revision": self.observed_geometry_revision,
                        "window_rect": list(self.window_rect),
                    },
                    hint="Call desktop_observe or resend with window-relative coordinates.",
                )
        return response

    def _dispatch_action(self, bridge, op, params):
        params = dict(params or {})
        if params.get("window_hwnd") is None and self.target_hwnd is not None:
            params["window_hwnd"] = int(self.target_hwnd)
        if self.session_id is not None:
            params["session_id"] = self.session_id
        params["op"] = op
        params["wait"] = True
        params.setdefault("wait_ms", 30000)
        self._touch_activity()
        self._ensure_background()
        self._sync_geometry(bridge, op, params)
        with self.lock:
            before_revision = self.revision
            self.action_sequence += 1
            action_id = "desktop-action-%d" % self.action_sequence
            pending = {
                "action_id": action_id,
                "op": op,
                "before_revision": before_revision,
                "dispatch_monotonic": time.monotonic(),
                "after_revision": None,
                "observed_change": None,
                "observed_after_ms": None,
            }
            self.pending_actions.append(pending)
        started = time.perf_counter()
        try:
            response = bridge.call("action", params)
        except Exception:
            with self.lock:
                self.pending_actions = [item for item in self.pending_actions if item is not pending]
            raise
        dispatch_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if response.get("ok") is not True:
            with self.lock:
                self.pending_actions = [item for item in self.pending_actions if item is not pending]
            error = response.get("error") or {}
            raise AgentRequestError(
                error.get("message") or "desktop action failed",
                kind=error.get("kind") or "desktop_action_failed",
                details={"response": response},
                hint=error.get("hint"),
            )
        action_result = response.get("result") or {}
        action_telemetry = action_result.get("window_telemetry") or {}
        result_rect = (
            action_telemetry.get("logical_target_rect")
            or ((action_result.get("post_observation") or {}).get("foreground") or {}).get("rect")
        )
        with self.lock:
            self._update_geometry_locked(result_rect)
        self._log({"type": "desktop_action_dispatched", **pending})
        result = {
            "action_id": action_id,
            "op": op,
            "input_dispatched": True,
            "dispatch_ms": dispatch_ms,
            "before_revision": before_revision,
            "geometry_revision": self.geometry_revision,
            "window_rect": list(self.window_rect) if self.window_rect else result_rect,
        }
        if action_telemetry.get("input_surface_hwnd") is not None:
            result["input_surface_hwnd"] = action_telemetry.get("input_surface_hwnd")
            result["logical_target_hwnd"] = action_telemetry.get("target_hwnd")
            result["input_routing"] = action_telemetry.get("input_routing")
            result["foreground_relation"] = action_telemetry.get("foreground_relation")
        if action_result.get("action_record_id"):
            result["action_record_id"] = action_result.get("action_record_id")
        return result

    def act(self, arguments):
        if self.session_id is None:
            raise AgentRequestError("desktop session is not active", kind="desktop_session_required")
        params = dict(arguments.get("params") or {})
        if arguments.get("window_hwnd") is not None:
            params["window_hwnd"] = int(arguments["window_hwnd"])
        return self._dispatch_action(self.foreground, str(arguments["op"]), params)

    def act_with_readback(self, arguments):
        readback = self._prepare_action_readback(arguments.get("readback"))
        result = self.act(arguments)
        return self._attach_action_readback(result, readback)

    def sequence(self, arguments):
        if self.session_id is None:
            raise AgentRequestError("desktop session is not active", kind="desktop_session_required")
        actions = arguments.get("actions")
        if not isinstance(actions, list) or not actions or len(actions) > 20:
            raise AgentRequestError("actions must contain 1..20 entries", kind="invalid_sequence")
        raw_pace = arguments.get("pace_ms", 0)
        if isinstance(raw_pace, bool) or not isinstance(raw_pace, (int, float)):
            raise AgentRequestError("pace_ms must be a number", kind="invalid_sequence")
        pace_ms = float(raw_pace)
        if not math.isfinite(pace_ms) or pace_ms < 0 or pace_ms > 1000:
            raise AgentRequestError("pace_ms must be between 0 and 1000", kind="invalid_sequence")
        dispatched = 0
        for index, item in enumerate(actions):
            self._touch_activity()
            draft = self._read_draft_status(self.foreground)
            if draft.get("available") and draft.get("pending_intervention"):
                return {
                    "session_id": self.session_id,
                    "action_count": len(actions),
                    "dispatched_count": dispatched,
                    "aborted": True,
                    "remaining_actions": len(actions) - index,
                    "reason": "draft_pending",
                    "draft_monitor": draft,
                }
            if not isinstance(item, dict):
                raise AgentRequestError("sequence action must be an object", kind="invalid_sequence")
            params = dict(item.get("params") or {})
            if arguments.get("window_hwnd") is not None:
                params["window_hwnd"] = int(arguments["window_hwnd"])
            self._dispatch_action(self.foreground, str(item.get("op")), params)
            dispatched += 1
            if pace_ms > 0 and index + 1 < len(actions):
                if self.stop_event.wait(pace_ms / 1000.0):
                    return {
                        "session_id": self.session_id,
                        "action_count": len(actions),
                        "dispatched_count": dispatched,
                        "aborted": True,
                        "remaining_actions": len(actions) - index - 1,
                        "reason": "session_released",
                    }
        return {
            "session_id": self.session_id,
            "action_count": len(actions),
            "dispatched_count": dispatched,
            "aborted": False,
        }

    def sequence_with_readback(self, arguments):
        readback = self._prepare_action_readback(arguments.get("readback"))
        result = self.sequence(arguments)
        if result.get("aborted"):
            return result, []
        return self._attach_action_readback(result, readback)

    def skill(self, arguments):
        if self.session_id is None:
            raise AgentRequestError(
                "desktop session is not active",
                kind="desktop_session_required",
            )
        operation = str(arguments.get("operation") or "").strip().lower()
        if operation == "define":
            definition = arguments.get("definition")
            if not isinstance(definition, dict):
                raise AgentRequestError(
                    "desktop_skill define requires a definition object",
                    kind="invalid_skill_definition",
                )
            response = self.foreground.call("visual_skill_define", definition)
        elif operation == "run":
            name = str(arguments.get("name") or "").strip()
            if not name:
                raise AgentRequestError(
                    "desktop_skill run requires name",
                    kind="missing_parameter",
                    details={"parameter": "name"},
                )
            with self.lock:
                target_hwnd = self.target_hwnd
            bindings = {"window_hwnd": int(target_hwnd)} if target_hwnd else {}
            bindings.update(dict(arguments.get("bindings") or {}))
            run_params = {
                "name": name,
                "bindings": bindings,
                "allow_foreground_takeover": bool(
                    arguments.get("allow_foreground_takeover", False)
                ),
            }
            response = self.foreground.call("visual_skill_run", run_params)
            if response.get("ok") and arguments.get("wait", True):
                run = response.get("run") or {}
                run_id = run.get("run_id")
                try:
                    timeout_s = float(arguments.get("wait_timeout_s", 30.0))
                except (TypeError, ValueError):
                    timeout_s = 30.0
                timeout_s = max(0.01, min(120.0, timeout_s))
                if run_id:
                    deadline = time.monotonic() + timeout_s
                    while True:
                        status = self.foreground.call(
                            "visual_skill_status",
                            {"run_id": str(run_id)},
                        )
                        current = status.get("run") or {}
                        if current.get("status") in (
                            "completed", "failed", "stopped"
                        ):
                            response = status
                            break
                        if time.monotonic() >= deadline:
                            response = status
                            response["wait_timed_out"] = True
                            break
                        time.sleep(0.08)
        elif operation in ("list", "status", "receipts", "stop"):
            params = {}
            if arguments.get("run_id") is not None:
                params["run_id"] = str(arguments["run_id"])
            response = self.foreground.call(
                "visual_skill_%s" % operation,
                params,
            )
        elif operation in ("get", "delete"):
            name = str(arguments.get("name") or "").strip()
            if not name:
                raise AgentRequestError(
                    "desktop_skill %s requires name" % operation,
                    kind="missing_parameter",
                    details={"parameter": "name"},
                )
            response = self.foreground.call(
                "visual_skill_%s" % operation,
                {"name": name},
            )
        else:
            raise AgentRequestError(
                "desktop_skill operation must be define, run, list, get, delete, status, stop or receipts",
                kind="invalid_skill_operation",
            )
        if response.get("ok") is not True:
            error = response.get("error") or {}
            raise AgentRequestError(
                error.get("message") or "desktop skill request failed",
                kind=error.get("kind") or "desktop_skill_failed",
                details={"response": response},
                hint=error.get("hint"),
            )
        return response

    def record(self, arguments):
        if self.session_id is None:
            raise AgentRequestError(
                "desktop session is not active",
                kind="desktop_session_required",
            )
        operation = str(arguments.get("operation") or "").strip().lower()
        if operation == "history":
            response = self.foreground.call(
                "record_history",
                {"limit": int(arguments.get("limit", 50))},
            )
        elif operation == "create":
            params = {
                key: value for key, value in arguments.items()
                if key != "operation"
            }
            response = self.foreground.call("motion_record_create", params)
        elif operation == "run":
            name = str(arguments.get("name") or "").strip()
            if not name:
                raise AgentRequestError(
                    "desktop_record run requires name",
                    kind="missing_parameter",
                    details={"parameter": "name"},
                )
            with self.lock:
                target_hwnd = self.target_hwnd
            params = {
                "name": name,
                "parameters": dict(arguments.get("parameters") or {}),
                "session_id": self.session_id,
                "pace_ms": float(arguments.get("pace_ms", 0.0)),
                "batch_points": int(arguments.get("batch_points", 64)),
                "max_duration_s": float(arguments.get("max_duration_s", 30.0)),
                "allow_target_rebind": bool(arguments.get("allow_target_rebind", False)),
            }
            if target_hwnd is not None:
                params["window_hwnd"] = int(target_hwnd)
            response = self.foreground.call("motion_record_run", params)
        elif operation in ("get", "delete"):
            name = str(arguments.get("name") or "").strip()
            if not name:
                raise AgentRequestError(
                    "desktop_record %s requires name" % operation,
                    kind="missing_parameter",
                    details={"parameter": "name"},
                )
            response = self.foreground.call(
                "motion_record_%s" % operation,
                {"name": name},
            )
        elif operation == "list":
            response = self.foreground.call("motion_record_list", {})
        else:
            raise AgentRequestError(
                "desktop_record operation must be history, create, run, get, list or delete",
                kind="invalid_record_operation",
            )
        if response.get("ok") is not True:
            error = response.get("error") or {}
            raise AgentRequestError(
                error.get("message") or "desktop record request failed",
                kind=error.get("kind") or "desktop_record_failed",
                details={"response": response},
                hint=error.get("hint"),
            )
        return response

    def acknowledge_draft(self, arguments):
        if self.session_id is None:
            raise AgentRequestError("desktop session is not active", kind="desktop_session_required")
        self._touch_activity()
        response = self.foreground.call("acknowledge_draft", {"revision": int(arguments["revision"])})
        if response.get("ok") is not True:
            error = response.get("error") or {}
            raise AgentRequestError(
                error.get("message") or "draft acknowledgement failed",
                kind=error.get("kind") or "draft_acknowledgement_failed",
                details={"response": response},
                hint=error.get("hint"),
            )
        self._cache_draft_response(response)
        return response

    def release(self):
        self.stop_event.set()
        self._stop_watcher()
        thread = self.thread
        self.thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        with self.lock:
            series_threads = list(self.observation_series_threads)
            self.observation_series_threads = []
        for series_thread in series_threads:
            if series_thread is not threading.current_thread():
                series_thread.join(timeout=1.0)
        with self.lock:
            self.observation_series.clear()
        restoration = self._restore_initialized_blockers("release")
        foreground = self.foreground
        background = self.background
        self.foreground = None
        self.background = None
        for bridge in (foreground, background):
            if bridge is not None:
                try:
                    bridge.close()
                except Exception:
                    pass
        with self.lock:
            summary = self._summary_locked()
            summary["restoration"] = restoration
            summary["stats"] = dict(self.stats)
            summary["action_change_average_ms"] = self._action_change_average()
            self.session_id = None
            self.target_hwnd = None
            self.agent_hwnd = None
            self.initialization = {}
            self.blockers_active = False
            self.region = None
            self.latest = None
            self.latest_digest = None
            self.latest_received_monotonic = None
            self.last_draft_revision = None
            self.last_draft_pending = None
            self.pending_actions = []
            self.observation_series.clear()
        return summary
