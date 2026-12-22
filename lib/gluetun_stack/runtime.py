"""Saved runtime targets and verified engine and Compose calls."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.compose import build_compose_invocation
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.fs_security import open_runtime_directory, open_runtime_file
from gluetun_stack.process import (
    COMPOSE_SCRUB_VARS,
    ROUTING_ENV_VARS,
    clean_routing_env,
    run_bounded,
)
from gluetun_stack.verb_args import expect_args, fail, strip_separator

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from typing import BinaryIO, TextIO

RUNTIME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


class EngineAccess:
    """How verified engine and Compose calls run, and where they report.

    The defaults are this process: its environment, `run_bounded`, and its
    stdio. The test harness answers many shell callers from one process, so it
    passes each caller's environment and streams and a runner backed by its
    fake engine. Verification and invocation stay the code in this module
    either way, so the fast test path cannot drift from production.
    """

    __slots__ = ("_environ", "_runner", "_stderr", "_stdout")

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        runner: Callable[..., tuple[int, bytes]] | None = None,
        stderr: TextIO | None = None,
        stdout: BinaryIO | None = None,
    ) -> None:
        self._environ = environ
        self._runner = runner
        self._stderr = stderr
        self._stdout = stdout

    @property
    def environ(self) -> Mapping[str, str]:
        """The caller's environment: what a helper process would inherit."""
        return os.environ if self._environ is None else self._environ

    def clean_env(self) -> dict[str, str]:
        """The caller's environment minus variables that could retarget the engine."""
        env = dict(self.environ)
        for name in ROUTING_ENV_VARS:
            env.pop(name, None)
        return env

    def run(
        self,
        command: list[str],
        seconds: float,
        byte_limit: int,
        *,
        env: dict[str, str],
        stderr: int | None = None,
    ) -> tuple[int, bytes]:
        """Run command with `run_bounded` semantics; raises as it does."""
        runner = run_bounded if self._runner is None else self._runner
        return runner(command, seconds, byte_limit, env=env, stderr=stderr)

    def report(self, message: str) -> None:
        """Write one diagnostic line to the caller's stderr."""
        print(message, file=sys.stderr if self._stderr is None else self._stderr)

    def write_output(self, data: bytes) -> None:
        """Pass captured command output through to the caller's stdout."""
        stream = sys.stdout.buffer if self._stdout is None else self._stdout
        stream.write(data)


_THIS_PROCESS = EngineAccess()


def runtime_record(engine: object, name: object, endpoint: object) -> dict[str, str]:
    """Validate a CLI target without printing untrusted endpoint contents."""
    import unicodedata
    from urllib.parse import urlsplit

    if engine not in ("podman", "docker"):
        raise ValueError("unsupported runtime engine")
    if not isinstance(name, str) or RUNTIME_NAME.fullmatch(name) is None:
        raise ValueError("invalid runtime target name")
    if (
        not isinstance(endpoint, str)
        or not endpoint
        or any(character.isspace() or ord(character) < 32 for character in endpoint)
        or any(
            unicodedata.category(character).startswith("C") for character in endpoint
        )
    ):
        raise ValueError("invalid runtime endpoint")
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError:
        raise ValueError("invalid runtime endpoint") from None
    if parsed.query or parsed.fragment or not parsed.path.startswith("/"):
        raise ValueError("runtime endpoint must use an absolute socket path")
    if parsed.scheme == "unix" and not parsed.netloc:
        endpoint = "unix://" + parsed.path
    elif engine == "podman" and parsed.scheme == "ssh" and sys.platform == "darwin":
        if (
            parsed.hostname not in ("localhost", "127.0.0.1", "::1")
            or parsed.password is not None
            or (port is not None and port < 1)
        ):
            raise ValueError("Podman endpoint must be a local machine connection")
        endpoint = "ssh://" + endpoint.split("://", 1)[1]
    else:
        raise ValueError("runtime endpoint must be a local socket")
    return {"engine": engine, "name": name, "endpoint": endpoint}


