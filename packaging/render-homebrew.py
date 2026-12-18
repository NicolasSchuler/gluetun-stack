#!/usr/bin/env python3
"""Render Homebrew Formula and Cask files from checked-in templates."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9_.-]+)?$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
HTTPS_URL_RE = re.compile(r"^https://[^\s\"']+$")


def validate_inputs(version: str, url: str, sha256: str) -> None:
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"invalid semantic version: {version!r}")
    if not HTTPS_URL_RE.fullmatch(url):
        raise ValueError(f"expected https:// URL, got: {url!r}")
    if not SHA256_RE.fullmatch(sha256):
        raise ValueError(f"expected 64-character lowercase hex sha256, got: {sha256!r}")


def render_template(template_path: Path, replacements: dict[str, str]) -> str:
    text = template_path.read_text(encoding="utf-8")
    for placeholder, value in replacements.items():
        if placeholder not in text:
            raise ValueError(f"template {template_path} is missing {placeholder}")
        text = text.replace(placeholder, value)
    if "__" in text:
        leftover = re.findall(r"__[A-Z0-9_]+__", text)
        if leftover:
            raise ValueError(f"unreplaced placeholders in output: {leftover}")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render Homebrew Formula or Cask from template"
    )
    parser.add_argument("kind", choices=("formula", "cask"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    templates_dir = Path(__file__).resolve().parent / "homebrew"
    try:
        validate_inputs(args.version, args.url, args.sha256.lower())
        if args.kind == "formula":
            template = templates_dir / "gluetun-stack.rb.tmpl"
            rendered = render_template(
                template,
                {
                    "__VERSION__": args.version,
                    "__TARBALL_URL__": args.url,
                    "__TARBALL_SHA256__": args.sha256.lower(),
                },
            )
        else:
            template = templates_dir / "gluetun-stack-cask.rb.tmpl"
            rendered = render_template(
                template,
                {
                    "__VERSION__": args.version,
                    "__DMG_URL__": args.url,
                    "__DMG_SHA256__": args.sha256.lower(),
                },
            )
    except (OSError, ValueError) as exc:
        print(f"render-homebrew: {exc}", file=sys.stderr)
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
