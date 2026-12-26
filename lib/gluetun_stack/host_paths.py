"""State directory, staged assets, and host bind-mount validation."""

from __future__ import annotations

import os
from pathlib import Path

from gluetun_stack.fs_security import (
    check_private_owner,
    ensure_owned_subdir,
    open_dir_fd,
    open_parent_directory,
    read_safe_code_bytes,
    read_safe_code_text,
    read_safe_text,
)
from gluetun_stack.verb_args import expect_args, strip_separator


def _reject_unsafe_path_chars(raw: str, label: str) -> None:
    if not raw or any(ch in raw for ch in (":", "\n", "\r", "\x00")):
        raise ValueError(f"{label} must not be empty or contain ':', NUL, or newlines")


def resolve_state_dir(raw: str, *, create: bool = False) -> Path:
    """Validate and canonicalize a GLUETUN_STACK_HOME directory path."""
    import stat
    from pathlib import Path as _Path

    _reject_unsafe_path_chars(raw, "GLUETUN_STACK_HOME")
    candidate = _Path(raw)
    if not candidate.is_absolute():
        raise ValueError("GLUETUN_STACK_HOME must be an absolute path")
    if ".." in candidate.parts:
        raise ValueError("GLUETUN_STACK_HOME must not contain parent traversal")
    if candidate.is_symlink():
        raise ValueError("GLUETUN_STACK_HOME must not be a symbolic link")
    home_resolved = _Path.home().resolve(strict=False)
    resolved = candidate.resolve(strict=False)
    if resolved == _Path("/") or resolved == home_resolved:
        raise ValueError("GLUETUN_STACK_HOME must be a dedicated subdirectory")
    if candidate.exists():
        info = os.lstat(candidate)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("GLUETUN_STACK_HOME must be a directory")
        check_private_owner(info)
        return candidate.resolve(strict=True)
    if create:
        candidate.mkdir(mode=0o755, parents=True, exist_ok=True)
        descriptor = open_dir_fd(candidate)
        os.close(descriptor)
        return candidate.resolve(strict=True)
    return resolved


STAGE_ASSET_FILES: tuple[tuple[str, str], ...] = (
    ("gluetun", "control-server-auth.toml"),
    ("gluetun", "post-rules.txt"),
    ("gluetun", "proxy-guard.py"),
    ("qbittorrent", "sync-trackers.sh"),
)


MAX_STAGED_ASSET_BYTES = 262144


DENY_ALL_POLICY = {"roles": [{"name": "deny-all", "auth": "none", "routes": []}]}


def _prune_unexpected_entries(dir_fd: int, allowed: set[str]) -> None:
    import stat

    with os.scandir(dir_fd) as entries:
        for entry in entries:
            if entry.name in allowed:
                continue
            info = os.lstat(entry.name, dir_fd=dir_fd)
            if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                raise ValueError(
                    f"unexpected directory in staged assets: {entry.name}"
                )
            os.unlink(entry.name, dir_fd=dir_fd)


def _existing_staged_asset_matches(
    sub_fd: int, filename: str, expected_size: int, expected_digest: bytes
) -> bool:
    import hashlib
    import stat

    try:
        fd = os.open(
            filename,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=sub_fd,
        )
    except OSError:
        return False
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                info.st_uid != os.getuid()
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o444
                or info.st_size != expected_size
            ):
                return False
            existing = handle.read(MAX_STAGED_ASSET_BYTES + 1)
    except OSError:
        return False
    return hashlib.sha256(existing).digest() == expected_digest


