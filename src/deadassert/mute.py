"""Captures that end the step before the check written for them can run.

logbook#109. Under `bash -e`, which is what a GitHub Actions `run:` step is,
a bare assignment takes the status of the command substitution in it. So in

    n=$(grep -c refused out.txt)
    test "$n" -eq 8 || { echo "expected 8 refused rows, got $n"; exit 1; }

`grep -c` prints `0` and exits 1 when nothing matches, the assignment fails,
and the step ends on the first line. The second line -- the one somebody
wrote for exactly that case -- never runs, and the log says nothing about
why the step is red.

**This is not a finding.** Every kind in `analyse.py` is an assertion that
passes whether or not the thing it names is true. This one fails when it
should, just without saying why, so it does not change the exit code and is
not in the counts. It is printed under `fails before its check:` because
the fix is one `|| true` and the cost of not making it is somebody reading
a red step with no message in it.

What is read, and what is left alone on purpose:

* **A bare assignment of one substitution, at the top level.** `n=$(...)`,
  `n="$(...)"` or backticks, as the whole command. `local n=$(...)`,
  `export n=$(...)` and `n=$(...) || true` take the substitution's status
  away, so the step does not end there. A line inside an `if`, a loop, a
  `case` or a function is not read: whether `-e` applies there depends on
  where the block is entered from.
* **The substitution's last command is the matcher.** `$(grep -c x f)`, or
  `$(cmd | grep x)`. Only the last command of a pipeline sets its status
  without `pipefail`, and whether `pipefail` is on is not known here --
  `shell: bash` turns it on and leaving `shell:` out does not -- so
  `$(grep x f | head -1)` is left alone. A substitution holding `||`, `&&`
  or `;` is left alone too.
* **The matcher is `grep`, `egrep`, `fgrep`, `rg` or `jq -e`.** The ones that
  exit 1 on an answer rather than on an error.
* **Something later checks the variable.** A `test`, `[`, `[[`, `((`, `if`
  or `case` that names it. Without one, the capture ending the step is
  probably what its author expected, and logbook#70 is about reading that
  as the assertion it is.
* **`-e` is on.** Every named `shell:` GitHub runs with `-e`; a custom one,
  `bash {0}`, only if it says so. A top-level `set +e` turns it off until a
  `set -e` turns it back on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import shell

#: A whole command that is one assignment of one command substitution.
_ASSIGNED = re.compile(
    r"^([A-Za-z_]\w*)=(\"?)(?:\$\((?P<paren>.*)\)|`(?P<tick>[^`]*)`)\2\s*;?$", re.S
)

#: The first word of a command that checks something.
_CHECK = re.compile(r"^(?:!\s*)?(?:test\b|\[\[?\s|\(\(|if\b|elif\b|while\b|until\b|case\b)")

#: `set` with options; `-e`/`+e` may be bundled with others, as in `set -euo pipefail`.
_SET = re.compile(r"^set\s+(.*)$")

#: Named shells GitHub runs with `-e`: `bash` is `bash -e {0}` or `bash
#: --noprofile --norc -eo pipefail {0}`, and `sh` is `sh -e {0}`.
_ERREXIT_NAMED = ("bash", "sh")


@dataclass
class Mute:
    """One capture that can end the step ahead of the check written for it."""

    #: 1-based, within the script.
    line: int
    #: The assignment, as written.
    text: str
    #: 1-based line, within the script, of the check it never reaches.
    check: int
    #: The variable.
    name: str
    #: Why the substitution fails, as a clause: `grep -c prints 0 and exits 1
    #: when nothing matches`.
    why: str


def errexit(shell_line: str) -> bool:
    """Whether a step's `shell:` runs its script with `-e`."""
    text = shell_line.strip() or "bash"
    if "{0}" not in text:
        return text in _ERREXIT_NAMED
    words = text.split()
    for word in words[1:]:
        if word == "errexit":
            return True
        if re.fullmatch(r"-[A-Za-z]*e[A-Za-z]*", word):
            return True
    return False


def _set_errexit(command: str) -> bool | None:
    """What a `set` command does to `-e`: True on, False off, None untouched."""
    match = _SET.match(command)
    if not match:
        return None
    words = match.group(1).split()
    state = None
    for index, word in enumerate(words):
        if word in ("-o", "+o") and index + 1 < len(words) and words[index + 1] == "errexit":
            state = word == "-o"
        elif re.fullmatch(r"[-+][A-Za-z]+", word) and "e" in word[1:]:
            state = word[0] == "-"
    return state


