# Visual Skills Evidence Demo

The demo launches a self-painted Tk window with no useful button automation ID,
then drives it entirely through the local visual tools:

1. detect the orange control from neutral pixel measurements;
2. create a manual `A1` region and reannotate it by region ID;
3. run a visual-click skill whose postcondition is anchored to
   `$last_input_rev`, brightness and stability;
4. let a local reflex launch a second note-only skill after the confirmed state
   remains stable beyond the main skill lifetime;
5. query both SHA-256 receipts and reannotate `A1` for the confirmed state;
6. save `A1` as a persistent visual map anchor, rank active focus regions, and
   build a timeline summary plus single-image history contact sheet;
7. close the showcase and remove all demo definitions.

0.9.0 also runs Visual Autopilot by default after the explicit demo visual
world is stopped; closing the showcase lets the follower return to its prior
right-side application and the low-overhead automatic world follows it. The
demo still uses an explicit world so timing and its captured history are
deterministic.

From `F:\cc\ai-desktop-agent`:

```powershell
F:\python38\python.exe -B demo\visual_skills_demo.py
```

To keep the JSON report and final screenshot:

```powershell
F:\python38\python.exe -B demo\visual_skills_demo.py --artifact-dir F:\cc\ai-desktop-agent\demo-output
```

The report includes receipt hashes, map metadata, temporal-memory counts and
active-vision reasons. The optional artifact directory receives the final
screenshot, report and `visual_skills_timeline.jpg`. The script restores the
previous stage configuration and closes the temporary showcase even when a
step fails. It does not write screenshots unless `--artifact-dir` is supplied;
the daemon itself always keeps captured images in memory only.
