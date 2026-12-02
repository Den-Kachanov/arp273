# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Check that every mutant in scripts/mutants still applies to its RTL: the old text occurs exactly once and the
mutant changes it. Needs no simulator (CI runs it), so a mutation list cannot silently go stale after an RTL edit"""

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    bad = 0
    total = 0
    for path in sorted((REPO / "scripts" / "mutants").glob("*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        source = (REPO / mod.RTL).read_text()
        for name, old, new in mod.MUTANTS:
            total += 1
            n = source.count(old)
            if n != 1:
                print(f"{path.name}: '{name}': the old text occurs {n} times in {mod.RTL}, expected 1")
                bad += 1
            elif old == new:
                print(f"{path.name}: '{name}': the mutant does not change anything")
                bad += 1
    print(f"mutants: {total} checked, {bad} stale")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
