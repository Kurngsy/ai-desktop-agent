"""Frame fingerprints, comparison metrics and loading readiness analysis."""

import math

import numpy as np
from PIL import Image, ImageFilter


MAX_FINGERPRINT_CELLS = 4096


def parse_region(value, default=None):
    if value is None:
        return default
    if isinstance(value, str):
        parts = [int(part.strip()) for part in value.split(",")]
    else:
        parts = [int(item) for item in value]
    if len(parts) != 4:
        raise ValueError("region must be [x, y, width, height]")
    return parts


def parse_grid(value):
    if isinstance(value, str):
        parts = [int(part.strip()) for part in value.split(",")]
    else:
        parts = [int(item) for item in value]
    if len(parts) != 2 or parts[0] < 2 or parts[1] < 2:
        raise ValueError("grid must contain two integers >= 2")
    if parts[0] * parts[1] > MAX_FINGERPRINT_CELLS:
        raise ValueError(
            "grid product must be at most %d cells" % MAX_FINGERPRINT_CELLS
        )
    return parts


def fingerprint_array(frame, region, grid):
    x, y, width, height = region
    sh, sw = frame.shape[:2]
    if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > sw or y + height > sh:
        raise ValueError("region lies outside %dx%d desktop frame" % (sw, sh))
    roi = np.ascontiguousarray(frame[y:y + height, x:x + width], dtype=np.uint8)
    return fingerprint_array_from_roi(roi, grid)


def fingerprint_array_from_roi(roi, grid):
    contiguous = roi if roi.flags.c_contiguous else np.ascontiguousarray(roi, dtype=np.uint8)
    image = Image.fromarray(contiguous, mode="RGB")
    gray = image.convert("L").resize(tuple(grid), Image.Resampling.BILINEAR)
    gray = gray.filter(ImageFilter.GaussianBlur(radius=0.7))
    return np.asarray(gray, dtype=np.uint8).reshape(-1).copy()


def fingerprint_region(frame, region, grid):
    return fingerprint_array(frame, region, grid).tolist()


def _readiness_sample(frame):
    array = np.asarray(frame)
    if array.ndim != 3 or array.shape[2] != 3:
        raise ValueError("frame readiness requires an RGB image")
    image = Image.fromarray(array.astype(np.uint8, copy=False), mode="RGB")
    width, height = image.size
    sample_width = 160
    sample_height = max(16, int(round(height * sample_width / max(1, width))))
    return np.asarray(
        image.resize((sample_width, sample_height), Image.Resampling.BILINEAR),
        dtype=np.float32,
    )


def _readiness_transition_delta(reference, current):
    """Measure material frame change against the previous observation."""
    first = np.asarray(reference, dtype=np.float32)
    second = np.asarray(current, dtype=np.float32)
    if first.shape != second.shape:
        return {
            "mae": None,
            "changed_ratio": 1.0,
            "material": True,
            "reason": "shape_changed",
        }
    delta = np.abs(first - second)
    mae = float(delta.mean())
    changed_ratio = float((delta.mean(axis=2) >= 12.0).mean())
    return {
        "mae": round(mae, 4),
        "changed_ratio": round(changed_ratio, 6),
        "material": bool(changed_ratio >= 0.004 or mae >= 2.0),
        "reason": "pixel_difference",
    }


def _largest_flat_component_ratio(mask):
    rows, cols = mask.shape
    seen = np.zeros(mask.shape, dtype=bool)
    largest = 0
    for y, x in zip(*np.where(mask)):
        if seen[y, x]:
            continue
        stack = [(int(y), int(x))]
        seen[y, x] = True
        size = 0
        while stack:
            cy, cx = stack.pop()
            size += 1
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = cy + dy, cx + dx
                if 0 <= ny < rows and 0 <= nx < cols and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        largest = max(largest, size)
    return float(largest) / float(max(1, mask.size))


