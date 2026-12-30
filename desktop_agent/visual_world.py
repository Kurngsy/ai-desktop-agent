"""Deterministic, memory-only visual perception for text-led agents.

This module deliberately measures pixels instead of interpreting them. It does
not use a vision-language model, OCR, object detection or any network service.
"""

import base64
import collections
import copy
import ctypes
import io
import json
import math
import os
import threading
import time

import numpy as np
from PIL import Image, ImageDraw


DEFAULT_ANALYSIS_WIDTH = 480
DEFAULT_STABLE_MS = 250.0
EDGE_THRESHOLD = 24.0
CHANGE_THRESHOLD = 18.0
CHANGE_CELL_THRESHOLD = 0.004
STRONG_MOTION_THRESHOLD = 0.015
PROPOSAL_MOTION_THRESHOLD = 0.004
MAX_PROPOSALS = 16
DEFAULT_INTERVAL_S = 0.20
DEFAULT_IDLE_INTERVAL_S = 1.0
MIN_INTERVAL_S = 0.05
MAX_INTERVAL_S = 5.0
MAX_IDLE_INTERVAL_S = 30.0
DEFAULT_HISTORY = 240
MAX_HISTORY = 2000
DEFAULT_MAX_REGIONS = 12
MAX_REGIONS = 48
DEFAULT_MAX_WATCHERS = 32
MAX_CONDITION_CHARS = 8192
MAX_CONDITION_DEPTH = 8
MAX_CONDITION_NODES = 64
MAX_ANNOTATIONS = 64
MAX_ANNOTATION_LABEL = 256
MAX_ANNOTATION_NOTE = 2000


def _round_list(values, digits=2):
    return [round(float(value), digits) for value in values]


def _resize_for_analysis(frame, analysis_width):
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise ValueError("frame must be an RGB array")
    source = np.asarray(frame[:, :, :3], dtype=np.uint8)
    source_height, source_width = source.shape[:2]
    width = int(analysis_width)
    if width < 64 or width > 1920:
        raise ValueError("analysis_width must be between 64 and 1920")
    if source_width <= width:
        return source.copy(), source_width, source_height
    target_height = max(1, int(round(source_height * float(width) / float(source_width))))
    image = Image.fromarray(source, mode="RGB").resize(
        (width, target_height), Image.Resampling.BILINEAR
    )
    return np.asarray(image, dtype=np.uint8), source_width, source_height


def _frame_metrics(frame):
    rgb = frame.astype(np.float32)
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    edge_mask = np.zeros_like(gray, dtype=bool)
    if gray.shape[1] > 1:
        horizontal = np.abs(gray[:, 1:] - gray[:, :-1]) >= EDGE_THRESHOLD
        edge_mask[:, :-1] |= horizontal
        edge_mask[:, 1:] |= horizontal
    if gray.shape[0] > 1:
        vertical = np.abs(gray[1:, :] - gray[:-1, :]) >= EDGE_THRESHOLD
        edge_mask[:-1, :] |= vertical
        edge_mask[1:, :] |= vertical
    return {
        "mean_rgb": [int(round(float(value))) for value in rgb.reshape(-1, 3).mean(axis=0)],
        "brightness": round(float(gray.mean()), 3),
        "edge_density": round(float(edge_mask.mean()), 6),
        "_gray": gray,
        "_rgb": rgb,
    }


def _components(mask):
    height, width = mask.shape
    seen = set()
    components = []
    for y in range(height):
        for x in range(width):
            if not bool(mask[y, x]) or (x, y) in seen:
                continue
            queue = collections.deque([(x, y)])
            seen.add((x, y))
            cells = []
            while queue:
                cx, cy = queue.popleft()
                cells.append((cx, cy))
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        if dx == 0 and dy == 0:
                            continue
                        nx, ny = cx + dx, cy + dy
                        if 0 <= nx < width and 0 <= ny < height and mask[ny, nx] and (nx, ny) not in seen:
                            seen.add((nx, ny))
                            queue.append((nx, ny))
            components.append(cells)
    return components


def _patch_signature(rgb, cell_left, cell_top, cell_right, cell_bottom, grid_width, grid_height):
    x0 = int(round(cell_left * rgb.shape[1] / float(grid_width)))
    x1 = int(round(cell_right * rgb.shape[1] / float(grid_width)))
    y0 = int(round(cell_top * rgb.shape[0] / float(grid_height)))
    y1 = int(round(cell_bottom * rgb.shape[0] / float(grid_height)))
    patch = rgb[max(0, y0):max(1, y1), max(0, x0):max(1, x1)]
    if patch.size == 0:
        return [0.0] * 48
    image = Image.fromarray(patch.astype(np.uint8), mode="RGB").resize((4, 4), Image.Resampling.BILINEAR)
    values = np.asarray(image, dtype=np.float32).reshape(-1)
    return [round(float(value), 2) for value in values]


def _analyze_arrays(frame, previous, source_width, source_height, grid):
    grid_width, grid_height = int(grid[0]), int(grid[1])
    if grid_width < 3 or grid_height < 3 or grid_width > 64 or grid_height > 64:
        raise ValueError("analysis grid must be between 3x3 and 64x64")
    height, width = frame.shape[:2]
    metrics = _frame_metrics(frame)
    rgb = metrics["_rgb"]
    gray = metrics["_gray"]
    changes = []
    motion = {
        "mean_delta": 0.0,
        "changed_ratio": 0.0,
        "score": 0.0,
        "active_ratio": 0.0,
    }
    motion_map = np.zeros((grid_height, grid_width), dtype=np.float32)
    changed_mask = None
    if previous is not None and previous.shape == frame.shape:
        previous_rgb = previous.astype(np.float32)
        delta = np.abs(rgb - previous_rgb)
        pixel_delta = delta.mean(axis=2)
        changed_mask = pixel_delta >= CHANGE_THRESHOLD
        changed_ratio = float(changed_mask.mean())
        mean_delta = float(pixel_delta.mean())
        motion = {
            "mean_delta": round(mean_delta, 4),
            "changed_ratio": round(changed_ratio, 6),
            "score": round(min(1.0, changed_ratio * 20.0 + mean_delta / 255.0), 6),
            "active_ratio": 0.0,
        }
        for row in range(grid_height):
            y0 = int(math.floor(row * height / float(grid_height)))
            y1 = int(math.ceil((row + 1) * height / float(grid_height)))
            for col in range(grid_width):
                x0 = int(math.floor(col * width / float(grid_width)))
                x1 = int(math.ceil((col + 1) * width / float(grid_width)))
                motion_map[row, col] = float(pixel_delta[y0:y1, x0:x1].mean()) / 255.0
        active_blocks = motion_map >= STRONG_MOTION_THRESHOLD
        motion["active_ratio"] = round(float(active_blocks.mean()), 6)
        for cells in _components(changed_mask_blocks(motion_map, grid_width, grid_height)):
            min_x = min(cell[0] for cell in cells)
            max_x = max(cell[0] for cell in cells) + 1
            min_y = min(cell[1] for cell in cells)
            max_y = max(cell[1] for cell in cells) + 1
            ax0 = int(math.floor(min_x * width / float(grid_width)))
            ax1 = int(math.ceil(max_x * width / float(grid_width)))
            ay0 = int(math.floor(min_y * height / float(grid_height)))
            ay1 = int(math.ceil(max_y * height / float(grid_height)))
            sx = source_width / float(width)
            sy = source_height / float(height)
            changes.append({
                "bbox": [int(round(ax0 * sx)), int(round(ay0 * sy)),
                         max(1, int(round((ax1 - ax0) * sx))),
                         max(1, int(round((ay1 - ay0) * sy)))],
                "area_ratio": round((ax1 - ax0) * (ay1 - ay0) / float(width * height), 6),
                "mean_delta": round(float(pixel_delta[ay0:ay1, ax0:ax1].mean()), 3),
                "changed_ratio": round(float(changed_mask[ay0:ay1, ax0:ax1].mean()), 6),
            })

    edge_mask = np.zeros_like(gray, dtype=bool)
    if width > 1:
        edge_mask[:, :-1] |= np.abs(gray[:, 1:] - gray[:, :-1]) >= EDGE_THRESHOLD
        edge_mask[:, 1:] |= np.abs(gray[:, 1:] - gray[:, :-1]) >= EDGE_THRESHOLD
    if height > 1:
        edge_mask[:-1, :] |= np.abs(gray[1:, :] - gray[:-1, :]) >= EDGE_THRESHOLD
        edge_mask[1:, :] |= np.abs(gray[1:, :] - gray[:-1, :]) >= EDGE_THRESHOLD
    global_rgb = rgb.reshape(-1, 3).mean(axis=0)
    edge_density_map = np.zeros((grid_height, grid_width), dtype=np.float32)
    colour_distance_map = np.zeros((grid_height, grid_width), dtype=np.float32)
    for row in range(grid_height):
        y0 = int(math.floor(row * height / float(grid_height)))
        y1 = int(math.ceil((row + 1) * height / float(grid_height)))
        for col in range(grid_width):
            x0 = int(math.floor(col * width / float(grid_width)))
            x1 = int(math.ceil((col + 1) * width / float(grid_width)))
            edge_density_map[row, col] = float(edge_mask[y0:y1, x0:x1].mean())
            block_rgb = rgb[y0:y1, x0:x1].mean(axis=(0, 1))
            colour_distance_map[row, col] = float(np.linalg.norm(block_rgb - global_rgb))
    edge_baseline = max(0.035, float(np.median(edge_density_map)) + 0.02)
    interesting = (
        (motion_map >= PROPOSAL_MOTION_THRESHOLD)
        | (edge_density_map >= edge_baseline)
        | (colour_distance_map >= 24.0)
    )
    proposals = []
    for cells in _components(interesting):
        min_x = min(cell[0] for cell in cells)
        max_x = max(cell[0] for cell in cells) + 1
        min_y = min(cell[1] for cell in cells)
        max_y = max(cell[1] for cell in cells) + 1
        ax0 = int(math.floor(min_x * width / float(grid_width)))
        ax1 = int(math.ceil(max_x * width / float(grid_width)))
        ay0 = int(math.floor(min_y * height / float(grid_height)))
        ay1 = int(math.ceil(max_y * height / float(grid_height)))
        sx = source_width / float(width)
        sy = source_height / float(height)
        area_ratio = (ax1 - ax0) * (ay1 - ay0) / float(width * height)
        if area_ratio < 0.0004:
            continue
        local_rgb = rgb[ay0:ay1, ax0:ax1]
        local_gray = gray[ay0:ay1, ax0:ax1]
        score = (
            float(motion_map[min_y:max_y, min_x:max_x].mean()) * 2.0
            + float(edge_density_map[min_y:max_y, min_x:max_x].mean()) * 1.5
            + float(colour_distance_map[min_y:max_y, min_x:max_x].mean()) / 255.0
        )
        proposals.append({
            "bbox": [int(round(ax0 * sx)), int(round(ay0 * sy)),
                     max(1, int(round((ax1 - ax0) * sx))),
                     max(1, int(round((ay1 - ay0) * sy)))],
            "bbox_norm": [
                round(ax0 / float(width), 6), round(ay0 / float(height), 6),
                round((ax1 - ax0) / float(width), 6), round((ay1 - ay0) / float(height), 6),
            ],
            "signals": {
                "motion": round(float(motion_map[min_y:max_y, min_x:max_x].mean()), 6),
                "edge_density": round(float(edge_density_map[min_y:max_y, min_x:max_x].mean()), 6),
                "mean_rgb": [int(round(float(value))) for value in local_rgb.reshape(-1, 3).mean(axis=0)],
                "brightness": round(float(local_gray.mean()), 2),
                "colour_distance": round(float(colour_distance_map[min_y:max_y, min_x:max_x].mean()), 3),
            },
            "score": round(score, 6),
            "_cells": [min_x, min_y, max_x, max_y],
            "_signature": _patch_signature(
                rgb, min_x, min_y, max_x, max_y, grid_width, grid_height
            ),
        })
    proposals.sort(key=lambda item: (-item["score"], item["bbox"][1], item["bbox"][0]))
    proposals = proposals[:MAX_PROPOSALS]
    return {
        "width": source_width,
        "height": source_height,
        "analysis_width": width,
        "analysis_height": height,
        "metrics": {
            "mean_rgb": metrics["mean_rgb"],
            "brightness": metrics["brightness"],
            "edge_density": metrics["edge_density"],
        },
        "motion": motion,
        "changes": changes,
        "proposals": proposals,
        "_analysis_frame": frame.copy(),
        "_motion_map": motion_map,
    }


