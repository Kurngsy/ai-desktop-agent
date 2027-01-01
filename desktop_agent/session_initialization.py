"""Session-scoped window initialization helpers and blocker restoration."""

import json
import os
from pathlib import Path
import threading
import time


SYSTEM_WINDOW_CLASSES = frozenset((
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "windows.ui.core.corewindow",
    "foregroundstaging",
    "multitaskingviewframe",
    "nvidia geforce overlay",
    "cef-osc-widget",
))


def _valid_rect(rect):
    return isinstance(rect, (list, tuple)) and len(rect) == 4


def _rect_area(rect):
    if not _valid_rect(rect):
        return 0
    return max(0, int(rect[2]) - int(rect[0])) * max(
        0, int(rect[3]) - int(rect[1])
    )


def rect_intersection_area(first, second):
    if not _valid_rect(first) or not _valid_rect(second):
        return 0
    left = max(int(first[0]), int(second[0]))
    top = max(int(first[1]), int(second[1]))
    right = min(int(first[2]), int(second[2]))
    bottom = min(int(first[3]), int(second[3]))
    return max(0, right - left) * max(0, bottom - top)


def _contains(rect, point):
    if not _valid_rect(rect):
        return False
    return (
        int(rect[0]) <= point[0] < int(rect[2])
        and int(rect[1]) <= point[1] < int(rect[3])
    )


def select_session_blockers(
    windows,
    target,
    agent=None,
    min_overlap_ratio=0.05,
):
    """Choose higher-Z windows that visibly obstruct the target session window."""
    target = target or {}
    target_hwnd = int(target.get("hwnd", 0) or 0)
    target_rect = target.get("rect") or []
    target_area = _rect_area(target_rect)
    if not target_hwnd or not target_area:
        return []
    rows = list(windows or [])
    target_index = None
    for index, info in enumerate(rows):
        if int(info.get("hwnd", 0) or 0) == target_hwnd:
            target_index = index
            break
    if target_index is None:
        return []

    agent = agent or {}
    agent_hwnd = int(agent.get("hwnd", 0) or 0)
    agent_pid = int(agent.get("pid", 0) or 0)
    target_pid = int(target.get("pid", 0) or 0)
    centre = [
        (int(target_rect[0]) + int(target_rect[2])) // 2,
        (int(target_rect[1]) + int(target_rect[3])) // 2,
    ]
    threshold = max(0.0, float(min_overlap_ratio))
    selected = []
    for info in rows[:target_index]:
        hwnd = int(info.get("hwnd", 0) or 0)
        pid = int(info.get("pid", 0) or 0)
        rect = info.get("rect") or []
        class_name = str(info.get("class_name") or "").strip().casefold()
        if (
            not hwnd
            or hwnd == target_hwnd
            or hwnd == agent_hwnd
            or (agent_pid and pid == agent_pid)
            or (target_pid and pid == target_pid)
            or class_name in SYSTEM_WINDOW_CLASSES
            or not _rect_area(rect)
        ):
            continue
        overlap_area = rect_intersection_area(rect, target_rect)
        overlap_ratio = float(overlap_area) / float(target_area)
        covers_centre = _contains(rect, centre)
        if overlap_ratio < threshold and not covers_centre:
            continue
        selected.append({
            "hwnd": hwnd,
            "title": str(info.get("title") or ""),
            "class_name": str(info.get("class_name") or ""),
            "pid": pid,
            "rect": [int(value) for value in rect],
            "overlap_ratio": round(overlap_ratio, 4),
            "covers_target_centre": bool(covers_centre),
            "popup_like": bool(info.get("popup_like")),
        })
    return selected


def foreground_allows_session_focus(
    foreground,
    target_hwnd,
    agent_hwnd=None,
    managed_blocker_hwnds=None,
):
    foreground_hwnd = int((foreground or {}).get("hwnd", 0) or 0)
    target_hwnd = int(target_hwnd or 0)
    if not foreground_hwnd or foreground_hwnd == target_hwnd:
        return True
    if agent_hwnd is not None and foreground_hwnd == int(agent_hwnd):
        return True
    return foreground_hwnd in {
        int(hwnd) for hwnd in (managed_blocker_hwnds or []) if hwnd
    }


def related_window_relation(target, candidate, describe_window=None):
    """Describe a foreground popup/dialog owned by or belonging to the target."""
    target = target or {}
    candidate = candidate or {}
    target_hwnd = int(target.get("hwnd", 0) or 0)
    candidate_hwnd = int(candidate.get("hwnd", 0) or 0)
    if not target_hwnd or not candidate_hwnd or target_hwnd == candidate_hwnd:
        return None
    owner = int(candidate.get("owner", 0) or 0)
    seen = {candidate_hwnd}
    for _depth in range(6):
        if owner == target_hwnd:
            return "owned_dialog"
        if not owner or owner in seen or not callable(describe_window):
            break
        seen.add(owner)
        try:
            owner_info = describe_window(owner) or {}
        except Exception:
            break
        owner = int(owner_info.get("owner", 0) or 0)
    target_pid = int(target.get("pid", 0) or 0)
    candidate_pid = int(candidate.get("pid", 0) or 0)
    if (
        target_pid
        and target_pid == candidate_pid
        and (candidate.get("popup_like") or candidate.get("owner"))
    ):
        return "same_process_popup"
    return None