def _analyze_readiness_sample(small):
    sample_height, sample_width = small.shape[:2]
    rgb_mean = small.mean(axis=(0, 1))
    rgb_std = small.std(axis=(0, 1))
    gray = (
        small[:, :, 0] * 0.299
        + small[:, :, 1] * 0.587
        + small[:, :, 2] * 0.114
    )
    dx = np.abs(gray[:, 1:] - gray[:, :-1])
    dy = np.abs(gray[1:, :] - gray[:-1, :])
    grad = np.zeros_like(gray)
    grad[:, 1:] += dx * 0.5
    grad[1:, :] += dy * 0.5
    edge_density = float((grad >= 12.0).mean())
    uniform_ratio = float((grad < 2.0).mean())
    mean = float(gray.mean())
    std = float(gray.std())
    p05, p50, p95, p99 = [float(v) for v in np.percentile(gray, [5, 50, 95, 99])]
    # Large, near-black rectangular regions are the common shape of an empty
    # video player or freshly navigated content pane. Normal dark UI chrome is
    # split into smaller cells by text and cards, so connected-component size
    # separates the two without depending on any application identity.
    block_size = 8
    grid_height = (gray.shape[0] // block_size) * block_size
    grid_width = (gray.shape[1] // block_size) * block_size
    if grid_height >= block_size and grid_width >= block_size:
        blocks = gray[:grid_height, :grid_width].reshape(
            grid_height // block_size, block_size, grid_width // block_size, block_size
        )
        block_means = blocks.mean(axis=(1, 3))
        block_stds = blocks.std(axis=(1, 3))
        flat_black = (block_means <= 20.0) & (block_stds <= 3.5)
        large_black_region_ratio = _largest_flat_component_ratio(flat_black)
    else:
        large_black_region_ratio = 0.0
    reasons = []
    if mean < 6.0 and p99 < 24.0:
        reasons.append("nearly_black")
    if std < 3.0:
        reasons.append("flat_image")
    if mean <= 38.0 and uniform_ratio >= 0.92 and edge_density <= 0.014:
        reasons.append("dark_loading_like")
    if uniform_ratio >= 0.965 and edge_density <= 0.010:
        reasons.append("mostly_uniform_spinner_or_blank")
    if mean >= 125.0 and uniform_ratio >= 0.86 and edge_density <= 0.012:
        reasons.append("skeleton_or_light_placeholder")
    if large_black_region_ratio >= 0.20:
        reasons.append("large_black_content_region")
    loading_candidate = bool(reasons)
    return {
        "loading_candidate": loading_candidate,
        "reasons": reasons,
        "mean": round(mean, 3),
        "std": round(std, 3),
        "percentiles": {"p05": round(p05, 3), "p50": round(p50, 3), "p95": round(p95, 3), "p99": round(p99, 3)},
        "edge_density": round(edge_density, 5),
        "uniform_ratio": round(uniform_ratio, 5),
        "large_black_region_ratio": round(large_black_region_ratio, 5),
        "rgb_mean": [round(float(v), 3) for v in rgb_mean],
        "rgb_std": [round(float(v), 3) for v in rgb_std],
        "sample_size": [sample_width, sample_height],
    }


def analyze_frame_readiness(frame):
    """Classify likely loading/blank/skeleton frames from pixels without OCR."""
    return _analyze_readiness_sample(_readiness_sample(frame))


class FingerprintComparator:
    """Precompute reference statistics for low-overhead watcher verification."""

    def __init__(self, reference):
        self.reference = np.asarray(reference, dtype=np.float64).reshape(-1)
        if self.reference.size == 0:
            raise ValueError("fingerprint reference is empty")
        self.mean = float(self.reference.mean())
        self.centered = self.reference - self.mean
        self.variance = float(np.dot(self.centered, self.centered))

    def compare(self, current):
        values = np.asarray(current, dtype=np.float64).reshape(-1)
        if values.size != self.reference.size:
            raise ValueError("fingerprint shape mismatch")
        mean_b = float(values.mean())
        centered_b = values - mean_b
        variance_b = float(np.dot(centered_b, centered_b))
        if self.variance == 0.0 or variance_b == 0.0:
            corr = 1.0 if self.variance == 0.0 and variance_b == 0.0 and self.mean == mean_b else 0.0
        else:
            corr = float(np.dot(self.centered, centered_b) / math.sqrt(self.variance * variance_b))
        mae = float(np.abs(self.reference - values).mean())
        return {
            "mae": round(mae, 3),
            "correlation": round(corr, 5),
            "similarity": round(1.0 - mae / 255.0, 5),
        }


def fingerprint_stats(reference, current):
    return FingerprintComparator(reference).compare(current)
