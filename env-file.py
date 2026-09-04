#!/usr/bin/env python3

"""Read script-only settings from single-line dotenv without executing input.

Supports quotes, comments, last-definition-wins, and variable expansion with
shell precedence. Compose itself resolves service settings such as bind mounts.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGNMENT = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*(.*)")


def expand(value: str, variables: dict[str, str], depth: int = 0) -> str:
    if depth > 32:
        raise ValueError("dotenv interpolation is too deeply nested")
    result = []
    position = 0
    while position < len(value):
        if value[position] != "$":
            result.append(value[position])
            position += 1
            continue
        position += 1
        if value[position:position + 1] == "$":
            result.append("$")
            position += 1
            continue
        braced = value[position:position + 1] == "{"
        if braced:
            position += 1
        match = NAME.match(value, position)
        if not match:
            if braced:
                raise ValueError("invalid dotenv interpolation")
            result.append("$")
            continue
        name = match.group()
        position = match.end()
        replacement = variables.get(name, "")
        if braced:
            end = position
            nesting = 1
            while end < len(value):
                nesting += (value[end] == "{") - (value[end] == "}")
                if nesting == 0:
                    break
                end += 1
            if nesting:
                raise ValueError("unterminated dotenv interpolation")
            expression = value[position:end]
            position = end + 1
            if expression:
                operator = re.match(r"(:?[-+?])(.*)", expression, re.DOTALL)
                if not operator:
                    raise ValueError("unsupported dotenv interpolation operator")
                operation, operand = operator.groups()
                absent = name not in variables or (
                    operation.startswith(":") and not replacement
                )
                if operation.endswith("?") and absent:
                    raise ValueError(f"required dotenv variable {name} is unset")
                if operation.endswith("-") and absent:
                    replacement = expand(operand, variables, depth + 1)
                if operation.endswith("+"):
                    replacement = (
                        "" if absent else expand(operand, variables, depth + 1)
                    )
        result.append(replacement)
    return "".join(result)


def parse_value(value: str, variables: dict[str, str]) -> str:
    if value.startswith("#"):
        return ""
    if not value.startswith(("'", '"')):
        return expand(re.split(r"\s+#", value, maxsplit=1)[0].rstrip(), variables)
    quote = value[0]
    result = []
    position = 1
    escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
    while position < len(value):
        character = value[position]
        position += 1
        if character == quote:
            remainder = value[position:].strip()
            if remainder and not remainder.startswith("#"):
                raise ValueError("unexpected text after quoted dotenv value")
            parsed = "".join(result)
            return parsed if quote == "'" else expand(parsed, variables)
        if character == "\\" and position < len(value):
            following = value[position]
            if quote == '"' and following in escapes:
                character = escapes[following]
                position += 1
            elif quote == "'" and following == "'":
                character = "'"
                position += 1
        result.append(character)
    raise ValueError("unterminated quote; multiline dotenv values are unsupported")


def read_values(path: Path, environment: dict[str, str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = ASSIGNMENT.fullmatch(line)
        if not match:
            raise ValueError(f"invalid dotenv assignment on line {number}")
        name, value = match.groups()
        values[name] = parse_value(value, values | environment)
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("key")
    args = parser.parse_args()
    try:
        values = read_values(args.file, dict(os.environ))
        if args.key not in values:
            return 1
        print(values[args.key])
    except (OSError, ValueError) as exc:
        print(f"env-file: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
