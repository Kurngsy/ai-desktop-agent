# Visual Memory V2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a resident, deterministic visual-memory and asynchronous condition layer to `desktop-control` without any VLM.

**Architecture:** A dependency-injected `VisualWorld` service analyses captured frames into neutral regions, tracks identities and AI-authored annotations, keeps a bounded memory, evaluates declarative conditions and publishes events. The daemon supplies the existing camera, exposes RPC methods and keeps all original input/stage behaviour.

**Tech Stack:** Python 3.8, NumPy 1.24, Pillow 10.4, existing daemon/EventBus/Unix-style unittest suite.

**Spec:** `docs/superpowers/specs/2026-12-30-visual-memory-v2-design.md`

## Global Constraints

- No VLM, OCR model, object detector or network inference.
- Never return business-semantic conclusions; only raw measurements and AI-authored annotations.
- Frames and crops stay memory-only.
- Python 3.8 compatible; no new packages.
- Existing 85 tests remain green.
- Do not change the existing daemon on port 17832 or its runtime directory during live verification.

## Review Focus

- Identical-looking regions must not inherit each other's AI annotations after a layout jump.
- Small clocks, cursors and decorative overlays must not make whole-window stability permanently false.
- A timed-out or stopped watcher must not publish a later satisfied event.
- Malformed or deeply nested conditions must be rejected before storage.
- A capture failure must not spin, publish repeatedly or take down other RPCs.

---

### Task 1: Pure frame analysis and region identity

**Files:**
- Create: `desktop_agent/visual_world.py`
- Create: `tests/test_visual_world.py`

**Interfaces:**
- Produces: `analyze_frame(frame, previous=None, width=480)` returning raw metrics, motion, change boxes and neutral proposals.
- Produces: `VisualSceneTracker.update(frame, ...)` returning a versioned scene and stable candidate IDs.

- [ ] Write failing tests for colour/brightness/edge metrics, changed boxes, stability accumulation, a small clock-like change not resetting the whole scene indefinitely, and candidate-ID reuse only after overlap/similarity.
- [ ] Run `F:\python38\python.exe -B -m unittest tests.test_visual_world -v`; confirm missing symbols/assertion failures are for the intended reasons.
- [ ] Implement pure NumPy/Pillow measurement, coarse block proposals, bounded regions and IoU/appearance tracking.
- [ ] Re-run the focused tests and the full suite; both must pass.
- [ ] Commit the analysis and tests.

### Task 2: VisualWorld memory, annotations and conditions

**Files:**
- Modify: `desktop_agent/visual_world.py`
- Modify: `tests/test_visual_world.py`

**Interfaces:**
- Produces: `VisualWorld(capture, publish=..., now_ms=..., monotonic=...)`.
- Produces methods `configure`, `stop`, `status`, `sample_once`, `brief`, `inspect`, `diff`, `annotate`, `unannotate`, `watch_when`, `watch_status`, `watch_stop`, `wait_condition`, `clear`.
- Produces: `validate_condition(expr)` and `evaluate_condition(expr, scene)`.

- [ ] Add failing tests for bounded revision memory/expiry, annotation stability and one-time stale events, annotation non-transfer on replacement, bounded condition validation, every primitive/boolean evaluator, one-shot/non-one-shot watches and timeout/stop races.
- [ ] Run the focused tests and verify RED.
- [ ] Implement the service, background thread, capture backoff, ring buffer, crop callback adapter, condition registry and thread-safe watcher lifecycle.
- [ ] Re-run focused and full tests; both must pass.
- [ ] Commit the service and tests.

### Task 3: Daemon integration and RPC surface

**Files:**
- Modify: `desktop_agent/daemon.py`
- Create: `tests/test_visual_daemon.py`

**Interfaces:**
- Daemon owns `self.visual_world` and injects camera/window/event adapters.
- Adds the RPC methods listed in the spec to `_handle`.
- Reports compact visual state under `status.visual_world` and stops it in `close`.

- [ ] Add failing tests for RPC dispatch, validation errors, start/stop/status, fake-capture brief/inspect/diff, event publication through `events`, shutdown cleanup and existing methods remaining reachable.
- [ ] Run focused tests and verify RED.
- [ ] Implement adapters and RPC methods with Windows result parsing and no input side effects.
- [ ] Re-run focused and full tests; all pass.
- [ ] Commit integration and tests.

### Task 4: Client/version, documentation and Prism-aware examples

**Files:**
- Modify: `agent.py`, `desktop_agent/__init__.py`, `desktop_agent/daemon.py` versions to `0.4.0`.
- Modify: `AI_USAGE.md`, `README.md`, `CHANGELOG.md`.
- Add: `tests/test_visual_client.py`.

- [ ] Add failing tests that ping reports `0.4.0` and the visual RPC methods remain ordinary generic RPC calls through the client.
- [ ] Update versions and concise usage documentation with text-native examples, condition syntax, async watching, action-before/after (`brief -> action -> diff`) and Prism HUD caveats.
- [ ] Run focused and full tests; all pass.
- [ ] Commit docs/version changes.

### Task 5: Live isolated-daemon smoke verification

**Files:**
- Add: `tests/smoke_visual_v2.py` (manual script, not discovered as a unit test).

- [ ] Start `agent.py daemon` on an isolated port and temporary runtime directory.
- [ ] Exercise start, wait for scenes, brief, diff with images disabled, inspect crop, watch registration/stop and stop against the visible desktop.
- [ ] Confirm no pointer/window mutation, memory-only images and clean process exit.
- [ ] Run all unit tests again and inspect `git diff --check`.

## Final checks

- Full command: `F:\python38\python.exe -B -m unittest discover -s tests -p 'test_*.py' -v`.
- Live smoke script exits zero on an unused port.
- Review the branch against the spec, fix only correctness gaps with RED→GREEN tests, then leave the existing daemon untouched.