class SessionBlockerRegistry:
    """Track temporarily minimized blockers and restore them exactly once."""

    def __init__(
        self,
        journal_path,
        exists,
        is_minimized,
        restore,
    ):
        self.journal_path = Path(journal_path) if journal_path else None
        self.exists = exists
        self.is_minimized = is_minimized
        self.restore_window = restore
        self.lock = threading.RLock()
        self.sessions = {}

    def _persist_locked(self):
        if self.journal_path is None:
            return
        if not self.sessions:
            try:
                if self.journal_path.exists():
                    self.journal_path.unlink()
            except OSError:
                pass
            return
        payload = {
            "version": 1,
            "updated_ms": int(time.time() * 1000),
            "sessions": self.sessions,
        }
        temporary = self.journal_path.with_suffix(".tmp")
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps(payload, ensure_ascii=True, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.journal_path))

    def register(self, session_id, blockers):
        session_id = str(session_id)
        records = []
        for item in blockers or []:
            records.append({
                "hwnd": int(item["hwnd"]),
                "title": str(item.get("title") or ""),
                "class_name": str(item.get("class_name") or ""),
                "pid": int(item.get("pid", 0) or 0),
                "overlap_ratio": float(item.get("overlap_ratio", 0.0) or 0.0),
            })
        with self.lock:
            if records:
                self.sessions[session_id] = records
            else:
                self.sessions.pop(session_id, None)
            self._persist_locked()
        return len(records)

    def _restore_records_locked(self, session_id, reason):
        records = self.sessions.pop(str(session_id), [])
        results = []
        for item in records:
            hwnd = int(item.get("hwnd", 0) or 0)
            entry = {
                "hwnd": hwnd,
                "title": item.get("title") or "",
            }
            if not hwnd or not self.exists(hwnd):
                entry["status"] = "skipped_missing"
            elif not self.is_minimized(hwnd):
                entry["status"] = "skipped_already_restored"
            else:
                try:
                    restored = bool(self.restore_window(hwnd))
                    still_minimized = bool(self.is_minimized(hwnd))
                    entry["status"] = (
                        "restored" if restored and not still_minimized else "failed"
                    )
                except Exception as error:
                    entry["status"] = "failed"
                    entry["error"] = "%s: %s" % (type(error).__name__, error)
            results.append(entry)
        return {
            "ok": all(item.get("status") != "failed" for item in results),
            "session_id": str(session_id),
            "reason": str(reason or "release"),
            "restored": sum(item.get("status") == "restored" for item in results),
            "skipped": sum(item.get("status", "").startswith("skipped") for item in results),
            "failed": sum(item.get("status") == "failed" for item in results),
            "windows": results,
        }

    def restore(self, session_id, reason="release"):
        with self.lock:
            summary = self._restore_records_locked(session_id, reason)
            self._persist_locked()
            return summary

    def restore_all(self, reason="shutdown"):
        with self.lock:
            summaries = [
                self._restore_records_locked(session_id, reason)
                for session_id in list(self.sessions)
            ]
            self._persist_locked()
        return {
            "ok": all(item.get("ok") for item in summaries),
            "reason": str(reason or "shutdown"),
            "sessions": summaries,
            "restored": sum(item.get("restored", 0) for item in summaries),
            "failed": sum(item.get("failed", 0) for item in summaries),
        }

    def status(self):
        with self.lock:
            sessions = {
                session_id: [dict(item) for item in records]
                for session_id, records in self.sessions.items()
            }
        return {
            "active_sessions": len(sessions),
            "managed_windows": sum(len(records) for records in sessions.values()),
            "sessions": sessions,
        }

    def restore_orphans(self, reason="startup_recovery"):
        if self.journal_path is None or not self.journal_path.exists():
            return {"ok": True, "reason": reason, "sessions": [], "restored": 0, "failed": 0}
        try:
            payload = json.loads(self.journal_path.read_text(encoding="utf-8"))
        except Exception:
            return {"ok": False, "reason": reason, "sessions": [], "restored": 0, "failed": 0}
        restored = {}
        sessions = payload.get("sessions") if isinstance(payload, dict) else None
        if isinstance(sessions, dict):
            for session_id, records in sessions.items():
                if isinstance(records, list):
                    restored[str(session_id)] = records
        with self.lock:
            self.sessions = restored
            summaries = [
                self._restore_records_locked(session_id, reason)
                for session_id in list(self.sessions)
            ]
            self._persist_locked()
        return {
            "ok": all(item.get("ok") for item in summaries),
            "reason": reason,
            "sessions": summaries,
            "restored": sum(item.get("restored", 0) for item in summaries),
            "failed": sum(item.get("failed", 0) for item in summaries),
        }
