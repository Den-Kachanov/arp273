#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Mutation check of the unit tests

Usage: mutate.py <name> [--jobs N] [--only TEXT ...] [--tests FILE ...] [-k EXPR]
       (list of mutants: scripts/mutants/<name>.py)

--only runs the mutants whose name contains one of the given texts (after a change to a few lines);
the full list must still pass before a module counts as checked
--tests runs the named test files instead of the list's TEST (to show that one test file alone kills
every mutant), -k replaces the list's KEXPR

A copy of rtl/ and tb/ is made in a temporary directory. Each mutant is one textual change
of one RTL file; the tests of that module run against the changed copy. A mutant is
"killed" when the tests fail. A survivor is either a gap in the tests or an equivalent
mutant (a change that cannot alter behaviour); equivalent mutants are listed in the file
with the reason, anything else that survives makes the script exit with 1

First the tests run once on the unchanged copy (the baseline): if they fail there, no mutant result would mean
anything and the script stops. Only a test failure (pytest exit code 1) counts as a kill; a pytest error (no
tests collected, an internal or usage error) or a run longer than --timeout (default: 10 times the baseline,
at least 5 minutes) is reported apart and makes the script exit with 1

A mutants file defines:
    RTL         RTL file to change, relative to the repo root
    TEST        test file (or list of files) that must kill the mutants, relative to the repo root
    KEXPR       optional pytest -k expression (for example "64" to run XLEN = 64 only)
    MUTANTS     list of (name, old text, new text); old text must occur exactly once
    EQUIVALENT  optional dict: mutant name -> why it cannot change behaviour
"""

import argparse
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# the tests need cocotb and pytest from the project virtualenv, whatever Python started this script
VENV_PYTHON = REPO / ".venv" / "bin" / "python"
PYTHON = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
IGNORE = shutil.ignore_patterns("sim_build", "__pycache__", "*.pyc")


def load(name):
    """Import scripts/mutants/<name>.py"""
    path = REPO / "scripts" / "mutants" / f"{name}.py"
    if not path.exists():
        names = sorted(p.stem for p in (REPO / "scripts" / "mutants").glob("*.py"))
        sys.exit(f"mutate: no {path.name}; available: {', '.join(names)}")
    spec = importlib.util.spec_from_file_location(f"mutants_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_one(work, mod, tests, kexpr, timeout, index, name, old, new):
    """Build a private copy with one mutant and run the tests;
    return (name, "killed" | "survived" | "build" | "error" | "timeout")"""
    copy = work / f"m{index}"
    for d in ("rtl", "tb"):
        shutil.copytree(REPO / d, copy / d, ignore=IGNORE)
    target = copy / mod.RTL
    target.write_text(target.read_text().replace(old, new))
    cmd = [PYTHON, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *(str(copy / t) for t in tests)]
    if kexpr:
        cmd += ["-k", kexpr]
    try:
        res = subprocess.run(cmd, cwd=copy, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return name, "timeout"
    finally:
        shutil.rmtree(copy, ignore_errors=True)
    if res.returncode == 0:
        return name, "survived"
    # a mutant that does not even build says nothing about the tests
    if "%Error" in res.stdout + res.stderr and "Exiting due to" in res.stdout + res.stderr:
        return name, "build"
    # 1: tests failed; anything else is pytest itself failing (interrupted, internal error, nothing collected)
    return name, "killed" if res.returncode == 1 else "error"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="mutants file name without .py")
    ap.add_argument("--jobs", type=int, default=2, help="mutants tested in parallel (default 2)")
    ap.add_argument("--only", nargs="+", help="run only the mutants whose name contains one of these texts")
    ap.add_argument("--tests", nargs="+", help="test files to run instead of the list's TEST")
    ap.add_argument("-k", dest="kexpr", help="pytest -k expression instead of the list's KEXPR")
    ap.add_argument("--timeout", type=int, help="seconds per mutant (default: 10 times the baseline, at least 300)")
    args = ap.parse_args()

    mod = load(args.name)
    if args.tests:
        tests = list(args.tests)
    else:
        tests = [mod.TEST] if isinstance(mod.TEST, str) else list(mod.TEST)
    kexpr = args.kexpr if args.kexpr is not None else getattr(mod, "KEXPR", None)
    source = (REPO / mod.RTL).read_text()
    equivalent = getattr(mod, "EQUIVALENT", {})

    jobs = []
    for i, (name, old, new) in enumerate(mod.MUTANTS):
        if source.count(old) != 1:
            sys.exit(f"mutate: '{name}': the old text occurs {source.count(old)} times in {mod.RTL}, expected 1")
        if old == new:
            sys.exit(f"mutate: '{name}': the mutant does not change anything")
        if args.only and not any(t in name for t in args.only):
            continue
        jobs.append((i, name, old, new))

    unexplained = []
    broken = []
    # the copies and their builds (GBs) go to build/tmp on disk: /tmp may be a tmpfs, which takes RAM
    (REPO / "build" / "tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mutate_", dir=REPO / "build" / "tmp") as tmp, \
            ThreadPoolExecutor(args.jobs) as pool:
        t0 = time.monotonic()
        _, base = run_one(Path(tmp), mod, tests, kexpr, None, -1, "baseline", "", "")
        if base != "survived":
            sys.exit(f"mutate: the tests fail on the unchanged RTL ({base}): fix them before checking mutants")
        timeout = args.timeout or max(300, int(10 * (time.monotonic() - t0)))
        print(f"  baseline   passes in {time.monotonic() - t0:.0f} s; timeout per mutant {timeout} s")
        futures = [pool.submit(run_one, Path(tmp), mod, tests, kexpr, timeout, *j) for j in jobs]
        killed = 0
        for f in futures:
            name, status = f.result()
            if status == "build":
                print(f"  BUILD ERROR {name}: the mutant does not compile, fix the mutant")
                broken.append(name)
            elif status in ("error", "timeout"):
                print(f"  {status.upper():<10} {name}: neither a kill nor a survivor, look at it")
                broken.append(name)
            elif status == "killed":
                killed += 1
                print(f"  killed     {name}")
            elif name in equivalent:
                print(f"  equivalent {name}: {equivalent[name]}")
            else:
                print(f"  SURVIVED   {name}")
                unexplained.append(name)

    print(f"{args.name}: {len(jobs)} mutants, {killed} killed, "
          f"{len(jobs) - killed - len(unexplained) - len(broken)} equivalent, "
          f"{len(unexplained)} survived, {len(broken)} do not build, error or time out")
    return 1 if unexplained or broken else 0


if __name__ == "__main__":
    sys.exit(main())
