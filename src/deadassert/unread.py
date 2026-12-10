"""Assertion-shaped constructs in a `run:` script that this tool does not read.

`deadassert` reads matchers -- `grep`, `rg` -- and says which of them cannot
fail. A step can assert in other ways, and the ones it cannot see fail in
exactly the shapes it exists to report. From `logbook#69`:

    stockbox roots -c loose.toml --json > loose.json
    python3 -c "
    import json
    tight = json.load(open('trees.json'))['shapes'][0]['candidates']
    loose = json.load(open('loose.json'))['shapes'][0]['candidates']
    assert loose > tight * 5, (loose, tight)
    "

That is an assertion whose truth depends on the runner image rather than on
the thing it names -- the same defect `deadassert` reported two steps up in
the same file -- and it was invisible, because it is a Python `assert` and
not a grep. The run said `2 findings` and `32 assertions in 20 scripts`, with
nothing to say that one of those 20 scripts asserted something it had not
read. The sweep that exists to find dead assertions walked past one.

**This module does not evaluate anything.** It finds the constructs and
counts them, so that a clean run says what it covered instead of implying it
covered everything -- the same move `deadassert` already makes with `not
decided:` and with the skipped non-POSIX shells. Deciding whether a `diff`
or a `jq -e` can fail is a different question, and a bigger one; the count is
the part that stops a clean run overclaiming.

Three shapes, chosen by counting what the organisation's 38 workflow files
actually use:

* `assert` -- a language's own assert, almost always Python via `python -c`
  or a heredoc. The one from `logbook#69`.
* `diff` -- and `cmp`. This is the shape this repository's own README
  recommends over `grep`, which is exactly why it needs counting: a file
  that takes the advice ends up with a tool that reads almost none of its
  assertions and does not currently admit it.
* `jq -e` -- the one jq invocation whose exit status is a verdict.
* `in function` -- a matcher inside a shell function body. One of two
  shapes here that `deadassert` could read and declines to: whether the body's
  verdict reaches the step depends on where the function is called, which
  `shell.scan` does not work out (logbook#66). It used to be silent about
  them, which is worse than either answer -- a repository whose guards all
  live in functions reported `Every assertion here fails when the thing it
  names stops being true.` over a file it had not read.
* `in a string` -- a matcher in a string a shell is told to run, `bash -c
  "..."` or `eval '...'`. The other one it declines: the string is one
  argument to another shell, not a line of this script (logbook#105).
* `in a compound` -- a matcher in a compound command written on one line,
  `case x in x) grep -q ok f;; esac` or `{ grep -q ok f; }`. Not declined
  on principle like the two above: `shell.scan` reads a line from its first
  command and never reached it, and said nothing (logbook#104).

`test "$s" -eq 0` and `[ -f x ]` are deliberately **not** counted, per the
caveat on `logbook#69`. They are the most common assertion in the org and
almost always sound -- the status *is* the assertion, with no pattern to rot
-- so counting them would put a non-zero number on nearly every file in the
org on day one and the number would stop being read. The cost of that choice
is real and it is written down in the README: a `test` whose captured status
came from the wrong command is not covered here either.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import shell

#: Programs whose exit status is a verdict about two files being equal.
DIFFERS = ("diff", "cmp")

#: Interpreters whose `-c` or heredoc body can hold an `assert`.
INTERPRETERS = ("python", "python3", "node", "ruby", "perl")

#: A line that *is* an assert statement, in an embedded program. `assert` is
#: not a shell command, so a `run:` line beginning with it is inside a
#: heredoc or a quoted `-c` body by construction. Requiring whitespace or a
#: bracket after the word keeps `assert_called_once()` and a bare mention of
#: `assertions` out.
_ASSERT_LINE = re.compile(r"^assert[\s(]")

#: An interpreter and an `assert` on one physical line: `python3 -c 'assert x'`.
#: `\bassert\b` rather than a substring so that `import deadassert` -- and the
#: name of this very package -- does not match.
_ASSERT_INLINE = re.compile(rf"\b(?:{'|'.join(INTERPRETERS)})\b.*\bassert\b")

#: Comment openers to skip. `#` covers both shell and Python; `//` covers an
#: embedded node program.
_COMMENT = ("#", "//")

#: Shell keywords that can sit in front of a simple command. `if diff -q a b;
#: then` is a `diff` assertion, and without this the clause's first word is
#: `if` and the construct is missed -- which is how the first version of this
#: module read `logbook#69`'s sibling shape as absent.
_KEYWORD = re.compile(r"^\s*(?:if|elif|while|until|then|else|do|done|fi|!|\{|\()\s+")

#: Operators that end one simple command and begin the next. A `case`
#: clause's terminators come first, longest first, so `;;&` is one operator
#: and is known to end a clause rather than read as `;;` and then `&`.
_OPERATORS = shell.CLAUSE_TERMINATORS + ("||", "&&", ";", "|", "&")

#: `case WORD in` on the front of a command: what is after it is a clause's
#: pattern, not a command -- logbook#104.
_CASE_HEAD = re.compile(rf"^case\s+{shell._PATTERN_WORD}\s+in\b\s*")


#: What sits in front of a string whose text a shell runs: `bash -c`, `sh
#: -ec`, `eval`. `$'` strings start one character late, hence the optional
#: `$` at the end.
_RUN_AS_SHELL = re.compile(
    r"(?:^|[\s;&|(/])(?:(?:ba|da|z|k|mk)?sh\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c[A-Za-z]*|eval)"
    r"\s+\$?$"
)


@dataclass
class Unread:
    """One assertion-shaped construct this tool did not read."""

    #: 1-based, within the script.
    line: int
    #: One of `assert`, `diff`, `jq -e`, `in function`, `in a string`,
    #: `in a compound`.
    kind: str
    #: The line it was found in, stripped, as one line.
    text: str


def _asserts(script: str) -> list[Unread]:
    """`assert` statements, found on physical lines.

    Physical rather than logical lines on purpose. `shell.logical_lines`
    models a shell script, and an embedded Python program is not one: the
    `python3 -c "` that opens it leaves a quote hanging that the shell
    tokeniser would have to track across the whole body to get right. The
    line-shape test below needs none of that, and it cannot be fooled into
    reporting the wrong line number.
    """
    found: list[Unread] = []
    for number, raw in enumerate(script.split("\n"), 1):
        text = raw.strip()
        if not text or text.startswith(_COMMENT):
            continue
        if _ASSERT_LINE.match(text) or _ASSERT_INLINE.search(text):
            found.append(Unread(line=number, kind="assert", text=text))
    return found


def _jq_asserts(words: list[str]) -> bool:
    """Whether a `jq` argv asks for `--exit-status`.

    Plain `jq -r .x` is extraction and its status says only that the JSON
    parsed. `-e` is the one that makes it a verdict about the value.
    """
    for word in words[1:]:
        if word == "--exit-status":
            return True
        if word.startswith("--"):
            continue
        if word.startswith("-") and len(word) > 1 and "e" in word[1:]:
            return True
    return False


def _simple_commands(text: str) -> list[tuple[int, str]]:
    """Every simple command in a logical line, with its offset in that line.

    `shell.pipeline_parts` splits on `|` alone, which is the right split for
    deciding whether a matcher's exit status survives its position. This
    module declines to decide that (see `_commands`) and wants something
    different: every place a command *starts*, so that the `diff` in
    `if diff -q a b; then ...` is found at all. So it splits on every
    operator and then steps over any shell keyword in front of the command.
    """
    out: list[tuple[int, str]] = []
    #: Whether the next command to start is a `case` clause, so `x)` in
    #: front of it is a pattern. True after `case WORD in` and after a
    #: clause's own `;;`, `;&` or `;;&`, and kept across the empty commands
    #: that `logical_lines`' `; ` joins leave between them -- logbook#104.
    clause = False

    def head(start: int) -> int:
        """Where the command starting at `start` really starts.

        Steps over keywords, a `case WORD in` and, after one, a clause's
        pattern. The pattern is stepped over here, before the operator
        scan, because `a|x)` holds a `|` that is not a pipe.
        """
        nonlocal clause
        while True:
            chunk = text[start:]
            match = _KEYWORD.match(chunk)
            if match:
                start += match.end()
                continue
            stripped = chunk.lstrip()
            lead = len(chunk) - len(stripped)
            match = _CASE_HEAD.match(stripped)
            if match:
                start += lead + match.end()
                clause = True
                continue
            match = shell.CLAUSE_PATTERN.match(stripped) if clause else None
            if match:
                start += lead + match.end()
                clause = False
                continue
            return start

    def emit(start: int, end: int) -> None:
        nonlocal clause
        chunk = text[start:end]
        if chunk.strip():
            out.append((start, chunk))
            clause = False

    begin = index = head(0)
    quote = None
    while index < len(text):
        ch = text[index]
        if quote:
            if ch == quote:
                quote = None
            index += 1
            continue
        if ch in "'\"":
            quote = ch
            index += 1
            continue
        for operator in _OPERATORS:
            if text.startswith(operator, index):
                emit(begin, index)
                if operator in shell.CLAUSE_TERMINATORS:
                    clause = True
                begin = index = head(index + len(operator))
                break
        else:
            index += 1
    emit(begin, len(text))
    return out


def _commands(script: str) -> list[Unread]:
    """`diff`, `cmp` and `jq -e` commands whose failure is not discarded.

    Two exclusions, and only two, because this is a disclosure and not a
    verdict:

    * inside `$(...)` or backticks -- a capture, feeding a variable, exactly
      as in `shell.scan`;
    * `|| true` on the logical line -- the failure is thrown away, so there
      is no assertion here to have missed.

    Everything else is counted, including a `diff` partway down a pipeline.
    Working out whether such a status reaches the step is the analysis this
    module is explicitly not doing, and guessing it away would reintroduce
    the silence the module exists to break.
    """
    found: list[Unread] = []
    programs = DIFFERS + ("jq",)
    written = shell.logical_lines(script)
    # A `case` clause's `pattern)` comes off first, as in `shell.scan`:
    # `x) diff a b;;` is a `diff`, not a command called `x)` -- logbook#102.
    for (lineno, text), (_, shown) in zip(shell.clause_bodies(written), written):
        if not any(name in text for name in programs):
            continue
        if shell.swallows(text):
            continue
        for offset, segment in _simple_commands(text):
            head = shell.command_head(segment, programs)
            if head is None:
                continue
            words = shell.split(head[0])
            if words is None:
                continue
            if shell.in_substitution(text, offset):
                continue
            if words[0].split("/")[-1] == "jq":
                if _jq_asserts(words):
                    found.append(Unread(line=lineno, kind="jq -e", text=shown))
            else:
                found.append(Unread(line=lineno, kind="diff", text=shown))
    return found


def _in_functions(script: str) -> list[Unread]:
    """Matchers inside a function body, on the physical line they sit on.

    Physical lines, like `_asserts` and for the same reason: the body is one
    logical line once `shell.logical_lines` has joined it, and a reader sent
    to the `name() {` line to look at a grep three lines below it will not
    thank us.

    Two exclusions, the same two `shell.scan` applies to a matcher it does
    read: a producing flag (`-o`, `-c`, `-l`) means the command is being run
    for its output, and `$(...)` means it is feeding a variable. Everything
    else in a function body is announced. Over-announcing here costs a line
    of output; under-announcing is the defect this exists to fix.
    """
    found: list[Unread] = []
    spans = shell.function_spans(script)
    if not spans:
        return []
    lines = script.split("\n")
    for first, last, _name in spans:
        for number in range(first, min(last, len(lines)) + 1):
            text = lines[number - 1].strip()
            if not text or text.startswith(_COMMENT):
                continue
            body = text
            if number == first:
                # `check() { grep -q x f; }` -- the definition's own prefix
                # hides the first command behind a head word that is the
                # function's name.
                head = shell.FUNCTION.match(text)
                if head:
                    body = text[head.end() :]
            for offset, segment in _simple_commands(body):
                command = shell.command_head(segment, shell.MATCHERS)
                if command is None:
                    continue
                words = shell.split(command[0])
                if words is None:
                    continue
                if shell.in_substitution(body, offset):
                    continue
                if shell.parse_matcher(words)[4]:
                    continue
                found.append(Unread(line=number, kind="in function", text=text))
    return found


def _in_strings(script: str) -> list[Unread]:
    """Matchers in command position inside a quoted string -- logbook#105.

    A string is an argument. Whether its text is ever run as shell depends
    on what receives it -- `bash -c` runs it, `echo` prints it, `ssh` runs it
    somewhere else -- and nothing in this script says which, so this declines
    to read it, the same way `_in_functions` declines a body it cannot place.
    Announcing it is the part that matters: before, a matcher in a
    `bash -c "..."` body that spanned lines was read as a command of the
    script it was quoted in, and reported as a finding or as `not decided`,
    neither of which is what the line is.

    Only a string a shell is told to run -- the argument of `sh -c`, `bash
    -ec` and the like, or of `eval` -- and only a matcher at the start of a
    command inside it. Anything else in quotes is data. Without this filter,
    deadassert's own CI gave 38 lines: 31 of `printf '%s\\n' "grep -q ..."`
    fixture text and a `sed` expression, burying the 6 a shell runs.
    Producing flags and `$(...)` are left out for the same reasons
    `_in_functions` leaves them out.
    """
    quoted = shell.strings(script)
    if quoted is None:
        return []
    lines = script.split("\n")
    found: list[Unread] = []
    for first, last in quoted.spans:
        before = script[script.rfind("\n", 0, first) + 1 : first]
        if not _RUN_AS_SHELL.search(before):
            continue
        body = script[first + 1 : last]
        if not any(name in body for name in shell.MATCHERS):
            continue
        # The string is a script, so it is read as one: its own logical
        # lines, `case` patterns off the front -- the `bash -c "case x in`
        # fixtures in deadassert's own CI put the matcher behind `x)`.
        base = script.count("\n", 0, first + 1)
        for lineno, text in shell.clause_bodies(shell.logical_lines(body)):
            for offset, segment in _simple_commands(text):
                command = shell.command_head(segment, shell.MATCHERS)
                if command is None:
                    continue
                words = shell.split(command[0])
                if words is None:
                    continue
                if shell.in_substitution(text, offset):
                    continue
                if shell.parse_matcher(words)[4]:
                    continue
                number = base + lineno
                found.append(
                    Unread(line=number, kind="in a string", text=lines[number - 1].strip())
                )
    return found


#: `|| true` or `|| :` straight after a command: its failure is thrown away.
_SWALLOWED_AFTER = re.compile(r"^\s*\|\|\s*(?:true\b|:\s*(?:;|$))")


def _in_compounds(script: str) -> list[Unread]:
    """Matchers `shell.scan` never reaches -- logbook#104.

    `shell.scan` reads a logical line from its first command, and a compound
    command it reads by walking the lines its body is written on. A body
    written on the *same* line as its opener has no lines of its own, so a
    matcher in it is not at the start of anything:

        case x in x) grep -q ok f;; esac
        { grep -q ok f; }
        if true; then grep -q ok f; fi

    Each of those fails the step under `bash -e` when `ok` is missing, and
    each used to come back `No assertions here`, exit 0. A `{ ... }` group
    written over several lines is the same shape, because `logical_lines`
    joins it into one (logbook#73).

    Reading them would mean taking the line apart into the lines it would
    have been, which is the analysis logbook#90 is still open for. This
    finds them and says so. The test is deliberately narrow, so it cannot
    disagree with `shell.scan` about anything `shell.scan` did read: only a
    logical line on which `shell.scan` read nothing at all, and only a
    matcher that `shell.scan` would itself have counted had it been at the
    start of the line -- not producing (`-c`, `-o`, `-l`), not feeding a
    variable, not thrown away by `|| true`, and when it is not `-q`, not
    feeding a pipe or a file. A function body is left to `_in_functions`.
    """
    written = shell.logical_lines(script)
    read = {item.line for item in shell.scan(script)}
    spans = shell.function_spans(script)
    physical = script.split("\n")
    found: list[Unread] = []
    for (lineno, text), (_, shown) in zip(shell.clause_bodies(written), written):
        if lineno in read or shell.in_function(spans, lineno):
            continue
        if not any(name in text for name in shell.MATCHERS):
            continue
        for offset, segment in _simple_commands(text):
            command = shell.command_head(segment, shell.MATCHERS)
            if command is None:
                continue
            words = shell.split(command[0])
            if words is None:
                continue
            if shell.in_substitution(text, offset):
                continue
            _, _, _, quiet, producing = shell.parse_matcher(words)
            if producing:
                continue
            rest = text[offset + len(segment) :]
            if _SWALLOWED_AFTER.match(rest):
                continue
            onward = rest.startswith("|") and not rest.startswith("||")
            if not quiet and (onward or shell._redirects_stdout(segment)):
                continue
            item = _physical(physical, lineno, command[0], shown)
            # `shell.scan` reports a matcher in a multi-line `{ ... }` on
            # its own line, not the group's first -- logbook#107.
            if item.line in read:
                continue
            found.append(item)
    return found


def _physical(lines: list[str], start: int, command: str, shown: str) -> Unread:
    """An `in a compound` entry on the physical line `command` is written on.

    A brace group over five lines is one logical line, and a reader sent to
    its `{` to look for a grep three lines down will not thank us -- the
    same reason `_in_functions` reports physical lines. Falls back to the
    logical line when the command is not found whole on one physical line,
    as with a backslash continuation.
    """
    for number in range(start, len(lines) + 1):
        if command in lines[number - 1] and not lines[number - 1].lstrip().startswith("#"):
            return Unread(line=number, kind="in a compound", text=lines[number - 1].strip())
    return Unread(line=start, kind="in a compound", text=shown)


def scan(script: str) -> list[Unread]:
    """Every assertion-shaped construct in `script` that `shell.scan` ignores.

    Sorted by line, so the report reads in file order.
    """
    return sorted(
        _asserts(script)
        + _commands(script)
        + _in_functions(script)
        + _in_strings(script)
        + _in_compounds(script),
        key=lambda item: item.line,
    )
