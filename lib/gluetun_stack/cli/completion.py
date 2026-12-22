"""`gluetun-stack completion bash|zsh|fish`: Tab completion for the command.

`WORDS` is the one list of what can follow each command, and all three scripts
are generated from it. test_packaging_cli compares it with every command's help.
"""

from __future__ import annotations

from gluetun_stack.config_schema import CONFIG_FLAG_MAP
from gluetun_stack.errors import UsageError

MODES = ("port-forwarding", "port-forwarding-off", "secure-core")
SWITCH = ("on", "off")
RUNTIME = ("--runtime", "--context", "--connection")

COMMANDS: dict[str, str] = {
    "init": "Guided first-run setup",
    "start": "Start the stack and verify it",
    "stop": "Stop the stack and verify that it is gone",
    "status": "Show the current state",
    "check": "Verify the running stack now",
    "self-test": "Try to get around the VPN and check that it is blocked",
    "history": "Show past checks, starts, stops, and alerts",
    "reconnect": "Get a new exit address, or switch mode and countries",
    "countries": "List Proton exit countries",
    "torrent": "Add, list, pause, resume, or remove torrents",
    "qbt-password": "Set the qBittorrent Web UI password",
    "proxy": "Show the shared VPN proxy, or rotate its credentials",
    "run": "Run one command through the VPN proxy",
    "config": "Show or change settings",
    "alerts": "Test the alerts for leaks and shutdowns",
    "runtime": "List container runtimes, or switch to another one",
    "wireguard-key": "Inspect or replace the Proton WireGuard key",
    "images": "Show the container image versions",
    "upgrade-images": "Update the container images, with rollback",
    "prune-images": "Remove old container images",
    "update-geoip": "Refresh the local IP location database",
    "launchd": "Start the monitor at login",
    "diagnose": "Export a redacted report for troubleshooting",
    "migrate": "Move state from an older git checkout",
    "completion": "Print Tab completion for your shell",
    "compose": "Run a Compose command against this stack",
    "monitor": "Run the monitor in this terminal",
    "version": "Print the installed version",
    "help": "Show help for a command",
}

WORDS: dict[str, tuple[str, ...]] = {
    "init": (
        "--non-interactive", *RUNTIME, "--downloads", "--tz", "--wg-conf", "--mode",
        "--tracker-mode", "--countries", "--qbt-password-stdin", "--skip-qbt-password",
        "--skip-dry-run", "--force", "--json",
    ),
    "start": ("--interactive", *RUNTIME),
    "stop": ("--timeout", *RUNTIME),
    "status": ("--json", "--probe"),
    "self-test": ("--json",),
    "history": ("--days", "--details", "--json", "--verify"),
    "reconnect": (
        "--mode", "--countries", "--cities", "--clear-cities", "--hostnames",
        "--clear-hostnames", "--wireguard-mtu", "--exclude-current", "--tracker-mode",
        "--json",
    ),
    "countries": ("--mode", "--json"),
    "torrent": (
        "add", "list", "label", "pause", "resume", "remove", "throttle",
        "limit", "schedule",
        "share-limits", "seeding-defaults", "reannounce", "recheck", "export",
        "watch-events", "dispatch-completion", "test-hooks", "--filter", "--output",
        "--all",
    ),
    "qbt-password": ("--password-stdin",),
    "proxy": (
        "status", "url", "env", "clients", "rotate-credentials", "container-example",
        "--socks5", "--json",
    ),
    "run": ("--socks5", "--check"),
    "config": (
        "get", "set", "reset", *CONFIG_FLAG_MAP,
        "--complete-webhook-url-stdin", "--clear-complete-webhook-url",
        "--complete-command-stdin", "--monitor-alert-command-stdin", "--json",
    ),
    "alerts": ("test", "--json"),
    "runtime": ("list", "select", *RUNTIME, "--json"),
    "wireguard-key": (
        "status", "inspect", "--wg-conf", "--mode", "--force", "--json",
    ),
    "images": ("--json",),
    "upgrade-images": ("--pull-only", "--json"),
    "prune-images": ("--all", "--yes", "--json"),
    "launchd": (
        "install", "uninstall", "status", "--plist-dir", "--no-load", "--json",
    ),
    "diagnose": ("--check", "--include-ips", "--json", "--output", "--log-lines"),
    "migrate": ("--force",),
    "completion": ("bash", "zsh", "fish"),
    "compose": ("config", "ps", "logs", "pull", "top", "stats", "images", "exec"),
    "help": tuple(COMMANDS),
}

