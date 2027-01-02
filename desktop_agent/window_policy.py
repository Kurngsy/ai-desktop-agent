"""Deterministic window geometry and workspace policy helpers."""


MIN_HIDDEN_LEFT_COVERAGE = 0.80
DESKTOP_SHELL_CLASSES = frozenset((
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
))


def _is_desktop_shell_window(info):
    if not isinstance(info, dict):
        return False
    class_name = str(info.get("class_name") or "").strip().casefold()
    title = str(info.get("title") or "").strip().casefold()
    return class_name in DESKTOP_SHELL_CLASSES or title == "program manager"


def rect_is_valid(rect):
    if not rect or len(rect) != 4:
        return False
    left, top, right, bottom = [int(v) for v in rect]
    return right > left and bottom > top


def rect_area(rect):
    if not rect_is_valid(rect):
        return 0
    return max(0, int(rect[2]) - int(rect[0])) * max(
        0, int(rect[3]) - int(rect[1])
    )


def rect_intersection(first, second):
    if not rect_is_valid(first) or not rect_is_valid(second):
        return [0, 0, 0, 0]
    left = max(int(first[0]), int(second[0]))
    top = max(int(first[1]), int(second[1]))
    right = min(int(first[2]), int(second[2]))
    bottom = min(int(first[3]), int(second[3]))
    if right <= left or bottom <= top:
        return [0, 0, 0, 0]
    return [left, top, right, bottom]


def rect_visible_ratio(rect, work_area):
    area = rect_area(rect)
    if not area:
        return 0.0
    return float(rect_area(rect_intersection(rect, work_area))) / float(area)


def layout_rect(work_area, layout, gap=0):
    if not rect_is_valid(work_area):
        raise ValueError("work area must be a non-empty rectangle")
    left, top, right, bottom = [int(v) for v in work_area]
    gap = max(0, int(gap))
    width = max(1, right - left - gap * 2)
    height = max(1, bottom - top - gap * 2)
    half = width // 2
    if layout == "left_half":
        x, y, w, h = left + gap, top + gap, half, height
    elif layout == "right_half":
        x, y, w, h = left + gap + width - half, top + gap, half, height
    elif layout == "full":
        x, y, w, h = left + gap, top + gap, width, height
    else:
        raise ValueError("unknown window layout: %s" % layout)
    return [x, y, x + w, y + h]


def rect_fits_layout(rect, work_area, layout, tolerance=3):
    if not rect_is_valid(rect) or not rect_is_valid(work_area):
        return False
    left, top, right, bottom = [int(v) for v in rect]
    wa_left, wa_top, wa_right, wa_bottom = [int(v) for v in work_area]
    tolerance = int(tolerance)
    if (
        left < wa_left - tolerance
        or top < wa_top - tolerance
        or right > wa_right + tolerance
        or bottom > wa_bottom + tolerance
    ):
        return False
    if layout == "right_half":
        return abs(right - wa_right) <= tolerance
    if layout == "left_half":
        return abs(left - wa_left) <= tolerance
    if layout == "full":
        return (
            abs(left - wa_left) <= tolerance
            and abs(top - wa_top) <= tolerance
            and abs(right - wa_right) <= tolerance
            and abs(bottom - wa_bottom) <= tolerance
        )
    return False


def rect_is_fullscreen(rect, work_area):
    if not rect_is_valid(rect) or not rect_is_valid(work_area):
        return False
    width = int(rect[2]) - int(rect[0])
    height = int(rect[3]) - int(rect[1])
    work_width = max(1, int(work_area[2]) - int(work_area[0]))
    work_height = max(1, int(work_area[3]) - int(work_area[1]))
    return (
        width >= work_width * 0.90
        and height >= work_height * 0.90
        and int(rect[0]) <= int(work_area[0]) + 16
        and int(rect[1]) <= int(work_area[1]) + 16
        and int(rect[2]) >= int(work_area[2]) - 16
        and int(rect[3]) >= int(work_area[3]) - 16
    )


def window_layout_state(rect, work_area):
    visible_ratio = round(rect_visible_ratio(rect, work_area), 4)
    if not rect_is_valid(rect):
        kind = "invalid"
    elif rect_is_fullscreen(rect, work_area):
        kind = "fullscreen"
    elif rect_fits_layout(rect, work_area, "right_half"):
        kind = "right_half"
    elif rect_fits_layout(rect, work_area, "left_half"):
        kind = "left_half"
    else:
        kind = "invalid"
    return {
        "kind": kind,
        "valid": kind != "invalid",
        "needs_repair": kind == "invalid",
        "visible_ratio": visible_ratio,
        "rect": list(rect) if rect and len(rect) == 4 else None,
    }