def validate_runtime_record(record: object) -> dict[str, str]:
    """Accept only an engine/name/endpoint dict with a local endpoint.

    Returns the normalised record; raises ValueError otherwise.
    """
    if not isinstance(record, dict) or set(record) != {"engine", "name", "endpoint"}:
        raise ValueError("invalid runtime record")
    return runtime_record(record["engine"], record["name"], record["endpoint"])


def read_runtime_input() -> dict[str, str]:
    """Read and validate a runtime record from stdin; ValueError on any defect."""
    try:
        return validate_runtime_record(json.load(sys.stdin))
    except (ValueError, TypeError):
        raise ValueError("invalid runtime record") from None


def runtime_load(path: Path) -> dict[str, str] | None:
    """Saved runtime record, or None when absent; ValueError when invalid.

    Directory and file must be user-owned non-symlinks; the file not hard-linked.
    """
    try:
        directory = open_runtime_directory(path.parent)
    except FileNotFoundError:
        return None
    try:
        try:
            descriptor = open_runtime_file(directory, path.name)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor) as handle:
            try:
                return validate_runtime_record(json.load(handle))
            except (ValueError, TypeError):
                raise ValueError("invalid saved runtime record") from None
    finally:
        os.close(directory)


def runtime_save(path: Path, record: dict[str, str]) -> None:
    """Atomically replace path with the validated record as a mode-600 file."""
    import secrets
    from contextlib import suppress

    directory = open_runtime_directory(path.parent)
    temporary = ".runtime-" + secrets.token_hex(16)
    try:
        try:
            existing = open_runtime_file(directory, path.name)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            os.close(existing)
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(
                json.dumps(validate_runtime_record(record), separators=(",", ":"))
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)


def runtime_endpoint(engine: str, name: str, records: object) -> str | None:
    """Normalised local endpoint for name in engine metadata; None if absent.

    Raises ValueError on malformed, ambiguous, or non-local metadata.
    """
    if engine not in ("docker", "podman") or RUNTIME_NAME.fullmatch(name) is None:
        raise ValueError("invalid runtime target")
    if not isinstance(records, list) or any(
        not isinstance(row, dict) for row in records
    ):
        raise ValueError("invalid runtime metadata")
    if any(not isinstance(row.get("Name"), str) for row in records):
        raise ValueError("invalid runtime target metadata")
    matches = [row for row in records if row.get("Name") == name]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("ambiguous runtime target metadata")
    try:
        endpoint = (
            matches[0]["Endpoints"]["docker"]["Host"]
            if engine == "docker"
            else matches[0]["URI"]
        )
    except (KeyError, TypeError):
        raise ValueError("invalid runtime endpoint metadata") from None
    return runtime_record(engine, name, endpoint)["endpoint"]


def podman_machine_name(endpoint: str, machines: object) -> str:
    """Match the explicit local SSH connection to its machine API preference."""
    from urllib.parse import urlsplit

    endpoint = runtime_record("podman", "machine", endpoint)["endpoint"]
    parsed = urlsplit(endpoint)
    if parsed.scheme != "ssh" or parsed.port is None:
        raise ValueError("Podman machine requires a local SSH endpoint with a port")
    if not isinstance(machines, list):
        raise TypeError("invalid Podman machine metadata")
    names = set()
    matches = []
    for machine in machines:
        if not isinstance(machine, dict):
            raise TypeError("invalid Podman machine metadata")
        name, port = machine.get("Name"), machine.get("Port")
        if (
            not isinstance(name, str)
            or not name
            or name in names
            or type(port) is not int
            or not 0 <= port <= 65535
        ):
            raise ValueError("invalid Podman machine metadata")
        names.add(name)
        if port == parsed.port:
            if RUNTIME_NAME.fullmatch(name) is None or port < 1:
                raise ValueError("invalid Podman machine metadata")
            matches.append(name)
    if len(matches) != 1:
        raise ValueError(
            "could not identify one Podman machine for the selected endpoint"
        )
    return matches[0]