# What may follow an option. Options that take a path or free text are in FILES or
# nowhere; a free value has nothing to complete.
VALUES: dict[str, tuple[str, ...]] = {
    "--mode": MODES,
    "--vpn-mode": MODES,
    "--runtime": ("docker", "podman"),
    "--tracker-mode": ("public", "private"),
    "--profile": ("full", "vpn-only"),
    "--filter": ("active", "all", "completed", "issues"),
    "--complete-webhook-format": ("generic", "ntfy", "discord", "pushover"),
    **dict.fromkeys(
        (
            "--proxy", "--dns-block-ads", "--dns-block-surveillance", "--auto-start-vm",
            "--complete-webhook", "--complete-webhook-via-proxy",
            "--safety-alert-webhook",
        ),
        SWITCH,
    ),
}
FILES = (
    "--wg-conf", "--downloads", "--watch-path", "--output", "--plist-dir",
    "--podman-compose-provider",
)
# Commands whose own arguments are files or folders.
FILE_COMMANDS = ("torrent", "migrate")


def _bash() -> str:
    values = "\n".join(
        f"    {option}) words='{' '.join(words)}' ;;"
        for option, words in VALUES.items()
    )
    commands = "\n".join(
        f"    {name}) words='{' '.join(words)}' ;;" for name, words in WORDS.items()
    )
    return f"""# bash completion for gluetun-stack
_gluetun_stack() {{
  local cur=${{COMP_WORDS[COMP_CWORD]}} prev=${{COMP_WORDS[COMP_CWORD-1]}}
  local words=
  COMPREPLY=()
  if [ "$COMP_CWORD" -eq 1 ]; then
    COMPREPLY=($(compgen -W "{" ".join(COMMANDS)}" -- "$cur"))
    return
  fi
  case "$prev" in
{values}
    {"|".join(FILES)}) COMPREPLY=($(compgen -f -- "$cur")); return ;;
  esac
  if [ -n "$words" ]; then
    COMPREPLY=($(compgen -W "$words" -- "$cur"))
    return
  fi
  case "${{COMP_WORDS[1]}}" in
{commands}
  esac
  COMPREPLY=($(compgen -W "$words" -- "$cur"))
  case "${{COMP_WORDS[1]}}" in
    {"|".join(FILE_COMMANDS)}) COMPREPLY+=($(compgen -f -- "$cur")) ;;
  esac
}}
complete -o filenames -F _gluetun_stack gluetun-stack
"""


def _zsh() -> str:
    described = "\n".join(
        f"    '{name}:{summary}'" for name, summary in COMMANDS.items()
    )
    values = "\n".join(
        f"    {option}) compadd -- {' '.join(words)}; return ;;"
        for option, words in VALUES.items()
    )
    commands = "\n".join(
        f"    {name}) compadd -- {' '.join(words)} ;;" for name, words in WORDS.items()
    )
    return f"""#compdef gluetun-stack
_gluetun_stack() {{
  local -a commands
  commands=(
{described}
  )
  if (( CURRENT == 2 )); then
    _describe 'command' commands
    return
  fi
  case "${{words[CURRENT-1]}}" in
{values}
    {"|".join(FILES)}) _files; return ;;
  esac
  case "${{words[2]}}" in
{commands}
  esac
  case "${{words[2]}}" in
    {"|".join(FILE_COMMANDS)}) _files ;;
  esac
}}
# Loaded from a completion folder, this file is the function; sourced, it isn't.
case "${{funcstack[1]}}" in
  _gluetun-stack|_gluetun_stack) _gluetun_stack "$@" ;;
  *) compdef _gluetun_stack gluetun-stack ;;
esac
"""


def _fish() -> str:
    lines = [
        "# fish completion for gluetun-stack",
        "complete -c gluetun-stack -f",
    ]
    lines += [
        f"complete -c gluetun-stack -n __fish_use_subcommand -a {name} -d '{summary}'"
        for name, summary in COMMANDS.items()
    ]
    for name, words in WORDS.items():
        seen = f"-n '__fish_seen_subcommand_from {name}'"
        plain = [word for word in words if not word.startswith("--")]
        if plain:
            lines.append(f"complete -c gluetun-stack {seen} -a '{' '.join(plain)}'")
        for option in (word for word in words if word.startswith("--")):
            extra = ""
            if option in VALUES:
                extra = f" -x -a '{' '.join(VALUES[option])}'"
            elif option in FILES:
                extra = " -r -F"
            lines.append(f"complete -c gluetun-stack {seen} -l {option[2:]}{extra}")
    lines += [
        f"complete -c gluetun-stack -n '__fish_seen_subcommand_from {name}' -F"
        for name in FILE_COMMANDS
    ]
    return "\n".join(lines) + "\n"


def manage_completion(argv: list[str]) -> int:
    """Print the completion script for one shell."""
    writers = {"bash": _bash, "zsh": _zsh, "fish": _fish}
    if len(argv) == 1 and argv[0] in writers:
        print(writers[argv[0]](), end="")
        return 0
    if argv and argv[0] not in ("-h", "--help"):
        raise UsageError("completion needs one of: bash, zsh, fish")
    print(
        "Usage: gluetun-stack completion bash|zsh|fish\n\n"
        "Print Tab completion for your shell. Homebrew installs it for you.\n"
        "Otherwise add this line to ~/.zshrc and open a new terminal:\n\n"
        '  source <(gluetun-stack completion zsh)'
    )
    return 0
