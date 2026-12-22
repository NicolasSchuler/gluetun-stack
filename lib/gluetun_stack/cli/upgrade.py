"""`gluetun-stack upgrade-images`: guided image updates with rollback."""

from __future__ import annotations

import json
import os
import signal
import sys
from contextlib import suppress
from typing import TYPE_CHECKING

from gluetun_stack.cli.engine import (
    collect_container_inventory,
    compose_config_json,
    inspect_image_id_digest,
    inspect_image_state,
    probe_engine_running_containers,
    run_verified_engine_capture,
    tag_image_rollback,
)
from gluetun_stack.cli.restart import (
    STOP_NOT_CONFIRMED,
    UPGRADE_START_TIMEOUT_SECONDS,
    UPGRADE_STOP_TIMEOUT_SECONDS,
    classify_upgrade_failure,
    confirm_stack_stopped,
    handoff_monitor_after_upgrade,
    stream_lifecycle_script,
)
from gluetun_stack.compose import (
    active_stack_services,
    resolve_stack_topology,
    resolve_tracker_mode,
    verify_pinned_docker_version,
)
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import UsageError
from gluetun_stack.lifecycle import acquire_lifecycle_fd9, close_lifecycle_fd9
from gluetun_stack.progress import emit_progress_event
from gluetun_stack.qbt_policy import restore_qbt_config_files, snapshot_qbt_config_files
from gluetun_stack.runtime import runtime_load

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path
    from typing import Any


UPGRADE_PULL_TIMEOUT_SECONDS = 600


def _no_rollback() -> dict[str, Any]:
    return {
        "attempted": False,
        "tags_restored": False,
        "config_restored": None,
        "verified_running": False,
    }


def _upgrade_fail_result(
    stage: str,
    category: str,
    summary: str,
    hint: str,
    *,
    pull_only: bool,
    was_running: bool = False,
    profile: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "was_running": was_running,
        "pull_only": pull_only,
        "profile": profile,
        "images": [],
        "rollback": _no_rollback(),
        "failure": {
            "stage": stage,
            "category": category,
            "summary": summary,
            "hint": hint,
            "matched_lines": [],
        },
    }


