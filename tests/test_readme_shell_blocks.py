"""Layer A: every bash/sh snippet in README.md must be paste-safe (issue #46).

The README tells the reader to copy-paste setup and troubleshooting commands.
A block that fails ``sh -n`` cannot be pasted at all (e.g. an unquoted
``<placeholder>`` is parsed as a shell redirection). This gate extracts every
fenced ``bash``/``sh`` block, applies the Markdown fence indentation / common
dedent, and runs ``sh -n`` over it.

Blocks that intentionally cannot be pasted must be listed in ``ALLOWLIST``
with a needle identifying the block and a reason. Keep the allowlist empty
unless a block is deliberately pseudo-code or non-shell content.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
import textwrap
from pathlib import Path

from conftest import REPO_ROOT

README = REPO_ROOT / "README.md"

FENCE_OPEN_RE = re.compile(r"^(\s*)```(bash|sh)\s*$")
FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")


@dataclass(frozen=True)
class ShellBlock:
    line: int
    lang: str
    source: str


@dataclass(frozen=True)
class AllowedBlock:
    needle: str
    reason: str


# Intentionally non-pasteable blocks only. Each entry needs a unique needle
# (substring of the block) and a reason; a stale entry fails the suite.
ALLOWLIST: tuple[AllowedBlock, ...] = ()


def extract_shell_blocks(markdown: str) -> list[ShellBlock]:
    """Extract fenced bash/sh blocks with Markdown indentation removed."""
    lines = markdown.splitlines()
    blocks: list[ShellBlock] = []
    i = 0
    while i < len(lines):
        match = FENCE_OPEN_RE.match(lines[i])
        if not match:
            i += 1
            continue
        indent, lang = match.group(1), match.group(2)
        start_line = i + 1
        body: list[str] = []
        i += 1
        while i < len(lines) and not FENCE_CLOSE_RE.match(lines[i]):
            line = lines[i]
            if indent and line.startswith(indent):
                line = line[len(indent):]
            body.append(line)
            i += 1
        # Drop the fence indentation, then dedent any common inner indent
        # (Markdown list items indent fenced content).
        source = textwrap.dedent("\n".join(body))
        blocks.append(ShellBlock(line=start_line, lang=lang, source=source))
        i += 1
    return blocks


def shell_syntax_error(source: str) -> str | None:
    result = subprocess.run(
        ["sh", "-n"],
        input=source + "\n",
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return None
    return (result.stderr or result.stdout).strip()


def test_every_readme_shell_block_is_paste_safe():
    blocks = extract_shell_blocks(README.read_text(encoding="utf-8"))
    assert len(blocks) >= 10, "README shell block extraction found too few blocks"

    problems: list[str] = []
    for block in blocks:
        error = shell_syntax_error(block.source)
        if error is None:
            continue
        matching = [entry for entry in ALLOWLIST if entry.needle in block.source]
        if len(matching) == 1 and matching[0].reason.strip():
            continue
        first_line = block.source.strip().splitlines()[0] if block.source.strip() else ""
        problems.append(
            f"README.md:{block.line} ```{block.lang} block is not valid shell "
            f"({error}): {first_line!r}"
        )
    assert not problems, (
        "README shell blocks must parse with `sh -n` after markdown dedent "
        "(quote placeholders deliberately or add a reasoned ALLOWLIST entry):\n"
        + "\n".join(problems)
    )


def test_unbanip_snippet_uses_an_explicit_variable():
    blocks = extract_shell_blocks(README.read_text(encoding="utf-8"))
    unbanip_blocks = [block for block in blocks if "unbanip" in block.source]
    assert unbanip_blocks, "README: missing the fail2ban unbanip snippet"
    assert any(
        'ip_address="' in block.source and 'unbanip "$ip_address"' in block.source
        for block in unbanip_blocks
    ), "unbanip snippet must quote an explicit ip_address variable (issue #46)"


def test_allowlist_entries_are_justified_and_still_needed():
    blocks = extract_shell_blocks(README.read_text(encoding="utf-8"))
    problems: list[str] = []
    for entry in ALLOWLIST:
        if not entry.needle.strip():
            problems.append("ALLOWLIST entry has an empty needle")
            continue
        if not entry.reason.strip():
            problems.append(f"ALLOWLIST entry for {entry.needle!r} has no reason")
            continue
        broken_matches = [
            block
            for block in blocks
            if entry.needle in block.source and shell_syntax_error(block.source) is not None
        ]
        if len(broken_matches) != 1:
            problems.append(
                f"ALLOWLIST entry for {entry.needle!r} must match exactly one "
                f"non-parseable block, found {len(broken_matches)}"
            )
    assert not problems, "\n".join(problems)
