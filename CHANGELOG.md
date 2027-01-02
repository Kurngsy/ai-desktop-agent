# Changelog

## Unreleased

- Managed Prism sessions can isolate the agent runtime and MCP access file with `DESKTOP_AGENT_RUNTIME_DIR` and `CODEX_PRISM_STATE_DIR`; regression coverage verifies both overrides. Third-party notices now explicitly list the bundled OpenCV runtime and its retained licenses.
- Workspace-follower now excludes desktop shell windows (`Progman`, `WorkerW`, taskbar classes) from target and fullscreen detection. Clicking Show Desktop now enters `yield/no_followable_window` instead of treating Program Manager as a fullscreen app and restoring ChatGPT as a topmost small overlay.
- Visual Autopilot `focus` now ranks regions using a rolling 5 second change window and exposes `samples`, `change_count_recent`, `change_rate_hz`, `observed_ms` and `confidence` in addition to motion, edge density, stability and AI annotations.
- Successful input actions trigger a short high-cadence Visual Autopilot burst (default 100 ms samples for 1.5 seconds) before returning to normal idle backoff, improving detection of stroke completion and brief submit/loading transitions without raising steady-state capture cost.
- `desktop_act` and `desktop_sequence` readback now accept optional `expect_color:{rgb,tolerance}`. The returned crop is reduced to mean RGB and produces explicit `confirmed`, `failed` or `unverified` verification instead of treating generic pixel change as semantic success.
- Pointer takeover now yields immediately: motion stops before remaining steps and skips its settle wait, clicks and drag setup are suppressed, drag always releases the mouse button, scroll positioning does not send wheel input, and interference returns `pointer_takeover` or `pointer_moved_during_scroll` for the caller to re-observe.
- External-interference jobs no longer block on a synchronous post-interference full-frame comparison. They return `context_capture_skipped:true` and `resume_guidance`, even when context capture is enabled, so user input takes priority over diagnostic capture.
- Confirmed pointer takeover now arms Draft Monitor fast polling for 30 seconds. Pointer-takeover activity is OR-ed with the target-foreground condition, so either condition selects `foreground_interval`; an unacknowledged draft keeps polling active after the takeover window expires.
- Managed desktop-control instructions and `AI_USAGE.md` now tell the model to append any question about a draft instruction directly inside the same draft box, after the instruction and wrapped in square brackets, instead of guessing or sending the draft.

## 1.0.3 - 2027-01-01

- Workspace-follower occupancy now respects visible Z-order. A left-side window underneath ChatGPT no longer counts as occupying the left half when ChatGPT already covers the complement required by the right-side target, so deliberately placing ChatGPT on the left is preserved and does not trigger `yield` or minimization when the right app is clicked. Windows above ChatGPT still count as real blockers; true `yield` only releases topmost and never moves or minimizes ChatGPT. Repeated-yield status now refreshes the observed agent rectangle and foreground handle.

## 1.0.2 - 2027-01-01

- Fixed the workspace follower when another application snaps to the left half. It now places ChatGPT in the right complement when only a left-half target is present, and removes `HWND_TOPMOST` when both halves are occupied by external windows.
- Fullscreen targets that close or leave fullscreen for a non-followable layout now enter explicit `mode:"yield"` instead of leaving ChatGPT as a stale topmost overlay. Follower results and stage sync expose `yielded`, `no_followable_window`, `both_halves_occupied`, and the occupied windows.
- Vertical split targets can now be on either side: the follower updates `preferred_layout` to `left_half` or `right_half` and places the agent in the measured opposite complement without resizing the target.

## 1.0.1 - 2027-01-01

- Declared AI Desktop Agent under GPL-3.0-only with a root `LICENSE` and aligned
  project notices; bundled dependencies retain their original licenses.
