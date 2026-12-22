"""Send leak and shutdown alerts to another device.

The monitor always notifies on this Mac, which doesn't help someone who left a
download running and walked away. With `SAFETY_ALERT_WEBHOOK_ENABLED=1` the same
alert also goes to the webhook that completion hooks use (ntfy, Pushover, Discord
or plain JSON).

Two rules hold here. The message is redacted before it leaves, because a verdict
can name addresses. And when the user routes webhooks through the shared proxy,
an alert never falls back to a direct connection: once the stack has stopped, the
proxy is gone and the alert is not delivered.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
import urllib.parse
from collections.abc import Collection, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from gluetun_stack.completion_hooks import (
    DEFAULT_WEBHOOK_FORMAT,
    WEBHOOK_SECRET_FILENAME,
    inspect_webhook_url_secret,
    parse_webhook_format,
    post_webhook,
    read_webhook_url_secret,
    resolve_proxy_url_for_webhook,
    sanitize_single_line,
    validate_webhook_url,
)
from gluetun_stack.diagnose_redact import (
    build_diagnostic_path_replacements,
    collect_local_secret_scrub_values,
    redact_diagnostic_text,
)
from gluetun_stack.dotenv import dotenv_lookup, parse_dotenv_raw
from gluetun_stack.verb_args import expect_args

ALERT_TIMEOUT_SECONDS = 8.0
MAX_ALERT_CHARACTERS = 400
USER_AGENT = "gluetun-stack-alerts/1"

# title, ntfy priority (1-5), ntfy tag, Pushover priority (1 ignores quiet hours)
SEVERITIES: dict[str, tuple[str, str, str, int]] = {
    "leak": ("VPN leak detected", "5", "rotating_light", 1),
    "error": ("Gluetun Stack stopped or failed", "4", "warning", 0),
    "warn": ("Gluetun Stack warning", "3", "warning", 0),
    "test": ("Gluetun Stack test alert", "3", "white_check_mark", 0),
}


def _switch(raw: dict[str, str], key: str) -> bool:
    value = (dotenv_lookup(raw, key) or "0").strip()
    if value not in ("0", "1"):
        raise ValueError(f"{key} must be 0 or 1")
    return value == "1"


def alert_config(state_dir: Path) -> dict[str, Any]:
    """Return the non-secret alert settings from .env and secrets/."""
    env_path = state_dir / ".env"
    raw = parse_dotenv_raw(env_path) if env_path.is_file() else {}
    secret = inspect_webhook_url_secret(state_dir)
    return {
        "enabled": _switch(raw, "SAFETY_ALERT_WEBHOOK_ENABLED"),
        "format": parse_webhook_format(
            dotenv_lookup(raw, "TORRENT_COMPLETE_WEBHOOK_FORMAT")
            or DEFAULT_WEBHOOK_FORMAT
        ),
        "via_proxy": _switch(raw, "TORRENT_COMPLETE_WEBHOOK_VIA_PROXY"),
        "url_configured": bool(secret["present"] and secret["permissions_ok"]),
    }


def build_alert_request(
    url: str,
    fmt: str,
    severity: str,
    message: str,
    *,
    secret_literals: Collection[str] = (),
    path_replacements: Sequence[tuple[str, str]] = (),
) -> tuple[str, bytes, dict[str, str]]:
    """Build one alert for a webhook format, with the message redacted."""
    title, ntfy_priority, ntfy_tag, pushover_priority = SEVERITIES[severity]
    text = sanitize_single_line(
        redact_diagnostic_text(
            message,
            path_replacements=path_replacements,
            secret_literals=secret_literals,
        ),
        max_len=MAX_ALERT_CHARACTERS,
    )
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    payload: dict[str, Any]
    if fmt == "ntfy":
        headers |= {
            "Content-Type": "text/plain; charset=utf-8",
            "Title": title,
            "Priority": ntfy_priority,
            "Tags": ntfy_tag,
        }
        return url, text.encode("utf-8"), headers
    if fmt == "discord":
        # Without this, "@everyone" in a message would notify a whole server.
        payload = {"content": f"**{title}:** {text}", "allowed_mentions": {"parse": []}}
    elif fmt == "pushover":
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        payload = {"title": title, "message": text, "priority": pushover_priority}
        payload |= {
            key: query[key][0] for key in ("token", "user", "device") if key in query
        }
        url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, "", "")
        )
    else:
        payload = {
            "event": "stack.alert",
            "severity": severity,
            "title": title,
            "message": text,
            "sent_at": _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    return url, json.dumps(payload, sort_keys=True).encode("utf-8"), headers


def send_safety_alert(
    state_dir: Path, severity: str, message: str, *, even_if_off: bool = False
) -> dict[str, Any]:
    """Send one alert and report what happened, without raising for a bad setup.

    `status` is "off", "ok" or "error".
    """
    try:
        config = alert_config(state_dir)
        if not config["enabled"] and not even_if_off:
            return {"status": "off"}
        url = read_webhook_url_secret(state_dir)
        if not url:
            return {
                "status": "error",
                "error": "no webhook address is saved in "
                f"secrets/{WEBHOOK_SECRET_FILENAME}",
            }
        proxy_url = None
        if config["via_proxy"]:
            proxy_url = resolve_proxy_url_for_webhook(state_dir)
            if proxy_url is None:
                return {
                    "status": "error",
                    "error": "webhooks are set to use the shared proxy, "
                    "but the proxy is off",
                }
        secret_literals: set[str] = set()
        path_replacements: list[tuple[str, str]] = []
        with suppress(OSError, ValueError):
            secret_literals = collect_local_secret_scrub_values(state_dir)
        with suppress(OSError, ValueError):
            path_replacements = build_diagnostic_path_replacements(
                state_dir, state_dir
            )
        target, body, headers = build_alert_request(
            validate_webhook_url(url),
            config["format"],
            severity,
            message,
            secret_literals=secret_literals,
            path_replacements=path_replacements,
        )
        return post_webhook(
            target,
            body,
            headers,
            fmt=config["format"],
            timeout=ALERT_TIMEOUT_SECONDS,
            proxy_url=proxy_url,
        )
    except (OSError, ValueError) as exc:
        redacted_err = redact_diagnostic_text(str(exc))
        return {
            "status": "error",
            "error": sanitize_single_line(redacted_err, max_len=160),
        }


def verb_safety_alert(raw: list[str]) -> int:
    """`safety-alert STATE_DIR SEVERITY MESSAGE`: exit 0 when sent or switched off."""
    state_dir, severity, message = expect_args("safety-alert", raw, 3)
    if severity not in SEVERITIES:
        raise ValueError("unknown alert severity")
    result = send_safety_alert(Path(state_dir), severity, message)
    if result["status"] == "error":
        print(result["error"], file=sys.stderr)
        return 1
    return 0