def changed_mask_blocks(motion_map, grid_width, grid_height):
    return motion_map >= CHANGE_CELL_THRESHOLD


def analyze_frame(frame, previous=None, analysis_width=DEFAULT_ANALYSIS_WIDTH, grid=(24, 16)):
    current, source_width, source_height = _resize_for_analysis(frame, analysis_width)
    before = None
    if previous is not None:
        before, _, _ = _resize_for_analysis(previous, analysis_width)
        if before.shape != current.shape:
            before = None
    result = _analyze_arrays(current, before, source_width, source_height, grid)
    result.pop("_analysis_frame", None)
    result.pop("_motion_map", None)
    for proposal in result["proposals"]:
        proposal.pop("_cells", None)
        proposal.pop("_signature", None)
    return result


def _iomin(first, second):
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    ax2, ay2, bx2, by2 = ax + aw, ay + ah, bx + bw, by + bh
    left, top = max(ax, bx), max(ay, by)
    right, bottom = min(ax2, bx2), min(ay2, by2)
    if right <= left or bottom <= top:
        return 0.0
    intersection = float((right - left) * (bottom - top))
    return intersection / float(min(aw * ah, bw * bh))


def _boxes_overlap(first, second):
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    return min(ax + aw, bx + bw) > max(ax, bx) and min(ay + ah, by + bh) > max(ay, by)


def _signature_distance(first, second):
    if not first or not second or len(first) != len(second):
        return 255.0
    return float(np.abs(np.asarray(first, dtype=np.float32) - np.asarray(second, dtype=np.float32)).mean())


class VisualSceneTracker:
    """Turn frame analyses into bounded, stable, neutral visual regions."""

    def __init__(self, stable_ms=DEFAULT_STABLE_MS, analysis_width=DEFAULT_ANALYSIS_WIDTH, grid=None):
        self.stable_ms = max(0.0, float(stable_ms))
        self.analysis_width = int(analysis_width)
        self.grid = grid
        self.rev = 0
        self.next_region_id = 1
        self._previous_analysis = None
        self._previous_regions = []
        self._stable_since_ms = None
        self._last_change_rev = 0

    def _grid_for(self, width, height):
        if self.grid is not None:
            return self.grid
        grid_width = 24
        grid_height = max(3, min(32, int(round(grid_width * height / float(width)))))
        return grid_width, grid_height

    def update(self, frame, captured_ms, offset=(0, 0)):
        analysis_frame, source_width, source_height = _resize_for_analysis(frame, self.analysis_width)
        previous = self._previous_analysis if self._previous_analysis is not None else None
        if previous is not None and previous.shape != analysis_frame.shape:
            previous = None
        grid = self._grid_for(analysis_frame.shape[1], analysis_frame.shape[0])
        analysis = _analyze_arrays(analysis_frame, previous, source_width, source_height, grid)
        self.rev += 1
        motion = analysis["motion"]
        tiny_change = (
            motion["changed_ratio"] <= 0.008
            and motion["mean_delta"] <= 3.0
        )
        if self._stable_since_ms is None:
            self._stable_since_ms = float(captured_ms)
        elif previous is not None and not tiny_change:
            self._stable_since_ms = float(captured_ms)
        if previous is None:
            self._last_change_rev = self.rev
        elif not tiny_change or analysis["changes"]:
            self._last_change_rev = self.rev
        stable_for_ms = 0.0 if previous is None else max(0.0, float(captured_ms) - self._stable_since_ms)
        stable = previous is not None and stable_for_ms >= self.stable_ms and tiny_change
        if not tiny_change:
            stable_for_ms = 0.0

        offset_x, offset_y = int(offset[0]), int(offset[1])
        proposals = analysis["proposals"]
        previous_regions = list(self._previous_regions)
        used = set()
        regions = []
        motion_map = analysis["_motion_map"]
        grid_width, grid_height = int(grid[0]), int(grid[1])
        for proposal in proposals:
            best_index = None
            best_score = -1.0
            for index, old in enumerate(previous_regions):
                if index in used:
                    continue
                overlap = _iomin(proposal["bbox"], old["bbox_local"])
                signature_distance = _signature_distance(proposal["_signature"], old.get("_signature"))
                cx1, cy1 = proposal["bbox"][0] + proposal["bbox"][2] / 2.0, proposal["bbox"][1] + proposal["bbox"][3] / 2.0
                cx2, cy2 = old["bbox_local"][0] + old["bbox_local"][2] / 2.0, old["bbox_local"][1] + old["bbox_local"][3] / 2.0
                largest_dimension = max(max(proposal["bbox"][2:]), max(old["bbox_local"][2:]))
                distance = math.hypot(cx1 - cx2, cy1 - cy2) / max(1.0, float(largest_dimension))
                if signature_distance <= 45.0 and (overlap >= 0.15 or distance <= 0.35):
                    score = overlap * 3.0 + max(0.0, 1.0 - distance) + max(0.0, 1.0 - signature_distance / 255.0)
                    if score > best_score:
                        best_score = score
                        best_index = index
            if best_index is None:
                region_id = "V%d" % self.next_region_id
                self.next_region_id += 1
                first_seen_rev = self.rev
                last_changed_rev = self.rev
                region_stable_for_ms = 0.0
            else:
                old = previous_regions[best_index]
                used.add(best_index)
                region_id = old["id"]
                first_seen_rev = old["first_seen_rev"]
                old_signature_distance = _signature_distance(proposal["_signature"], old.get("_signature"))
                if old_signature_distance > 18.0 or proposal["signals"]["motion"] > 0.008:
                    last_changed_rev = self.rev
                    region_stable_for_ms = 0.0
                else:
                    last_changed_rev = old["last_changed_rev"]
                    region_stable_for_ms = max(0.0, float(captured_ms) - old["stable_since_ms"])
                if any(_boxes_overlap(proposal["bbox"], change["bbox"])
                       for change in analysis["changes"]):
                    last_changed_rev = self.rev
                    region_stable_for_ms = 0.0
            local_bbox = list(proposal["bbox"])
            region = {
                "id": region_id,
                "bbox": [offset_x + local_bbox[0], offset_y + local_bbox[1], local_bbox[2], local_bbox[3]],
                "bbox_local": local_bbox,
                "bbox_norm": list(proposal["bbox_norm"]),
                "signals": dict(proposal["signals"]),
                "score": proposal["score"],
                "first_seen_rev": first_seen_rev,
                "last_seen_rev": self.rev,
                "last_changed_rev": last_changed_rev,
                "stable_for_ms": round(region_stable_for_ms, 2),
                "stable_since_ms": float(captured_ms) - region_stable_for_ms,
                "_signature": proposal["_signature"],
            }
            regions.append(region)

        self._previous_analysis = analysis["_analysis_frame"]
        self._previous_regions = [dict(region) for region in regions]
        scene = {
            "rev": self.rev,
            "captured_ms": round(float(captured_ms), 3),
            "width": source_width,
            "height": source_height,
            "analysis_width": analysis["analysis_width"],
            "analysis_height": analysis["analysis_height"],
            "stable": bool(stable),
            "stable_for_ms": round(float(stable_for_ms), 2),
            "metrics": dict(analysis["metrics"]),
            "motion": dict(motion),
            "last_change_rev": self._last_change_rev,
            "changes": [dict(change) for change in analysis["changes"]],
            "regions": [self._public_region(region) for region in regions],
            "_regions_internal": regions,
        }
        return scene

    @staticmethod
    def _public_region(region):
        return {key: copy.deepcopy(value) for key, value in region.items() if not key.startswith("_") and key != "stable_since_ms"}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _require_number(value, name, minimum=None, maximum=None):
    if not _is_number(value):
        raise ValueError("%s must be a finite number" % name)
    value = float(value)
    if minimum is not None and value < minimum:
        raise ValueError("%s must be >= %s" % (name, minimum))
    if maximum is not None and value > maximum:
        raise ValueError("%s must be <= %s" % (name, maximum))