- `desktop_sequence` now returns only a compact dispatch summary instead of per-action logs and accepts optional `pace_ms` (0..1000) for applications that drop rapid input. Normal and recorded drags now emit real absolute mouse-move events while the button is down, fixing short drags that previously left only a starting stroke.
- `desktop_record` guidance now centers on retroactive capture: after a task is verified, sparse, non-contiguous meaningful `record_ids` can be selected from action history and combined into one reusable block. This can be especially useful for fragile pointer work, custom controls and repetitive batches.
- `desktop_observe` now accepts `count` (1..8) and `interval_ms` (0..5000,
  total series budget 30 seconds) for continuous monitoring across actions. For
  `count>1`, the first frame is captured synchronously and returns `series_id`;
  remaining frames capture on the separate background connection without
  holding the input path. Later `desktop_observe(series_id)` calls collect the
  ordered samples and image indices, supports closed-loop observe-act-collect-reassess
  workflows, and keeps `count:1` backward compatible.
- Draft monitoring now uses a 1 second general active interval and a 0.5 second interval while ChatGPT is foreground. Idle periods keep only the low-cost foreground-handle check.
- The native MCP server follows Codex Prism's desktop-control access state while remaining registered. With the switch off, `tools/list` is empty, direct calls return `desktop_control_disabled`, and background observation stops; switching emits `notifications/tools/list_changed`.
- MCP initialization and managed prompt guidance now distinguish actionable drafts from unfinished IME/composition fragments before consequential actions.
- The Codex Prism lifecycle contract now describes separate Prism open/close and access enable/disable transitions instead of treating the switch as MCP registration lifecycle.

## 1.0.0 - 2026-12-31

- The thinking stage no longer animates the cursor back to the agent window after
  every action, and the matching cursor-restoration move in the execution stage
  is removed. Foreground/window staging remains unchanged.
- Draft monitoring now promotes the ChatGPT window to the active 0.5 second
  cadence whenever it is foreground, including when the daemon is otherwise
  idle. Idle mode performs no UIA sampling and only watches the foreground handle
  cheaply so an external foreground switch wakes the monitor promptly.
- Recorded workflow blocks now support semantic `bindings`: recorded text,
  click/scroll counts, key combo, button and boolean fields can be exposed as
  typed string/choice/number/boolean runtime parameters instead of only numeric
  coordinate offsets. Forms, settings panels, selectors, batch operations and
  canvas tools can be demonstrated once and reused with domain-named inputs;
  speed is a replay property, not the purpose of recording.
- Recorded blocks are temporarily session-scoped only: they are no longer
  restored from or written to `runtime/motion_blocks.json`, and are cleared on
  `desktop_release`, idle-session expiry or supersession. Any legacy persisted
  block file is removed when the daemon starts.
- Added in-memory action history with stable `action_record_id` values for every
  real input, plus native `desktop_record` to select arbitrary record IDs or
  ranges and compile them into reusable direct motion blocks with origin,
  fixed offsets and numeric runtime parameters.
- Recorded blocks bypass easing, 60Hz stepping, distance speed caps, default
  duration and settle waits. They retain serialized input, draft interruption,
  foreground/window/modal checks and bounded actions/points/time. Sensitive
  `type` blocks stay in memory unless explicitly persisted.
- Added native `desktop_skill` for authoring, listing and running the existing
  bounded local visual skills. Runs default to the current session's target
  binding and wait for a terminal result, making repeated drawing or control
  workflows reusable instead of manually repeating every step.
- `desktop_act` and `desktop_sequence` accept an optional `readback` region.
  After input dispatch and a bounded UI settle delay, the same MCP result
  returns a fresh high-resolution crop plus metadata, enabling closed-loop
  slider, knob and keyboard-nudge workflows without a missed second observe.
- Foreground modal dialogs owned by the bound target, or same-process
  `popup_like` top-level windows, are now accepted as the input surface for
  actions while coordinates remain relative to the original target window.
  Results expose `input_routing`, `logical_target_hwnd` and
  `input_surface_hwnd`; observations report `foreground_relation` and no
  longer mask the related dialog as an occluder.
- `desktop_observe` now adds `image_mode:"detail"` for fresh high-resolution
  captures (2000px width, JPEG quality 85 by default). Per-call `max_width`,
  `quality` and target-relative `region` let the model zoom into fine text
  without rebinding or changing the session's background resolution, and
  without polluting cached incremental revisions.
- Draft monitoring now defaults to a 0.5 second active cadence and
  `idle_interval:null`. When the target window is not foreground and there is no
  active request, waiter, unacknowledged draft or daemon work, the monitor stops
  UIA polling and only watches the foreground handle.
