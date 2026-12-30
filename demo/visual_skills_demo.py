"""One-command live demonstration of visual skills, evidence and local reflexes."""

import argparse
import base64
import json
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent  # noqa: E402


APP = ROOT / "demo" / "visual_showcase_app.py"
PORT = 17832
TITLE = "Visual Evidence Demo"
SKILL_NAME = "demo-verified-arm"
NOTE_SKILL = "demo-reflex-note"
REFLEX_NAME = "demo-after-confirmed"
LABEL = "DEMO ARM BUTTON"
MAP_NAME = "demo-confirmed-map"


def rpc(method, params=None, timeout=35.0):
    response = agent.request_with_autostart(
        method, params or {}, port=PORT, timeout=timeout
    )
    if response.get("ok") is not True:
        raise RuntimeError("%s failed: %s" % (method, json.dumps(response, ensure_ascii=True)))
    return response


def wait_until(predicate, timeout=12.0, interval=0.12):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise TimeoutError("demo condition timed out; last=%r" % (last,))


def optional_rpc(method, params=None):
    try:
        return rpc(method, params or {})
    except Exception:
        return None


def cleanup(process, demo_hwnd=None):
    optional_rpc("visual_map_delete", {"name": MAP_NAME})
    optional_rpc("visual_reflex_delete", {"name": REFLEX_NAME})
    optional_rpc("visual_skill_delete", {"name": SKILL_NAME})
    optional_rpc("visual_skill_delete", {"name": NOTE_SKILL})
    optional_rpc("visual_stop", {})
    if demo_hwnd is not None:
        optional_rpc(
            "action",
            {
                "op": "key",
                "window_hwnd": demo_hwnd,
                "combo": "alt+f4",
                "wait": True,
                "wait_ms": 900,
            },
        )
    try:
        process.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.kill()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact-dir", default=None)
    args = parser.parse_args()
    artifact_dir = Path(args.artifact_dir).resolve() if args.artifact_dir else None
    if artifact_dir is not None:
        artifact_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    previous_stage = None
    process = None
    demo_hwnd = None
    report = {"ok": False, "version": None}
    try:
        status = rpc("status", {})
        report["version"] = status["version"]
        if tuple(int(part) for part in status["version"].split(".")[:2]) < (0, 8):
            raise RuntimeError("visual evidence demo requires Desktop Agent >= 0.8.0")
        try:
            previous_stage = rpc("window_status", {}).get("stage_config")
        except Exception:
            previous_stage = None
        optional_rpc("visual_reflex_delete", {"name": REFLEX_NAME})
        optional_rpc("visual_map_delete", {"name": MAP_NAME})
        optional_rpc("visual_skill_delete", {"name": SKILL_NAME})
        optional_rpc("visual_skill_delete", {"name": NOTE_SKILL})

        process = subprocess.Popen(
            [sys.executable, "-B", str(APP), "--title", TITLE],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        def find_demo():
            windows = rpc("list_windows", {}).get("windows", [])
            matches = [item for item in windows if item.get("title") == TITLE]
            return matches[0] if len(matches) == 1 else None

        demo = wait_until(find_demo, timeout=10.0)
        demo_hwnd = int(demo["hwnd"])
        rpc("arrange_window", {"window_hwnd": demo_hwnd, "layout": "right_half"})
        rpc(
            "configure_stage",
            {
                "agent_title_contains": "ChatGPT",
                "target_title_contains": TITLE,
                "agent_size": [610, 750],
                "agent_anchor": "bottom_left",
                "agent_margins": [0, 0],
            },
        )
        follower = rpc("workspace_follower_status", {}).get("workspace_follower", {})
        if follower.get("enabled"):
            wait_until(
                lambda: rpc("workspace_follower_status", {})["workspace_follower"]
                .get("current_target_hwnd") == demo_hwnd,
                timeout=6.0,
            )
        else:
            stage = rpc("execution_stage", {})
            if not stage.get("ok"):
                raise RuntimeError("execution stage failed: %s" % stage)

        rpc(
            "visual_start",
            {
                "window_hwnd": demo_hwnd,
                "interval_s": 0.15,
                "idle_interval_s": 0.8,
                "analysis_width": 480,
                "stable_ms": 200,
                "history": 64,
                "max_regions": 24,
                "max_watchers": 8,
            },
        )
        def ready_brief():
            try:
                item = rpc("visual_brief", {"max_regions": 48})
            except RuntimeError:
                return None
            return item if item.get("stable") and item.get("scene_rev", 0) >= 3 else None

        brief = wait_until(ready_brief, timeout=8.0)

        def find_orange_region():
            item = rpc("visual_brief", {"max_regions": 48})
            candidates = []
            for region in item.get("regions", []):
                rgb = region.get("signals", {}).get("mean_rgb", [0, 0, 0])
                bbox = region.get("bbox_local", [0, 0, 0, 0])
                # The self-painted orange control is the largest warm region:
                # its mixed mean keeps border/text contrast below pure RGB(232,155,43).
                if (
                    rgb[0] >= 100
                    and rgb[0] >= rgb[1] + 10
                    and rgb[1] >= rgb[2] + 15
                    and rgb[2] <= 90
                    and bbox[2] >= 80
                    and bbox[3] >= 40
                    and region.get("signals", {}).get("edge_density", 0.0) >= 0.05
                ):
                    candidates.append((bbox[2] * bbox[3], region))
            return max(candidates, key=lambda pair: pair[0])[1] if candidates else None

        region = wait_until(find_orange_region, timeout=5.0)
        local = [int(value) for value in region["bbox_local"]]
        created = rpc(
            "visual_annotate",
            {"bbox": local, "label": LABEL, "note": "manual visual selection"},
        )["annotation"]
        annotation_id = created["region_id"]
        reannotated = rpc(
            "visual_annotate",
            {"region_id": annotation_id, "label": LABEL, "note": "reannotated before action"},
        )["annotation"]
        wait_until(
            lambda: next(
                (
                    item for item in rpc("visual_brief", {"max_regions": 48}).get("regions", [])
                    if item.get("id") == annotation_id
                    and float(item.get("stable_for_ms", 0.0)) >= 250.0
                ),
                None,
            ),
            timeout=5.0,
        )

        rpc(
            "visual_skill_define",
            {
                "name": NOTE_SKILL,
                "description": "Local reflex note-only skill.",
                "steps": [
                    {"type": "emit", "payload": {"event": "reflex-confirmed-state"}}
                ],
            },
        )
        rpc(
            "visual_skill_define",
            {
                "name": SKILL_NAME,
                "description": "Click the visually annotated control and prove the state changed.",
                "require_confirmation": True,
                "steps": [
                    {
                        "type": "visual_click",
                        "annotation_label": LABEL,
                        "require_stable_ms": 200,
                        "duration": 0.18,
                    },
                    {
                        "type": "visual_assert",
                        "condition": {
                            "all": [
                                {"changed": {"since_rev": "$last_input_rev"}},
                                {"brightness": {"min": 90}},
                                {"stable": {"for_ms": 150}},
                            ]
                        },
                        "timeout_s": 8.0,
                    },
                    {"type": "emit", "payload": {"event": "main-skill-verified"}},
                ],
            },
        )
        rpc(
            "visual_reflex_define",
            {
                "name": REFLEX_NAME,
                "description": "After the green state has remained stable beyond the main skill lifetime, run a local note skill.",
                "condition": {
                    "all": [
                        {"brightness": {"min": 90}},
                        {"stable": {"for_ms": 3000}},
                    ]
                },
                "skill": NOTE_SKILL,
                "once": True,
                "cooldown_s": 0.0,
                "fire_if_satisfied": False,
                "enabled": True,
            },
        )
        event_cursor = rpc("events", {"since": 0, "timeout": 0.0, "limit": 500})["cursor"]
        main_run = rpc("visual_skill_run", {"name": SKILL_NAME})["run"]

        def terminal_run(run_id):
            item = rpc("visual_skill_status", {"run_id": run_id})["run"]
            return item if item["status"] in ("completed", "failed", "stopped") else None

        main_finished = wait_until(lambda: terminal_run(main_run["run_id"]), timeout=15.0)
        if main_finished["status"] != "completed" or main_finished["verification"]["status"] != "confirmed":
            raise RuntimeError("main skill was not confirmed: %s" % main_finished)
        def current_reflex_fired():
            items = rpc(
                "events",
                {"since": event_cursor, "timeout": 0.0, "limit": 500},
            ).get("events", [])
            return next(
                (
                    item for item in items
                    if item.get("type") == "visual_reflex"
                    and item.get("name") == REFLEX_NAME
                    and item.get("state") == "fired"
                ),
                None,
            )

        reflex_wait = wait_until(current_reflex_fired, timeout=10.0)
        reflex_run_id = reflex_wait["run_id"]
        reflex_skill_finished = wait_until(lambda: terminal_run(reflex_run_id), timeout=8.0)
        main_receipt = rpc("visual_skill_receipts", {"run_id": main_run["run_id"]})["receipt"]
        reflex_receipt = rpc("visual_skill_receipts", {"run_id": reflex_run_id})["receipt"]

        verified_annotation = rpc(
            "visual_annotate",
            {
                "region_id": annotation_id,
                "label": "VERIFIED ARM CONTROL",
                "note": "AI accepted the confirmed green appearance",
            },
        )["annotation"]
        final_brief = rpc("visual_brief", {"max_regions": 48})
        final_region = next(
            item for item in final_brief["regions"] if item["id"] == annotation_id
        )
        focus = rpc("visual_focus", {"max_regions": 8})
        timeline = rpc("visual_timeline", {"since_rev": 0, "limit": 100})
        contact_sheet = rpc(
            "visual_contact_sheet",
            {
                "since_rev": 0,
                "max_frames": 8,
                "columns": 4,
                "cell_width": 180,
                "quality": 55,
            },
        )
        saved_map = rpc(
            "visual_map_save",
            {
                "name": MAP_NAME,
                "description": "Confirmed showcase state authored by the demo AI",
            },
        )["map"]
        rpc("visual_unannotate", {"region_id": annotation_id})
        map_load = rpc("visual_map_load", {"name": MAP_NAME})
        restored_brief = rpc("visual_brief", {"max_regions": 48})
        restored_anchor = next(
            item for item in restored_brief["regions"]
            if (item.get("annotation") or {}).get("label") == "VERIFIED ARM CONTROL"
        )
        snapshot = rpc(
            "snapshot",
            {"window_hwnd": demo_hwnd, "max_width": 720, "quality": 45},
        )["snapshot"]

        if artifact_dir is not None:
            screenshot_path = artifact_dir / "visual_skills_demo.jpg"
            encoded = snapshot["image"].split(",", 1)[1]
            screenshot_path.write_bytes(base64.b64decode(encoded))
            timeline_path = artifact_dir / "visual_skills_timeline.jpg"
            timeline_path.write_bytes(
                base64.b64decode(contact_sheet["image"].split(",", 1)[1])
            )
        report = {
            "ok": True,
            "version": report["version"],
            "elapsed_s": round(time.monotonic() - started, 3),
            "demo_hwnd": demo_hwnd,
            "candidate_region": {
                "id": region["id"],
                "bbox_local": local,
                "mean_rgb": region["signals"]["mean_rgb"],
            },
            "annotation": {
                "id": annotation_id,
                "revision_before_action": reannotated["revision"],
                "revision_after_success": verified_annotation["revision"],
                "final_label": final_region["annotation"]["label"],
                "final_stale": final_region["annotation"]["stale"],
            },
            "main_skill": {
                "run_id": main_run["run_id"],
                "status": main_finished["status"],
                "verification": main_finished["verification"],
                "receipt_id": main_receipt["receipt_id"],
                "receipt_sha256": main_receipt["sha256"],
            },
            "reflex": {
                "launch": reflex_wait,
                "run_id": reflex_run_id,
                "skill_status": reflex_skill_finished["status"],
                "verification": reflex_skill_finished["verification"],
                "receipt_sha256": reflex_receipt["sha256"],
            },
            "final_snapshot": {
                "image_width": snapshot["image_width"],
                "image_height": snapshot["image_height"],
                "file_written_by_daemon": snapshot["file_written"],
            },
            "visual_map": {
                "name": saved_map["name"],
                "revision": saved_map["revision"],
                "anchor_count": saved_map["anchor_count"],
                "contains_pixels": saved_map["contains_pixels"],
                "load_restored": map_load["restored"],
                "load_stale": map_load["stale"],
                "restored_region_id": restored_anchor["id"],
                "restored_label": restored_anchor["annotation"]["label"],
                "restored_stale": restored_anchor["annotation"]["stale"],
            },
            "temporal_memory": {
                "timeline_events": timeline["frame_count"],
                "contact_sheet_frames": len(contact_sheet["frames"]),
                "contact_sheet_columns": contact_sheet["columns"],
                "contact_sheet_rows": contact_sheet["rows"],
            },
            "active_vision": {
                "stable": focus["stable"],
                "focus_count": len(focus["focus_regions"]),
                "first_reasons": focus["focus_regions"][0]["reasons"] if focus["focus_regions"] else [],
            },
        }
        if artifact_dir is not None:
            report["artifacts"] = {
                "report": str(artifact_dir / "visual_skills_demo_report.json"),
                "screenshot": str(artifact_dir / "visual_skills_demo.jpg"),
                "timeline_sheet": str(artifact_dir / "visual_skills_timeline.jpg"),
            }
    finally:
        if process is not None:
            cleanup(process, demo_hwnd)
        if previous_stage:
            optional_rpc("configure_stage", previous_stage)
    if artifact_dir is not None:
        (artifact_dir / "visual_skills_demo_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    if not report.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
