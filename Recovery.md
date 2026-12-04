# Native CC1 recovery prototype

This worktree uses the upstream COSMOS recipes to package optional native recovery components on CC1. The installed Mainsail helper is a separate project. Neither recovery component is enabled by default.

## First native path

Kalico emits an in-process event on explicit layer changes. With `[cosmos_recovery_capture]` enabled, the CC1 capture module records one layer checkpoint in memory. It accepts only a Virtual SD marker with a forward file byte and a loaded file. It records the byte immediately after the marker, the reported layer, the commanded G-code position, and the modal flags. It clears the active checkpoint on reset or cancellation and clears all evidence on completion or a new file. An SD dispatch error is captured before COSMOS runs its cancellation cleanup. The failure record survives that cleanup. An SD error or Klippy shutdown emits one versioned record to Kalico's existing log and exposes it as a printer object. It does no per-layer disk writes, polling, extra process creation, or motion.

With `[print_recovery]` enabled in Moonraker, `GET /server/print_recovery` can validate the native capture when the latest job ended with an SD print error and Klipper remains ready in the same session. This also covers COSMOS recording the cleanup as a cancellation when a matching native dispatch error was captured. It matches the file, timestamps, byte, mode, and layer against Moonraker history and a one-pass G-code scan. The existing matching shutdown-log path remains available and returns a nominal deposited envelope for the geometry planner.

Native error and saved power-loss candidates are preview-only. Their physical Z is unknown. The staging endpoint still requires the verified shutdown-log path. The capture byte describes command dispatch and can be ahead of executed motion or deposition. Native records also report the loaded mesh profile name, G-code Z offset, heater targets and AFC-reported CANVAS lane at the event when those values are available. Those settings are for review.

## Optional CC1 outage recorder

The recorder is disabled by default. This prototype is intended for supervised bench qualification. The Kalico opt-in in `printer.cfg` is:

```ini
[cosmos_recovery_capture]
outage_enable: True
# outage_save_path: /data/cosmos_recovery_outage.json
```

The recorder uses the same two CC1 mainboard lines as the [community power-loss add-on](https://github.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/blob/32ce6a7d24d8f2afcea744e2042d4a77fc5aa120/power_loss.py). It verifies the board and GPIO controller, refuses to start alongside an active community power-loss module, and uses the kernel's exclusive GPIO handles. It enables supercapacitor charging on PC1 and listens for a sustained high event on PG0 after a 30-second charge window. It leaves the rail-control GPIO untouched.

On an outage during a print with a valid layer marker, it writes one bounded JSON record to the configured absolute path on the data volume. A short-lived writer flushes and replaces the file outside the Kalico reactor. There are no periodic writes. The Moonraker preview can read this record after a reboot when it matches the latest interrupted job. Saved community checkpoints remain supported for eligible jobs.

If Moonraker recorded a Klippy shutdown and the native outage record matches, the default GET shows the outage preview. Use `GET /server/print_recovery?source=shutdown-log` to ask for the independently verified shutdown-log preview and its staging token, when the logs support one.

## Supervised optical-first Z reference

Add `[cosmos_recovery_z]` to opt in on a CC1 test image. The module is separate from automatic capture and the Moonraker preview. With capture enabled too, new jobs can retain the effective optical trigger coordinate in the print's original machine frame. The checkpoint records whether this value was sampled at the event or at the last recorded layer. The optical datum can therefore survive a later `PROBE HOME=Z` rebase and can be reviewed after a restart. Older jobs may only have the configured endstop and saved mesh and offset. An old checkpoint still reports unknown physical Z.

Use these commands only while supervising a qualified CC1. Start at a stationary, confirmed bare-plate XY position with the mesh cleared. Confirm the clearance of the whole toolhead and gantry through each planned Z sweep. The measured minimum gap and the route's geometry are operator inputs. The commands use machine coordinates and leave XY and extrusion stationary.

```text
RECOVERY_HOME_Z GAP_MIN=<measured-lower-gap-mm> TRAVEL=<bounded-descent-mm> CONFIRM=BARE_PLATE_AND_CLEAR_SWEEP
RECOVERY_PROBE_BED EXPECTED_Z=<original-local-contact-z-mm> CONFIRM=CLEAN_NOZZLE_BARE_PLATE_AND_CLEAR_SWEEP
```

- **Optical first.** Both approaches use Kalico's native endstop stop handling. The command checks that the switch was open, seeks two repeatable edges, and keeps the backoff within the original sweep. The descent is capped at 12 mm and preserves at least 0.5 mm of the supplied bare-plate gap even if the switch fails. Optional `SWITCH_Z` restores the effective trigger coordinate from a verified original-job checkpoint. With the parameter omitted it uses the calibrated endstop in the current config. Evidence from a last-layer record needs corroboration if the frame could have changed after that marker. Only the Z axis can gain a homed reference.
- **Conditional bare-bed check.** Prepare the filament and clean the nozzle before starting the optical move. Use a qualified unload and cleaning route under supervision if travel is needed. The tap checks the actual nozzle temperature and target and requires the optical pose to be intact. Its downward travel ends at most 0.2 mm below the expected bare-plate contact, with no more than 8 mm of overall descent. It accepts two valid load-cell readings within 0.05 mm. Use the contact result to corroborate optical recovery. Add `APPLY=1` only when XY is homed and the expected contact is the original bed-plane coordinate for that location. That rebase is session-only. A failed sensor move clears Z trust. The deepest part of the tap needs its own confirmed whole-assembly clearance.

Moonraker's GET preview reports any current optical sample and last bare-bed reading under `live_z_reference`. The preview does not start a motion and still reports G28 clearance as unknown. After reference work, use the job's original mesh and G-code offset for any separately reviewed restart. A Z-only reference does not establish XY. Bench-test trigger repeatability across cold and hot conditions, load-cell behavior and the bounds before qualifying this sequence on hardware.

## Integration boundaries

- Add a frontend `Review recovery` offer using native Moonraker job history and ready events. Call the endpoint on request and keep movement and heating behind the existing physical checks.
- A Klippy shutdown clears the in-memory checkpoint on restart. The emitted native log record is evidence for a future restart adapter. The existing exact shutdown-log path is the current recovery route after restart.
- Qualify the GPIO identity, signal polarity, charging and durable write deadline on CC1 hardware. Verify the saved record across reboot and check how far command dispatch was ahead of deposition.
- Keep physical Z checks and the toolhead/gantry model in the preview. Bench-test actual hardware envelopes and homing before qualifying motion. The native API currently supplies evidence and the deposited envelope; it does not expose the full clearance dialog.

## Test locally

On Linux, run `python3 -B -m unittest discover -s tests -v` from the worktree. The tests use synthetic SD state, GPIO edges and G-code. They verify capture lifecycle, the native error and outage preview paths, community checkpoint compatibility, the atomic writer and staging isolation. The layer hook targets COSMOS's pinned Kalico revision. An image build and physical power-cut tests are required to qualify a release.

The [clearance proof contribution](contrib/recovery-proof/README.md) includes the Lean source, the checked axiom report, and a verifier for the small decision block used by the Python preview.