- Added a unified session initializer behind native `desktop_session`: it accepts
  a HWND or unique title fragment without shell window discovery, repairs invalid
  layout, temporarily minimizes higher-Z blockers covering the target centre or
  at least 5% of its area, and focuses once only from the agent, a managed
  blocker or the target itself.
- Added a persistent blocker-restoration journal. Managed windows are restored
  on `desktop_release`, idle-session expiry, daemon shutdown, initialization
  failure or daemon startup recovery after an interrupted process, while
  already restored and closed windows are skipped safely.
- Native MCP sessions now have daemon-wide single-owner leases. A newly
  initialized session supersedes older sessions and restores their temporary
  blockers; stale session ids cannot dispatch input. Foreground handling stays
  inside the serialized daemon action path, and native actions no longer move
  the cursor back to the agent through automatic thinking-stage recovery.
- Native MCP observations now include the resident draft monitor projection,
  advance session revisions for unsent draft changes and publish a
  `desktop_draft` notification. Added `desktop_acknowledge_draft` for exact
  revision acknowledgement, and preserved `draft_intervention` as the native
  action error kind instead of flattening it to `desktop_action_failed`.
- MCP/session initialization and Prism's managed instructions now require an
  explicitly user-selected interaction method to persist through every task
  phase; a faster search or direct-navigation shortcut cannot replace it.
- Desktop-control instructions now default to quiet execution after tool
  results until a blocker, live user draft, confirmation or completion. The
  rule explicitly preserves observation, playback readback and safety checks.
- The Codex Prism contract now enables the ChatGPT draft monitor alongside the
  workspace follower, so native observations carry live unsent steering from
  a clean enable without a separate manual configuration step. Disabling the
  switch explicitly revokes the persisted draft-monitor configuration before
  stopping the daemon.
- Aligned the internal usage manual title with the runtime version (`1.0.0`)
  and added a contract test that prevents future header drift.
- Clarified background-monitoring activation: Visual Autopilot never captures
  without a bound window target, and draft monitoring starts only after explicit
  configuration or restoration of persisted authorization.
- Split pure verification, frame observation, monitoring configuration, RPC
  error, and neutral visual-condition logic into dedicated modules. Existing
  `daemon` and `visual_world` imports remain available for compatibility.
- Moved `DraftMonitor` and `RegionWatcher` into isolated background-monitor
  modules and centralized vendored Win32 runtime loading. This reduces the
  daemon core by about one fifth without changing RPC methods or persisted
  configuration formats.
- Added a deterministic, model-free capability router for task-scoped
  automatic adoption. Targeted snapshots can now carry a bounded UIA
  projection, post-action observations receive a short readiness budget,
  repeated ROIs obtain a leased watcher, stable annotated regions create
  memory-only maps, and repeated bounded action batches compile into
  non-persistent ephemeral skills that execute later identical batches within
  the same task without adding operations.
- Added optional `capability_assist` and `capability_hints` response fields
  without adding RPC methods or required parameters. Automatic watchers and
  ephemeral skills expire after 90 seconds of inactivity and never generate
  additional input operations.
- Reworked common observation around a concurrent observation bundle:
  targeted snapshots include independent, cache-backed UIA and local Windows
  OCR sources with status, coverage, age, stale and timing data. Empty or
  missing sources are no longer reported as successfully adopted.
- Added a persistent local AI bridge that reuses one authenticated socket and
  hands images to the model as native image content instead of Base64 text.
- Added request, snapshot and action-job timing plus `status.timings`
  percentiles. Safe foreground actions use a reduced stage fast path and return
  a compact post-action observation in the same job.
- Disabled the low-hit-rate watcher, automatic map and ephemeral-skill routing
  by default. Those RPC capabilities remain available for explicit use.
- Added a Codex-native stdio MCP server with persistent desktop sessions.
  Foreground actions return after input dispatch while an independent
  background RPC connection advances observation revisions. Native MCP tools
  expose session, observe, act, bounded sequence and release without adding
  daemon RPC methods or blocking actions on UI stability.
- Replaced periodic full MCP snapshots with watcher-backed light checks and
  adaptive idle backoff. Incremental observation omits duplicate images,
  returns changed-region crops in auto mode, and exposes OCR/UIA/full-refresh
  statistics. Sessions now expire after inactivity, interrupt sequences for
  unacknowledged drafts, reject stale absolute coordinates after geometry
  changes, and mask windows covering the capture target.
