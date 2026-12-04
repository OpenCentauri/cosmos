# CC1 recovery clearance proofs

This contribution verifies the geometric decision shared by the bare-plate route and the nominal COSMOS optical Home All trace. The printer uses the small Python decision block emitted by Lean and standard-library exact arithmetic for diagonal checks. The firmware build has no Lean dependency.

## Check the contribution

Run from the repository root with Python 3 and the pinned Lean toolchain. Elan will select the pin in this directory. For a standalone Lean distribution, pass `--lean /path/to/lean`.

```sh
python3 contrib/recovery-proof/verify.py
python3 -B -m unittest discover -s tests -v
```

The verifier type-checks [Recovery.lean](Recovery.lean), rejects unexpected axiom dependencies, and compares the generated decision block byte for byte after newline normalization with `recovery_clearance.py`. It prints machine-readable output with theorem and source hashes. [verification.json](verification.json) records the contribution's checked proof run. The Python suite tests the shipped adapters, including a 1,024-case comparison against an independent exact closed-slab oracle.

## Guarantees

| Lean theorem | Meaning for Recovery Preview |
| --- | --- |
| `padded_translation_bounds` | Translating a rectangular body can overlap the padded obstacle only inside the calculated forbidden interval on each axis. |
| `fixed_axis_inactive` | The fixed gantry X position must overlap the obstacle in X before Y or Z can produce a collision. |
| `outward_bounds_enclose` | Widening either endpoint of a forbidden interval preserves containment. |
| `box_certificate_sound` | A strict projection separating both endpoints from a closed box separates the entire straight segment. Face, edge, and corner contact counts as blocked. |
| `travel_is_convex` | A straight segment between two in-bounds waypoints stays within rectangular travel. |
| `route_certificate_sound` | Every supplied segment and obstacle pair is certified if the route is clear. |
| `unknown_z` and `clear_requires_trust_and_checks` | A clear verdict requires explicit physical Z trust, successful travel checks, and separation. Missing trust returns unknown. |

The arithmetic proof uses integers. Every finite input to the Python check is a binary rational, and each exact projection can be written using a positive common denominator. Nonnegative integer endpoint weights represent every rational point reached during a move. A collision at a real-valued interpolant would also have a rational witness. Each slab constrains the segment parameter to a closed interval with rational endpoints, and any nonempty intersection of those intervals contains a rational point.

The runtime tries box-axis projections first. For diagonal moves, it also tries perpendiculars from the segment direction and box edge axes using `Fraction`. A certificate can use any normal that passes the verified test. The choice of candidates affects whether a certificate is found. A missing separator counts as blocked. For the fixed-X gantry, the modeled obstacles span all nozzle X positions wherever the fixed axis overlaps, so perpendiculars involving that unbounded dimension cannot certify separation.

## What the conclusion depends on

The model assumes each box encloses its physical component or obstacle and all waypoints and motion share the supplied coordinate frame. The Python adapter supplies every segment and obstacle pair, calculates each projection, and rounds forbidden bounds outward after each floating subtraction or addition. The executable tests exercise that adapter and the CC1 macro and rail checks. The Lean proof carries the exact geometric implication and the decision rules. Python execution and the conversion from live Klipper values remain trusted parts of the integration.

The G28 verdict covers the recognized nominal optical sequence. It uses the modeled starting pose, the installed macro signatures, the live rectangular travel, and the endstop behavior represented by its waypoints. The caller must establish the physical Z reference independently. A stored checkpoint supplies no such reference, so the Moonraker recovery endpoints report unknown for G28. The test fixtures use known model coordinates to exercise the guarded calculation. The bare-plate planner checks every waypoint against travel and uses the same strict segment check.

The deposited envelope, measured gantry and printhead dimensions, plate shape and mesh interpolation supply model inputs. Hardware qualification still needs to establish those envelopes, clearance through sensorless homing retries and mechanical overshoot, and the physical position after a power cut. Recovery Preview is read-only. The existing staged-print path remains separate.