def _require_revision(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("%s must be a non-negative integer" % name)


def _require_region_id(value, name="region_id"):
    if not isinstance(value, str) or not value or len(value) > 32:
        raise ValueError("%s must be a non-empty string of at most 32 characters" % name)


def _validate_numeric_ops(spec, name, minimum, maximum, keys):
    if not isinstance(spec, dict):
        raise ValueError("%s must be an object" % name)
    unknown = set(spec) - set(keys) - {"region_id"}
    if unknown:
        raise ValueError("unknown %s fields: %s" % (name, ", ".join(sorted(unknown))))
    matched = False
    for key in keys:
        if key in spec:
            matched = True
            _require_number(spec[key], "%s.%s" % (name, key), minimum, maximum)
    if not matched:
        raise ValueError("%s requires at least one numeric bound" % name)
    if "region_id" in spec:
        _require_region_id(spec["region_id"])


def validate_condition(expression):
    """Validate an AI-authored condition without storing or executing it."""
    try:
        encoded = json.dumps(expression, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as error:
        raise ValueError("condition must be JSON-serializable: %s" % error)
    if len(encoded) > MAX_CONDITION_CHARS:
        raise ValueError("condition exceeds %d JSON characters" % MAX_CONDITION_CHARS)
    counter = [0]

    def walk(node, depth):
        if depth > MAX_CONDITION_DEPTH:
            raise ValueError("condition exceeds maximum depth %d" % MAX_CONDITION_DEPTH)
        counter[0] += 1
        if counter[0] > MAX_CONDITION_NODES:
            raise ValueError("condition exceeds maximum node count %d" % MAX_CONDITION_NODES)
        if not isinstance(node, dict) or len(node) != 1:
            raise ValueError("each condition node must be an object with exactly one operator")
        operator, spec = next(iter(node.items()))
        if operator in ("all", "any"):
            if not isinstance(spec, list) or not spec or len(spec) > MAX_CONDITION_NODES:
                raise ValueError("%s requires a non-empty list" % operator)
            for child in spec:
                walk(child, depth + 1)
            return
        if operator == "not":
            if not isinstance(spec, dict):
                raise ValueError("not requires one condition object")
            walk(spec, depth + 1)
            return
        if operator == "stable":
            if not isinstance(spec, dict) or set(spec) - {"for_ms", "region_id"}:
                raise ValueError("stable accepts for_ms and optional region_id")
            _require_number(spec.get("for_ms", 0), "stable.for_ms", 0, 3600000)
            if "region_id" in spec:
                _require_region_id(spec["region_id"])
            return
        if operator == "changed":
            if not isinstance(spec, dict) or set(spec) - {"since_rev", "region_id"}:
                raise ValueError("changed accepts since_rev and optional region_id")
            _require_revision(spec.get("since_rev"), "changed.since_rev")
            if "region_id" in spec:
                _require_region_id(spec["region_id"])
            return
        if operator == "motion":
            _validate_numeric_ops(spec, "motion", 0, 1, ("gt", "gte", "lt", "lte", "min", "max"))
            return
        if operator == "brightness":
            _validate_numeric_ops(spec, "brightness", 0, 255, ("gt", "gte", "lt", "lte", "min", "max"))
            return
        if operator == "edge_density":
            _validate_numeric_ops(spec, "edge_density", 0, 1, ("gt", "gte", "lt", "lte", "min", "max"))
            return
        if operator == "color":
            if not isinstance(spec, dict) or set(spec) - {"rgb", "max_distance", "region_id"}:
                raise ValueError("color accepts rgb, max_distance and optional region_id")
            rgb = spec.get("rgb")
            if not isinstance(rgb, list) or len(rgb) != 3:
                raise ValueError("color.rgb must contain three numbers")
            for index, value in enumerate(rgb):
                _require_number(value, "color.rgb[%d]" % index, 0, 255)
            _require_number(spec.get("max_distance"), "color.max_distance", 0, 442.0)
            if "region_id" in spec:
                _require_region_id(spec["region_id"])
            return
        if operator == "region_exists":
            if not isinstance(spec, dict) or set(spec) - {"region_id", "annotated"}:
                raise ValueError("region_exists accepts region_id and optional annotated")
            _require_region_id(spec.get("region_id"))
            if "annotated" in spec and not isinstance(spec["annotated"], bool):
                raise ValueError("region_exists.annotated must be boolean")
            return
        if operator == "annotation":
            if not isinstance(spec, dict) or set(spec) - {"region_id", "label_contains", "stale"}:
                raise ValueError("annotation accepts region_id, label_contains and stale")
            _require_region_id(spec.get("region_id"))
            if "label_contains" in spec and (not isinstance(spec["label_contains"], str) or len(spec["label_contains"]) > 256):
                raise ValueError("annotation.label_contains must be a string of at most 256 characters")
            if "stale" in spec and not isinstance(spec["stale"], bool):
                raise ValueError("annotation.stale must be boolean")
            return
        if operator == "scene_rev":
            if not isinstance(spec, dict) or not spec or set(spec) - {"gte", "gt", "eq"}:
                raise ValueError("scene_rev accepts gte, gt or eq")
            for key, value in spec.items():
                _require_revision(value, "scene_rev.%s" % key)
            return
        raise ValueError("unknown condition operator: %s" % operator)

    walk(expression, 0)


def _find_scene_region(scene, region_id):
    for region in scene.get("regions") or []:
        if region.get("id") == region_id:
            return region
    return None


def _numeric_matches(actual, spec):
    checks = []
    for key, op in (
        ("gt", lambda value: actual > value),
        ("gte", lambda value: actual >= value),
        ("lt", lambda value: actual < value),
        ("lte", lambda value: actual <= value),
        ("min", lambda value: actual >= value),
        ("max", lambda value: actual <= value),
    ):
        if key in spec:
            checks.append(bool(op(float(spec[key]))))
    return all(checks)


def evaluate_condition(expression, scene):
    """Evaluate neutral facts; no branch assigns application semantics."""
    validate_condition(expression)

    def evaluate(node):
        operator, spec = next(iter(node.items()))
        if operator == "all":
            children = [evaluate(child) for child in spec]
            return {"satisfied": all(child["satisfied"] for child in children),
                    "evidence": {"all": [child["evidence"] for child in children]}}
        if operator == "any":
            children = [evaluate(child) for child in spec]
            return {"satisfied": any(child["satisfied"] for child in children),
                    "evidence": {"any": [child["evidence"] for child in children]}}
        if operator == "not":
            child = evaluate(spec)
            return {"satisfied": not child["satisfied"], "evidence": {"not": child["evidence"]}}
        region = _find_scene_region(scene, spec.get("region_id")) if spec.get("region_id") else None
        region_required = bool(spec.get("region_id"))
        if operator == "stable":
            actual = float(region.get("stable_for_ms", 0.0)) if region else float(scene.get("stable_for_ms", 0.0))
            satisfied = (not region_required or region is not None) and actual >= float(spec.get("for_ms", 0))
            return {"satisfied": satisfied, "evidence": {"stable_for_ms": round(actual, 2)}}
        if operator == "changed":
            changed_rev = int(region.get("last_changed_rev", 0)) if region else int(scene.get("last_change_rev", 0))
            satisfied = (not region_required or region is not None) and changed_rev > int(spec["since_rev"])
            return {"satisfied": satisfied, "evidence": {"last_changed_rev": changed_rev}}
        if operator in ("motion", "brightness", "edge_density"):
            if region_required and region is None:
                return {"satisfied": False, "evidence": {operator: None, "region_exists": False}}
            if operator == "motion":
                actual = region["signals"]["motion"] if region else scene.get("motion", {}).get("score", 0.0)
            elif region:
                actual = region["signals"][operator]
            else:
                actual = scene.get("metrics", {}).get(operator, 0.0)
            return {"satisfied": _numeric_matches(float(actual), spec), "evidence": {operator: round(float(actual), 6)}}
        if operator == "color":
            if region_required and region is None:
                return {"satisfied": False, "evidence": {"color_rgb": None}}
            actual = region["signals"]["mean_rgb"] if region else scene.get("metrics", {}).get("mean_rgb", [0, 0, 0])
            distance = float(np.linalg.norm(np.asarray(actual, dtype=np.float32) - np.asarray(spec["rgb"], dtype=np.float32)))
            return {"satisfied": distance <= float(spec["max_distance"]),
                    "evidence": {"mean_rgb": list(actual), "distance": round(distance, 3)}}
        if operator == "region_exists":
            satisfied = region is not None
            if satisfied and "annotated" in spec:
                satisfied = bool(region.get("annotation")) is bool(spec["annotated"])
            return {"satisfied": satisfied, "evidence": {"region_id": spec["region_id"], "exists": region is not None}}
        if operator == "annotation":
            annotation = region.get("annotation") if region else None
            if annotation is None:
                annotation = next(
                    (item for item in scene.get("annotations") or []
                     if item.get("region_id") == spec["region_id"]),
                    None,
                )
            satisfied = bool(annotation)
            if satisfied and "label_contains" in spec:
                satisfied = spec["label_contains"] in str(annotation.get("label", ""))
            if satisfied and "stale" in spec:
                satisfied = bool(annotation.get("stale")) is bool(spec["stale"])
            return {"satisfied": satisfied,
                    "evidence": {"annotation": copy.deepcopy(annotation) if annotation else None}}
        if operator == "scene_rev":
            actual = int(scene.get("rev", 0))
            checks = []
            if "gte" in spec:
                checks.append(actual >= int(spec["gte"]))
            if "gt" in spec:
                checks.append(actual > int(spec["gt"]))
            if "eq" in spec:
                checks.append(actual == int(spec["eq"]))
            return {"satisfied": all(checks), "evidence": {"scene_rev": actual}}
        raise ValueError("unknown condition operator: %s" % operator)

    return evaluate(expression)


def _encode_image(frame, max_width=960, quality=72, image_format="JPEG"):
    source = np.asarray(frame[:, :, :3], dtype=np.uint8)
    height, width = source.shape[:2]
    target_width = int(max_width)
    if target_width <= 0:
        target_width = width
    target_width = min(width, target_width)
    target_height = max(1, int(round(height * target_width / float(width))))
    image = Image.fromarray(source, mode="RGB")
    if (target_width, target_height) != (width, height):
        image = image.resize((target_width, target_height), Image.Resampling.BILINEAR)
    fmt = str(image_format).upper()
    if fmt not in ("JPEG", "PNG"):
        raise ValueError("format must be JPEG or PNG")
    buffer = io.BytesIO()
    if fmt == "JPEG":
        image.save(buffer, format="JPEG", quality=int(quality), optimize=False)
        mime = "image/jpeg"
    else:
        image.save(buffer, format="PNG", optimize=False)
        mime = "image/png"
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {
        "image": "data:%s;base64,%s" % (mime, encoded),
        "image_width": target_width,
        "image_height": target_height,
        "source_width": width,
        "source_height": height,
        "file_written": False,
    }


def _region_signature(rgb):
    source = np.asarray(rgb[:, :, :3], dtype=np.uint8)
    if source.size == 0:
        return [0.0] * 48
    image = Image.fromarray(source, mode="RGB").resize((4, 4), Image.Resampling.BILINEAR)
    return [round(float(value), 2) for value in np.asarray(image, dtype=np.float32).reshape(-1)]


def _measure_local_box(frame, bbox, previous_frame=None):
    source_height, source_width = frame.shape[:2]
    x, y, width, height = [int(value) for value in bbox]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(source_width, x + width), min(source_height, y + height)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("box lies outside the captured frame")
    crop = frame[y0:y1, x0:x1]
    metrics = _frame_metrics(crop)
    motion = 0.0
    if previous_frame is not None and previous_frame.shape == frame.shape:
        delta = np.abs(crop.astype(np.float32) - previous_frame[y0:y1, x0:x1].astype(np.float32)).mean(axis=2)
        motion = float(delta.mean()) / 255.0
    return {
        "bbox_local": [x0, y0, x1 - x0, y1 - y0],
        "bbox_norm": [round(x0 / float(source_width), 6), round(y0 / float(source_height), 6),
                      round((x1 - x0) / float(source_width), 6), round((y1 - y0) / float(source_height), 6)],
        "signals": {
            "motion": round(motion, 6),
            "edge_density": metrics["edge_density"],
            "mean_rgb": metrics["mean_rgb"],
            "brightness": metrics["brightness"],
        },
        "signature": _region_signature(crop),
    }


class VisualWorld:
    """Resident memory, annotations and asynchronous neutral conditions."""

    def __init__(self, capture, publish=None, now_ms=None, monotonic=None, should_yield=None):
        if not callable(capture):
            raise ValueError("capture must be callable")
        if should_yield is not None and not callable(should_yield):
            raise ValueError("should_yield must be callable")
        self.capture = capture
        self.publish = publish or (lambda event: None)
        self.now_ms = now_ms or (lambda: time.time() * 1000.0)
        self.monotonic = monotonic or time.monotonic
        self.should_yield = should_yield
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self._sample_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.running = False
        self.started_ms = None
        self.stopped_ms = None
        self.yield_count = 0
        self.idle_streak = 0
        self.last_delay_s = DEFAULT_INTERVAL_S
        self.config = {
            "interval_s": DEFAULT_INTERVAL_S,
            "idle_interval_s": DEFAULT_IDLE_INTERVAL_S,
            "analysis_width": DEFAULT_ANALYSIS_WIDTH,
            "stable_ms": DEFAULT_STABLE_MS,
            "history": DEFAULT_HISTORY,
            "max_regions": DEFAULT_MAX_REGIONS,
            "max_watchers": DEFAULT_MAX_WATCHERS,
        }
        self._reset_state_locked()

    def _reset_state_locked(self):
        self.tracker = VisualSceneTracker(
            stable_ms=self.config["stable_ms"],
            analysis_width=self.config["analysis_width"],
        )
        self.scenes = collections.OrderedDict()
        self.annotations = collections.OrderedDict()
        self.watches = collections.OrderedDict()
        self.next_watch_id = 1
        self.next_annotation_id = 1
        self.finished_watches = collections.deque(maxlen=128)
        self.current_scene = None
        self.current_frame = None
        self.previous_frame = None
        self.current_meta = {}
        self.successful_samples = 0
        self.failure_count = 0
        self.last_error = None
        self.last_capture_monotonic = None
        self.idle_streak = 0
        self.last_delay_s = float(self.config["interval_s"])
        self.world_id = "visual-%d" % int(time.time() * 1000)

    def configure(self, config=None):
        values = dict(config or {})
        allowed = set(self.config)
        unknown = set(values) - allowed
        if unknown:
            raise ValueError("unknown visual world settings: %s" % ", ".join(sorted(unknown)))
        with self.lock:
            if self.running:
                raise ValueError("visual world cannot be reconfigured while running")
            updated = dict(self.config)
            updated.update(values)
            interval = float(updated["interval_s"])
            if not math.isfinite(interval) or interval < MIN_INTERVAL_S or interval > MAX_INTERVAL_S:
                raise ValueError("interval_s must be between %.2f and %.2f" % (MIN_INTERVAL_S, MAX_INTERVAL_S))
            if "idle_interval_s" in values:
                idle_interval = float(updated["idle_interval_s"])
            else:
                idle_interval = max(float(updated.get("idle_interval_s", DEFAULT_IDLE_INTERVAL_S)), interval)
            if (
                not math.isfinite(idle_interval)
                or idle_interval < interval
                or idle_interval > MAX_IDLE_INTERVAL_S
            ):
                raise ValueError(
                    "idle_interval_s must be between interval_s and %.1f" % MAX_IDLE_INTERVAL_S
                )
            analysis_width = int(updated["analysis_width"])
            if analysis_width < 64 or analysis_width > 960:
                raise ValueError("analysis_width must be between 64 and 960")
            stable_ms = float(updated["stable_ms"])
            _require_number(stable_ms, "stable_ms", 0, 3600000)
            history = int(updated["history"])
            if history < 1 or history > MAX_HISTORY:
                raise ValueError("history must be between 1 and %d" % MAX_HISTORY)
            max_regions = int(updated["max_regions"])
            if max_regions < 1 or max_regions > MAX_REGIONS:
                raise ValueError("max_regions must be between 1 and %d" % MAX_REGIONS)
            max_watchers = int(updated["max_watchers"])
            if max_watchers < 1 or max_watchers > DEFAULT_MAX_WATCHERS:
                raise ValueError("max_watchers must be between 1 and %d" % DEFAULT_MAX_WATCHERS)
            updated.update({
                "interval_s": interval,
                "idle_interval_s": idle_interval,
                "analysis_width": analysis_width,
                "stable_ms": stable_ms,
                "history": history,
                "max_regions": max_regions,
                "max_watchers": max_watchers,
            })
            self.config = updated
            self._reset_state_locked()
            return dict(self.config)

    def start(self):
        with self.lock:
            if self.running:
                return self.status()
            self.running = True
            self.stop_event.clear()
            self.started_ms = float(self.now_ms())
            self.stopped_ms = None
            self.thread = threading.Thread(target=self._run, name="visual-world", daemon=True)
            self.thread.start()
            return self.status()

    def stop(self, timeout=3.0):
        self.stop_event.set()
        with self.condition:
            self.condition.notify_all()
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.0, float(timeout)))
        with self.lock:
            self.running = False
            self.thread = None
            self.stopped_ms = float(self.now_ms())
            return self.status()

    @staticmethod
    def _lower_current_thread_priority():
        """Keep optional perception below interactive RPC worker threads."""
        if os.name != "nt":
            return False
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.GetCurrentThread.restype = ctypes.c_void_p
            handle = kernel32.GetCurrentThread()
            kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            kernel32.SetThreadPriority.restype = ctypes.c_int
            return bool(kernel32.SetThreadPriority(handle, -1))  # THREAD_PRIORITY_BELOW_NORMAL
        except Exception:
            return False

    @staticmethod
    def _next_run_delay(base, idle_interval, failures, idle_streak, has_watchers, changed):
        base = float(base)
        idle_interval = float(idle_interval)
        if failures:
            return min(5.0, base * (2 ** min(5, max(0, int(failures) - 1))))
        if has_watchers or changed or idle_streak <= 0:
            return base
        return min(idle_interval, max(base, base * (2 ** min(8, int(idle_streak)))))

    def _run(self):
        self._lower_current_thread_priority()
        while not self.stop_event.is_set():
            if self.should_yield is not None:
                try:
                    yielding = bool(self.should_yield())
                except Exception:
                    yielding = False
                if yielding:
                    with self.lock:
                        self.yield_count += 1
                        base = float(self.config["interval_s"])
                    self.stop_event.wait(min(0.05, max(0.01, base)))
                    continue
            started = self.monotonic()
            scene = None
            try:
                scene = self.sample_once()
            except Exception:
                pass
            with self.lock:
                failures = self.failure_count
                base = float(self.config["interval_s"])
                idle_interval = float(self.config["idle_interval_s"])
                has_watchers = any(watch["status"] == "active" for watch in self.watches.values())
            changed = bool(scene and (scene.get("changes") or scene.get("motion", {}).get("changed_ratio", 0.0) > 0.0))
            with self.lock:
                if failures or changed:
                    self.idle_streak = 0
                else:
                    self.idle_streak += 1
                streak = self.idle_streak
            delay = self._next_run_delay(
                base, idle_interval, failures, streak, has_watchers, changed
            )
            with self.lock:
                self.last_delay_s = delay
            elapsed = self.monotonic() - started
            self.stop_event.wait(max(0.01, delay - elapsed))
        with self.lock:
            self.running = False

    def _publish_stale(self, annotation, reason, rev):
        if annotation.get("stale"):
            return
        annotation["stale"] = True
        annotation["stale_reason"] = reason
        annotation["stale_rev"] = rev
        self.publish({
            "type": "visual_annotation_stale",
            "world_id": self.world_id,
            "scene_rev": rev,
            "region_id": annotation["region_id"],
            "label": annotation["label"],
            "reason": reason,
        })

    def _annotation_public(self, annotation):
        return {key: copy.deepcopy(value) for key, value in annotation.items()
                if not key.startswith("_") and key not in ("reference_signature", "last_signature", "manual_bbox")}

    def _apply_annotations_locked(self, scene, frame, previous_frame, captured_mono):
        manual_ids = {
            annotation["region_id"] for annotation in self.annotations.values()
            if annotation.get("manual_bbox")
        }
        public_regions = [
            copy.deepcopy(region) for region in scene["regions"]
            if not (region.get("id") in manual_ids and region.get("annotation"))
        ]
        internal_regions = {region["id"]: region for region in scene.get("_regions_internal", [])}
        offset_x, offset_y = scene.get("offset", [0, 0])
        manual_regions = []
        for region in public_regions:
            annotation = self.annotations.get(region["id"])
            if annotation is None:
                continue
            internal = internal_regions.get(region["id"])
            if internal is not None:
                distance = _signature_distance(internal.get("_signature"), annotation.get("reference_signature"))
                if distance > 30.0:
                    self._publish_stale(annotation, "appearance_changed", scene["rev"])
            region["annotation"] = self._annotation_public(annotation)

        for annotation in self.annotations.values():
            if not annotation.get("manual_bbox"):
                if not any(region["id"] == annotation["region_id"] for region in public_regions):
                    self._publish_stale(annotation, "region_missing", scene["rev"])
                continue
            measured = _measure_local_box(frame, annotation["manual_bbox"], previous_frame)
            local = measured["bbox_local"]
            distance = _signature_distance(measured["signature"], annotation["reference_signature"])
            motion = measured["signals"]["motion"]
            if distance > 30.0:
                self._publish_stale(annotation, "appearance_changed", scene["rev"])
            previous_signature = annotation.get("last_signature")
            if previous_signature is None or _signature_distance(measured["signature"], previous_signature) > 8.0 or motion > 0.008:
                annotation["stable_since_ms"] = float(scene["captured_ms"])
                annotation["last_changed_rev"] = scene["rev"]
            stable_for = max(0.0, float(scene["captured_ms"]) - float(annotation.get("stable_since_ms", scene["captured_ms"])))
            annotation["last_signature"] = measured["signature"]
            manual_region = {
                "id": annotation["region_id"],
                "bbox": [offset_x + local[0], offset_y + local[1], local[2], local[3]],
                "bbox_local": local,
                "bbox_norm": measured["bbox_norm"],
                "signals": measured["signals"],
                "score": 1.0,
                "first_seen_rev": annotation["created_rev"],
                "last_seen_rev": scene["rev"],
                "last_changed_rev": annotation.get("last_changed_rev", annotation["created_rev"]),
                "stable_for_ms": round(stable_for, 2),
                "annotation": self._annotation_public(annotation),
            }
            manual_regions.append(manual_region)
        scene["regions"] = manual_regions + public_regions

    def _expire_visual_watches_locked(self, scene_rev):
        monotonic_now = self.monotonic()
        for watch in list(self.watches.values()):
            if watch["status"] != "active":
                continue
            if watch.get("deadline_monotonic") is not None and monotonic_now >= watch["deadline_monotonic"]:
                watch["status"] = "timeout"
                watch["finished_rev"] = scene_rev
                self.publish({
                    "type": "visual_condition",
                    "world_id": self.world_id,
                    "watch_id": watch["watch_id"],
                    "name": watch["name"],
                    "state": "timeout",
                    "scene_rev": scene_rev,
                    "evidence": {"timeout_s": watch["timeout_s"]},
                })
                self.finished_watches.append(self._watch_public(watch))
                del self.watches[watch["watch_id"]]

    def _evaluate_watches_locked(self, scene):
        self._expire_visual_watches_locked(scene["rev"])
        for watch in list(self.watches.values()):
            if watch["status"] != "active":
                continue
            result = evaluate_condition(watch["expression"], scene)
            was_satisfied = watch["was_satisfied"]
            watch["last_evaluated_rev"] = scene["rev"]
            watch["last_evidence"] = result["evidence"]
            if result["satisfied"] and not was_satisfied:
                watch["fired_count"] += 1
                self.publish({
                    "type": "visual_condition",
                    "world_id": self.world_id,
                    "watch_id": watch["watch_id"],
                    "name": watch["name"],
                    "state": "satisfied",
                    "scene_rev": scene["rev"],
                    "evidence": result["evidence"],
                })
                if watch["once"]:
                    watch["status"] = "satisfied"
                    watch["finished_rev"] = scene["rev"]
                    self.finished_watches.append(self._watch_public(watch))
                    del self.watches[watch["watch_id"]]
                else:
                    watch["status"] = "active"
                    watch["was_satisfied"] = True
            else:
                watch["was_satisfied"] = bool(result["satisfied"])

    def sample_once(self):
        with self._sample_lock:
            try:
                captured = self.capture()
                if isinstance(captured, tuple) and len(captured) == 2:
                    frame, meta = captured
                else:
                    frame, meta = captured, {}
                frame = np.asarray(frame[:, :, :3], dtype=np.uint8)
                if frame.ndim != 3 or frame.shape[2] != 3 or frame.shape[0] < 2 or frame.shape[1] < 2:
                    raise ValueError("capture must return a non-empty RGB frame")
                meta = dict(meta or {})
                captured_ms = float(self.now_ms())
                captured_mono = self.monotonic()
                with self.lock:
                    offset = meta.get("offset") or [0, 0]
                    internal_scene = self.tracker.update(frame, captured_ms=captured_ms, offset=offset)
                    internal_scene["offset"] = [int(offset[0]), int(offset[1])]
                    previous_frame = self.previous_frame
                    self._apply_annotations_locked(internal_scene, frame, previous_frame, captured_mono)
                    scene = {key: copy.deepcopy(value) for key, value in internal_scene.items()
                             if not key.startswith("_")}
                    scene["scene_rev"] = scene["rev"]
                    scene["world_id"] = self.world_id
                    scene["offset"] = [int(offset[0]), int(offset[1])]
                    for key in ("foreground", "target", "target_foreground", "target_topmost_at_center", "paused_reason"):
                        if key in meta:
                            scene[key] = copy.deepcopy(meta[key])
                    scene["annotations"] = [self._annotation_public(annotation) for annotation in self.annotations.values()]
                    max_regions = int(self.config["max_regions"])
                    annotated = [region for region in scene["regions"] if region.get("annotation")]
                    plain = [region for region in scene["regions"] if not region.get("annotation")]
                    scene["regions"] = (annotated + plain)[:max_regions]
                    analysis_frame, _, _ = _resize_for_analysis(frame, int(self.config["analysis_width"]))
                    self.scenes[scene["rev"]] = {
                        "scene": copy.deepcopy(scene),
                        "thumb": analysis_frame.copy(),
                    }
                    while len(self.scenes) > int(self.config["history"]):
                        self.scenes.popitem(last=False)
                    self.current_scene = scene
                    self.current_frame = frame.copy()
                    self.previous_frame = frame.copy()
                    self.current_meta = meta
                    self.successful_samples += 1
                    self.failure_count = 0
                    self.last_error = None
                    self.last_capture_monotonic = captured_mono
                    self._evaluate_watches_locked(scene)
                    self.condition.notify_all()
                    return copy.deepcopy(scene)
            except Exception as error:
                with self.lock:
                    self.failure_count += 1
                    self.last_error = {"type": type(error).__name__, "message": str(error)}
                    if self.failure_count == 1:
                        self.publish({
                            "type": "visual_world_unavailable",
                            "world_id": self.world_id,
                            "error": dict(self.last_error),
                            "scene_rev": self.current_scene["rev"] if self.current_scene else None,
                        })
                    self._expire_visual_watches_locked(
                        self.current_scene["rev"] if self.current_scene else None
                    )
                    self.condition.notify_all()
                raise

    def brief(self, max_regions=None, max_changes=8, include_annotations=True):
        with self.lock:
            if self.current_scene is None:
                raise ValueError("visual world has not captured a scene yet")
            scene = copy.deepcopy(self.current_scene)
            limit = int(max_regions if max_regions is not None else self.config["max_regions"])
            limit = max(1, min(MAX_REGIONS, limit))
            scene["regions"] = scene["regions"][:limit]
            scene["changes"] = scene.get("changes", [])[:max(0, min(32, int(max_changes)))]
            if not include_annotations:
                for region in scene["regions"]:
                    region.pop("annotation", None)
                scene["annotations"] = []
            scene["truncated_regions"] = len(self.current_scene["regions"]) > limit
            return scene

    def inspect(self, region_id=None, bbox=None, max_width=960, quality=72, image_format="JPEG", include_image=True):
        max_width = int(max_width)
        quality = int(quality)
        if max_width < 0 or max_width > 8192:
            raise ValueError("max_width must be between 0 and 8192")
        if quality < 1 or quality > 100:
            raise ValueError("quality must be between 1 and 100")
        image_format = str(image_format).upper()
        if image_format not in ("JPEG", "PNG"):
            raise ValueError("format must be JPEG or PNG")
        with self.lock:
            if self.current_frame is None or self.current_scene is None:
                raise ValueError("visual world has not captured a scene yet")
            offset_x, offset_y = self.current_scene.get("offset", [0, 0])
            if region_id is not None:
                _require_region_id(region_id)
                region = _find_scene_region(self.current_scene, region_id)
                if region is None:
                    raise ValueError("unknown visual region: %s" % region_id)
                local_bbox = list(region["bbox_local"])
            elif bbox is not None:
                if not isinstance(bbox, list) or len(bbox) != 4:
                    raise ValueError("bbox must be [x,y,width,height] in capture-local pixels")
                local_bbox = [int(value) for value in bbox]
                if local_bbox[2] <= 0 or local_bbox[3] <= 0:
                    raise ValueError("bbox width and height must be positive")
            else:
                raise ValueError("inspect requires region_id or bbox")
            frame = self.current_frame
            height, width = frame.shape[:2]
            x, y, box_width, box_height = local_bbox
            x0, y0 = max(0, x), max(0, y)
            x1, y1 = min(width, x + box_width), min(height, y + box_height)
            if x1 <= x0 or y1 <= y0:
                raise ValueError("inspection box lies outside the captured frame")
            crop = frame[y0:y1, x0:x1]
            measured = _measure_local_box(frame, [x0, y0, x1 - x0, y1 - y0], self.previous_frame)
            result = {
                "region_id": region_id,
                "scene_rev": self.current_scene["rev"],
                "bbox": [offset_x + x0, offset_y + y0, x1 - x0, y1 - y0],
                "bbox_local": [x0, y0, x1 - x0, y1 - y0],
                "bbox_norm": measured["bbox_norm"],
                "metrics": measured["signals"],
                "coordinate_space": "screen_px",
                "local_coordinate_space": "capture_px",
                "file_written": False,
            }
            if include_image:
                result.update(_encode_image(crop, max_width=max_width, quality=quality, image_format=image_format))
            else:
                result["image"] = None
            return result

    def diff(self, since_rev, include_images=False, max_changes=8):
        since_rev = int(since_rev)
        if since_rev < 0:
            raise ValueError("since_rev must be non-negative")
        with self.lock:
            if self.current_scene is None or self.current_frame is None:
                raise ValueError("visual world has not captured a scene yet")
            current_rev = int(self.current_scene["rev"])
            if since_rev > current_rev:
                raise ValueError("since_rev cannot be newer than the current scene")
            revisions = sorted(self.scenes)
            if not revisions:
                raise ValueError("visual history is empty")
            minimum = revisions[0]
            baseline_expired = since_rev < minimum
            if since_rev in self.scenes:
                baseline_rev = since_rev
            else:
                later = [rev for rev in revisions if rev >= since_rev]
                baseline_rev = later[0] if later else revisions[-1]
            baseline_thumb = self.scenes[baseline_rev]["thumb"]
            current_thumb, _, _ = _resize_for_analysis(self.current_frame, int(self.config["analysis_width"]))
            baseline_scene = self.scenes[baseline_rev]["scene"]
            baseline_dimensions = [int(baseline_scene["width"]), int(baseline_scene["height"])]
            current_dimensions = [int(self.current_scene["width"]), int(self.current_scene["height"])]
            dimensions_changed = baseline_dimensions != current_dimensions
            if dimensions_changed:
                analysis = {
                    "motion": {
                        "mean_delta": None,
                        "changed_ratio": None,
                        "score": None,
                        "active_ratio": None,
                    },
                    "changes": [],
                }
            else:
                analysis = analyze_frame(
                    current_thumb,
                    previous=baseline_thumb,
                    analysis_width=int(self.config["analysis_width"]),
                )
            scale_x = float(self.current_scene["width"]) / float(current_thumb.shape[1])
            scale_y = float(self.current_scene["height"]) / float(current_thumb.shape[0])
            changes = []
            for change in analysis["changes"]:
                x, y, width, height = change["bbox"]
                copied = copy.deepcopy(change)
                copied["bbox"] = [int(round(x * scale_x)), int(round(y * scale_y)),
                                  int(round(width * scale_x)), int(round(height * scale_y))]
                changes.append(copied)
            changes = changes[:max(0, min(32, int(max_changes)))]
            result = {
                "since_rev": since_rev,
                "current_rev": current_rev,
                "baseline_rev": baseline_rev,
                "baseline_expired": bool(baseline_expired),
                "comparable": not dimensions_changed,
                "dimensions_changed": bool(dimensions_changed),
                "baseline_dimensions": baseline_dimensions,
                "current_dimensions": current_dimensions,
                "motion": analysis["motion"],
                "changes": changes,
                "change_count": len(changes),
                "before_image": None,
                "after_image": None,
                "file_written": False,
            }
            if include_images:
                before = _encode_image(baseline_thumb, max_width=int(self.config["analysis_width"]), quality=58)
                after = _encode_image(current_thumb, max_width=int(self.config["analysis_width"]), quality=58)
                result["before_image"] = before["image"]
                result["after_image"] = after["image"]
                result["memory_image_width"] = before["image_width"]
                result["memory_image_height"] = before["image_height"]
            return result

    def timeline(self, since_rev=0, limit=100):
        since_rev = int(since_rev)
        limit = int(limit)
        if since_rev < 0 or limit < 1 or limit > 2000:
            raise ValueError("timeline requires since_rev >= 0 and limit 1..2000")
        with self.lock:
            if not self.scenes:
                return {"since_rev": since_rev, "frames": [], "frame_count": 0, "truncated": False}
            frames = []
            previous_stable = None
            for revision, entry in self.scenes.items():
                scene = entry["scene"]
                changes = copy.deepcopy(scene.get("changes") or [])
                stable_changed = previous_stable is not None and bool(scene.get("stable")) != previous_stable
                previous_stable = bool(scene.get("stable"))
                if revision <= since_rev:
                    continue
                if not changes and not stable_changed:
                    continue
                frames.append({
                    "rev": int(revision),
                    "captured_ms": scene.get("captured_ms"),
                    "stable": bool(scene.get("stable")),
                    "stable_for_ms": scene.get("stable_for_ms", 0.0),
                    "last_change_rev": scene.get("last_change_rev"),
                    "motion": copy.deepcopy(scene.get("motion") or {}),
                    "changes": changes,
                    "change_count": len(changes),
                    "region_count": len(scene.get("regions") or []),
                    "annotations": copy.deepcopy(scene.get("annotations") or []),
                })
            truncated = len(frames) > limit
            selected = frames[-limit:]
            return {
                "since_rev": since_rev,
                "current_rev": self.current_scene["rev"] if self.current_scene else None,
                "frames": selected,
                "frame_count": len(selected),
                "total_sampled_events": len(frames),
                "truncated": truncated,
                "memory_only": True,
            }

    def keyframe(self, rev=None, max_width=960, quality=65, image_format="JPEG"):
        with self.lock:
            revisions = sorted(self.scenes)
            if not revisions:
                raise ValueError("visual history is empty")
            current = max(revisions)
            requested = current if rev is None else int(rev)
            if requested < 0 or requested > current:
                raise ValueError("keyframe rev must be between 0 and current scene revision")
            baseline_rev = min(revisions, key=lambda item: (abs(item - requested), item))
            expired = requested < revisions[0]
            entry = self.scenes[baseline_rev]
            encoded = _encode_image(
                entry["thumb"], max_width=max_width, quality=quality, image_format=image_format
            )
            return {
                "requested_rev": requested,
                "baseline_rev": baseline_rev,
                "baseline_expired": bool(expired),
                "captured_ms": entry["scene"].get("captured_ms"),
                "stable": entry["scene"].get("stable"),
                "changes": copy.deepcopy(entry["scene"].get("changes") or []),
                "memory_resolution": True,
                **encoded,
            }

    def contact_sheet(self, since_rev=0, max_frames=12, columns=4, cell_width=240, quality=65):
        max_frames = int(max_frames)
        columns = int(columns)
        cell_width = int(cell_width)
        if max_frames < 2 or max_frames > 36:
            raise ValueError("contact_sheet max_frames must be between 2 and 36")
        if columns < 1 or columns > 8:
            raise ValueError("contact_sheet columns must be between 1 and 8")
        if cell_width < 64 or cell_width > 800:
            raise ValueError("contact_sheet cell_width must be between 64 and 800")
        with self.lock:
            revisions = [revision for revision in sorted(self.scenes) if revision > int(since_rev)]
            if not revisions:
                raise ValueError("no stored frames are available after since_rev")
            changed = [
                revision for revision in revisions
                if self.scenes[revision]["scene"].get("changes")
            ]
            if changed:
                all_ordered = sorted(self.scenes)
                selected = set()
                for revision in changed:
                    index = all_ordered.index(revision)
                    if index > 0 and all_ordered[index - 1] > int(since_rev):
                        selected.add(all_ordered[index - 1])
                    selected.add(revision)
                candidates = sorted(selected)
                if len(candidates) < 2:
                    candidates = revisions
            else:
                candidates = revisions
            if len(candidates) > max_frames:
                last = len(candidates) - 1
                indexes = sorted(set(
                    int(round(index * last / float(max_frames - 1)))
                    for index in range(max_frames)
                ))
                candidates = [candidates[index] for index in indexes]
            thumbs = [self.scenes[revision]["thumb"] for revision in candidates]
            height, width = thumbs[0].shape[:2]
            render_width = cell_width
            render_height = max(32, int(round(height * render_width / float(width))))
            label_height = 22
            gap = 6
            rows = int(math.ceil(len(candidates) / float(columns)))
            sheet_width = columns * render_width + (columns + 1) * gap
            sheet_height = rows * (render_height + label_height) + (rows + 1) * gap
            sheet = Image.new("RGB", (sheet_width, sheet_height), (28, 34, 44))
            draw = ImageDraw.Draw(sheet)
            metadata = []
            for index, revision in enumerate(candidates):
                row, column = divmod(index, columns)
                x = gap + column * (render_width + gap)
                y = gap + row * (render_height + label_height + gap)
                thumb = Image.fromarray(thumbs[index], mode="RGB").resize(
                    (render_width, render_height), Image.Resampling.BILINEAR
                )
                sheet.paste(thumb, (x, y + label_height))
                scene = self.scenes[revision]["scene"]
                label = "#%d  rev %d  ch %d  %s" % (
                    index + 1,
                    revision,
                    len(scene.get("changes") or []),
                    "stable" if scene.get("stable") else "moving",
                )
                draw.text((x + 3, y + 3), label, fill=(235, 241, 248))
                metadata.append({
                    "index": index + 1,
                    "rev": revision,
                    "captured_ms": scene.get("captured_ms"),
                    "stable": scene.get("stable"),
                    "change_count": len(scene.get("changes") or []),
                    "changes": copy.deepcopy(scene.get("changes") or []),
                })
            encoded = _encode_image(
                np.asarray(sheet, dtype=np.uint8),
                max_width=sheet_width,
                quality=quality,
                image_format="JPEG",
            )
            return {
                "since_rev": int(since_rev),
                "current_rev": self.current_scene["rev"] if self.current_scene else None,
                "frames": metadata,
                "columns": columns,
                "rows": rows,
                "memory_resolution": True,
                **encoded,
            }

    def focus(self, max_regions=8):
        limit = max(1, min(48, int(max_regions)))
        with self.lock:
            if self.current_scene is None:
                raise ValueError("visual world has not captured a scene yet")
            scene = self.current_scene
            last_change = int(scene.get("last_change_rev", 0) or 0)
            ranked = []
            for region in scene.get("regions") or []:
                signals = region.get("signals") or {}
                reasons = []
                priority = float(region.get("score", 0.0) or 0.0)
                annotation = region.get("annotation") or {}
                if annotation and not annotation.get("stale"):
                    priority += 10.0
                    reasons.append("ai_annotation")
                if int(region.get("last_changed_rev", 0) or 0) >= last_change and last_change > 0:
                    priority += 5.0
                    reasons.append("recent_change")
                motion = float(signals.get("motion", 0.0) or 0.0)
                if motion >= 0.003:
                    priority += min(5.0, motion * 100.0)
                    reasons.append("motion")
                edge_density = float(signals.get("edge_density", 0.0) or 0.0)
                if edge_density >= 0.08:
                    priority += min(3.0, edge_density * 5.0)
                    reasons.append("edge_dense")
                if float(region.get("stable_for_ms", 0.0) or 0.0) >= float(self.config["stable_ms"]):
                    reasons.append("stable")
                ranked.append({
                    "id": region.get("id"),
                    "bbox": copy.deepcopy(region.get("bbox")),
                    "bbox_norm": copy.deepcopy(region.get("bbox_norm")),
                    "signals": copy.deepcopy(signals),
                    "annotation": copy.deepcopy(annotation) if annotation else None,
                    "stable_for_ms": region.get("stable_for_ms", 0.0),
                    "reasons": reasons,
                    "priority_score": round(priority, 4),
                })
            ranked.sort(key=lambda item: (-item["priority_score"], item["id"]))
            return {
                "scene_rev": scene["rev"],
                "stable": scene.get("stable"),
                "stable_for_ms": scene.get("stable_for_ms", 0.0),
                "focus_regions": ranked[:limit],
                "selection_basis": "neutral_measurements_and_ai_annotations_only",
                "memory_only": True,
            }

    def annotate(self, label, region_id=None, bbox=None, note=""):
        if not isinstance(label, str) or not label.strip() or len(label) > MAX_ANNOTATION_LABEL:
            raise ValueError("label must be a non-empty string of at most %d characters" % MAX_ANNOTATION_LABEL)
        if not isinstance(note, str) or len(note) > MAX_ANNOTATION_NOTE:
            raise ValueError("note must be a string of at most %d characters" % MAX_ANNOTATION_NOTE)
        if (region_id is None) == (bbox is None):
            raise ValueError("annotate requires exactly one of region_id or bbox")
        with self.lock:
            if self.current_scene is None or self.current_frame is None:
                raise ValueError("visual world has not captured a scene yet")
            if region_id not in self.annotations and len(self.annotations) >= MAX_ANNOTATIONS:
                raise ValueError("visual annotation limit %d reached" % MAX_ANNOTATIONS)
            existing = self.annotations.get(region_id) if region_id is not None else None
            reusing_manual = bool(existing and existing.get("manual_bbox") and bbox is None)
            if region_id is not None:
                if reusing_manual:
                    manual_bbox = list(existing["manual_bbox"])
                    measured = _measure_local_box(
                        self.current_frame, manual_bbox, self.previous_frame
                    )
                    signature = measured["signature"]
                else:
                    region = _find_scene_region(self.current_scene, region_id)
                    if region is None:
                        raise ValueError("unknown visual region: %s" % region_id)
                    internal = next(
                        (item for item in self.tracker._previous_regions if item["id"] == region_id), None
                    )
                    if internal is None:
                        raise ValueError("region no longer has a trackable visual signature: %s" % region_id)
                    manual_bbox = None
                    signature = list(internal.get("_signature") or [])
            else:
                if not isinstance(bbox, list) or len(bbox) != 4:
                    raise ValueError("bbox must be [x,y,width,height] in capture-local pixels")
                x, y, width, height = [int(value) for value in bbox]
                if width <= 0 or height <= 0:
                    raise ValueError("bbox width and height must be positive")
                region_id = "A%d" % self.next_annotation_id
                manual_bbox = [x, y, width, height]
                measured = _measure_local_box(self.current_frame, manual_bbox, self.previous_frame)
                signature = measured["signature"]
                existing = None
            created_rev = existing.get("created_rev", self.current_scene["rev"]) if existing else self.current_scene["rev"]
            created_ms = existing.get("created_ms", self.current_scene["captured_ms"]) if existing else self.current_scene["captured_ms"]
            annotation = {
                "region_id": region_id,
                "label": label.strip(),
                "note": note,
                "created_rev": created_rev,
                "created_ms": created_ms,
                "revision": int(existing.get("revision", 1)) + 1 if existing else 1,
                "updated_rev": self.current_scene["rev"],
                "updated_ms": self.current_scene["captured_ms"],
                "stale": False,
                "stale_reason": None,
                "stale_rev": None,
                "reference_signature": signature,
                "last_signature": signature,
                "manual_bbox": manual_bbox,
                "stable_since_ms": self.current_scene["captured_ms"],
                "last_changed_rev": self.current_scene["rev"],
            }
            if manual_bbox is not None and not reusing_manual:
                self.next_annotation_id += 1
            self.annotations[region_id] = annotation
            # Refresh the current public scene immediately so callers can
            # inspect or query the new annotation without waiting a frame.
            self._apply_annotations_locked(
                self.current_scene, self.current_frame, self.previous_frame, self.monotonic()
            )
            self.current_scene["annotations"] = [
                self._annotation_public(item) for item in self.annotations.values()
            ]
            return self._annotation_public(annotation)

    def unannotate(self, region_id):
        _require_region_id(region_id)
        with self.lock:
            removed = self.annotations.pop(region_id, None)
            if self.current_scene is not None:
                if removed is not None and removed.get("manual_bbox"):
                    self.current_scene["regions"] = [
                        region for region in self.current_scene.get("regions", [])
                        if region.get("id") != region_id
                    ]
                self.current_scene["annotations"] = [
                    self._annotation_public(annotation) for annotation in self.annotations.values()
                ]
                for region in self.current_scene.get("regions", []):
                    if region.get("id") == region_id:
                        region.pop("annotation", None)
            return {"removed": removed is not None, "region_id": region_id}

    def restore_map_anchors(self, anchors):
        """Re-anchor persisted AI labels without storing or loading any image."""
        if not isinstance(anchors, list):
            raise ValueError("map anchors must be a list")
        with self.lock:
            if self.current_scene is None or self.current_frame is None:
                raise ValueError("visual world has not captured a scene yet")
            frame_height, frame_width = self.current_frame.shape[:2]
            results = []
            restored = 0
            stale_count = 0
            candidate_count = 0
            manual_count = 0
            existing_count = 0
            internal = {item["id"]: item for item in self.tracker._previous_regions}

            def norm_iou(first, second):
                ax, ay, aw, ah = [float(value) for value in first]
                bx, by, bw, bh = [float(value) for value in second]
                left, top = max(ax, bx), max(ay, by)
                right, bottom = min(ax + aw, bx + bw), min(ay + ah, by + bh)
                if right <= left or bottom <= top:
                    return 0.0
                intersection = (right - left) * (bottom - top)
                union = aw * ah + bw * bh - intersection
                return intersection / union if union > 0 else 0.0

            def existing_anchor_match(label, saved_norm):
                for existing_id, existing in self.annotations.items():
                    if str(existing.get("label") or "").strip() != label:
                        continue
                    manual = existing.get("manual_bbox")
                    current_norm = None
                    if isinstance(manual, list) and len(manual) == 4:
                        mx, my, mw, mh = [float(value) for value in manual]
                        current_norm = [
                            mx / float(frame_width),
                            my / float(frame_height),
                            mw / float(frame_width),
                            mh / float(frame_height),
                        ]
                    else:
                        region = next(
                            (
                                item for item in self.current_scene.get("regions") or []
                                if item.get("id") == existing_id
                            ),
                            None,
                        )
                        if region is not None and len(region.get("bbox_norm") or []) == 4:
                            current_norm = region.get("bbox_norm")
                        elif region is not None and len(region.get("bbox") or []) == 4:
                            rx, ry, rw, rh = [float(value) for value in region["bbox"]]
                            current_norm = [
                                rx / float(frame_width),
                                ry / float(frame_height),
                                rw / float(frame_width),
                                rh / float(frame_height),
                            ]
                    if current_norm is None:
                        continue
                    iou = norm_iou(saved_norm, current_norm)
                    if iou >= 0.85:
                        return existing_id, existing, iou
                return None

            for anchor in anchors:
                label = str(anchor.get("label") or "").strip()
                if not label:
                    continue
                saved_signature = list(anchor.get("signature") or [])
                bbox_norm = [float(value) for value in anchor.get("bbox_norm") or []]
                if len(bbox_norm) != 4:
                    continue
                existing_match = existing_anchor_match(label, bbox_norm)
                if existing_match is not None:
                    existing_id, existing, existing_iou = existing_match
                    existing_count += 1
                    results.append({
                        "label": label,
                        "region_id": existing_id,
                        "kind": "existing",
                        "stale": bool(existing.get("stale")),
                        "iou": round(existing_iou, 4),
                    })
                    continue
                best = None
                best_score = -1.0
                for region in self.current_scene.get("regions") or []:
                    if region.get("annotation") or region.get("id") in self.annotations:
                        continue
                    current_norm = region.get("bbox_norm") or []
                    if len(current_norm) != 4:
                        continue
                    iou = norm_iou(bbox_norm, current_norm)
                    if iou <= 0.0:
                        continue
                    region_internal = internal.get(region.get("id")) or {}
                    signature_distance = _signature_distance(
                        saved_signature, region_internal.get("_signature")
                    )
                    if iou >= 0.45 and signature_distance <= 35.0:
                        score = iou * 3.0 + max(0.0, 1.0 - signature_distance / 255.0)
                        if score > best_score:
                            best_score = score
                            best = (region, signature_distance, iou)
                now_rev = self.current_scene["rev"]
                now_ms = self.current_scene["captured_ms"]
                if best is not None:
                    region, signature_distance, iou = best
                    region_id = region["id"]
                    current_signature = list(
                        (internal.get(region_id) or {}).get("_signature") or saved_signature
                    )
                    annotation = {
                        "region_id": region_id,
                        "label": label,
                        "note": str(anchor.get("note") or ""),
                        "created_rev": now_rev,
                        "created_ms": now_ms,
                        "revision": int(anchor.get("annotation_revision", 1) or 1),
                        "updated_rev": now_rev,
                        "updated_ms": now_ms,
                        "stale": False,
                        "stale_reason": None,
                        "stale_rev": None,
                        "reference_signature": saved_signature,
                        "last_signature": current_signature,
                        "manual_bbox": None,
                        "stable_since_ms": now_ms,
                        "last_changed_rev": now_rev,
                    }
                    self.annotations[region_id] = annotation
                    candidate_count += 1
                    restored += 1
                    results.append({
                        "label": label,
                        "region_id": region_id,
                        "kind": "candidate",
                        "stale": False,
                        "iou": round(iou, 4),
                        "signature_distance": round(signature_distance, 3),
                    })
                    continue
                local_bbox = [
                    int(round(bbox_norm[0] * frame_width)),
                    int(round(bbox_norm[1] * frame_height)),
                    max(1, int(round(bbox_norm[2] * frame_width))),
                    max(1, int(round(bbox_norm[3] * frame_height))),
                ]
                measured = _measure_local_box(
                    self.current_frame, local_bbox, self.previous_frame
                )
                signature_distance = _signature_distance(
                    saved_signature, measured.get("signature")
                )
                is_stale = bool(anchor.get("stale")) or signature_distance > 30.0
                region_id = "A%d" % self.next_annotation_id
                self.next_annotation_id += 1
                annotation = {
                    "region_id": region_id,
                    "label": label,
                    "note": str(anchor.get("note") or ""),
                    "created_rev": now_rev,
                    "created_ms": now_ms,
                    "revision": int(anchor.get("annotation_revision", 1) or 1),
                    "updated_rev": now_rev,
                    "updated_ms": now_ms,
                    "stale": is_stale,
                    "stale_reason": "appearance_changed_from_saved_map" if is_stale else None,
                    "stale_rev": now_rev if is_stale else None,
                    "reference_signature": saved_signature,
                    "last_signature": measured.get("signature") or saved_signature,
                    "manual_bbox": local_bbox,
                    "stable_since_ms": now_ms,
                    "last_changed_rev": now_rev,
                }
                self.annotations[region_id] = annotation
                manual_count += 1
                restored += 1
                if is_stale:
                    stale_count += 1
                results.append({
                    "label": label,
                    "region_id": region_id,
                    "kind": "manual",
                    "stale": is_stale,
                    "signature_distance": round(signature_distance, 3),
                })
            self._apply_annotations_locked(
                self.current_scene, self.current_frame, self.previous_frame, self.monotonic()
            )
            self.current_scene["annotations"] = [
                self._annotation_public(item) for item in self.annotations.values()
            ]
            return {
                "scene_rev": self.current_scene["rev"],
                "restored": restored,
                "candidate_anchors": candidate_count,
                "manual_anchors": manual_count,
                "already_present": existing_count,
                "stale": stale_count,
                "anchors": results,
                "memory_only": True,
            }

    def _watch_public(self, watch):
        return {key: copy.deepcopy(value) for key, value in watch.items()
                if not key.startswith("_") and key not in ("expression",)}

    def watch_when(self, expression, name=None, once=True, timeout_s=None, fire_if_satisfied=True):
        validate_condition(expression)
        if name is not None and (not isinstance(name, str) or len(name) > 128):
            raise ValueError("watch name must be a string of at most 128 characters")
        if not isinstance(once, bool) or not isinstance(fire_if_satisfied, bool):
            raise ValueError("once and fire_if_satisfied must be boolean")
        if timeout_s is not None:
            _require_number(timeout_s, "timeout_s", 0.001, 86400.0)
        with self.condition:
            active = [watch for watch in self.watches.values() if watch["status"] == "active"]
            if len(active) >= int(self.config["max_watchers"]):
                raise ValueError("visual watcher limit %d reached" % self.config["max_watchers"])
            watch_id = "vw-%d" % self.next_watch_id
            self.next_watch_id += 1
            now = self.monotonic()
            watch = {
                "watch_id": watch_id,
                "name": name or "",
                "expression": copy.deepcopy(expression),
                "status": "active",
                "once": once,
                "timeout_s": None if timeout_s is None else float(timeout_s),
                "created_monotonic": now,
                "deadline_monotonic": None if timeout_s is None else now + float(timeout_s),
                "created_rev": self.current_scene["rev"] if self.current_scene else None,
                "last_evaluated_rev": None,
                "finished_rev": None,
                "was_satisfied": False,
                "last_evidence": None,
                "fired_count": 0,
            }
            self.watches[watch_id] = watch
            if self.current_scene is not None:
                result = evaluate_condition(expression, self.current_scene)
                watch["last_evaluated_rev"] = self.current_scene["rev"]
                watch["last_evidence"] = result["evidence"]
                if result["satisfied"] and fire_if_satisfied:
                    watch["fired_count"] += 1
                    self.publish({
                        "type": "visual_condition",
                        "world_id": self.world_id,
                        "watch_id": watch_id,
                        "name": watch["name"],
                        "state": "satisfied",
                        "scene_rev": self.current_scene["rev"],
                        "evidence": result["evidence"],
                    })
                    if once:
                        watch["status"] = "satisfied"
                        watch["finished_rev"] = self.current_scene["rev"]
                        self.finished_watches.append(self._watch_public(watch))
                        del self.watches[watch_id]
                    else:
                        watch["status"] = "active"
                        watch["was_satisfied"] = True
                else:
                    watch["was_satisfied"] = bool(result["satisfied"])
            return self._watch_public(watch)

    def watch_status(self, watch_id=None):
        with self.lock:
            if watch_id is not None:
                watch = self.watches.get(watch_id)
                if watch is None:
                    watch = next((item for item in self.finished_watches if item["watch_id"] == watch_id), None)
                if watch is None:
                    raise ValueError("unknown visual watch: %s" % watch_id)
                return self._watch_public(watch)
            return {
                "active": [self._watch_public(watch) for watch in self.watches.values()],
                "finished": [copy.deepcopy(item) for item in self.finished_watches],
            }

    def watch_stop(self, watch_id):
        with self.condition:
            watch = self.watches.get(watch_id)
            if watch is None:
                finished = next((item for item in self.finished_watches if item["watch_id"] == watch_id), None)
                if finished is None:
                    raise ValueError("unknown visual watch: %s" % watch_id)
                return self._watch_public(finished)
            watch["status"] = "stopped"
            watch["finished_rev"] = self.current_scene["rev"] if self.current_scene else None
            self.finished_watches.append(self._watch_public(watch))
            del self.watches[watch_id]
            self.condition.notify_all()
            return self._watch_public(watch)

    def wait_condition(self, expression, timeout_s=10.0):
        validate_condition(expression)
        _require_number(timeout_s, "timeout_s", 0.0, 86400.0)
        deadline = self.monotonic() + float(timeout_s)
        with self.condition:
            while True:
                if self.current_scene is not None:
                    result = evaluate_condition(expression, self.current_scene)
                    if result["satisfied"]:
                        return {
                            "satisfied": True,
                            "timed_out": False,
                            "scene_rev": self.current_scene["rev"],
                            "evidence": result["evidence"],
                        }
                remaining = deadline - self.monotonic()
                if remaining <= 0:
                    return {"satisfied": False, "timed_out": True,
                            "scene_rev": self.current_scene["rev"] if self.current_scene else None,
                            "evidence": None}
                if not self.running and self.thread is None and self.successful_samples == 0:
                    self.condition.wait(max(0.001, min(0.05, remaining)))
                else:
                    self.condition.wait(max(0.001, min(0.25, remaining)))

    def clear(self, restart=True):
        if not restart:
            self.stop()
            with self.lock:
                self._reset_state_locked()
                self.running = False
                self.thread = None
                return self.status()
        with self.lock:
            keep_running = self.running
            if keep_running:
                # The capture thread keeps running; resetting state is enough.
                self._reset_state_locked()
                self.running = keep_running
                return self.status()
            self._reset_state_locked()
            return self.status()

    def status(self):
        with self.lock:
            active = sum(1 for watch in self.watches.values() if watch["status"] == "active")
            return {
                "world_id": self.world_id,
                "configured": True,
                "running": bool(self.running and (self.thread is None or self.thread.is_alive())),
                "scene_rev": self.current_scene["rev"] if self.current_scene else None,
                "captured_ms": self.current_scene["captured_ms"] if self.current_scene else None,
                "successful_samples": self.successful_samples,
                "failure_count": self.failure_count,
                "last_error": copy.deepcopy(self.last_error),
                "history_scenes": len(self.scenes),
                "annotations": len(self.annotations),
                "active_watchers": active,
                "max_watchers": int(self.config["max_watchers"]),
                "idle_streak": self.idle_streak,
                "last_delay_s": round(float(self.last_delay_s), 3),
                "yield_count": self.yield_count,
                "interactive_yield_enabled": self.should_yield is not None,
                "config": dict(self.config),
                "started_ms": self.started_ms,
                "stopped_ms": self.stopped_ms,
                "memory_only": True,
            }


__all__ = [
    "VisualSceneTracker",
    "VisualWorld",
    "analyze_frame",
    "evaluate_condition",
    "validate_condition",
]