- Split deferred snapshot enrichment from base capture. `desktop_observe`
  now returns the current image and geometry immediately, then polls the same
  `observation_id` for OCR/UIA without recapturing; base and enrichment
  revisions are tracked independently. Observation source profiles skip OCR
  for UIA-rich windows, and the persistent OCR worker is launched without a
  visible console window.

## 0.9.0 - 2026-12-30

- Enabled low-overhead Visual Autopilot by default. When the resident workspace
  follower selects a right-half target, the daemon automatically binds a visual
  world using 0.5s active / 2.0s idle sampling and 256px analysis width.
- Autopilot follows target switches, pauses when a fullscreen target needs the
  bottom-left topmost overlay, and never replaces a manually started visual
  world.
- `snapshot` now embeds a compact `visual_context` automatically: scene age,
  stability, motion, changes, annotations and up to four focused regions. AI no
  longer needs to know or call the visual RPC surface to receive basic visual
  memory context.
- `status` now reports `visual_autopilot` and compact `visual_context`;
  `configure_visual_autopilot` and `visual_autopilot_status` expose opt-out,
  timing, analysis width, history and fullscreen policy. Settings persist in
  `runtime/visual_autopilot.json`.

## 0.8.0 - 2026-12-30

- Enforced evidence grades in the local skill runtime. Definitions containing
  real input now require a `visual_assert` after the last input by default;
  omitting it is rejected at definition time.
- Added explicit `require_confirmation:false` escape hatch for best-effort
  input skills. Such runs may execute but can only finish `unverified`.
- Every skill run now reports `verification.status` (`confirmed`, `unverified`
  or `failed`), numeric level 0–3, evidence domain, clean/dirty input counts,
  the last input step and the qualifying postcondition.
- Added hashed local evidence receipts persisted in
  `runtime/visual_skill_receipts.json`; each preserves definition revision/hash,
  verification summary, input job evidence, postconditions and stage-exit
  outcome. Query with `visual_skill_receipts`.
- Reflex `fired` events explicitly remain `unverified` launch evidence; outcome
  confirmation comes only from the launched skill's own verification.
- Skill conditions can anchor to `$last_input_rev`, retaining the pre-input
  revision so `changed` postconditions can prove a transition caused after the
  last real input.
- Added the one-command Tk showcase under `demo/` covering visual discovery,
  manual reannotation, confirmed input, delayed local reflex and evidence
  receipts, with optional JSON report and screenshot artifacts.
- Added persistent AI visual maps (`visual_map_save/load/list/get/delete`).
  Maps store text, normalized geometry and appearance signatures only—never
  images—and re-anchor onto matching regions or restore stale manual anchors
  when appearance differs.
- Added temporal-memory queries (`visual_timeline`, `visual_keyframe`,
  `visual_contact_sheet`) and neutral active-attention ranking
  (`visual_focus`). Contact sheets label frame order, revision, change count and
  stability in one memory-only image.
- Skill run IDs now include a random per-process namespace so receipts from
  previous daemon sessions cannot collide or be mistaken for new runs.
- A successful `visual_assert` can no longer promote a run with dirty input
  telemetry to `confirmed`; such runs remain `unverified` with the
  postcondition retained as non-confirming evidence.
- Explicit `require_confirmation:false` skills now remain `unverified` even
  when they include a later `visual_assert`, matching the best-effort escape
  hatch contract.
- Receipt files are integrity-checked when restored: each canonical receipt is
  hashed again and modified or malformed entries are rejected with
  `receipt_restore_error` instead of being returned as history.
- Visual-map loading is idempotent: anchors already present with the same
  label and normalized geometry return as `kind:"existing"` instead of
  creating duplicate manual annotations.
- Visual reflex restoration now supports the real resident
  `VisualSkillManager.skills` mapping instead of requiring a test-only
  `.defined` attribute.

## 0.7.0 - 2026-12-30

- Added persistent local visual reflexes. An AI-authored neutral condition can
  launch a previously defined visual skill when a non-recurring watcher moves
  from false to true, without invoking any model inside the daemon.