def upgrade_images(
    code_dir: Path,
    state_dir: Path,
    *,
    pull_only: bool = False,
    emit_to: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Pull latest images, restart running stack under verification, or roll back."""
    monitor_disabled_by_caller = os.environ.get("MONITOR_DISABLE", "0") == "1"
    active_proc: list[subprocess.Popen[str] | None] = [None]
    interrupted_sig: list[int | None] = [None]

    def _on_signal(signum: int, _frame: Any) -> None:
        interrupted_sig[0] = signum
        proc = active_proc[0]
        if proc is not None and proc.poll() is None:
            with suppress(OSError, ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            if proc.poll() is None:
                with suppress(OSError):
                    proc.terminate()

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)

    fd9_held = False
    try:
        acquire_lifecycle_fd9(state_dir)
        fd9_held = True
    except (OSError, ValueError) as exc:
        return 1, _upgrade_fail_result(
            "lock",
            "lock_contention",
            str(exc),
            "Wait for the active stack operation to finish and retry.",
            pull_only=pull_only,
        )

    try:
        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)

        env_file = state_dir / ".env"
        if not env_file.is_file() or env_file.is_symlink():
            return 1, _upgrade_fail_result(
                "preflight",
                "config_missing",
                ".env is missing or unsafe",
                "Run `gluetun-stack init` or copy .env.example first.",
                pull_only=pull_only,
            )

        runtime_record = runtime_load(state_dir / ".runtime.json")
        if runtime_record is None:
            return 1, _upgrade_fail_result(
                "preflight",
                "runtime_missing",
                "no saved runtime in .runtime.json",
                "Run `./start-stack.sh` with your runtime flags first.",
                pull_only=pull_only,
            )

        engine = runtime_record["engine"]
        name = runtime_record["name"]
        endpoint = runtime_record["endpoint"]
        runtime_json = json.dumps(runtime_record, separators=(",", ":"))

        # Validate runtime security policy before pulling or stopping anything.
        if emit_to is not None:
            emit_to.write("Validating pinned container runtime...\n")
            emit_to.flush()
        status_probe = probe_engine_running_containers(
            engine, name, expected_endpoint=endpoint
        )
        if not status_probe[0]:
            return 1, _upgrade_fail_result(
                "preflight",
                "runtime_unavailable",
                f"pinned {engine} target ({name}) is unavailable or failed preflight",
                "Start the container VM and confirm it passes policy checks.",
                pull_only=pull_only,
            )
        docker_ver_err = verify_pinned_docker_version(
            run_verified_engine_capture, engine, name, endpoint
        )
        if docker_ver_err is not None:
            return 1, _upgrade_fail_result(
                "preflight",
                "docker_version",
                docker_ver_err,
                "Upgrade Docker Engine to 28.0 or newer.",
                pull_only=pull_only,
            )

        profile, proxy_enabled, proxy_port = resolve_stack_topology(
            env_file, environ={}
        )
        tracker_mode = resolve_tracker_mode(env_file, environ={})
        trackers_sync_enabled = profile == "full" and tracker_mode == "public"
        active_services = active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=trackers_sync_enabled,
        )
        vpn_mode = dotenv_value(env_file, "VPN_MODE") or "port-forwarding"
        upgrade_notes: list[str] = []
        if profile == "full" and tracker_mode == "private":
            upgrade_notes.append(
                "Private tracker reminder: private trackers may take days or "
                "weeks to whitelist a newly released qBittorrent version; check "
                "your tracker allowlists or roll back if needed."
            )
            if emit_to is not None:
                emit_to.write(f"Note: {upgrade_notes[0]}\n")
                emit_to.flush()

        compose_cfg = compose_config_json(code_dir, state_dir, runtime_record)
        if compose_cfg is None:
            return 1, _upgrade_fail_result(
                "preflight",
                "compose_config",
                "could not render Compose configuration",
                "Run `./stack-compose.sh config` to inspect the error.",
                pull_only=pull_only,
                profile=profile,
            )

        services_cfg = compose_cfg.get("services") or {}
        image_services: dict[str, list[str]] = {}
        image_order: list[str] = []
        for svc_name in active_services:
            svc_cfg = (
                services_cfg.get(svc_name) if isinstance(services_cfg, dict) else None
            )
            if not isinstance(svc_cfg, dict):
                continue
            img_ref = svc_cfg.get("image")
            if isinstance(img_ref, str) and img_ref:
                if img_ref not in image_services:
                    image_services[img_ref] = []
                    image_order.append(img_ref)
                image_services[img_ref].append(svc_name)

        # Capture current container image IDs & local tag state before pulling.
        containers = collect_container_inventory(
            code_dir, state_dir, runtime_record, active_services
        )
        running_by_service = {
            c["service"]: c for c in containers if c.get("running")
        }
        was_running = bool(running_by_service)

        before_map: dict[str, dict[str, Any]] = {}
        for img_ref in image_order:
            tag_state = inspect_image_state(engine, name, endpoint, img_ref)
            running_ids = [
                running_by_service[s]["image_id"]
                for s in image_services[img_ref]
                if s in running_by_service and running_by_service[s].get("image_id")
            ]
            rollback_id = running_ids[0] if running_ids else tag_state["id"]
            before_digest = (
                inspect_image_id_digest(engine, name, endpoint, rollback_id, img_ref)
                if rollback_id and rollback_id != tag_state["id"]
                else tag_state["digest"]
            )
            before_map[img_ref] = {
                "before_id": rollback_id,
                "before_digest": before_digest,
                "tag_id_before_pull": tag_state["id"],
                "running_ids": running_ids,
            }

        emit_progress_event("upgrade", "pull", "Pulling latest container images")
        if emit_to is not None:
            emit_to.write("Pulling latest container images...\n")
            emit_to.flush()
        pull_rc, pull_out = stream_lifecycle_script(
            code_dir / "stack-compose.sh",
            ["pull"],
            code_dir=code_dir,
            state_dir=state_dir,
            timeout=UPGRADE_PULL_TIMEOUT_SECONDS,
            emit_to=emit_to,
            isolated_process_group=True,
            active_proc_holder=active_proc,
        )
        if interrupted_sig[0] is not None:
            return 128 + interrupted_sig[0], _upgrade_fail_result(
                "pull",
                "interrupted",
                "image update interrupted during pull",
                "Running containers were left untouched.",
                pull_only=pull_only,
                was_running=was_running,
                profile=profile,
            )
        if pull_rc != 0:
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": was_running,
                "pull_only": pull_only,
                "profile": profile,
                "images": [],
                "rollback": _no_rollback(),
                "failure": classify_upgrade_failure(
                    pull_out, stage="pull", code_dir=code_dir, state_dir=state_dir
                ),
            }

        entries: list[dict[str, Any]] = []
        any_changed = False
        for img_ref in image_order:
            after_state = inspect_image_state(engine, name, endpoint, img_ref)
            before_info = before_map[img_ref]
            after_id = after_state["id"]
            running_drift = any(
                rid != after_id for rid in before_info["running_ids"]
            )
            changed = (
                after_id != before_info["before_id"]
                or running_drift
            )
            if changed:
                any_changed = True
            entries.append(
                {
                    "image": img_ref,
                    "services": image_services[img_ref],
                    "before_id": before_info["before_id"],
                    "before_digest": before_info["before_digest"],
                    "after_id": after_id,
                    "after_digest": after_state["digest"],
                    "changed": changed,
                }
            )

        if pull_only or not was_running:
            return 0, {
                "schema_version": SCHEMA_VERSION,
                "status": "pulled" if any_changed else "up_to_date",
                "was_running": was_running,
                "pull_only": pull_only,
                "profile": profile,
                "tracker_mode": tracker_mode,
                "notes": upgrade_notes,
                "images": entries,
                "rollback": {
                    "attempted": False,
                    "tags_restored": False,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": None,
            }

        if not any_changed:
            if emit_to is not None:
                emit_to.write(
                    "PASS: all running container images are already up to date\n"
                )
                emit_to.flush()
            return 0, {
                "schema_version": SCHEMA_VERSION,
                "status": "up_to_date",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "tracker_mode": tracker_mode,
                "notes": upgrade_notes,
                "images": entries,
                "rollback": {
                    "attempted": False,
                    "tags_restored": False,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": None,
            }

        # Ordered stop of the currently running stack.
        emit_progress_event("upgrade", "stop", "Stopping running stack")
        if emit_to is not None:
            emit_to.write("Stopping running stack before applying updated images...\n")
            emit_to.flush()
        stop_rc, stop_out = stream_lifecycle_script(
            code_dir / "stop-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            timeout=UPGRADE_STOP_TIMEOUT_SECONDS,
            emit_to=emit_to,
            isolated_process_group=True,
            active_proc_holder=active_proc,
        )
        if stop_rc not in (0, 2):
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": False,
                    "tags_restored": False,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": classify_upgrade_failure(
                    stop_out, stage="stop", code_dir=code_dir, state_dir=state_dir
                ),
            }

        # Snapshot qBittorrent config after ordered flush before new images start.
        qbt_snapshot: dict[str, bytes | None] | None = None
        if profile == "full":
            with suppress(OSError, ValueError):
                qbt_snapshot = snapshot_qbt_config_files(state_dir)

        if interrupted_sig[0] is not None:
            tags_restored = True
            for entry in entries:
                if (
                    entry["changed"]
                    and entry["before_id"]
                    and not tag_image_rollback(
                        engine, name, endpoint, entry["before_id"], entry["image"]
                    )
                ):
                    tags_restored = False
            return 128 + interrupted_sig[0], {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": tags_restored,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": {
                    "stage": "stop",
                    "category": "interrupted",
                    "summary": "image update interrupted before starting new images",
                    "hint": "Previous image tags were restored; stack remains stopped.",
                    "matched_lines": [],
                },
            }

        # Verified start on updated images (MONITOR_DISABLE=1 while FD 9 is held).
        emit_progress_event("upgrade", "start", "Starting updated stack and verifying")
        if emit_to is not None:
            emit_to.write("Starting updated stack and running live verification...\n")
            emit_to.flush()
        start_rc, start_out = stream_lifecycle_script(
            code_dir / "start-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            extra_env={"MONITOR_DISABLE": "1"},
            timeout=UPGRADE_START_TIMEOUT_SECONDS,
            emit_to=emit_to,
            isolated_process_group=True,
            active_proc_holder=active_proc,
        )

        failure_info: dict[str, Any] | None = None
        if start_rc == 0 and interrupted_sig[0] is None:
            if monitor_disabled_by_caller:
                return 0, {
                    "schema_version": SCHEMA_VERSION,
                    "status": "upgraded",
                    "was_running": True,
                    "pull_only": False,
                    "profile": profile,
                    "images": entries,
                    "rollback": {
                        "attempted": False,
                        "tags_restored": False,
                        "config_restored": None,
                        "verified_running": False,
                    },
                    "failure": None,
                }
            mon_ok, released, mon_err = handoff_monitor_after_upgrade(
                code_dir,
                state_dir,
                runtime_json=runtime_json,
                vpn_mode=vpn_mode,
                profile=profile,
                proxy_enabled=proxy_enabled,
                proxy_port=proxy_port,
                tracker_mode=tracker_mode,
                emit_to=emit_to,
            )
            if released:
                fd9_held = False
            if mon_ok:
                return 0, {
                    "schema_version": SCHEMA_VERSION,
                    "status": "upgraded",
                    "was_running": True,
                    "pull_only": False,
                    "profile": profile,
                    "tracker_mode": tracker_mode,
                    "notes": upgrade_notes,
                    "images": entries,
                    "rollback": {
                        "attempted": False,
                        "tags_restored": False,
                        "config_restored": None,
                        "verified_running": False,
                    },
                    "failure": None,
                }
            # Monitor failed its initial check on the upgraded stack: check if
            # containers are still intact; if not, re-acquire lock and roll back.
            post_containers = collect_container_inventory(
                code_dir, state_dir, runtime_record, active_services
            )
            all_running = bool(post_containers) and all(
                c.get("running") for c in post_containers
            )
            if all_running:
                return 0, {
                    "schema_version": SCHEMA_VERSION,
                    "status": "upgraded",
                    "was_running": True,
                    "pull_only": False,
                    "profile": profile,
                    "images": entries,
                    "rollback": {
                        "attempted": False,
                        "tags_restored": False,
                        "config_restored": None,
                        "verified_running": False,
                    },
                    "failure": {
                        "stage": "monitor",
                        "category": "monitor_not_ready",
                        "summary": mon_err or "monitor did not reach ready state",
                        "hint": "Check `.monitor/monitor.log` for details.",
                        "matched_lines": [],
                    },
                }
            failure_info = classify_upgrade_failure(
                mon_err or "monitor exited and tore down upgraded stack",
                stage="monitor",
                code_dir=code_dir,
                state_dir=state_dir,
            )
            if not fd9_held:
                try:
                    acquire_lifecycle_fd9(state_dir)
                    fd9_held = True
                except (OSError, ValueError) as exc:
                    return 1, {
                        "schema_version": SCHEMA_VERSION,
                        "status": "failed",
                        "was_running": True,
                        "pull_only": False,
                        "profile": profile,
                        "images": entries,
                        "rollback": _no_rollback(),
                        "failure": {
                            "stage": "rollback",
                            "category": "lock_contention",
                            "summary": (
                                "could not re-acquire lifecycle.guard for rollback: "
                                f"{exc}"
                            ),
                            "hint": (
                                "Wait for the active stack operation to finish and "
                                "check `gluetun-stack status`."
                            ),
                            "matched_lines": [],
                        },
                    }
        else:
            failure_info = classify_upgrade_failure(
                start_out,
                stage="verify",
                code_dir=code_dir,
                state_dir=state_dir,
            )

        # Confirm the failed/interrupted upgraded stack is stopped before
        # touching qBittorrent.conf or exiting on a failed tag rollback.
        stopped_before_rollback = confirm_stack_stopped(
            code_dir, state_dir, stream_fn=stream_lifecycle_script
        )
        if not stopped_before_rollback:
            failure_info["hint"] = STOP_NOT_CONFIRMED

        # Roll back changed image tags and qBittorrent config snapshot.
        if emit_to is not None:
            emit_to.write(
                "\nWARN: upgraded stack failed verification; rolling back images...\n"
            )
            emit_to.flush()
        tags_restored = True
        for entry in entries:
            if (
                entry["changed"]
                and entry["before_id"]
                and not tag_image_rollback(
                    engine, name, endpoint, entry["before_id"], entry["image"]
                )
            ):
                tags_restored = False

        config_restored: bool | None = None
        if qbt_snapshot is not None:
            config_restored = restore_qbt_config_files(state_dir, qbt_snapshot)

        if interrupted_sig[0] is not None:
            return 128 + interrupted_sig[0], {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": tags_restored,
                    "config_restored": config_restored,
                    "verified_running": False,
                },
                "failure": failure_info,
            }

        if not tags_restored or not stopped_before_rollback:
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": tags_restored,
                    "config_restored": config_restored,
                    "verified_running": False,
                },
                "failure": failure_info,
            }

        rb_rc, _ = stream_lifecycle_script(
            code_dir / "start-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            extra_env={"MONITOR_DISABLE": "1"},
            timeout=UPGRADE_START_TIMEOUT_SECONDS,
            emit_to=emit_to,
            isolated_process_group=True,
            active_proc_holder=active_proc,
        )
        if rb_rc == 0:
            if not monitor_disabled_by_caller:
                _, released, _ = handoff_monitor_after_upgrade(
                    code_dir,
                    state_dir,
                    runtime_json=runtime_json,
                    vpn_mode=vpn_mode,
                    profile=profile,
                    proxy_enabled=proxy_enabled,
                    proxy_port=proxy_port,
                    tracker_mode=tracker_mode,
                    emit_to=emit_to,
                )
                if released:
                    fd9_held = False
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "rolled_back",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": True,
                    "config_restored": config_restored,
                    "verified_running": True,
                },
                "failure": failure_info,
            }
        if not confirm_stack_stopped(code_dir, state_dir):
            failure_info["hint"] = STOP_NOT_CONFIRMED
        return 1, {
            "schema_version": SCHEMA_VERSION,
            "status": "failed",
            "was_running": True,
            "pull_only": False,
            "profile": profile,
            "images": entries,
            "rollback": {
                "attempted": True,
                "tags_restored": True,
                "config_restored": config_restored,
                "verified_running": False,
            },
            "failure": failure_info,
        }
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        if fd9_held:
            close_lifecycle_fd9()


def _format_upgrade_result_human(result: dict[str, Any]) -> str:
    lines = [f"Image update status: {result['status']}"]
    for img in result.get("images") or []:
        before = img.get("before_digest") or img.get("before_id") or "absent"
        after = img.get("after_digest") or img.get("after_id") or "absent"
        marker = "changed" if img.get("changed") else "unchanged"
        lines.append(f"  - {img['image']} ({marker}): {before} -> {after}")
    failure = result.get("failure")
    if isinstance(failure, dict):
        lines.append(
            f"FAIL: [{failure.get('category', 'unknown')}] {failure.get('summary', '')}"
        )
        if failure.get("hint"):
            lines.append(f"Hint: {failure['hint']}")
        for line in failure.get("matched_lines") or []:
            lines.append(f"  {line}")
    rb = result.get("rollback")
    if isinstance(rb, dict) and rb.get("attempted"):
        lines.append(
            "Rollback: "
            f"tags_restored={rb.get('tags_restored')} "
            f"config_restored={rb.get('config_restored')} "
            f"verified_running={rb.get('verified_running')}"
        )
    for note in result.get("notes") or []:
        lines.append(f"Note: {note}")
    return "\n".join(lines) + "\n"


def manage_upgrade_images(
    code_dir: Path, state_dir: Path, argv: list[str]
) -> int:
    """`gluetun-stack upgrade-images`: pull, then a verified restart if running.

    0 on success; 1 on failure, rolling back if post-upgrade checks fail;
    128+N after signal N.
    """
    pull_only = False
    as_json = False
    for arg in argv:
        if arg in ("-h", "--help"):
            print(
                "Usage: gluetun-stack upgrade-images [--pull-only] [--json]\n\n"
                "Pull latest container images through the pinned runtime under\n"
                "lifecycle.guard. When the stack is running, stops in order,\n"
                "restarts with full verification, and automatically rolls back\n"
                "image tags and qBittorrent.conf if post-upgrade checks fail."
            )
            return 0
        if arg == "--pull-only":
            pull_only = True
        elif arg == "--json":
            as_json = True
        else:
            raise UsageError(f"unknown upgrade-images option: {arg}")

    emit_to = sys.stderr if as_json else sys.stdout
    rc, result = upgrade_images(
        code_dir, state_dir, pull_only=pull_only, emit_to=emit_to
    )
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        sys.stdout.write(_format_upgrade_result_human(result))
    return rc