def stage_assets(code_dir: Path, state_dir: Path) -> Path:
    """Atomically stage read-only container assets under state_dir/assets.

    In git-checkout mode (code_dir == state_dir), returns code_dir without
    copying. In split mode, copies the fixed asset set into state_dir/assets
    with 0755 dirs and 0444 files so non-owner container UIDs (65534) can read
    them over macOS VM mounts, prunes unexpected entries, skips unchanged
    verified assets, and verifies SHA-256 equality plus the deny-all Gluetun
    control policy.
    """
    import hashlib
    import secrets
    import tomllib
    from contextlib import suppress

    code_root = code_dir.resolve(strict=True)
    state_root = state_dir.resolve(strict=True)
    if code_root == state_root:
        return code_root

    state_fd = open_dir_fd(state_root)
    try:
        assets_fd = ensure_owned_subdir(state_fd, "assets", 0o755)
    finally:
        os.close(state_fd)

    expected_by_subdir: dict[str, set[str]] = {}
    for subdir, filename in STAGE_ASSET_FILES:
        expected_by_subdir.setdefault(subdir, set()).add(filename)

    try:
        _prune_unexpected_entries(assets_fd, set(expected_by_subdir))
        for subdir, filenames in expected_by_subdir.items():
            sub_fd = ensure_owned_subdir(assets_fd, subdir, 0o755)
            try:
                _prune_unexpected_entries(sub_fd, filenames)
                for filename in sorted(filenames):
                    src = code_root / subdir / filename
                    payload = read_safe_code_bytes(
                        src, max_bytes=MAX_STAGED_ASSET_BYTES, base_dir=code_root
                    )
                    expected_digest = hashlib.sha256(payload).digest()
                    if (subdir, filename) == ("gluetun", "control-server-auth.toml"):
                        policy = tomllib.loads(payload.decode("utf-8"))
                        if policy != DENY_ALL_POLICY:
                            raise ValueError(
                                f"restore the deny-all policy in {src}"
                            )
                    if _existing_staged_asset_matches(
                        sub_fd, filename, len(payload), expected_digest
                    ):
                        continue
                    tmp_name = f".{filename}.tmp-{secrets.token_hex(12)}"
                    tmp_fd = os.open(
                        tmp_name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o644,
                        dir_fd=sub_fd,
                    )
                    try:
                        with os.fdopen(tmp_fd, "wb") as handle:
                            handle.write(payload)
                            handle.flush()
                            os.fsync(handle.fileno())
                            os.fchmod(handle.fileno(), 0o444)
                        os.replace(
                            tmp_name,
                            filename,
                            src_dir_fd=sub_fd,
                            dst_dir_fd=sub_fd,
                        )
                        os.fsync(sub_fd)
                    finally:
                        with suppress(FileNotFoundError):
                            os.unlink(tmp_name, dir_fd=sub_fd)

                    verify_fd = os.open(
                        filename,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=sub_fd,
                    )
                    with os.fdopen(verify_fd, "rb") as handle:
                        check_private_owner(os.fstat(handle.fileno()), regular=True)
                        staged = handle.read(MAX_STAGED_ASSET_BYTES + 1)
                    if hashlib.sha256(staged).digest() != expected_digest:
                        raise ValueError(
                            f"staged asset verification failed for {subdir}/{filename}"
                        )
            finally:
                os.close(sub_fd)
    finally:
        os.close(assets_fd)
    return state_root / "assets"


def _is_cloud_synced(resolved: Path) -> bool:
    """True inside iCloud Drive or a File Provider mount (Dropbox, OneDrive, ...)."""
    from itertools import pairwise

    return any(
        first.lower() == "library"
        and second.lower() in ("mobile documents", "cloudstorage")
        for first, second in pairwise(resolved.parts)
    )


def _validate_bind_directory(
    target: Path,
    label: str,
    *,
    roots: list[Path],
) -> Path:
    _reject_unsafe_path_chars(str(target), label)
    resolved = target.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError(f"{label} must be a directory")
    if _is_cloud_synced(resolved):
        raise ValueError(
            f"{label} is inside a cloud-synced folder, which would upload your "
            "files outside the VPN; choose a local folder such as ~/Downloads"
        )
    for root in roots:
        if any(resolved.samefile(path) for path in (root, *root.parents)):
            raise ValueError(f"{label} must not contain stack code or state")

    # Compare identities as well as resolving symlinks. APFS can present the
    # same directory under differently capitalized names.
    protected_names = (
        ".devcontainer",
        ".git",
        ".github",
        ".monitor",
        "assets",
        "contrib",
        "dist",
        "docs",
        "geoip",
        "gluetun",
        "lib",
        "macos-app",
        "packaging",
        "qbittorrent",
        "secrets",
        "state",
        "tests",
    )
    for root in roots:
        for name in protected_names:
            protected = root / name
            is_symlink = protected.is_symlink()
            exists = protected.exists()
            if not exists and not is_symlink:
                continue
            overlaps = exists and any(
                protected.samefile(path) for path in (resolved, *resolved.parents)
            )
            if not overlaps and is_symlink:
                link_target = protected.resolve(strict=False)
                overlaps = any(
                    path.exists() and resolved.samefile(path)
                    for path in (link_target, *link_target.parents)
                )
            if overlaps:
                raise ValueError(f"{label} overlaps protected directory {name}")
    return resolved


def validate_host_paths(
    downloads: Path | None,
    *,
    watch: Path | None = None,
    code_dir: Path | None = None,
    state_dir: Path | None = None,
    auth_file: Path | None = None,
    require_downloads: bool = True,
) -> None:
    """Keep host bind mounts separate from code, credentials, state, and each other."""
    import tomllib
    from pathlib import Path as _Path

    state_root = (_Path.cwd() if state_dir is None else state_dir).resolve(strict=True)
    code_root = (state_root if code_dir is None else code_dir).resolve(strict=True)
    _reject_unsafe_path_chars(str(state_root), "GLUETUN_STACK_HOME")
    roots = [state_root] if code_root == state_root else [state_root, code_root]

    downloads_resolved: Path | None = None
    if require_downloads:
        if downloads is None:
            raise ValueError("DOWNLOADS_PATH must be a directory")
        downloads_resolved = _validate_bind_directory(
            downloads, "DOWNLOADS_PATH", roots=roots
        )

    watch_resolved: Path | None = None
    if watch is not None:
        watch_resolved = _validate_bind_directory(
            watch, "TORRENT_WATCH_PATH", roots=roots
        )

    if downloads_resolved is not None and watch_resolved is not None:
        dl_overlaps = any(
            watch_resolved.samefile(path)
            for path in (downloads_resolved, *downloads_resolved.parents)
        )
        watch_overlaps = any(
            downloads_resolved.samefile(path)
            for path in (watch_resolved, *watch_resolved.parents)
        )
        if dl_overlaps or watch_overlaps:
            raise ValueError("TORRENT_WATCH_PATH must not overlap DOWNLOADS_PATH")

    if auth_file is None:
        auth_path = (
            state_root / "gluetun/control-server-auth.toml"
            if code_root == state_root
            else state_root / "assets/gluetun/control-server-auth.toml"
        )
    else:
        auth_path = auth_file
    try:
        policy = tomllib.loads(read_safe_text(auth_path, max_bytes=16384))
    except (OSError, ValueError) as exc:
        raise ValueError(f"restore a regular, readable {auth_path}") from exc
    if policy != DENY_ALL_POLICY:
        raise ValueError(f"restore the deny-all policy in {auth_path}")