def _parse_compose_version(value: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(
        r"(?:Docker Compose version\s+)?v?(\d+)\.(\d+)\.(\d+)"
        r"(?:[-+][A-Za-z0-9_.-]+)?",
        value.strip(),
    )
    if not match:
        return None
    major, minor, patch = map(int, match.groups())
    return (major, minor, patch)


def modern_compose_version(value: str) -> bool:
    """True when a Compose version string is 2.20.2 or newer.

    Earlier versions reject the health check's start_interval.
    """
    parsed = _parse_compose_version(value)
    return bool(parsed and parsed >= (2, 20, 2))


def compose_supports_no_trunc(value: str) -> bool:
    """True when a Compose version string is 2.23.0 or newer."""
    parsed = _parse_compose_version(value)
    return bool(parsed and parsed >= (2, 23, 0))


def runtime_error(message: str) -> int:
    """Print a Runtime: message to stderr and return exit status 2."""
    print(f"Runtime: {message}", file=sys.stderr)
    return 2


def resolve_live_endpoint(
    engine: str,
    name: str,
    *,
    stderr: int | None = None,
    access: EngineAccess = _THIS_PROCESS,
) -> tuple[int, str, str]:
    """Resolve a context or connection to (status, endpoint, identity).

    Status 0 resolved, 2 metadata unavailable or invalid, 3 target missing;
    identity is a key path set only for Podman SSH endpoints.
    """
    if engine not in ("podman", "docker"):
        access.report("Runtime: runtime must be podman or docker")
        return 2, "", ""
    if RUNTIME_NAME.fullmatch(name) is None:
        access.report("Runtime: invalid runtime target name")
        return 2, "", ""
    cmd = (
        ["podman", "system", "connection", "list", "--format", "json"]
        if engine == "podman"
        else ["docker", "context", "inspect", "--", name]
    )
    try:
        status, raw = access.run(
            cmd, 10.0, 262144, env=access.clean_env(), stderr=stderr
        )
    except CommandTimeout as exc:
        access.report(f"stack-helpers: {exc}")
        return 2, "", ""
    except (OSError, ValueError) as exc:
        access.report(f"stack-helpers: bounded-output: {exc}")
        return 2, "", ""
    if status != 0:
        return 2, "", ""
    try:
        records = json.loads(raw.decode("utf-8"))
        endpoint = runtime_endpoint(engine, name, records)
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        detail = (
            "invalid runtime metadata"
            if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
            else str(exc)
        )
        access.report(f"stack-helpers: runtime-endpoint: {detail}")
        return 2, "", ""
    if endpoint is None:
        return 3, "", ""
    # Keep only the identity *path* from this verified metadata snapshot.
    # An emergency Podman call can then use the exact SSH URL and identity
    # without resolving a mutable connection name again.
    identity = ""
    if engine == "podman" and endpoint.startswith("ssh://"):
        row = next(item for item in records if item["Name"] == name)
        candidate = row.get("Identity")
        if (
            isinstance(candidate, str)
            and candidate.startswith("/")
            and candidate.isprintable()
        ):
            identity = candidate
    return 0, endpoint, identity


def endpoint_changed(access: EngineAccess = _THIS_PROCESS) -> int:
    """Report a repointed saved target and return 3, distinct from unavailable 2."""
    # The Compose wrapper distinguishes a mismatch from unavailable metadata.
    access.report(
        "Runtime: the selected context/connection now points to another "
        "endpoint; restore the saved target"
    )
    return 3


def verify_live_endpoint(
    engine: str, name: str, expected: str, *, access: EngineAccess = _THIS_PROCESS
) -> int:
    """0 when the target still resolves to expected; 2 if unresolved, 3 if moved."""
    status, current, _ = resolve_live_endpoint(engine, name, access=access)
    if status != 0:
        access.report(f"Runtime: could not resolve {engine} target {name}")
        return 2
    if current != expected:
        return endpoint_changed(access)
    return 0


def verify_podman_machine_rootless(
    machine: str, *, access: EngineAccess = _THIS_PROCESS
) -> int:
    """0 for no machine or a rootless one; 2 if rootful or not inspectable."""
    if not machine:
        return 0
    try:
        status, raw = access.run(
            ["podman", "machine", "inspect", "--format", "{{.Rootful}}", "--", machine],
            10.0,
            262144,
            env=access.clean_env(),
        )
    except CommandTimeout as exc:
        access.report(f"stack-helpers: {exc}")
        return 2
    except (OSError, ValueError) as exc:
        access.report(f"stack-helpers: bounded-output: {exc}")
        return 2
    if status != 0:
        return 2
    if raw.decode("utf-8", errors="replace").strip() != "false":
        access.report(
            "Runtime: Podman Compose requires the selected machine to forward its "
            "rootless socket; verify the machine Rootful setting before using Compose"
        )
        return 2
    return 0


def _cmd_runtime_init(
    project_dir: str, requested_engine: str, requested_name: str
) -> int:
    from pathlib import Path as _Path

    previous = runtime_load(_Path(project_dir) / ".runtime.json")
    previous_json = (
        json.dumps(previous, separators=(",", ":")) if previous is not None else ""
    )
    if requested_engine:
        if requested_engine not in ("docker", "podman"):
            return runtime_error("runtime must be podman or docker")
        if not requested_name:
            return runtime_error("an explicit context or connection is required")
        engine, name = requested_engine, requested_name
    elif previous is not None:
        engine, name = previous["engine"], previous["name"]
    else:
        engine, name = "podman", "podman-machine-default"

    status, endpoint, identity = resolve_live_endpoint(engine, name)
    if status != 0:
        if previous is None and not requested_engine:
            return runtime_error(
                "no saved runtime; configure podman-machine-default or select Docker "
                "with start-stack.sh --runtime docker --context NAME"
            )
        return runtime_error(f"could not resolve {engine} target {name}")
    selected = runtime_record(engine, name, endpoint)
    if not requested_engine and previous is not None and selected != previous:
        return endpoint_changed()
    selected_json = json.dumps(selected, separators=(",", ":"))
    if (
        not requested_engine
        and os.environ.get("STACK_RUNTIME_PROJECT") == project_dir
        and os.environ.get("STACK_RUNTIME_TARGET")
        and os.environ["STACK_RUNTIME_TARGET"] != selected_json
    ):
        return runtime_error("saved runtime changed while an operation was active")
    print(selected["engine"])
    print(selected["name"])
    print(selected["endpoint"])
    print(selected_json)
    print(previous_json)
    print(identity)
    return 0


def apply_dotenv_podman_provider(
    env: dict[str, str],
    env_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Copy PODMAN_COMPOSE_PROVIDER from .env into env unless already exported.

    environ is the caller's environment (this process's by default). A
    symlinked or unreadable .env is ignored.
    """
    from contextlib import suppress
    from pathlib import Path as _Path

    if "PODMAN_COMPOSE_PROVIDER" in (os.environ if environ is None else environ):
        return
    candidate = (
        env_path
        if env_path is not None
        else _Path(os.environ.get("GLUETUN_STACK_HOME") or ".") / ".env"
    )
    with suppress(OSError, ValueError):
        if candidate.exists() and not candidate.is_symlink():
            provider_val = dotenv_value(candidate, "PODMAN_COMPOSE_PROVIDER")
            if provider_val:
                env["PODMAN_COMPOSE_PROVIDER"] = provider_val


def cmd_compose_ready(engine: str, name: str, expected_endpoint: str) -> int:
    """`compose-ready`: print provider, no-trunc flag, and Podman machine lines.

    Verifies the pinned endpoint and rootless machine first; 0 ready, 2 runtime
    unverified or Podman Compose too old, 1 no Docker Compose 2.20.2+.
    """
    import shutil
    import subprocess

    clean_env = clean_routing_env()
    if engine == "podman":
        apply_dotenv_podman_provider(clean_env)
        podman_machine = ""
        if expected_endpoint.startswith("ssh://"):
            try:
                status, raw = run_bounded(
                    ["podman", "machine", "list", "--format", "json"],
                    10.0,
                    262144,
                    env=clean_env,
                )
            except CommandTimeout as exc:
                return fail(str(exc), 2)
            except (OSError, ValueError) as exc:
                return fail(f"bounded-output: {exc}", 2)
            if status != 0:
                return 2
            try:
                machines = json.loads(raw.decode("utf-8"))
                podman_machine = podman_machine_name(expected_endpoint, machines)
            except (UnicodeDecodeError, ValueError, TypeError) as exc:
                detail = (
                    "invalid Podman machine metadata"
                    if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
                    else str(exc)
                )
                return fail(f"podman-machine-name: {detail}", 2)
        if verify_podman_machine_rootless(podman_machine) != 0:
            return 2
        if verify_live_endpoint(engine, name, expected_endpoint) != 0:
            return 2
        try:
            status, raw = run_bounded(
                ["podman", "--connection", name, "compose", "version"],
                10.0,
                262144,
                env=clean_env,
            )
        except CommandTimeout as exc:
            return fail(str(exc), 2)
        except (OSError, ValueError) as exc:
            return fail(f"bounded-output: {exc}", 2)
        version_text = raw.decode("utf-8", errors="replace")
        if status != 0 or not modern_compose_version(version_text):
            return runtime_error(
                "Podman requires a Docker Compose provider version 2.20.2 or newer; "
                "set PODMAN_COMPOSE_PROVIDER to the modern docker-compose executable"
            )
        no_trunc = "1" if compose_supports_no_trunc(version_text) else "0"
        print(f"podman\n{no_trunc}\n{podman_machine}")
        return 0

    try:
        status, raw = run_bounded(
            ["docker", "compose", "version"],
            10.0,
            262144,
            env=clean_env,
            stderr=subprocess.DEVNULL,
        )
    except (CommandTimeout, OSError, ValueError):
        status, raw = 1, b""
    version_text = raw.decode("utf-8", errors="replace")
    if status == 0 and modern_compose_version(version_text):
        no_trunc = "1" if compose_supports_no_trunc(version_text) else "0"
        print(f"plugin\n{no_trunc}\n")
        return 0

    if shutil.which("docker-compose"):
        try:
            status, raw = run_bounded(
                ["docker-compose", "version"],
                10.0,
                262144,
                env=clean_env,
                stderr=subprocess.DEVNULL,
            )
        except (CommandTimeout, OSError, ValueError):
            status, raw = 1, b""
        version_text = raw.decode("utf-8", errors="replace")
        if status == 0 and modern_compose_version(version_text):
            no_trunc = "1" if compose_supports_no_trunc(version_text) else "0"
            print(f"standalone\n{no_trunc}\n")
            return 0

    print(
        "Runtime: install Docker Compose 2.20.2 or newer (plugin or modern "
        "standalone)",
        file=sys.stderr,
    )
    return 1


def engine_command(engine: str, name: str, arguments: Sequence[str]) -> list[str]:
    """Build an engine call that names its target. The caller verifies the endpoint."""
    if engine == "podman":
        return ["podman", "--connection", name, *arguments]
    if engine == "docker":
        return ["docker", "--context", name, *arguments]
    raise ValueError("no container runtime is selected")


def verified_engine_command(
    engine: str,
    name: str,
    expected_endpoint: str,
    arguments: Sequence[str],
    *,
    access: EngineAccess = _THIS_PROCESS,
) -> tuple[int, list[str]]:
    """(0, argv) pinned to a target that still resolves to expected_endpoint.

    Otherwise (2 or 3, []) after reporting why; 3 means the target now points
    to another endpoint. Build the argv here and run it at once: the check is
    only as fresh as the call that follows it.
    """
    verify_status = verify_live_endpoint(
        engine, name, expected_endpoint, access=access
    )
    if verify_status != 0:
        return verify_status, []
    try:
        return 0, engine_command(engine, name, arguments)
    except ValueError as error:
        access.report(f"Runtime: {error}")
        return 2, []


def resolve_compose_ready_tuple(
    engine: str,
    name: str,
    expected_endpoint: str,
    env_file: Path | None = None,
) -> tuple[str, bool, str] | None:
    """In-process equivalent of `compose-ready`: (provider, no_trunc, machine)."""
    import shutil
    import subprocess

    clean_env = clean_routing_env()
    if engine == "podman":
        apply_dotenv_podman_provider(clean_env, env_file)
        podman_machine = ""
        if expected_endpoint.startswith("ssh://"):
            try:
                status, raw = run_bounded(
                    ["podman", "machine", "list", "--format", "json"],
                    10.0,
                    262144,
                    env=clean_env,
                )
            except (CommandTimeout, OSError, ValueError):
                return None
            if status != 0:
                return None
            try:
                machines = json.loads(raw.decode("utf-8"))
                podman_machine = podman_machine_name(expected_endpoint, machines)
            except (UnicodeDecodeError, ValueError, TypeError):
                return None
        if verify_podman_machine_rootless(podman_machine) != 0:
            return None
        if verify_live_endpoint(engine, name, expected_endpoint) != 0:
            return None
        try:
            status, raw = run_bounded(
                ["podman", "--connection", name, "compose", "version"],
                10.0,
                262144,
                env=clean_env,
            )
        except (CommandTimeout, OSError, ValueError):
            return None
        version_text = raw.decode("utf-8", errors="replace")
        if status != 0 or not modern_compose_version(version_text):
            return None
        return "podman", compose_supports_no_trunc(version_text), podman_machine

    try:
        status, raw = run_bounded(
            ["docker", "compose", "version"],
            10.0,
            262144,
            env=clean_env,
            stderr=subprocess.DEVNULL,
        )
    except (CommandTimeout, OSError, ValueError):
        status, raw = 1, b""
    version_text = raw.decode("utf-8", errors="replace")
    if status == 0 and modern_compose_version(version_text):
        return "plugin", compose_supports_no_trunc(version_text), ""

    if shutil.which("docker-compose"):
        try:
            status, raw = run_bounded(
                ["docker-compose", "version"],
                10.0,
                262144,
                env=clean_env,
                stderr=subprocess.DEVNULL,
            )
        except (CommandTimeout, OSError, ValueError):
            status, raw = 1, b""
        version_text = raw.decode("utf-8", errors="replace")
        if status == 0 and modern_compose_version(version_text):
            return "standalone", compose_supports_no_trunc(version_text), ""
    return None


def prepare_compose_invocation(
    *,
    provider: str,
    engine: str,
    name: str,
    expected_endpoint: str,
    podman_machine: str,
    code_dir: Path,
    state_dir: Path,
    assets_dir: str,
    env_file: str,
    arguments: Sequence[str],
    topology_environ: Mapping[str, str] | None,
    access: EngineAccess = _THIS_PROCESS,
) -> tuple[list[str], dict[str, str]] | None:
    """Compose argv and environment for an endpoint the caller just verified.

    None after reporting a rootful Podman machine. topology_environ is where
    stack settings may override .env (None: this process's environment); the
    child environment always starts from the caller's, minus routing
    variables. Raises ValueError for an unsupported provider.
    """
    if (
        provider == "podman"
        and verify_podman_machine_rootless(podman_machine, access=access) != 0
    ):
        return None
    base_env = access.clean_env()
    if provider == "podman" and env_file:
        apply_dotenv_podman_provider(
            base_env, Path(env_file), environ=access.environ
        )
    return build_compose_invocation(
        provider=provider,
        engine=engine,
        name=name,
        expected_endpoint=expected_endpoint,
        code_dir=code_dir,
        state_dir=state_dir,
        assets_dir=assets_dir,
        env_file=env_file,
        arguments=arguments,
        base_env=base_env,
        compose_scrub_vars=COMPOSE_SCRUB_VARS,
        environ=topology_environ,
    )


def verb_runtime_record(raw: list[str]) -> int:
    """`runtime-record ENGINE NAME ENDPOINT`: print a validated record."""
    engine, name, endpoint = expect_args("runtime-record", raw, 3)
    print(json.dumps(runtime_record(engine, name, endpoint), separators=(",", ":")))
    return 0


def verb_runtime_fields(raw: list[str]) -> int:
    """`runtime-fields`: print engine, name and endpoint of stdin's record."""
    expect_args("runtime-fields", raw, 0)
    record = read_runtime_input()
    print("\n".join(record[key] for key in ("engine", "name", "endpoint")))
    return 0


def verb_runtime_save(raw: list[str]) -> int:
    """`runtime-save FILE`: save the runtime record read from stdin."""
    (file_arg,) = expect_args("runtime-save", raw, 1)
    runtime_save(Path(file_arg), read_runtime_input())
    return 0


def verb_runtime_resolve_endpoint(raw: list[str]) -> int:
    """`runtime-resolve-endpoint ENGINE NAME`: print the live endpoint."""
    engine, name = expect_args("runtime-resolve-endpoint", raw, 2)
    status, endpoint, _ = resolve_live_endpoint(engine, name)
    if status == 0:
        print(endpoint)
    return status


def verb_runtime_init(raw: list[str]) -> int:
    """`runtime-init PROJECT ENGINE NAME`: pin the requested or saved target."""
    project_dir, req_engine, req_name = expect_args("runtime-init", raw, 3)
    return _cmd_runtime_init(project_dir, req_engine, req_name)


def verb_compose_ready(raw: list[str]) -> int:
    """`compose-ready ENGINE NAME ENDPOINT`: print provider, no-trunc, machine."""
    engine, name, endpoint = expect_args("compose-ready", raw, 3)
    return cmd_compose_ready(engine, name, endpoint)


def verb_verified_engine(
    raw: list[str], *, access: EngineAccess = _THIS_PROCESS
) -> int:
    """`verified-engine SECONDS BYTES ENGINE NAME ENDPOINT -- ARGS`."""
    clean = strip_separator(raw)
    if len(clean) < 6:
        raise ValueError("verified-engine requires limits, target, and command")
    seconds = float(clean[0])
    byte_limit = int(clean[1])
    engine, name, endpoint = clean[2], clean[3], clean[4]
    status, command = verified_engine_command(
        engine, name, endpoint, strip_separator(clean[5:]), access=access
    )
    if status != 0:
        return status
    status, output = access.run(
        command, seconds, byte_limit, env=access.clean_env()
    )
    if status == 0:
        access.write_output(output)
    return status


def verb_verified_compose(
    raw: list[str], *, access: EngineAccess = _THIS_PROCESS
) -> int:
    """`verified-compose [--state-dir D] [--assets-dir D] SECONDS BYTES PROVIDER
    ENGINE NAME ENDPOINT MACHINE CODE_DIR ENV_FILE -- ARGS`.
    """
    clean = list(raw)
    state_dir_arg: str | None = None
    assets_dir_arg: str | None = None
    while clean and clean[0] in ("--state-dir", "--assets-dir"):
        opt = clean.pop(0)
        if not clean:
            raise ValueError(f"{opt} requires a path")
        val = clean.pop(0)
        if opt == "--state-dir":
            state_dir_arg = val
        else:
            assets_dir_arg = val
    clean = strip_separator(clean)
    if len(clean) < 10:
        raise ValueError("verified-compose requires limits, target, and command")
    seconds = float(clean[0])
    byte_limit = int(clean[1])
    provider, engine, name, endpoint, machine, code_dir, env_file = clean[2:9]
    if verify_live_endpoint(engine, name, endpoint, access=access) != 0:
        return 2
    state_dir = code_dir if state_dir_arg is None else state_dir_arg
    # A checkout run keeps its assets in place; a separate state directory
    # holds staged copies under assets/.
    if assets_dir_arg is not None:
        assets_dir = assets_dir_arg
    elif state_dir == code_dir:
        assets_dir = "."
    else:
        assets_dir = f"{state_dir}/assets"
    try:
        prepared = prepare_compose_invocation(
            provider=provider,
            engine=engine,
            name=name,
            expected_endpoint=endpoint,
            podman_machine=machine,
            code_dir=Path(code_dir),
            state_dir=Path(state_dir),
            assets_dir=assets_dir,
            env_file=env_file,
            arguments=strip_separator(clean[9:]),
            topology_environ=access.environ,
            access=access,
        )
    except ValueError as exc:
        if "unsupported Compose provider" in str(exc):
            access.report("Runtime: unsupported Compose provider")
            return 2
        raise
    if prepared is None:
        return 2
    command, env = prepared
    status, output = access.run(command, seconds, byte_limit, env=env)
    if status == 0:
        access.write_output(output)
    return status