- Added `visual_reflex_define/list/get/delete/enable/disable/status`. Reflexes
  support runtime `window_hwnd` bindings, one-shot mode, cooldown suppression,
  busy-skill skipping, persistence in `runtime/visual_reflexes.json`, and
  automatic rearming when a new visual world starts.
- Reflexes with `$current_rev` defer until the first scene is available, then
  materialize the real revision before registering their condition.
- Fixed `visual_skill_stop` synchronous responses so a completed stop returns
  the final `stopped` state instead of a pre-join `running` snapshot.
- Manual `A<n>` annotations can now be reannotated through
  `visual_annotate(region_id=...)`, preserving their identity and creation
  history while refreshing the signature and clearing staleness.

## 0.6.0 - 2026-12-30

- Added persistent AI-authored local visual skills. The daemon stores bounded
  deterministic step lists and executes them asynchronously without any model
  call inside the runner.
- Supported skill steps are `visual_wait`, live-region `visual_click` by region
  id or active annotation label, `visual_annotate`, raw `action`, `sleep` and
  event `emit`. `$current_rev` can anchor waits to the revision at step start.
- A skill run enters the execution stage once and returns to the thinking
  stage once even when it contains several actions. Input still passes through
  the existing serialized job, draft-intervention, foreground, interference and
  telemetry checks.
- Added `visual_skill_define/list/get/delete/run/status/stop`. Definitions are
  capped at 64 skills and 32 steps each, persist in
  `runtime/visual_skills.json`, and only one run may be active at a time.
- Fixed `wait_ready` transition evidence so an unchanged loading-like dark
  frame no longer reports `transition_observed:true` without an actual visual
  change.

## 0.5.0 - 2026-12-30

- Added long-running daemon guardrails: adaptive draft-monitor cadence (`0.10s` while work or an unacknowledged draft is active, `1.0s` when idle), eviction of ordinary finished jobs beyond the latest 500, a 64-job pending action limit, and a hard cap of 8 active watchers with a default 300-second TTL. External-interference jobs retain their before/after context screenshots until daemon restart as requested.
- `status` now exposes `job_queue`, `job_retention`, `watcher_policy`, and `runtime` counters so resident-process growth and cleanup can be monitored without attaching a debugger. Watcher status also reports `ttl_s`, `remaining_ms`, and `stopped_reason`; expiration publishes `watch_expired` and returns `watcher_expired` to active waiters.
- Draft monitor status now reports `active_interval`, `idle_interval`, `polling_mode`, and `current_interval`. Active RPCs, queued actions, live watchers, and `wait_draft` callers wake an idle monitor immediately and temporarily restore the fast polling cadence.
- `batch` steps now accept declarative `expect` postconditions with equality shorthand and `$eq/$ne/$exists/$in/$contains/$gt/$gte/$lt/$lte` operators. Each step reports `confirmed`, `unverified`, or `failed` with bounded evidence previews; invalid assertions are rejected before any step runs, failed assertions follow `stop_on_error`, and the batch-level verification status is `confirmed` only when no step failed and the final executed step passed its declared postcondition.
- `arrange_window` now restores maximized windows without activating them, verifies the observed final rectangle instead of reporting `SetWindowPos` success alone, and compares the real foreground handle before/after placement.
- `snapshot(wait_ready:true)` now requires its candidate stable frame to remain quiet for `ready_quiet_ms` (default 250 ms), preventing a briefly stable old page from being reported as ready before navigation starts without a half-second delay.
- `click` accepts `center_of:[left,top,right,bottom]` so button targets resolve from their geometric center instead of hand-estimated corners; results echo `center_resolution`.
- `ui_tree` projects non-password editable values through UIA Property 30045, including `value`/`value_truncated` and value-aware query matching, so unsent composer drafts can be monitored as live steering hints when the user requests it.
- Added a resident daemon `DraftMonitor` with persisted configuration, revisioned `priority:1000` draft events, `configure_draft_monitor`, `draft_status`, and condition-based `wait_draft`; the monitor survives daemon restarts and never reads password fields.
- Draft monitoring now interrupts active work instead of only being checked between model turns: move, drag, scroll, per-character type, sleep, watcher waits, `snapshot wait_ready`, and batch steps stop promptly on an unacknowledged nonempty draft with a structured `draft_intervention` error. The default polling interval is reduced to 100 ms.
- Standardized PowerShell Unicode calls on `agent_safe.py` with quote-free `key=value` tokens, avoiding both native-pipe code-page conversion and PowerShell 5 double-quote stripping without depending on `.ps1` execution policy. `agent.py --stdin` and `agent_safe.py` reject untrusted repeated `??` as possible pipe corruption; `agent.ps1` remains optional when script execution is allowed.
- Split stage layout now sizes the agent window from the right-anchored target's observed left edge instead of assuming both windows receive exactly half the work area. Wider minimum-sized targets narrow the agent automatically, and both stage responses report `split_fit` with the measured overlap.

