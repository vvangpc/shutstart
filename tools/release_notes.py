"""Extract one version's section from CHANGELOG.md for the GitHub Release body.

Usage: python tools/release_notes.py v1.4.0 release_notes.md

Writes UTF-8 directly (stdout redirection on a Windows runner would use the
ANSI code page and choke on Chinese text). A missing section only warns, so a
forgotten changelog entry never blocks a release.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def section(text: str, version: str) -> str:
    """Body of ``## [version]`` up to the next version heading / link refs."""
    version = version.lstrip("v")
    lines = text.splitlines()
    head = re.compile(rf"^## \[{re.escape(version)}\]")
    out: list[str] = []
    inside = False
    for line in lines:
        if inside and (line.startswith("## [") or re.match(r"^\[[^\]]+\]: ", line)):
            break
        if inside:
            out.append(line)
        elif head.match(line):
            inside = True
    return "\n".join(out).strip()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    tag, dest = argv
    body = section(CHANGELOG.read_text(encoding="utf-8"), tag)
    if not body:
        print(f"::warning::CHANGELOG.md has no section for {tag}")
    Path(dest).write_text(body + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
