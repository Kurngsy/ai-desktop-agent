"""Deterministic, memory-only visual perception for text-led agents.

This module deliberately measures pixels instead of interpreting them. It does
not use a vision-language model, OCR, object detection or any network service.
"""

import collections
import copy
import math
import threading
import time

import numpy as np
from PIL import Image


DEFAULT_ANALYSIS_WIDTH = 480
DEFAULT_STABLE_MS = 250.0
EDGE_THRESHOLD = 24.0
CHANGE_THRESHOLD = 18.0
MAX_PROPOSALS = 16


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
        active_blocks = motion_map >= 0.015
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
        (motion_map >= 0.01)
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
    return motion_map >= 0.015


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
            "changes": [dict(change) for change in analysis["changes"]],
            "regions": [self._public_region(region) for region in regions],
            "_regions_internal": regions,
        }
        return scene

    @staticmethod
    def _public_region(region):
        return {key: copy.deepcopy(value) for key, value in region.items() if not key.startswith("_") and key != "stable_since_ms"}


__all__ = [
    "VisualSceneTracker",
    "analyze_frame",
]