- RPC `action`/`act` calls now receive a per-job automatic
  `execution_stage -> input -> thinking_stage` lifecycle. A failed/not-ready
  execution stage suppresses the input. Input batches with explicit
  `stage:false` are rejected instead of relying on prompt compliance.
- Draft acknowledgement is now explicit. `status`, `draft_status`, `events`,
  `wait_draft`, batch interventions and job errors no longer acknowledge a
  revision before the caller sees it. Use `acknowledge_draft` with the exact
  observed `revision`.
- Clipboard text input is transactional. Temporary values request exclusion
  from Windows clipboard history/cloud upload, prior text is restored when the
  clipboard sequence is unchanged, and non-text-only clipboard content causes a
  structured refusal instead of silent data loss.
- Window snapshots retain a bounded in-memory sample per window/ROI. A later
  `snapshot` with `wait_ready:true` requires observed transition evidence
  against that baseline and returns `unchanged_candidate` rather than accepting
  an unchanged pre-navigation page as `ready`.
- Added read-only RPC `policy_status` to expose which rules are enforced by
  code and which semantic/platform limits remain.
- Added high-level window orchestration RPCs `prepare_window`, `window_status`
  and `focus_window`. A prepared target is bound by stable HWND, ambiguous
  title matches are rejected, visible windows above the target are treated as
  half-screen obstacles, valid left/right half layouts and fullscreen are
  preserved, and the observed rectangle is verified before success.
- Stage configuration can now bind `agent_hwnd` and `target_hwnd` instead of
  relying only on mutable titles. Automatic execution stage yields when a
  third-party foreground window is active, respects a fullscreen target on the
  first attempt, and repairs a bound target moved back to an invalid size or
  position while preserving valid left/right half and fullscreen choices.
- Thinking stage and visible-caption focus yield to external foreground
  activity without moving the pointer or stealing focus. High-level window
  policy can restore a minimized window with no-activate show semantics before
  arranging it.
- Split layout is now a measured two-window partition rather than an
  overlap-only check. `prepare_window` places both target and agent immediately;
  right-half targets use the left complement and left-half targets use the
  right complement. The agent is restored from maximized/minimized state before
  placement and up to two corrective placements are attempted.
- `split_fit.observed_partition` reports overlap area, workspace coverage,
  horizontal gap and uncovered area. A layout passes only with at most 1px
  boundary tolerance and at least 99.9% workspace coverage. The observed 122px
  ChatGPT/Bilibili gap now fails instead of passing merely because horizontal
  overlap was zero.
- Added persistent `WorkspaceFollower` RPCs `configure_workspace_follower` and
  `workspace_follower_status`. The resident thread selects the topmost
  right-anchored application, reads its actual width, and resizes only the
  ChatGPT window to the full left complement after a stable debounce. It never
  resizes the selected right application.
- Application changes and right-edge width changes now drive different agent
  widths automatically: the live test moved Bilibili 1483px -> ChatGPT 1077px,
  switched to EDA 1280px -> ChatGPT 1280px, then switched back and restored
  ChatGPT to 1077px, each with 100% coverage and no gap or overlap. Stage
  entry also synchronizes the current right target before acting.
- The follower now also handles a foreground fullscreen application. It shrinks
  ChatGPT/Codex to the configured bottom-left stage panel with
  `HWND_TOPMOST + SWP_NOACTIVATE`, records whether placement changed the
  foreground, retains fullscreen mode if the user later focuses the small
  panel, and clears topmost/restores split after the fullscreen target exits.