def foreground_occupancy(foreground_rect, work_area, layout, threshold=0.25):
    target_rect = layout_rect(work_area, layout)
    target_area = float(rect_area(target_rect))
    overlap = float(rect_area(rect_intersection(foreground_rect, target_rect)))
    ratio = overlap / target_area if target_area else 0.0
    return {
        "layout": layout,
        "occupied": bool(ratio >= float(threshold)),
        "overlap_ratio": round(ratio, 4),
        "candidate_rect": target_rect,
    }


def two_window_partition_metrics(
    first,
    second,
    work_area,
    coverage_threshold=0.999,
    overlap_tolerance_px=1,
):
    """Validate that two rectangles form a full, non-overlapping workspace split."""
    work_valid = rect_is_valid(work_area)
    first_valid = rect_is_valid(first)
    second_valid = rect_is_valid(second)
    work_rect = [int(v) for v in work_area] if work_valid else [0, 0, 0, 0]
    first_rect = [int(v) for v in first] if first_valid else [0, 0, 0, 0]
    second_rect = [int(v) for v in second] if second_valid else [0, 0, 0, 0]
    work_size = float(rect_area(work_rect))
    first_clip = rect_intersection(first_rect, work_rect)
    second_clip = rect_intersection(second_rect, work_rect)
    overlap = rect_intersection(first_clip, second_clip)
    overlap_area = rect_area(overlap)
    union_area = max(
        0,
        rect_area(first_clip) + rect_area(second_clip) - overlap_area,
    )
    coverage_ratio = union_area / work_size if work_size else 0.0
    uncovered_area = max(0, int(round(work_size - union_area)))
    if first_valid and second_valid:
        horizontal_overlap = max(
            0,
            min(first_rect[2], second_rect[2])
            - max(first_rect[0], second_rect[0]),
        )
        vertical_overlap = max(
            0,
            min(first_rect[3], second_rect[3])
            - max(first_rect[1], second_rect[1]),
        )
        if first_rect[2] <= second_rect[0]:
            horizontal_gap = second_rect[0] - first_rect[2]
        elif second_rect[2] <= first_rect[0]:
            horizontal_gap = first_rect[0] - second_rect[2]
        else:
            horizontal_gap = 0
    else:
        horizontal_overlap = 0
        vertical_overlap = 0
        horizontal_gap = None
    height_for_tolerance = max(
        1,
        min(
            int(first_rect[3]) - int(first_rect[1]) if first_valid else 0,
            int(second_rect[3]) - int(second_rect[1]) if second_valid else 0,
            int(work_rect[3]) - int(work_rect[1]) if work_valid else 0,
        ),
    )
    allowed_overlap_area = int(overlap_tolerance_px) * height_for_tolerance
    no_overlap = bool(overlap_area <= allowed_overlap_area)
    covered = bool(coverage_ratio >= float(coverage_threshold))
    return {
        "ok": bool(work_valid and first_valid and second_valid and no_overlap and covered),
        "no_overlap": no_overlap,
        "covered": covered,
        "coverage_ratio": round(coverage_ratio, 6),
        "coverage_percent": round(coverage_ratio * 100.0, 3),
        "coverage_threshold": float(coverage_threshold),
        "uncovered_area_px": int(uncovered_area),
        "overlap_area_px": int(overlap_area),
        "allowed_overlap_area_px": int(allowed_overlap_area),
        "horizontal_overlap_px": int(horizontal_overlap),
        "vertical_overlap_px": int(vertical_overlap),
        "horizontal_gap_px": horizontal_gap,
        "work_area": work_rect,
        "first": first_rect,
        "second": second_rect,
    }


def choose_unoccupied_layout(preferred, occupancy_by_layout):
    preferred = str(preferred or "right_half")
    fallback = "left_half" if preferred == "right_half" else "right_half"
    if preferred not in ("left_half", "right_half"):
        raise ValueError("preferred layout must be left_half or right_half")
    if not (occupancy_by_layout.get(preferred) or {}).get("occupied"):
        return preferred, "preferred"
    if not (occupancy_by_layout.get(fallback) or {}).get("occupied"):
        return fallback, "preferred_occupied"
    return None, "both_halves_occupied"


