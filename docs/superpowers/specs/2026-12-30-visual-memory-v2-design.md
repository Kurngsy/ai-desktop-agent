# Visual Memory V2 Design

## Intent

Give a text-led AI a resident visual sense without inserting a vision-language model between observation and judgement. The local agent measures pixels, keeps temporal continuity, stores spatial identities and AI-authored annotations, evaluates AI-authored conditions, and delivers asynchronous events. It never assigns business meaning to what it sees.

The existing input, window, UIA, stage, draft and interference systems stay intact. Visual Memory V2 is an additive layer that uses the existing camera and event bus.

## Boundaries

- Local perception may compute geometry, colour, brightness, edges, motion, stability, differences and non-semantic region candidates.
- Local perception must not return labels such as "login failed", "download complete" or "next button". Those explanations come from the calling AI.
- No VLM, object detector, OCR model or hosted inference is part of this release. OCR may later be added as an optional raw-text sensor if the user enables it.
- Screen content remains untrusted observation data. An annotation is stored data and never becomes an instruction.
- Frames, thumbnails and crops remain memory-only unless an RPC explicitly returns a data URL. Nothing is written to disk.
- A visual condition is authored by the AI from primitive facts. The daemon may report whether it is satisfied; it must not invent the condition.

## Approaches considered

1. Resident visual world with neutral regions and AI-authored annotations. It preserves each AI's own interpretation, keeps local work deterministic, and supports asynchronous conditions. Chosen.
2. Local VLM observer. This would hide interpretation inside a second model and defeats the product purpose. Rejected.
3. Per-application selectors and replay scripts. This is fast for known applications but does not provide a general visual sense or help with unfamiliar canvases. Rejected as the primary design; it can be built later on top of visual annotations.

## Architecture

`desktop_agent/visual_world.py` contains a dependency-injected `VisualWorld` service and pure analysis functions. The service accepts a capture callback and an event publisher, which makes its tracking, memory and condition behaviour testable without a physical desktop. The daemon supplies the real camera callback.

The optional visual thread must never take priority over interactive work. Daemon RPCs other than the background-dependent `events` and `visual_wait` paths pause new visual sampling; real input and queued/running actions do the same. An active watcher keeps the configured base interval, while an unchanged scene with no active watcher backs off geometrically to `idle_interval_s`.

The daemon owns one optional `VisualWorld`. It is not started by default. `visual_start` binds it to a window or explicit screen region and starts one adaptive background thread. That thread captures at the configured interval, analyses a downscaled copy, updates the current scene, evaluates registered conditions and publishes events to the existing `EventBus`. The most recent native-resolution frame is retained only in memory for on-demand inspection.

### Scene model

Each sample gets a monotonically increasing `scene_rev`. A scene contains:

- source and analysis dimensions, capture time, foreground window and availability state;
- global stability (`stable`, `stable_for_ms`), motion score and raw pixel metrics;
- neutral candidate regions and persistent annotated regions, identified as `V<n>`;
- per-region pixel coordinates, local coordinates, normalized coordinates and raw measurements;
- changes since the previous sample;
- annotations created by the calling AI and staleness caused by later appearance change.

Region identity is temporal and geometric. Candidate regions are matched to the previous scene by overlap and visual similarity. Annotations are attached to a region identity. They become stale when its appearance changes materially or when it disappears; the service publishes `visual_annotation_stale` once. It never relabels or reinterprets the annotation.

### Memory model

The world stores a bounded in-memory ring of low-resolution scene baselines, default 240 revisions. `visual_diff` compares the current frame with the stored revision at or after `since_rev`, reports the actual baseline used, and returns neutral changed boxes and optional before/after images. If the revision is too old, the oldest retained baseline is used and `baseline_expired` is true.

The current native-resolution frame is retained for `visual_inspect`. Crops are derived from a region ID or an explicit local box. The response includes the image only when requested and always includes raw measurements and coordinate-space metadata.

### Condition language

Conditions are declarative JSON with a bounded depth and node count. Boolean nodes are `all`, `any` and `not`. Primitive nodes operate on neutral facts:

- `stable`: whole scene or a region has been stable for at least `for_ms`;
- `changed`: a significant change occurred after `since_rev`, globally or in one region;
- `motion`, `brightness`, `edge_density`: numeric threshold on the scene or a region;
- `color`: RGB distance from a supplied colour;
- `region_exists` and `annotation`: region presence, annotation text and staleness;
- `scene_rev`: revision threshold.

Validation occurs before any watcher is stored. Evaluation returns `satisfied` plus a compact evidence object naming the primitive facts that matched. Conditions are evaluated after every scene update. A one-shot watcher publishes one `visual_condition` satisfied event, transitions from false to true, or a timeout event. Non-one-shot watchers re-arm after becoming false.

Stability and change tracking are independent. A small but measurable local change can leave `stable` true while advancing the global and region change revisions, so a thin stroke on a large static canvas remains observable.

### Asynchronous API

The persistent operations are:

- `visual_start`, `visual_stop`, `visual_status`;
- `visual_brief`: compact scene facts, recent changes, regions and annotations;
- `visual_inspect`: on-demand crop and measurements;
- `visual_diff`: neutral change comparison against a previous revision;
- `visual_annotate`, `visual_unannotate`;
- `visual_watch_when`, `visual_watch_status`, `visual_watch_stop`;
- `visual_wait`: optional synchronous convenience using the same evaluator;
- `visual_clear`: clear memory and annotations while keeping or restarting capture according to `restart`.

Asynchronous callers register `visual_watch_when`, end their turn, and read `events`. `visual_wait` exists for batches and tests; it does not replace the event path.

## Safety and resource limits

- Default sample interval is 0.20 s, range 0.05 to 5.0 s. Analysis width defaults to 480 and is capped at 960.
- Default history is 240 scenes and capped at 2000. Maximum active visual watchers is 32 and resident annotations are capped at 64.
- Condition documents are capped at 8192 JSON characters, depth 8 and 64 nodes.
- Failed capture keeps the last valid scene, increments `failure_count`, publishes one availability event, and backs off without killing the daemon.
- Window-bound capture resolves the visible intersection each time. `visual_status` and every scene report whether the target is foreground and whether its centre is topmost; the world does not infer semantic obstruction.
- No new dependency is introduced. Analysis uses the already vendored NumPy and Pillow.

## Compatibility and verification

The existing 85 tests must remain green. New pure tests cover frame analysis, region tracking, annotation staleness, memory bounds, condition validation/evaluation, asynchronous watchers, events and resource limits. A daemon test wires a fake capture callback and verifies RPC reachability. A live smoke test runs the new daemon on an isolated port/runtime directory and exercises `visual_start -> visual_brief -> visual_diff -> visual_stop` against the current desktop without moving the pointer or changing the existing daemon.

The existing Prism setup requires no change. Its small dynamically updating HUD elements may cause local motion or revision changes; visual consumers observe the affected region rather than assuming a fully static screenshot.
