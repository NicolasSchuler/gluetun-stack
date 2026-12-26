#!/usr/bin/env python3

"""Parallel stdlib runner for the offline unittest suite.

Fans out individual test methods across worker processes while keeping full
unittest compatibility. Usage:

    python3 tests/run_tests.py
    TEST_CONTAINER_ENGINE=docker python3 tests/run_tests.py \\
        test_checker test_lifecycle test_monitor test_compose
"""

from __future__ import annotations

import concurrent.futures
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def _iter_tests(suite: unittest.TestSuite) -> list[tuple[str, int]]:
    import inspect

    items: list[tuple[str, int]] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            items.extend(_iter_tests(item))
        else:
            weight = 1
            method_name = getattr(item, "_testMethodName", "")
            method = getattr(item, method_name, None) if method_name else None
            if method is not None:
                try:
                    lines, _ = inspect.getsourcelines(method)
                    source = "".join(lines)
                    # Weight multi-invocation and loop-heavy tests higher so
                    # Longest-Processing-Time-First scheduling starts them at t=0.
                    weight = len(lines) + 25 * (
                        source.count("run_connection_checker(")
                        + source.count("run_monitor(")
                        + source.count("run_script(")
                        + source.count("run_preflight(")
                        + source.count("run_sync(")
                        + source.count("_run_cli(")
                        + source.count("build_spawn_project(")
                        + source.count("prepare_stop(")
                        + source.count("subprocess.run(")
                        + source.count("for ")
                    )
                    if "ProductionHelperTests" in item.id():
                        weight += 200
                except (OSError, TypeError):
                    weight = 1
            items.append((item.id(), weight))
    return items


def _run_one(test_id: str) -> tuple[str, bool, str, float]:
    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))
    start = time.monotonic()
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromName(test_id)
    buffer = io.StringIO()
    runner = unittest.TextTestRunner(stream=buffer, verbosity=1)
    result = runner.run(suite)
    elapsed = time.monotonic() - start
    return test_id, result.wasSuccessful(), buffer.getvalue(), elapsed


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    verbose = False
    jobs: int | None = None
    targets: list[str] = []
    index = 0
    while index < len(raw):
        arg = raw[index]
        if arg in ("-v", "--verbose"):
            verbose = True
        elif arg in ("-j", "--jobs"):
            index += 1
            if index >= len(raw):
                print(
                    "run_tests.py: --jobs requires a positive integer", file=sys.stderr
                )
                return 2
            jobs = int(raw[index])
        elif arg.startswith("--jobs="):
            jobs = int(arg.split("=", 1)[1])
        elif arg in ("-h", "--help"):
            print(
                "Usage: run_tests.py [-v] [-j N] [test_module_or_id ...]\n"
                "Runs the unittest suite in parallel across CPU cores."
            )
            return 0
        else:
            targets.append(arg)
        index += 1

    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))
    loader = unittest.TestLoader()
    if targets:
        suite = loader.loadTestsFromNames(targets)
    else:
        suite = loader.discover(str(TESTS_DIR))

    weighted_tests = _iter_tests(suite)
    if not weighted_tests:
        print("No tests found.", file=sys.stderr)
        return 1

    # Longest-Processing-Time-First scheduling starts multi-case and
    # production-helper tests at t=0 across all modules to prevent straggler tails.
    weighted_tests.sort(key=lambda entry: -entry[1])
    test_ids = [tid for tid, _ in weighted_tests]
    worker_count = jobs if jobs is not None else min(os.cpu_count() or 1, len(test_ids))
    if worker_count < 1:
        print("run_tests.py: --jobs must be at least 1", file=sys.stderr)
        return 2

    import support

    started = time.monotonic()
    failures: list[tuple[str, str]] = []
    completed = 0
    with tempfile.TemporaryDirectory(prefix="gluetun-test-shared-") as shared_dir:
        support.prepare_shared_cache(Path(shared_dir))
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=worker_count
        ) as pool:
            futures = [pool.submit(_run_one, test_id) for test_id in test_ids]
            for future in concurrent.futures.as_completed(futures):
                test_id, ok, output, elapsed = future.result()
                completed += 1
                if not ok:
                    failures.append((test_id, output))
                    if verbose:
                        print(f"FAIL {test_id} ({elapsed:.2f}s)", flush=True)
                elif verbose:
                    print(f"ok   {test_id} ({elapsed:.2f}s)", flush=True)
    total_elapsed = time.monotonic() - started
    for test_id, output in failures:
        print(f"\n=== FAILURE: {test_id} ===", file=sys.stderr)
        print(output, file=sys.stderr)

    status = "OK" if not failures else f"FAILED (failures={len(failures)})"
    print(
        f"Ran {completed} tests in {total_elapsed:.2f}s "
        f"({worker_count} workers)\n\n{status}"
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