def verb_resolve_state_dir(raw: list[str]) -> int:
    """`resolve-state-dir [--create] PATH`: print the state directory."""
    clean = list(raw)
    create_dir = False
    while clean and clean[0] == "--create":
        create_dir = True
        clean.pop(0)
    (path_arg,) = expect_args("resolve-state-dir", clean, 1)
    print(resolve_state_dir(path_arg, create=create_dir))
    return 0


def verb_stage_assets(raw: list[str]) -> int:
    """`stage-assets CODE_DIR STATE_DIR`: stage assets and print their path."""
    code_arg, state_arg = expect_args("stage-assets", raw, 2)
    print(stage_assets(Path(code_arg), Path(state_arg)))
    return 0


def check_python_syntax_file(path: Path, *, code_dir: Path | None = None) -> None:
    """Validate Python syntax of a staged/read-only file under code_dir."""
    import ast

    source = read_safe_code_text(
        path, max_bytes=MAX_STAGED_ASSET_BYTES, base_dir=code_dir
    )
    try:
        ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        raise ValueError(f"invalid Python syntax in {path}: {exc}") from None


def verb_check_python_syntax(raw: list[str]) -> int:
    """`check-python-syntax [--code-dir D] FILE`: parse FILE."""
    clean = list(raw)
    code_opt: Path | None = None
    if clean[:1] == ["--code-dir"]:
        if len(clean) < 2:
            raise ValueError("--code-dir requires a path")
        code_opt = Path(clean[1])
        clean = clean[2:]
    (file_arg,) = expect_args("check-python-syntax", clean, 1)
    check_python_syntax_file(Path(file_arg), code_dir=code_opt)
    return 0


def verb_validate_host_paths(raw: list[str]) -> int:
    """`validate-host-paths [OPTIONS] DOWNLOADS`: check bind mounts."""
    clean = list(raw)
    code_opt: Path | None = None
    state_opt: Path | None = None
    auth_opt: Path | None = None
    watch_path_opt: Path | None = None
    no_downloads = False
    while clean and clean[0] in (
        "--code-dir",
        "--state-dir",
        "--auth-file",
        "--watch-path",
        "--no-downloads",
    ):
        opt = clean.pop(0)
        if opt == "--no-downloads":
            no_downloads = True
            continue
        if not clean:
            raise ValueError(f"{opt} requires a path")
        val = Path(clean.pop(0))
        if opt == "--code-dir":
            code_opt = val
        elif opt == "--state-dir":
            state_opt = val
        elif opt == "--watch-path":
            watch_path_opt = val
        else:
            auth_opt = val
    if no_downloads:
        expect_args("validate-host-paths", clean, 0)
        validate_host_paths(
            None,
            watch=watch_path_opt,
            code_dir=code_opt,
            state_dir=state_opt,
            auth_file=auth_opt,
            require_downloads=False,
        )
    else:
        (downloads,) = expect_args("validate-host-paths", clean, 1)
        validate_host_paths(
            Path(downloads),
            watch=watch_path_opt,
            code_dir=code_opt,
            state_dir=state_opt,
            auth_file=auth_opt,
        )
    return 0


def validate_secret_files(paths: list[Path]) -> None:
    """Verify every secret file is regular, private (0600), owned, and non-empty."""
    import stat

    for target in paths:
        directory, leaf = open_parent_directory(target)
        try:
            if target.parent.name == "secrets":
                dir_info = os.fstat(directory)
                if stat.S_IMODE(dir_info.st_mode) != 0o700:
                    raise ValueError("secrets must have mode 700")
            descriptor = os.open(
                leaf,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory,
            )
            with os.fdopen(descriptor, "rb") as handle:
                info = os.fstat(handle.fileno())
                check_private_owner(info, regular=True)
                if stat.S_IMODE(info.st_mode) != 0o600:
                    raise ValueError(f"{target} must have mode 600")
                if not handle.read(4096).strip():
                    raise ValueError(f"{target} is missing or empty")
        finally:
            os.close(directory)


def verb_validate_secret_file(raw: list[str]) -> int:
    """`validate-secret-file FILE...`: require private secrets."""
    clean = strip_separator(raw)
    if not clean:
        raise ValueError("validate-secret-file requires at least one path")
    validate_secret_files([Path(file_arg) for file_arg in clean])
    return 0