def _heredoc_lines(script: str) -> set[int]:
    """1-based physical lines that are inside a heredoc body."""
    inside: set[int] = set()
    pending: list[tuple[str, bool]] = []
    current: tuple[str, bool] | None = None
    for number, raw in enumerate(script.split("\n"), 1):
        if current is not None:
            word, strip = current
            inside.add(number)
            if (raw.lstrip("\t") if strip else raw) == word:
                current = pending.pop(0) if pending else None
            continue
        for match in shell._HEREDOC.finditer(raw):
            pending.append((match.group(3), match.group(1) == "-"))
        if pending:
            current = pending.pop(0)
    return inside


def _short_flags(words: list[str]) -> set[str]:
    flags: set[str] = set()
    for word in words:
        if word == "--":
            break
        if word.startswith("--"):
            flags.add(word)
        elif word.startswith("-") and len(word) > 1:
            flags.update(word[1:])
    return flags


def _fails_on_nothing(body: str) -> str | None:
    """Why the substitution's status is a failure when it finds nothing, or None.

    `body` is the text inside `$(...)`. None when its status is not the
    matcher's, or the matcher is not one that fails on an empty answer.
    """
    if len(shell.raw_command_parts(body)) != 1 or re.search(r"\|\||&&", body):
        return None
    parts = shell.pipeline_parts(body)
    last = parts[-1][1]
    head = shell.command_head(last, shell.MATCHERS + ("jq",))
    if head is None or head[1]:
        return None
    words = shell.split(head[0])
    if not words:
        return None
    program = words[0].split("/")[-1]
    flags = _short_flags(words[1:])
    if program == "jq":
        if "e" not in flags and "--exit-status" not in flags:
            return None
        return "jq -e exits 1 when its last output is false or null"
    count = "c" in flags or "--count" in flags
    invert = "v" in flags or "--invert-match" in flags
    if "q" in flags or "--quiet" in flags:
        # Captures nothing; somebody wrote `$(grep -q ...)` for its status.
        return None
    letters = ("v" if invert else "") + ("c" if count else "")
    shown = f"{program} -{letters}" if letters else program
    nothing = "every line matches" if invert else "nothing matches"
    if count:
        return f"{shown} prints 0 and exits 1 when {nothing}"
    return f"{shown} exits 1 when {nothing}"


def _one_substitution(text: str, match: re.Match) -> bool:
    """Whether the `$(` after the `=` closes at the end, not halfway along.

    `n=$(a)$(b)` fits `_ASSIGNED` with `a)$(b` as the body.
    """
    if match.group("tick") is not None:
        return True
    opened = text.index("$(")
    closed = text.rindex(")")
    return (opened, closed) in shell._substitution_spans(text)


def _names(command: str, name: str) -> bool:
    return (
        re.search(rf"\$\{{?{re.escape(name)}\b", command) is not None
        or re.search(rf"\(\([^)]*\b{re.escape(name)}\b", command) is not None
    )


def scan(script: str, shell_line: str = "bash") -> list[Mute]:
    """Every capture in `script` that can end the step before its check runs."""
    on = errexit(shell_line)
    heredoc = _heredoc_lines(script)
    functions = shell.function_spans(script)
    lines = shell.logical_lines(script)

    found: list[Mute] = []
    depth = 0
    for index, (number, text) in enumerate(lines):
        top = depth == 0 and number not in heredoc
        depth = max(depth + shell.nesting_delta(text), 0)
        if not top or shell.in_function(functions, number):
            continue
        state = _set_errexit(text)
        if state is not None:
            on = state
            continue
        if not on:
            continue
        match = _ASSIGNED.match(text)
        if not match or not _one_substitution(text, match):
            continue
        body = match.group("paren") if match.group("paren") is not None else match.group("tick")
        why = _fails_on_nothing(body)
        if why is None:
            continue
        name = match.group(1)
        for later, after in lines[index + 1 :]:
            if later in heredoc:
                continue
            if _ASSIGNED.match(after) and after.startswith(f"{name}="):
                break
            if _CHECK.match(after) and _names(after, name):
                found.append(Mute(line=number, text=text, check=later, name=name, why=why))
                break
    return found
