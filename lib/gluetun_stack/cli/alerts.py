"""`gluetun-stack alerts test`: send a harmless alert to see that it arrives."""

from __future__ import annotations

import json
from pathlib import Path

from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.errors import UsageError
from gluetun_stack.safety_alerts import alert_config, send_safety_alert

TEST_MESSAGE = "This is a test. Alerts about leaks and shutdowns arrive like this."


def manage_alerts(state_dir: Path, argv: list[str]) -> int:
    """Send one test alert through the saved webhook."""
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack alerts test [--json]\n\n"
            "Send a test alert to your phone or chat, using the webhook saved for\n"
            "finished downloads. Real alerts are only sent when this is on:\n\n"
            "  gluetun-stack config set --safety-alert-webhook on"
        )
        return 0
    if argv[0] != "test":
        raise ValueError("alerts knows one action: test")
    for item in argv[1:]:
        if item != "--json":
            raise UsageError(f"unknown alerts option: {item}")
    result = send_safety_alert(state_dir, "test", TEST_MESSAGE, even_if_off=True)
    try:
        enabled = alert_config(state_dir)["enabled"]
    except ValueError:
        enabled = False
    if "--json" in argv:
        payload = {"schema_version": SCHEMA_VERSION, "enabled": enabled, **result}
        print(json.dumps(payload, indent=2, sort_keys=True))
    elif result["status"] == "ok":
        print("PASS: the test alert was sent")
        if not enabled:
            print(
                "NOTE: real alerts are off; switch them on with "
                "gluetun-stack config set --safety-alert-webhook on"
            )
    else:
        print(f"FAIL: the test alert was not sent: {result['error']}")
    return 0 if result["status"] == "ok" else 1