def safe_caption_focus_points(rect):
    """Return likely non-client caption points, ordered from safest to fallback."""
    if not rect_is_valid(rect):
        return []
    left, top, right, bottom = [int(v) for v in rect]
    width = right - left
    height = bottom - top
    center_x = left + width // 2
    candidates = [
        [center_x, top + min(18, max(8, height // 12))],
        [left + width // 3, top + min(18, max(8, height // 12))],
        [left + width * 2 // 3, top + min(18, max(8, height // 12))],
        [center_x, top + min(34, max(14, height // 6))],
    ]
    unique = []
    for point in candidates:
        if point not in unique and left <= point[0] < right and top <= point[1] < bottom:
            unique.append(point)
    return unique


def _select_anchored_workspace_window(
    windows,
    work_area,
    side,
    agent_hwnd=None,
    edge_tolerance=40,
    min_agent_width=200,
    min_height_ratio=0.80,
):
    """Pick the topmost edge-anchored app whose opposite half fits the agent."""
    if side not in ("left", "right"):
        raise ValueError("side must be left or right")
    if not rect_is_valid(work_area):
        return None
    wa_left, wa_top, wa_right, wa_bottom = [int(v) for v in work_area]
    work_width = max(1, wa_right - wa_left)
    work_height = max(1, wa_bottom - wa_top)
    tolerance = max(1, int(edge_tolerance))
    excluded = int(agent_hwnd) if agent_hwnd is not None else None
    for index, info in enumerate(windows or []):
        try:
            hwnd = int(info.get("hwnd", 0) or 0)
            rect = [int(v) for v in (info.get("rect") or [])]
        except (TypeError, ValueError):
            continue
        if not hwnd or hwnd == excluded or not rect_is_valid(rect):
            continue
        left, top, right, bottom = rect
        if top > wa_top + tolerance or bottom < wa_bottom - tolerance:
            continue
        if side == "right":
            if abs(right - wa_right) > tolerance:
                continue
            complement_width = left - wa_left
            complement_rect = [wa_left, wa_top, left, wa_bottom]
            anchor_delta = right - wa_right
        else:
            if abs(left - wa_left) > tolerance:
                continue
            complement_width = wa_right - right
            complement_rect = [right, wa_top, wa_right, wa_bottom]
            anchor_delta = left - wa_left
        if complement_width < int(min_agent_width):
            continue
        height_ratio = float(bottom - top) / float(work_height)
        if height_ratio < float(min_height_ratio):
            continue
        width_ratio = float(right - left) / float(work_width)
        anchor_key = (
            "right_anchor_delta_px"
            if side == "right"
            else "left_anchor_delta_px"
        )
        return {
            "window": dict(info),
            "z_index": index,
            "target_rect": rect,
            "target_layout": side + "_half",
            "agent_layout": ("left_half" if side == "right" else "right_half"),
            "agent_complement_rect": complement_rect,
            "agent_width_px": int(complement_width),
            "target_width_px": int(right - left),
            "target_width_ratio": round(width_ratio, 4),
            "height_ratio": round(height_ratio, 4),
            **{anchor_key: int(anchor_delta)},
            "reason": "topmost_%s_anchored_window" % side,
        }
    return None


def select_right_workspace_window(
    windows,
    work_area,
    agent_hwnd=None,
    edge_tolerance=40,
    min_agent_width=200,
    min_height_ratio=0.80,
):
    """Pick the topmost right-anchored app whose left complement fits the agent."""
    return _select_anchored_workspace_window(
        windows,
        work_area,
        "right",
        agent_hwnd=agent_hwnd,
        edge_tolerance=edge_tolerance,
        min_agent_width=min_agent_width,
        min_height_ratio=min_height_ratio,
    )


def select_left_workspace_window(
    windows,
    work_area,
    agent_hwnd=None,
    edge_tolerance=40,
    min_agent_width=200,
    min_height_ratio=0.80,
):
    """Pick the topmost left-anchored app whose right complement fits the agent."""
    return _select_anchored_workspace_window(
        windows,
        work_area,
        "left",
        agent_hwnd=agent_hwnd,
        edge_tolerance=edge_tolerance,
        min_agent_width=min_agent_width,
        min_height_ratio=min_height_ratio,
    )


def select_follow_workspace_mode(
    windows,
    work_area,
    foreground_hwnd,
    agent_hwnd=None,
    edge_tolerance=40,
    min_agent_width=200,
    keep_fullscreen=False,
    fullscreen_hwnd=None,
):
    """Choose fullscreen overlay or right-half complement for the follower."""
    foreground_hwnd = int(foreground_hwnd or 0)
    excluded = int(agent_hwnd) if agent_hwnd is not None else None
    follow_windows = [
        info for info in (windows or [])
        if not _is_desktop_shell_window(info)
    ]
    def fullscreen_info_for(hwnd):
        for info in follow_windows:
            try:
                candidate_hwnd = int(info.get("hwnd", 0) or 0)
                rect = [int(v) for v in (info.get("rect") or [])]
            except (TypeError, ValueError):
                continue
            if candidate_hwnd != int(hwnd or 0):
                continue
            if candidate_hwnd != excluded and rect_is_fullscreen(rect, work_area):
                return {
                    "mode": "fullscreen",
                    "window": dict(info),
                    "target_rect": rect,
                    "reason": "foreground_window_is_fullscreen",
                }
            return None
        return None

    if foreground_hwnd and foreground_hwnd != excluded:
        for info in follow_windows:
            try:
                hwnd = int(info.get("hwnd", 0) or 0)
                rect = [int(v) for v in (info.get("rect") or [])]
            except (TypeError, ValueError):
                continue
            if hwnd != foreground_hwnd:
                continue
            if rect_is_fullscreen(rect, work_area):
                return {
                    "mode": "fullscreen",
                    "window": dict(info),
                    "target_rect": rect,
                    "reason": "foreground_window_is_fullscreen",
                }
            break
    if keep_fullscreen and fullscreen_hwnd is not None:
        retained = fullscreen_info_for(fullscreen_hwnd)
        if retained is not None:
            retained["reason"] = "retained_fullscreen_target"
            return retained
    right_selected = select_right_workspace_window(
        follow_windows,
        work_area,
        agent_hwnd=agent_hwnd,
        edge_tolerance=edge_tolerance,
        min_agent_width=min_agent_width,
    )
    agent_index = None
    agent_rect = None
    if excluded is not None:
        for index, info in enumerate(follow_windows):
            try:
                if int(info.get("hwnd", 0) or 0) == excluded:
                    agent_index = index
                    agent_rect = [int(v) for v in (info.get("rect") or [])]
                    break
            except (TypeError, ValueError):
                continue
    # A left-anchored window above the agent always blocks the left half.
    above_agent = (
        list(follow_windows)
        if agent_index is None
        else list(follow_windows)[:agent_index]
    )
    left_selected = select_left_workspace_window(
        above_agent,
        work_area,
        agent_hwnd=agent_hwnd,
        edge_tolerance=edge_tolerance,
        min_agent_width=min_agent_width,
    )
    # A left window underneath the agent stops blocking only when the agent
    # itself already covers the complement needed by the right-side target.
    if left_selected is None and agent_index is not None:
        ignore_hidden_left = False
        if right_selected is not None and agent_rect and rect_is_valid(agent_rect):
            planned = [int(v) for v in right_selected["agent_complement_rect"]]
            coverage = float(
                rect_area(rect_intersection(agent_rect, planned))
            ) / float(max(1, rect_area(planned)))
            ignore_hidden_left = coverage >= MIN_HIDDEN_LEFT_COVERAGE
        if not ignore_hidden_left:
            left_selected = select_left_workspace_window(
                follow_windows,
                work_area,
                agent_hwnd=agent_hwnd,
                edge_tolerance=edge_tolerance,
                min_agent_width=min_agent_width,
            )
    if right_selected is not None and left_selected is not None:
        occupied = [right_selected["window"], left_selected["window"]]
        active = next(
            (
                item
                for item in occupied
                if int(item.get("hwnd", 0) or 0) == foreground_hwnd
            ),
            right_selected["window"],
        )
        return {
            "mode": "yield",
            "window": dict(active),
            "target_rect": list(active.get("rect") or []),
            "reason": "both_halves_occupied",
            "occupied_windows": [
                {
                    "hwnd": int(item.get("hwnd", 0) or 0),
                    "title": item.get("title"),
                    "rect": list(item.get("rect") or []),
                }
                for item in occupied
            ],
        }
    selected = right_selected if right_selected is not None else left_selected
    if selected is None:
        return None
    selected = dict(selected)
    selected["mode"] = "split"
    return selected
