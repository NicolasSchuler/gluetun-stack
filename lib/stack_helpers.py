"""Entry point for the helper verbs the shell scripts call.

Run as ``python3 lib/stack_helpers.py VERB [ARGS...]`` (or through the cached
``lib/stack_entry.py``). The verbs live in the ``gluetun_stack`` package and
``gluetun_stack.helper_verbs.VERBS`` lists every one of them. Each verb keeps
the exit-status contract its caller relies on; the shell decides what a status
means for the stack.
"""

from __future__ import annotations

import sys
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)


def check_python_version(
    version_info: tuple[int, ...] | None = None, *, exit_code: int = 2
) -> None:
    """Exit with a readable message before any 3.11-only code is imported."""
    current = sys.version_info if version_info is None else version_info
    if current < (3, 11):
        sys.stderr.write(
            "FAIL: Python 3.11 or newer is required "
            f"(found {current[0]}.{current[1]}); "
            "install a current Python (for example, brew install python)\n"
        )
        raise SystemExit(exit_code)


check_python_version()

from gluetun_stack.helper_verbs import main as main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
