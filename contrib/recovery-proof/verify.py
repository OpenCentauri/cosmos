# SPDX-License-Identifier: GPL-3.0-only
"""Type-check the Lean certificate and verify the shipped Python decision block."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess


HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[1] / "meta-opencentauri/recipes-apps/moonraker/files/recovery_clearance.py"
EXPECTED = {
    "Recovery.box_certificate_sound",
    "Recovery.padded_translation_bounds",
    "Recovery.fixed_axis_inactive",
    "Recovery.outward_bounds_enclose",
    "Recovery.travel_is_convex",
    "Recovery.unknown_z",
    "Recovery.clear_requires_trust_and_checks",
    "Recovery.route_checks_all",
    "Recovery.route_certificate_sound",
}
AXIOMS = {"propext", "Classical.choice", "Quot.sound"}


def run_lean(executable, *args):
    result = subprocess.run([executable, *args], cwd=HERE, check=True, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return result.stdout


def verify(executable):
    version = run_lean(executable, "--version").strip()
    pin = (HERE / "lean-toolchain").read_text(encoding="ascii").strip()
    if f"version {pin.split(':')[1].removeprefix('v')}," not in version:
        raise ValueError(f"Expected the pinned Lean release {pin}. Got {version}.")
    output = run_lean(executable, "-j1", "--run", "Recovery.lean")
    audits, divider, kernel_body = output.partition("\ndef projection_separates(")
    if not divider:
        raise ValueError("Lean did not emit the decision kernel.")
    checked = {}
    for line in audits.splitlines():
        match = re.fullmatch(r"'([^']+)' (?:depends on axioms: \[([^\]]*)\]|does not depend on any axioms)", line)
        if not match:
            raise ValueError(f"Unexpected Lean output: {line}")
        theorem, raw_axioms = match.groups()
        axioms = raw_axioms.split(", ") if raw_axioms else []
        if theorem in checked or not set(axioms) <= AXIOMS:
            raise ValueError(f"Invalid audit for {theorem}: {axioms}")
        checked[theorem] = axioms
    if checked.keys() != EXPECTED:
        raise ValueError("Lean did not audit exactly the expected theorems.")
    emitted = divider.removeprefix("\n") + kernel_body
    runtime = RUNTIME.read_text(encoding="utf-8")
    if runtime.count("# BEGIN LEAN KERNEL\n") != 1 or runtime.count("# END LEAN KERNEL\n") != 1:
        raise ValueError("Expected exactly one marked Python kernel.")
    shipped = runtime.partition("# BEGIN LEAN KERNEL\n")[2].partition("# END LEAN KERNEL\n")[0]
    if shipped != emitted:
        raise ValueError("Python decision block differs from the Lean output:\n" + emitted)
    return {
        "lean": version,
        "proof_sha256": sha256((HERE / "Recovery.lean").read_text(encoding="utf-8").encode()).hexdigest(),
        "python_kernel_sha256": sha256(emitted.encode()).hexdigest(),
        "theorems": checked,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lean", default="lean", help="Path to the pinned Lean executable")
    args = parser.parse_args()
    try:
        report = verify(args.lean)
    except subprocess.CalledProcessError as error:
        parser.exit(1, error.stdout)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
