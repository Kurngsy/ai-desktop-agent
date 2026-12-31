"""Persistent AI-authored semantic anchors. No pixels are written to disk."""

import copy
import json
import os
from pathlib import Path
import threading
import time


MAX_MAPS = 32
MAX_ANCHORS = 128


def _now_ms():
    return time.time() * 1000.0


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("map name must be a non-empty string of at most 128 characters")
    return value.strip()


class VisualMapStore:
    def __init__(self, runtime_path):
        self.path = Path(runtime_path)
        self.lock = threading.RLock()
        self.maps = {}
        self.restore_error = None
        self._restore()

    def _restore(self):
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            records = payload.get("maps") if isinstance(payload, dict) else None
            if not isinstance(records, list):
                raise ValueError("visual maps file has no maps list")
            self.maps = {
                _name(record["name"]): copy.deepcopy(record)
                for record in records[:MAX_MAPS]
            }
        except Exception as error:
            self.restore_error = "%s: %s" % (type(error).__name__, error)
            self.maps = {}

    def _persist(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"schemaVersion": 1, "maps": list(self.maps.values())},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.path))

    def save(
        self, name, world, description="", origin="ai", automatic=False,
        include_stale=True,
    ):
        name = _name(name)
        if not isinstance(description, str) or len(description) > 512:
            raise ValueError("map description must be at most 512 characters")
        if origin not in ("ai", "auto"):
            raise ValueError("map origin must be ai or auto")
        if not isinstance(automatic, bool):
            raise ValueError("map automatic flag must be boolean")
        if not isinstance(include_stale, bool):
            raise ValueError("map include_stale flag must be boolean")
        with world.lock:
            if world.current_scene is None:
                raise ValueError("visual world has not captured a scene yet")
            anchors = []
            for region in world.current_scene.get("regions") or []:
                annotation_public = region.get("annotation") or {}
                if not annotation_public:
                    continue
                if not include_stale and annotation_public.get("stale"):
                    continue
                region_id = region.get("id")
                annotation = world.annotations.get(region_id) or {}
                anchor = {
                    "label": annotation_public.get("label"),
                    "note": annotation_public.get("note", ""),
                    "annotation_revision": annotation_public.get("revision", 1),
                    "bbox_norm": list(region.get("bbox_norm") or []),
                    "signature": list(annotation.get("reference_signature") or []),
                    "stale": bool(annotation_public.get("stale")),
                }
                if len(anchor["bbox_norm"]) == 4 and anchor["label"]:
                    anchors.append(anchor)
            if not anchors:
                raise ValueError("current visual scene has no AI annotations to save")
            if len(anchors) > MAX_ANCHORS:
                raise ValueError("visual map anchor limit %d exceeded" % MAX_ANCHORS)
            with self.lock:
                previous = self.maps.get(name)
                if previous is None and len(self.maps) >= MAX_MAPS:
                    raise ValueError("visual map limit %d reached" % MAX_MAPS)
                record = {
                    "name": name,
                    "description": description,
                    "revision": int(previous.get("revision", 0)) + 1 if previous else 1,
                    "updated_ms": _now_ms(),
                    "source": {
                        "width": world.current_scene.get("width"),
                        "height": world.current_scene.get("height"),
                    },
                    "anchor_count": len(anchors),
                    "anchors": anchors,
                    "contains_pixels": False,
                    "origin": origin,
                    "automatic": automatic,
                }
                self.maps[name] = record
                self._persist()
                return copy.deepcopy(record)

    def get(self, name):
        name = _name(name)
        with self.lock:
            record = self.maps.get(name)
            if record is None:
                raise ValueError("visual map not found: %s" % name)
            return copy.deepcopy(record)

    def list(self):
        with self.lock:
            items = [
                {
                    "name": item["name"],
                    "description": item.get("description", ""),
                    "revision": item.get("revision", 1),
                    "updated_ms": item.get("updated_ms"),
                    "anchor_count": item.get("anchor_count", len(item.get("anchors") or [])),
                    "contains_pixels": bool(item.get("contains_pixels")),
                    "origin": item.get("origin", "ai"),
                    "automatic": bool(item.get("automatic", False)),
                }
                for item in self.maps.values()
            ]
            return {"count": len(items), "maps": items, "restore_error": self.restore_error}

    def delete(self, name):
        name = _name(name)
        with self.lock:
            removed = self.maps.pop(name, None)
            if removed is not None:
                self._persist()
            return {"deleted": removed is not None, "name": name}

    def load(self, name, world):
        record = self.get(name)
        result = world.restore_map_anchors(record.get("anchors") or [])
        return {
            "map": {
                "name": record["name"],
                "revision": record["revision"],
                "anchor_count": record["anchor_count"],
                "contains_pixels": record.get("contains_pixels", False),
            },
            **result,
        }


__all__ = ["VisualMapStore"]
