"""Output. One block per finding, in the order you would fix them."""

from __future__ import annotations

import json
import textwrap

from .analyse import Result

HEADLINE = {
    "unwitnessed": "passes whether or not the pattern is ever produced",
    "prefix": "matches a whole sentence as a substring",
    "swallowed": "cannot fail the step",
    "masked": "cannot fail the step",
    "decorative": "cannot fail the step",
}


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _wrap(text: str, indent: str) -> str:
    return textwrap.fill(text, width=92, initial_indent=indent, subsequent_indent=indent)


def _unread_tally(result: Result) -> str:
    """`2 diff, 1 assert`, commonest kind first."""
    kinds: dict[str, int] = {}
    for _, kind, _ in result.unread:
        kinds[kind] = kinds.get(kind, 0) + 1
    ordered = sorted(kinds.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{count} {kind}" for kind, count in ordered)


def _gap(result: Result) -> str:
    """`9 assertions in 1 of those scripts (9 assert)` -- the size of the gap.

    logbook#69. Everything above a denominator is about the assertions this
    tool *read*, and until this existed there was nothing to say that a
    script could also assert in a way it had not read -- which is how a sweep
    for dead assertions walked past one in the repository it was auditing.
    Not a finding and not in the exit code; `unread.py` evaluates nothing.
    """
    return (
        f"{_plural(len(result.unread), 'assertion')} in "
        f"{result.unread_scripts} of those scripts ({_unread_tally(result)})"
    )


def _denominator(result: Result) -> str:
    """What the verdict was measured over.

    logbook#59 and logbook#57: a verdict with no denominator cannot be told
    apart from a verdict over nothing, and this tool is itself about
    assertions that look like they are checking something and are not.
    """
    line = (
        f"{_plural(len(result.assertions), 'assertion')} in "
        f"{_plural(result.scripts, 'script')} across "
        f"{_plural(len(result.files), 'workflow file')}, "
        f"{result.negated} of them negated."
    )
    if result.unread:
        return f"{line} Not counted above: {_gap(result)}, listed below."
    return line


def nothing_to_check(result: Result) -> str:
    """Said instead of an all-clear when there were no assertions at all.

    The `unread` clause matters more here than anywhere else. A repository
    that asserts entirely with `diff` -- which this project's own README
    tells people to prefer -- read `Nothing to check.` before logbook#69,
    and that was the broadest false statement the tool made.
    """
    read = (
        f"No assertions here. Read {_plural(result.scripts, 'run: script')} in "
        f"{_plural(len(result.files), 'workflow file')} and found no command whose "
        "exit status decides a step."
    )
    if result.unread:
        return f"{read} What it does not read: {_gap(result)}, listed below."
    if result.mute:
        # logbook#109: a capture is not an assertion here (logbook#70), but
        # one that can end the step is not nothing either.
        return (
            f"{read} Captures are not counted as assertions, and {len(result.mute)} of "
            "them can end the step before the check written for it, listed below."
        )
    return f"{read} Nothing to check."


def error_lines(result: Result) -> list[str]:
    """Diagnostics, for stderr. Never part of any mode's stdout."""
    lines = []
    for path, why in result.unreadable:
        lines.append(f"deadassert: {path}: {why}")
    for where, shell_name in result.foreign:
        lines.append(f"deadassert: {where}: skipped, shell is `{shell_name}`")
    return lines


def _tail(result: Result) -> list[str]:
    """The blocks under every verdict: what was not matched, decided or read."""
    out: list[str] = []
    for block in (_absent_block, _mute_block, _undecided_block, _unread_block):
        lines = block(result)
        if lines:
            out.append("")
            out.extend(lines)
    return out


def text(result: Result, quiet: bool = False) -> str:
    if result.nothing_to_check:
        return "\n".join([nothing_to_check(result), *_tail(result)])

    out: list[str] = []
    if not result.findings:
        out.append("Every assertion here fails when the thing it names stops being true.")
        out.append(_denominator(result))
        out.extend(_tail(result))
        return "\n".join(out)

    if quiet:
        for finding in result.findings:
            pattern = finding.assertion.pattern or "?"
            out.append(f"{finding.file}:{finding.line}: {finding.kind}: {pattern!r}")
        return "\n".join(out)

    for finding in result.findings:
        pattern = finding.assertion.pattern or "?"
        out.append(f"{finding.where}  {finding.kind}  {pattern!r}")
        out.append(_wrap(f"{finding.assertion.program}: {HEADLINE[finding.kind]}", "    "))
        out.append(_wrap(finding.detail, "    "))
        out.append(f"      {finding.assertion.text}")
        out.append("")

    kinds = {}
    for finding in result.findings:
        kinds[finding.kind] = kinds.get(finding.kind, 0) + 1
    breakdown = ", ".join(f"{count} {kind}" for kind, count in kinds.items())
    out.append(
        f"{_plural(len(result.findings), 'assertion')} here "
        f"{'does' if len(result.findings) == 1 else 'do'} not check what "
        f"{'it reads' if len(result.findings) == 1 else 'they read'} as checking "
        f"({breakdown})."
    )
    out.append(_denominator(result))
    out.extend(_tail(result))
    return "\n".join(out)


def _absent_block(result: Result) -> list[str]:
    """Positive assertions whose pattern is nowhere in the `--against` file.

    Not a finding: a positive assertion that cannot match is already failing
    CI, so it is either about a different step's output or the wrong file was
    given. Worth printing either way, because it says the comparison is not
    measuring what the reader thinks.
    """
    if not result.absent:
        return []
    lines = [f"not matched in {result.against}:"]
    for where, pattern in result.absent:
        lines.append(f"  {where}  {pattern!r}")
    return lines


def _mute_block(result: Result) -> list[str]:
    """Captures that fail the step before its own check can say why. See `mute.py`.

    Not a finding, and not in the exit code: the step these are in does go
    red when it should. What it does not do is print the message somebody
    wrote for that case.
    """
    if not result.mute:
        return []
    lines = ["fails before its check:"]
    for where, command, _, why in result.mute:
        lines.append(f"  {where}  {command}")
        lines.append(_wrap(why, "      "))
    return lines


def _undecided_block(result: Result) -> list[str]:
    if not result.undecided:
        return []
    lines = ["not decided:"]
    for where, why in result.undecided:
        lines.append(f"  {where}  {why}")
    return lines


def _unread_block(result: Result) -> list[str]:
    """Assertion-shaped constructs this tool did not read. See `unread.py`.

    Separate from `not decided:` on purpose. That block is for a matcher
    `deadassert` read and could not judge; this one is for an assertion it
    never read at all, which is a different admission and a wider one.
    """
    if not result.unread:
        return []
    lines = ["not read:"]
    place = max(len(where) for where, _, _ in result.unread)
    width = max(len(kind) for _, kind, _ in result.unread)
    for where, kind, command in result.unread:
        lines.append(f"  {where:<{place}}  {kind:<{width}}  {command}")
    return lines


def as_json(result: Result) -> str:
    payload = {
        "files": result.files,
        "scripts": result.scripts,
        "assertions": len(result.assertions),
        "negated": result.negated,
        "findings": [
            {
                "kind": finding.kind,
                "file": finding.file,
                "line": finding.line,
                "job": finding.script.job,
                "step": finding.script.label,
                "program": finding.assertion.program,
                "pattern": finding.assertion.pattern,
                "fixed": finding.assertion.fixed,
                "anchored": finding.assertion.anchored,
                "polarity": finding.assertion.polarity,
                "detail": finding.detail,
                "command": finding.assertion.text,
            }
            for finding in result.findings
        ],
        "unread_scripts": result.unread_scripts,
        "unread": [{"where": w, "kind": k, "command": c} for w, k, c in result.unread],
        "undecided": [{"where": w, "why": y} for w, y in result.undecided],
        "mute": [{"where": w, "command": c, "check": k, "why": y} for w, c, k, y in result.mute],
        "foreign": [{"where": w, "shell": s} for w, s in result.foreign],
        "unreadable": [{"path": p, "why": y} for p, y in result.unreadable],
        "not_matched": [{"where": w, "pattern": p} for w, p in result.absent],
    }
    return json.dumps(payload, indent=2)