- Replaced the long 0.5.0 usage manual with a concise repository-internal
  contract covering the complete two-window partition, persistent workspace
  follower, fullscreen small-window mode, explicit draft acknowledgement,
  transactional clipboard, streamed verification and Visual Memory V2. The
  document is no longer registered as the user-invocable `desktop-control`
  skill.
- Added the Codex Prism-managed desktop-control integration. The Prism toolbar
  switch persists its state, starts/stops this agent, enables/disables the
  ChatGPT workspace follower, and owns a removable `~/.codex/AGENTS.md` block
  that tells Codex to use the internal desktop tools proactively without the
  user naming them. Disabling the switch or Prism removes the instruction and
  stops the managed runtime.
- Added [integration/codex-prism.json](integration/codex-prism.json) as the
  declarative one-way dependency contract. Prism reads runtime port/Python,
  agent title, follower timings and internal manual path from this manifest;
  Desktop Agent remains standalone and has no Prism runtime dependency.

## 0.4.0 - 2026-12-30

- Added a resident, memory-only `VisualWorld` that measures colours, brightness,
  edges, motion, stability, changes and neutral region candidates using only
  NumPy and Pillow. It invokes no VLM, OCR model, detector or network service.
- Added versioned visual memory, on-demand crops, before/after diffs, stable
  candidate IDs and AI-authored annotations. Annotations become stale on a
  material appearance change or disappearance instead of being reinterpreted
  by the agent.
- Added a bounded declarative condition language and asynchronous visual
  watchers. Conditions combine neutral facts such as stability, revision,
  motion, brightness, edge density, RGB distance and annotation state; matches,
  timeouts and stale annotations use the existing resident event bus.
- Added daemon RPC methods `visual_start`, `visual_stop`, `visual_status`,
  `visual_brief`, `visual_inspect`, `visual_diff`, `visual_annotate`,
  `visual_unannotate`, `visual_watch_when`, `visual_watch_status`,
  `visual_watch_stop`, `visual_wait` and `visual_clear`.
- Visual worlds are opt-in and stop with daemon shutdown. Existing input,
  window, UIA, draft, stage, watcher and screenshot behaviour remains intact.
- The resident visual thread now runs below normal priority, yields while
  interactive RPCs or queued/running actions need the daemon, and backs off
  geometrically on unchanged scenes up to `idle_interval_s`. Active watchers
  keep the base interval, and `events`/`visual_wait` retain background sampling.

## 0.3.0 - 2026-12-30

### Performance

- Replaced full-screen zero-frame scans with an exact coarse-sample fast path,
  falling back to the full scan only when the sample is zero.
- Removed JPEG Huffman optimization, which added latency without a useful size
  benefit for model-facing UI screenshots.
- Snapshot and watcher capture now copy only the requested ROI under the camera
  lock, then perform PIL/NumPy encoding or fingerprinting after releasing it.
- Fingerprint extraction avoids a redundant source array copy. Watchers use
  contiguous NumPy buffers, a precomputed reference comparator, and vectorized
  frame-difference calculations.
- `wait_watch` waits on the watcher condition variable instead of polling every
  40 ms.
- `window_hwnd` lookups use a validated direct Win32 path instead of describing
  every visible top-level window. Drag resolves its bound window once for both
  endpoints.
- The local TCP endpoints use `TCP_NODELAY`, and the CLI sends one normal RPC
  instead of a preflight `ping` followed by the real request.

### Reliability

- Async action jobs are serialized across their full lifecycle, preventing two
  requests from interleaving physical mouse/keyboard input or telemetry.
- `scroll` with `steps: 0` is a true no-op; it no longer emits one unintended
  wheel notch.
- Constant fingerprints with different luminance now report correlation `0.0`
  instead of a false `1.0`.
- Snapshot encoding options, fingerprint grid size, and request body shape are
  validated with structured errors before expensive work starts.
- Oversized, malformed, non-object, and unauthenticated requests receive
  structured JSON errors where a response can be written.
- Daemon and standalone desktop-control shutdown now release the DXGI camera;
  changing camera output index releases the previous camera first.
- Temporary batch stage overrides restore the complete previous stage state.

### Compatibility

- Existing RPC method names and normal parameters remain supported. The version
  reported by the daemon, CLI, and package is now `0.3.0`.
