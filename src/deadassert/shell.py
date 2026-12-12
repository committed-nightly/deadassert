"""Find the assertions in a shell script, and say which way round each fails.

An assertion, here, is a command whose **exit status** decides whether the CI
step passes. `grep -q 'all clear' out.txt` is one. `grep -c 'x' out.txt > n`
is not -- it is extraction, and its status is incidental to what it is for.
Telling those two apart is most of this file, and getting it wrong in the
generous direction is how a tool like this becomes something people turn off.

The distinction that the rest of `deadassert` is built on is **polarity**:

* `needs-match` -- the step fails when the pattern is *absent*. If the output
  it names changes, CI goes red and somebody fixes it. It rots loudly.
* `needs-no-match` -- the step fails when the pattern is *present*. If the
  output it names changes, the assertion keeps passing, forever, while no
  longer checking anything. It rots silently.

Four things in here exist because the first version got them wrong against
real workflow files, and each one was a false positive rather than a miss:

1. A leading `!` negates the whole **pipeline**, not the command it sits in
   front of. `! printf '%s' "$out" | grep -q X` fails the step when grep
   *does* match, and the `!` is five words away from the grep.
2. A branch can fail the step without an `exit`. Under `bash -e`, which is
   what GitHub Actions runs, a bare `grep -q X f` in an `else` is itself an
   assertion and fails the step on its own. A branch holding only that is not
   a branch that does nothing.
3. `line=$(whichrc -q | grep '\\.bash_login:') || true` is a capture, not a
   swallowed assertion. The `|| true` is correct there -- no match is an
   expected answer, and the test comes later, on the variable.
4. A branch that fails *because a second matcher missed* does not make the
   condition the verdict. `if grep -q A f; then :; else grep -q B f; fi`
   fails only when neither pattern matches, so neither one decides the step
   on its own, and calling the condition `needs-match` is a claim the step
   does not make -- logbook#78.

Where a shape is recognised but cannot be decided, the assertion carries
`polarity="undecided"` and a sentence saying why, and `analyse` prints it
under `not decided:`. Getting that wiring wrong is quiet in a particular way:
a reason attached to an assertion still labelled `needs-match` is never
printed *and* the assertion is counted and may stand as a witness. Three of
these sentences could not print at all before logbook#77 and logbook#78.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

#: Programs whose exit status answers "did this appear?".
MATCHERS = ("grep", "egrep", "fgrep", "rg")

#: Flags that mean the command is being run for its output, not its verdict.
PRODUCING = ("o", "c", "l", "L")

#: Flags that mean the command is being run for its verdict only.
QUIET = ("q", "s")

#: Polarities for which the step's pass/fail actually depends on the match.
LIVE = ("needs-match", "needs-no-match")

#: A command that fails the step, at the start of a command list. The
#: keyword alternative is not decoration: `then` and `do` separate commands
#: exactly as `;` does, so without it the only statement in
#: `if grep -q x f; then exit 1; fi` is invisible and a working guard reads
#: as `decorative`. Found while fixing logbook#73, which is the same
#: blindness one newline further along.
_FAILING = re.compile(
    r"(?:^|[;&|{(]\s*|\b(?:then|else|do)\s+)"
    r"(?:exit\s+[1-9]|exit\s*$|false\b|return\s+[1-9])"
)
_SWALLOW = re.compile(r"\|\|\s*(?:true\b|:\s*(?:;|$))")
_LONG_PRODUCING = ("--only-matching", "--count", "--files-with-matches", "--files-without-match")


@dataclass
class Assertion:
    """One matcher command whose exit status reaches the step's exit status."""

    #: 1-based, within the script.
    line: int
    #: The logical line it was found in, comments stripped, as one line.
    text: str
    program: str
    pattern: str | None
    polarity: str
    #: Fixed-string matching: `-F`, `fgrep`, or `rg -F`.
    fixed: bool
    #: Whole-line matching: `-x`.
    anchored: bool
    #: Set when the shape was recognised but not decided. Never a finding.
    undecided: str | None = None
    #: Set on a finding polarity whose kind's usual sentence would be wrong
    #: about this one -- why *this* assertion cannot fail the step.
    reason: str | None = None

    @property
    def live(self) -> bool:
        return self.polarity in LIVE


def _strip_comment(line: str) -> str:
    """Drop a trailing `#` comment, respecting quotes.

    Naive splitting on `#` would cut `grep -qF '^not checked: #3'` in half and
    silently change the pattern being reported.
    """
    out: list[str] = []
    quote = None
    for index, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            continue
        if ch == "#" and (index == 0 or line[index - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out)


#: A `{` opens a brace group only in word position. `${VAR}`, `awk '{print}'`
#: and a brace expansion are all part of a word and open nothing.
_GROUP_OPEN_AFTER = " \t;&|("

#: A function definition: `name() {`, `function name {`, either with a body
#: that opens on the same line. Both forms are bash; the first is POSIX.
FUNCTION = re.compile(
    r"^(?:function\s+([A-Za-z_]\w*)\s*(?:\(\s*\))?|([A-Za-z_]\w*)\s*\(\s*\))\s*\{"
)


def group_delta(text: str) -> int:
    """Net brace-group depth across one physical line.

    Counts only a `{` or `}` that stands as a word of its own, outside quotes
    and outside `$(...)`, `${...}` and backticks. Everything that rule leaves
    out is there because of what the depth is used for: a logical line stays
    open while the depth is positive, so a stray `{` that never closes would
    swallow the rest of the script. Quote state is per line, matching
    `_strip_comment`; a brace inside a string that spans lines is the one
    thing this miscounts, and `logical_lines` falls back when the script does
    not balance.
    """
    delta = 0
    quote: str | None = None
    #: Closers owed to `$(`, `${` and backticks. A brace is only a group
    #: while this is empty.
    stack: list[str] = []
    index = 0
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
        if ch == "`":
            if stack and stack[-1] == "`":
                stack.pop()
            else:
                stack.append("`")
            index += 1
            continue
        if ch == "$" and index + 1 < len(text) and text[index + 1] in "({":
            stack.append(")" if text[index + 1] == "(" else "}")
            index += 2
            continue
        if ch == "(" and stack:
            stack.append(")")
            index += 1
            continue
        if ch in ")}" and stack and stack[-1] == ch:
            stack.pop()
            index += 1
            continue
        if not stack:
            if ch == "{" and (index == 0 or text[index - 1] in _GROUP_OPEN_AFTER):
                after = text[index + 1 : index + 2]
                if after in ("", " ", "\t"):
                    delta += 1
            elif ch == "}" and (index == 0 or text[index - 1] in " \t;&("):
                delta -= 1
        index += 1
    return delta


#: Keywords that open a compound command, and the words that close one. A `;`
#: inside one of these separates commands *inside the nested block*, not the
#: commands of the list being read, so it must not split one.
_BLOCK_OPEN = ("if", "while", "until", "for", "case", "select")
_BLOCK_CLOSE = ("fi", "done", "esac")

#: What may stand immediately before a word for that word to be a command
#: rather than an argument. Without this `echo fi` closes a block.
_COMMAND_AFTER = ";&|({"
_COMMAND_KEYWORD = re.compile(r"(?:^|[;\s&|(){])(?:then|else|elif|do|in)$")

#: A command list keeps going after `then`, `else`, `do` and `in` exactly as
#: it does after a `;` -- the reason `_FAILING` lists them too. Stripped off
#: the front of a part so the command behind one is visible to both.
LEADING_KEYWORD = re.compile(r"^(?:then|else|elif|do|in)\s+")

#: What ends a `case` clause, longest first so `;;&` is not read as `;;`.
#: `;;` ends the `case`; `;&` runs the next clause's body; `;;&` tests the
#: next clause's patterns, so what runs after it depends on the value.
CLAUSE_TERMINATORS = (";;&", ";;", ";&")

#: A `case` clause's patterns, `x)`, `a|b)`, `(*.txt)`, `"a b")`, on the
#: front of a line. The word class leaves out what cannot be in an unquoted
#: pattern -- blanks, parentheses, `|`, `;`, `&`, redirections -- which is
#: also what keeps `(cd x && make)` and `$(cmd) arg` from matching.
_PATTERN_WORD = r"""(?:"[^"]*"|'[^']*'|[^\s()|;&<>'"])+"""
CLAUSE_PATTERN = re.compile(rf"^\(?\s*{_PATTERN_WORD}(?:\s*\|\s*{_PATTERN_WORD})*\s*\)\s*")

#: A clause terminator at the end of a line: never part of the command
#: before it, and outside a `case` it is a syntax error.
_TRAILING_TERMINATOR = re.compile(r"\s*;(?:;&?|&)\s*$")


def _is_command(text: str, index: int) -> bool:
    """Whether the word at `index` stands where a command can start."""
    before = text[:index].rstrip()
    if not before:
        return True
    return before[-1] in _COMMAND_AFTER or bool(_COMMAND_KEYWORD.search(before))


def command_parts(text: str) -> list[str]:
    """`text` split on the `;` that separate one command from the next.

    The scanning rules are `group_delta`'s, for the same reason: a `;` only
    separates commands at the top level, and not one inside quotes,
    `$(...)`, `${...}`, backticks, a `{ ... }` group, a `(...)` subshell or a
    nested `if`/`while`/`case`. Each part comes back stripped, with any
    leading `then`/`else`/`do` dropped, because a part is handed to
    `_bare_assertion` and `command_head` starts its match at the program
    name -- `then grep -q X f` reads as a command called `then`.

    Why this is a splitter and not a regex: the two shapes it has to keep
    apart are one `;` deep each.

        grep -q 'B' f; exit 1          two commands -- the exit is nobody's verdict
        grep -q 'B' f || { echo; exit 1; }   one command -- the exit is grep's verdict

    `&&` and `||` are left alone on purpose: they make what follows
    conditional on a verdict, which is the distinction `_branch_polarity`
    exists to read. A lone `&` separates commands too and is also left
    alone -- not splitting declines rather than over-claims, and nothing in
    37 workflow files backgrounds a command in a branch.
    """
    stripped = (LEADING_KEYWORD.sub("", part.strip()) for part in _scan_commands(text)[0])
    return [part for part in stripped if part and part not in CLAUSE_TERMINATORS]


def raw_command_parts(text: str) -> list[str]:
    """`command_parts` without dropping a leading `then`/`else`/`elif`/`do`.

    `_reaches_the_end` needs those: an `else` after a command ends that
    command's branch rather than running after it. It needs a `case`
    clause's `;;`, `;&` or `;;&` for the same reason, so those come back
    too, each as a part of its own.
    """
    return [part.strip() for part in _scan_commands(text)[0] if part.strip()]


def block_events(text: str) -> list[str]:
    """The compound-command keywords `text` opens and closes, in order.

    Same scanner as `nesting_delta`, so `echo fi` closes nothing. Brace
    groups and subshells are not listed; `nesting_delta` counts them, and a
    caller that sees the two disagree knows one is open.
    """
    return _scan_commands(text)[2]


def nesting_delta(text: str) -> int:
    """How many compound commands `text` leaves open: `if ...; then` is 1, `fi` is -1.

    Counted by the same scanner as `command_parts`, so an `if` inside quotes or
    after `echo` opens nothing. A brace group or subshell left open on a line of
    its own counts too; `logical_lines` normally joins those, but falls back to
    one line at a time when the script's braces do not balance.
    """
    return _scan_commands(text)[1]


def _scan_commands(text: str) -> tuple[list[str], int, list[str], list[tuple[int, int]]]:
    """`command_parts` and `nesting_delta` in one pass. See both.

    The fourth value is where each part sits in `text`, for `unfold`, which
    has to cut a `case` clause off at its terminator and carry on after it.
    """
    parts: list[str] = []
    spans: list[tuple[int, int]] = []
    start = 0
    quote: str | None = None
    #: Closers owed to `$(`, `${` and backticks, as in `group_delta`.
    stack: list[str] = []
    braces = 0
    parens = 0
    block = 0
    events: list[str] = []
    #: The open compound keywords, innermost last, so a `case` can be told
    #: from the `if` inside it. `block` is their count, but can go negative
    #: on a line holding only a closer; this cannot.
    blocks: list[str] = []
    #: Where the innermost `case` is in its own grammar -- logbook#110.
    #: "header" until its `in`, then "pattern" until the `)` that ends a
    #: clause's patterns, then "body" until a `;;`, `;&` or `;;&` puts it
    #: back to "pattern". Inside a pattern no word opens or closes a block
    #: (`for)` is a pattern, not a loop), except `esac`, and its `(` and `)`
    #: are the pattern's, not a subshell's.
    case_at: list[str] = []
    #: Where the last pattern's `)` ended: the first word after it is a
    #: command, though `)` is not in `_COMMAND_AFTER` -- see `_is_command`.
    after_pattern = -1
    index = 0
    while index < len(text):
        ch = text[index]
        in_pattern = bool(blocks) and blocks[-1] == "case" and case_at[-1] == "pattern"
        if quote:
            if ch == quote:
                quote = None
            index += 1
            continue
        if ch in "'\"":
            quote = ch
            index += 1
            continue
        if ch == "`":
            if stack and stack[-1] == "`":
                stack.pop()
            else:
                stack.append("`")
            index += 1
            continue
        if ch == "$" and index + 1 < len(text) and text[index + 1] in "({":
            stack.append(")" if text[index + 1] == "(" else "}")
            index += 2
            continue
        if ch == "(" and stack:
            stack.append(")")
            index += 1
            continue
        if ch in ")}" and stack and stack[-1] == ch:
            stack.pop()
            index += 1
            continue
        if stack:
            index += 1
            continue
        if ch == "{" and (index == 0 or text[index - 1] in _GROUP_OPEN_AFTER):
            if text[index + 1 : index + 2] in ("", " ", "\t"):
                braces += 1
            index += 1
            continue
        if ch == "}" and (index == 0 or text[index - 1] in " \t;&("):
            braces -= 1
            index += 1
            continue
        if in_pattern and ch in "()":
            if ch == ")":
                case_at[-1] = "body"
                after_pattern = index + 1
            index += 1
            continue
        if ch == "(":
            parens += 1
            index += 1
            continue
        if ch == ")":
            parens = max(parens - 1, 0)
            index += 1
            continue
        if ch.isalpha() or ch == "_":
            word = re.match(r"\w+", text[index:]).group(0)
            if blocks and blocks[-1] == "case" and case_at[-1] == "header":
                if word == "in":
                    case_at[-1] = "pattern"
            elif in_pattern and word != "esac":
                pass
            elif _is_command(text, index) or (
                after_pattern >= 0 and not text[after_pattern:index].strip()
            ):
                if word in _BLOCK_OPEN:
                    block += 1
                    events.append(word)
                    blocks.append(word)
                    case_at.append("header" if word == "case" else "")
                elif word in _BLOCK_CLOSE:
                    block -= 1
                    events.append(word)
                    if blocks:
                        blocks.pop()
                        case_at.pop()
            index += len(word)
            continue
        if ch == ";" and blocks and blocks[-1] == "case" and case_at[-1] == "body":
            if text.startswith((";;", ";&"), index):
                case_at[-1] = "pattern"
        if ch == ";" and braces <= 0 and parens <= 0 and block <= 0:
            parts.append(text[start:index])
            spans.append((start, index))
            # `;;`, `;&` and `;;&` end a `case` clause. Split as two `;`
            # they came back as empty parts and were dropped, so nothing
            # downstream could tell "end of this clause" from "the next
            # command" -- logbook#102. Kept as a part of their own.
            terminator = next(t for t in CLAUSE_TERMINATORS + (";",) if text.startswith(t, index))
            if terminator != ";":
                parts.append(terminator)
                spans.append((index, index + len(terminator)))
            start = index + len(terminator)
            index += len(terminator)
            continue
        index += 1
    parts.append(text[start:])
    spans.append((start, len(text)))
    return parts, block + braces + parens, events, spans


def clause_bodies(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """`lines` with each `case` clause's `pattern)` taken off the front.

    logbook#102. `x) grep -q ok f;;` reads as a command whose program is
    `x)`, so no matcher is found on it, and a script whose one assertion is
    written that way was told `No assertions here`. It is the same move as
    `LEADING_KEYWORD` taking `then` off -- the command list starts after it.

    Only a line whose innermost open block is a `case` is touched, because
    that is the only place a pattern can stand. A `pattern)` with nothing
    after it leaves an empty line, which reads as no command at all.
    """
    out: list[tuple[int, str]] = []
    blocks: list[str] = []
    for lineno, text in lines:
        if blocks and blocks[-1] == "case":
            text = CLAUSE_PATTERN.sub("", text, count=1)
        out.append((lineno, text))
        for word in block_events(text):
            if word in _BLOCK_OPEN:
                blocks.append(word)
            elif blocks:
                blocks.pop()
    return out


#: Where a compound command can end: its closing word, with nothing after
#: it that would carry the command on. `unfold` checks each one.
_CLOSER = re.compile(r"(?:\}|\)|\bfi|\bdone|\besac)(?=[\s;&|)}]|$)")
_LOOPS = ("for", "while", "until", "select")
_BRANCH_WORD = re.compile(r"^(then|elif|else)\b\s*(.*)$", re.S)


def _whole(text: str) -> bool:
    """Whether `text` is one compound command and nothing else.

    `{ grep -q ok f; } || exit 1` gives the group's status to the `||`, and
    `if a; then b; fi && c` gives the `if`'s to the `&&`. Taken apart, both
    would read as if the inside stood alone, so the compound has to close at
    the very end and nowhere before it.
    """
    if nesting_delta(text) != 0:
        return False
    for match in _CLOSER.finditer(text):
        if match.end() < len(text) and nesting_delta(text[: match.end()]) <= 0:
            return False
    return True


def _listed(text: str) -> list[str] | None:
    """A command list as the lines it would be written on, compounds unfolded."""
    out: list[str] = []
    for part in _scan_commands(text)[0]:
        part = part.strip()
        if not part:
            continue
        if part in CLAUSE_TERMINATORS:
            return None
        out.extend(unfold(part) or [part])
    return out


def _unfold_if(inner: str) -> list[str] | None:
    lines: list[str] = []
    header: str | None = "if"
    condition: list[str] = []
    body: list[str] = []
    for part in _scan_commands(inner)[0]:
        part = part.strip()
        if not part:
            continue
        if part in CLAUSE_TERMINATORS:
            return None
        word = _BRANCH_WORD.match(part)
        rest = word.group(2).strip() if word else part
        if word and word.group(1) == "then":
            if header is None or not condition:
                return None
            lines.append(f"{header} {'; '.join(condition)}; then")
            header, condition = None, []
        elif word and word.group(1) == "elif":
            if header is not None:
                return None
            lines.extend(body)
            body, header, condition = [], "elif", [rest] if rest else []
            continue
        elif word:
            if header is not None:
                return None
            lines.extend(body)
            body = []
            lines.append("else")
        elif header is not None:
            condition.append(part)
            continue
        if rest:
            body.extend(unfold(rest) or [rest])
    if header is not None:
        return None
    return lines + body + ["fi"]


def _unfold_loop(keyword: str, inner: str) -> list[str] | None:
    header: list[str] = []
    body: list[str] | None = None
    for part in _scan_commands(inner)[0]:
        part = part.strip()
        if not part:
            continue
        if part in CLAUSE_TERMINATORS:
            return None
        if body is None:
            word = re.match(r"^do\b\s*(.*)$", part, re.S)
            if not word:
                header.append(part)
                continue
            body, part = [], word.group(1).strip()
            if not part:
                continue
        body.extend(unfold(part) or [part])
    if body is None or not header:
        return None
    return [f"{keyword} {'; '.join(header)}; do", *body, "done"]


def _unfold_case(text: str) -> list[str] | None:
    head = re.match(r"^case\s+(.+?)\s+in\s", text)
    if not head:
        return None
    lines = [text[: head.end()].strip()]
    rest = text[head.end() : -len("esac")]
    while True:
        # A clause's own `;;` joined to the next line by `logical_lines`'
        # `; ` leaves a stray `;` in front of the next pattern.
        rest = rest.lstrip(" \t;")
        if not rest:
            break
        pattern = CLAUSE_PATTERN.match(rest)
        if not pattern:
            return None
        after = rest[pattern.end() :]
        parts, _, _, spans = _scan_commands(after)
        cut = next((i for i, part in enumerate(parts) if part in CLAUSE_TERMINATORS), None)
        if cut is None:
            body_text, terminator, rest = after, "", ""
        else:
            body_text, terminator = after[: spans[cut][0]], parts[cut]
            rest = after[spans[cut][1] :]
        body = _listed(body_text)
        if body is None:
            return None
        label = pattern.group(0).strip()
        if len(body) <= 1:
            lines.append(" ".join([label, *body]) + terminator)
        else:
            lines.extend([label, *body[:-1], body[-1] + terminator])
    return [*lines, "esac"]


def unfold(text: str) -> list[str] | None:
    """A compound written on one line, as the lines it would have been written on.

    logbook#107. `scan` reads a logical line from its first command, and it
    reads a compound by walking the lines its body is on. A body on the same
    line as its opener has no lines of its own, so

        case x in x) grep -q ok f;; esac
        { grep -q ok f; }
        if true; then grep -q ok f; fi

    were read by nothing, though each fails the step under `bash -e` when
    `ok` is missing. Here they become

        case x in          {                  if true; then
        x) grep -q ok f;;  grep -q ok f       grep -q ok f
        esac               }                  fi

    which is what `scan` already reads, so the walk that decides them is the
    one that decides the multi-line spelling -- nothing new decides anything.
    Nested compounds unfold too.

    `None` when `text` is not one whole compound: an ordinary command, a
    compound with anything after its closing word, or one this cannot take
    apart with confidence.
    """
    text = text.strip()
    if not text or not _whole(text):
        return None
    first = re.match(r"^[^\s;]+", text)
    word = first.group(0) if first else ""
    if word == "{" and text.endswith("}") and text[-2:-1] in (" ", "\t", ";"):
        body = _listed(text[1:-1])
        return None if body is None else ["{", *body, "}"]
    if text.startswith("(") and not text.startswith("((") and text.endswith(")"):
        body = _listed(text[1:-1])
        return None if body is None else ["(", *body, ")"]
    if word == "if" and re.search(r"\bfi$", text):
        return _unfold_if(text[2:-2])
    if word in _LOOPS and re.search(r"\bdone$", text):
        return _unfold_loop(word, text[len(word) : -len("done")])
    if word == "case" and re.search(r"\besac$", text):
        return _unfold_case(text)
    return None


def _unfold_clause(text: str, body: str) -> list[str] | None:
    """A `case` clause's line whose body is a one-line compound, unfolded.

    `x) if a; then grep -q ok f; fi;;` inside a `case` written over several
    lines, or `{ ...; };;` when the group opened on the line after `x)`.
    `body` is the line as `clause_bodies` left it, pattern off; the pattern
    and the terminator go back on the first and last pieces, which is how
    `_unfold_case` writes a clause out. `None` when the line has neither,
    because then it is `unfold`'s and `unfold` already said no.
    """
    label = text[: len(text) - len(body)].strip()
    end = _TRAILING_TERMINATOR.search(body)
    if not label and not end:
        return None
    terminator = end.group(0).strip() if end else ""
    pieces = unfold(body[: end.start()] if end else body)
    if pieces is None:
        return None
    return [*([label] if label else []), *pieces[:-1], pieces[-1] + terminator]


def unfolded(script: str, written: list[tuple[int, str]]) -> list[tuple[int, str, str]]:
    """`written` with every one-line compound unfolded, as `(line, text, shown)`.

    `line` is the physical line a piece is written on when it can be found
    there -- a `{ ... }` group over several lines is one logical line, and a
    reader sent to its `{` to look at a grep three lines down will not thank
    us. `shown` is that physical line, or the logical line when it was not
    found, so a report quotes what the author wrote rather than this
    module's reconstruction of it.
    """
    physical = script.split("\n")
    out: list[tuple[int, str, str]] = []
    bodies = clause_bodies(written)
    for position, (lineno, text) in enumerate(written):
        pieces = unfold(text) or _unfold_clause(text, bodies[position][1])
        if pieces is None:
            out.append((lineno, text, text))
            continue
        last = written[position + 1][0] - 1 if position + 1 < len(written) else len(physical)
        cursor = lineno
        for piece in pieces:
            for number in range(cursor, last + 1):
                raw = physical[number - 1]
                if piece in raw and not raw.lstrip().startswith("#"):
                    cursor = number
                    break
            same = lineno == last or cursor == lineno and physical[lineno - 1].strip() == text
            out.append((cursor, piece, text if same else physical[cursor - 1].strip()))
    return out


def function_spans(script: str) -> list[tuple[int, int, str]]:
    """`(first line, last line, name)` for each function definition.

    Over physical lines, so the span is usable for reporting the line a
    command inside the body is really on. An unclosed body runs to the end of
    the script: that is a malformed function, and claiming it ends earlier
    would put commands that are inside it outside.
    """
    spans: list[tuple[int, int, str]] = []
    depth = 0
    start = 0
    name = ""
    for number, raw in enumerate(script.split("\n"), 1):
        body = _strip_comment(raw).rstrip()
        if depth == 0:
            match = FUNCTION.match(body.strip())
            if match:
                start = number
                name = match.group(1) or match.group(2)
                depth = group_delta(body)
                if depth <= 0:
                    spans.append((number, number, name))
                    depth = 0
                continue
            continue
        depth += group_delta(body)
        if depth <= 0:
            spans.append((start, number, name))
            depth = 0
    if depth > 0:
        spans.append((start, len(script.split("\n")), name))
    return spans


def in_function(spans: list[tuple[int, int, str]], line: int) -> str | None:
    """The name of the function whose body holds `line`, if any."""
    for first, last, name in spans:
        if first <= line <= last:
            return name
    return None


#: A logical line is still open after one of these: the newline that follows
#: is not a command separator, it is whitespace before the next word.
#: Not after a `case` clause's `;;`, `;&` or `;;&`, which end the clause
#: rather than continue it -- joined, `x) grep -q ok f;;` swallowed the next
#: clause's pattern line, and the pattern sat mid-line where nothing reads
#: it (logbook#102).
_OPEN = re.compile(r"(?:\|\||&&|(?<![;&])&|\||(?<!;);|\{)$")

#: The same, for the keywords that can only be followed by a command list.
#: Only consulted inside a brace group, because at the top level an `if ...;
#: then` line is deliberately left as its own logical line for
#: `_branch_polarity` to walk.
_OPEN_KEYWORD = re.compile(r"(?:\bthen|\bdo|\belse|\bin)$")


#: A heredoc's opening operator and its delimiter word, quoted or not.
#: `<<<` is a here-string and opens nothing, hence the lookarounds.
_HEREDOC = re.compile(r"(?<!<)<<(-?)(?!<)\s*(['\"]?)([A-Za-z_][\w.-]*)\2")


@dataclass(frozen=True)
class Strings:
    """Where a script's quoted strings are, for the parts that span lines.

    `opens[i]` is the quote physical line `i + 1` starts inside -- `'`, `"`
    or `$'` -- or `""` if it starts in live shell. `spans` are the outermost
    quoted strings, as the offsets of their opening and closing quote, in
    the order they appear.
    """

    opens: list[str]
    spans: list[tuple[int, int]]


def strings(script: str) -> Strings | None:
    """Track quoting across the whole script, the way bash does.

    The other scanners in this module start every physical line outside
    quotes, which is right for every line that is not inside a string and
    wrong for the ones that are -- logbook#105. In

        bash -e -c "if true; then
          grep -qE 'oops' out.txt && echo x
        fi" > /dev/null; first=$?

    the middle line is part of one argument to `bash`. It is not a command of
    this script, and reading it as one gave a `decorative` on deadassert's
    own CI fixture under one version and a `not decided` under the next.

    Heredoc bodies are stepped over without being tracked: they are not
    shell, an apostrophe in one is common, and a quote that a heredoc left
    open would swallow every live line after it. `None` when the quotes do
    not close by the end of the script, for the same reason `logical_lines`
    gives up on braces that do not balance: the conservative direction is
    to read line by line, as before.
    """
    opens: list[str] = []
    spans: list[tuple[int, int]] = []
    #: Open contexts, innermost last: a quote, `$'` for an ANSI-C string,
    #: `(` for `$(`, or a backtick.
    stack: list[str] = []
    start = 0
    offset = 0
    pending: list[tuple[str, bool]] = []
    heredoc: tuple[str, bool] | None = None

    for raw in script.split("\n"):
        top = stack[-1] if stack else ""
        opens.append(top if top in ("'", '"', "$'") else "")
        if heredoc is not None:
            word, strip = heredoc
            if (raw.lstrip("\t") if strip else raw) == word:
                heredoc = pending.pop(0) if pending else None
            offset += len(raw) + 1
            continue

        index = 0
        while index < len(raw):
            ch = raw[index]
            top = stack[-1] if stack else ""
            if top == "'":
                if ch == "'":
                    stack.pop()
                    if not stack:
                        spans.append((start, offset + index))
                index += 1
                continue
            if top in ('"', "$'"):
                if ch == "\\":
                    index += 2
                    continue
                if (ch == '"' and top == '"') or (ch == "'" and top == "$'"):
                    stack.pop()
                    if not stack:
                        spans.append((start, offset + index))
                    index += 1
                    continue
                if top == '"' and raw.startswith("$(", index):
                    stack.append("(")
                    index += 2
                    continue
                if top == '"' and ch == "`":
                    stack.append("`")
                index += 1
                continue

            # Live shell: the top level, or inside `$(...)` or backticks.
            if ch == "\\":
                index += 2
                continue
            if ch == "#" and (index == 0 or raw[index - 1] in " \t;&|("):
                break
            if ch in "'\"" or raw.startswith("$'", index):
                if not stack:
                    start = offset + index + (1 if ch == "$" else 0)
                if ch == "$":
                    stack.append("$'")
                    index += 2
                else:
                    stack.append(ch)
                    index += 1
                continue
            if ch == "`":
                if top == "`":
                    stack.pop()
                else:
                    stack.append("`")
                index += 1
                continue
            if raw.startswith("$(", index):
                stack.append("(")
                index += 2
                continue
            if ch == "(" and top == "(":
                stack.append("(")
            elif ch == ")" and top == "(":
                stack.pop()
            elif ch == "<":
                match = _HEREDOC.match(raw, index)
                if match:
                    pending.append((match.group(3), match.group(1) == "-"))
                    index = match.end()
                    continue
            index += 1

        if pending and not stack:
            heredoc = pending.pop(0)
        offset += len(raw) + 1

    if stack:
        return None
    return Strings(opens=opens, spans=spans)


def logical_lines(script: str) -> list[tuple[int, str]]:
    """The script as logical lines, each with the 1-based line it starts on.

    Joins backslash continuations and lines left open by a trailing `|`, `||`,
    `&&`, `;` or `{`, because an assertion is routinely written across two
    physical lines and its polarity lives on the second one.

    A brace group holds the line open until it closes, and the newlines inside
    it are joined as the command separators they are -- logbook#73. Before
    that, `cmd || {` joined one line and stopped, so

        echo hi | grep -qxF X || {
            echo "no"
            exit 1
          }

    came out as `echo hi | grep -qxF X || { echo "no"`, the `exit 1` was never
    seen, and a working assertion was reported as `decorative`. Joining with
    `; ` rather than a space is the whole fix: `_FAILING` looks for an `exit`
    that starts a command, and `"no" exit 1` does not.

    A script whose braces do not balance gets the old line-at-a-time
    behaviour. That is the conservative direction -- an unclosed `{`, whether
    in a heredoc or from a brace this miscounts, would otherwise swallow every
    line after it.
    """
    lines = script.split("\n")
    quoted = strings(script)
    opens = quoted.opens if quoted else [""] * len(lines)
    # A line that starts inside a string is handed to the per-line scanners
    # with its opening quote in front, so a `#` or a `{` in the string is
    # read as the text it is. The quote comes off again before joining.
    bodies: list[str] = []
    deltas: list[int] = []
    for raw, inside in zip(lines, opens):
        quote = "'" if inside == "$'" else inside
        body = _strip_comment(quote + raw)[len(quote) :].rstrip()
        bodies.append(body)
        deltas.append(group_delta(quote + body))
    #: Whether physical line `n` (0-based) ends inside a string.
    unclosed = opens[1:] + [""]
    groups = sum(deltas) == 0

    out: list[tuple[int, str]] = []
    buffer = ""
    start = 0
    depth = 0
    separate = False
    for number, body in enumerate(bodies, 1):
        stripped = body.strip()
        if not buffer:
            if not stripped:
                continue
            start = number
        if body.endswith("\\"):
            buffer += body[:-1].strip() + " "
            if groups:
                depth += deltas[number - 1]
            continue
        if separate and stripped:
            buffer += "; "
        separate = False
        buffer += stripped
        if groups:
            depth += deltas[number - 1]
        # A newline inside quotes is part of the string, not the end of a
        # command -- logbook#105.
        if unclosed[number - 1]:
            buffer += " "
            continue
        if _OPEN.search(buffer) or (depth > 0 and _OPEN_KEYWORD.search(buffer)):
            buffer += " "
            continue
        if depth > 0:
            separate = True
            continue
        out.append((start, buffer.strip()))
        buffer = ""
        depth = 0
    if buffer.strip():
        out.append((start, buffer.strip()))
    return out


def _substitution_spans(text: str) -> list[tuple[int, int]]:
    """Character spans covered by `$(...)` or backticks.

    A matcher inside one of these is feeding a variable, not deciding the
    step. `<(...)` is deliberately not included: a process substitution is an
    argument, and the matcher outside it is still the assertion.
    """
    spans: list[tuple[int, int]] = []
    quote = None
    stack: list[int] = []
    index = 0
    while index < len(text):
        ch = text[index]
        if quote == "'":
            if ch == "'":
                quote = None
            index += 1
            continue
        if ch == "'" and quote is None:
            quote = "'"
            index += 1
            continue
        if ch == '"' and quote in (None, '"'):
            quote = None if quote == '"' else '"'
            index += 1
            continue
        if ch == "`":
            if stack:
                spans.append((stack.pop(), index))
            else:
                stack.append(index)
            index += 1
            continue
        if ch == "$" and index + 1 < len(text) and text[index + 1] == "(":
            stack.append(index)
            index += 2
            continue
        if ch == ")" and stack:
            spans.append((stack.pop(), index))
            index += 1
            continue
        index += 1
    return spans


def _in_substitution(text: str, offset: int) -> bool:
    return any(a <= offset <= b for a, b in _substitution_spans(text))


def pipeline_parts(text: str) -> list[tuple[int, str]]:
    """Split on a `|` that is neither `||` nor inside quotes. Offsets kept."""
    parts: list[tuple[int, str]] = []
    buffer = ""
    begin = 0
    quote = None
    index = 0
    while index < len(text):
        ch = text[index]
        if quote:
            buffer += ch
            if ch == quote:
                quote = None
            index += 1
            continue
        if ch in "'\"":
            quote = ch
            buffer += ch
            index += 1
            continue
        if ch == "|":
            if index + 1 < len(text) and text[index + 1] == "|":
                buffer += "||"
                index += 2
                continue
            parts.append((begin, buffer))
            buffer = ""
            index += 1
            begin = index
            continue
        buffer += ch
        index += 1
    parts.append((begin, buffer))
    return parts


def command_head(segment: str, programs: tuple[str, ...] = MATCHERS) -> tuple[str, bool] | None:
    """A simple command whose program is one of `programs`, and whether `!`-negated.

    `programs` is a parameter because `unread` asks the same question of
    `diff` and `jq` that this module asks of `grep`, and the fiddly part --
    leading `VAR=value` assignments, `env`/`command` prefixes, a path to the
    program, and a `!` that belongs to the pipeline -- is the same either way.
    """
    text = segment.strip()
    negated = False
    while text.startswith("!"):
        negated = True
        text = text[1:].strip()
    # Step over leading `VAR=value` assignments and `command`/`env` prefixes.
    while True:
        match = re.match(r"(?:[A-Za-z_]\w*=\S*|command|env)\s+", text)
        if not match:
            break
        text = text[match.end() :]
    match = re.match(r"([A-Za-z_][\w./-]*)", text)
    if not match:
        return None
    if match.group(1).split("/")[-1] not in programs:
        return None
    return text, negated


def _matcher_head(segment: str) -> tuple[str, bool] | None:
    """The matcher command in a simple command, and whether `!`-negated."""
    return command_head(segment, MATCHERS)


def swallows(text: str) -> bool:
    """Whether `text` discards a command's failure with `|| true` or `|| :`."""
    return bool(_SWALLOW.search(text))


def in_substitution(text: str, offset: int) -> bool:
    """Whether `offset` in `text` falls inside `$(...)` or backticks."""
    return _in_substitution(text, offset)


def split(text: str) -> list[str] | None:
    """`shlex.split`, or None when the text does not tokenise."""
    return _split(text)


def parse_matcher(words: list[str]) -> tuple[str | None, bool, bool, bool, bool]:
    """`(pattern, fixed, anchored, quiet, producing)` from a matcher argv."""
    pattern: str | None = None
    fixed = words[0].split("/")[-1] == "fgrep"
    anchored = quiet = producing = False
    expecting = False
    index = 1
    while index < len(words):
        word = words[index]
        if expecting:
            pattern = word if pattern is None else pattern
            expecting = False
            index += 1
            continue
        if word == "--":
            index += 1
            if pattern is None and index < len(words):
                pattern = words[index]
                index += 1
            continue
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            if name in ("--fixed-strings",):
                fixed = True
            elif name in ("--line-regexp",):
                anchored = True
            elif name in ("--quiet", "--silent"):
                quiet = True
            elif name in _LONG_PRODUCING:
                producing = True
            elif name == "--regexp":
                if "=" in word:
                    pattern = word.split("=", 1)[1] if pattern is None else pattern
                else:
                    expecting = True
            index += 1
            continue
        if word.startswith("-") and len(word) > 1:
            letters = word[1:]
            if "F" in letters:
                fixed = True
            if "x" in letters:
                anchored = True
            if any(flag in letters for flag in QUIET):
                quiet = True
            if any(flag in letters for flag in PRODUCING):
                producing = True
            if "e" in letters:
                tail = letters[letters.index("e") + 1 :]
                if tail:
                    pattern = tail if pattern is None else pattern
                else:
                    expecting = True
            index += 1
            continue
        if pattern is None:
            pattern = word
        index += 1
    return pattern, fixed, anchored, quiet, producing


def _redirects_stdout(segment: str) -> bool:
    """Whether a simple command sends its stdout somewhere other than a pipe."""
    return bool(re.search(r"(?<![0-9<>])>{1,2}\s*\S", segment))


def _branch_polarity(lines: list[tuple[int, str]], index: int) -> tuple[str, str | None]:
    """For an `if` at `index`, which branch can fail the step.

    A branch "can fail" if it holds an explicit `exit N`/`false`/`return N`,
    or a bare matcher assertion, which under `bash -e` fails the step by
    itself. Rule 2 in this module's docstring: leaving the second case out
    made a real `if`/`else` in `whichrc` look decorative.

    *How* a branch fails is tracked separately, because it changes what the
    condition means -- rule 4, and logbook#78. A branch that fails on its own
    makes the condition the whole verdict. A branch that fails only when a
    *second* matcher misses makes the two patterns alternatives, and then
    neither one decides the step by itself.

    `elif` is the same walk with two corrections, both logbook#82. An `elif`
    is *the subject* when the matcher is in its own condition: its branch is
    its own `then`, and the walk has to start already inside the enclosing
    block, because `depth` is counted from the tokens on each line and the
    `if` in `elif` is preceded by `el` rather than a separator -- so it was
    never counted, the walk broke on its first line, and the function fell
    through to `decorative` over no branches at all.

    An `elif` is *part of the else-path* when the matcher is in an earlier
    condition in the same chain. A later condition holding a matcher gates
    everything the else-path can do, so a failure reached past one is not a
    failure "no matcher gets a say in" -- it is logbook#78's either-or with
    the second matcher one line further away. `if A; then :; elif B; then
    exit 1; fi` exits 1 only when `A` misses *and* `B` matches, which is not
    what `needs-match` claims about `A`.

    Polarity is what this condition's status does to the step *when it is
    reached*, which is the convention everywhere else here: a matcher nested
    inside another `if` is read the same way, and an `elif` is gated by the
    conditions above it exactly as nesting gates that one.
    """
    subject = lines[index][1]
    #: An `elif` subject is already inside its enclosing `if`. Seeding this
    #: is the whole of logbook#82's first half: counted from the line's own
    #: tokens it stays 0, and `if depth <= 0: break` then ends the walk
    #: before a single branch has been read.
    depth = 1 if subject.startswith("elif") else 0
    #: Whether the walk ever got inside the block it is about. A walk that
    #: did not has established nothing, and must not report `decorative` --
    #: logbook#77's lesson one function up, made an invariant here.
    entered = depth >= 1
    branch = "then"
    #: Whether the branch can fail the step at all.
    fails = {"then": False, "else": False}
    #: Whether it has a way of failing that no matcher gets a say in.
    alone = {"then": False, "else": False}
    #: Set once a later `elif` condition holds a matcher: from there on the
    #: else-path is gated by it, so nothing it does is unconditional.
    gated = False

    def note(which: str, part: str) -> None:
        # Asked per command, not per part. A branch body is a command list,
        # and both questions below are about one command: `grep -q B f`
        # followed by `exit 1` fails whatever `B` does, while
        # `grep -q B f || { exit 1; }` fails only when `B` misses, and read
        # as one blob those two are indistinguishable -- logbook#81.
        for piece in command_parts(part):
            asserts = _bare_assertion(piece)
            if asserts:
                fails[which] = True
            if _FAILING.search(piece):
                fails[which] = True
                # An `exit` reached through `|| { ... }` on a matcher is that
                # matcher's verdict, not an unconditional failure. Neither is
                # one reached past an `elif` condition that holds a matcher.
                unconditional = not asserts and not (which == "else" and gated)
                alone[which] = alone[which] or unconditional

    for offset, (_, text) in enumerate(lines[index:]):
        for token in re.findall(r"(?:^|[;\s])(if|fi)(?=[;\s]|$)", text):
            depth += 1 if token == "if" else -1
            # Asked per token, not per line: a one-line `if ... fi` opens and
            # closes the block before the line ends, so a depth read after the
            # line says the walk was never inside it. That shape is live, and
            # `TestOneLineIf` caught this guard getting it wrong.
            entered = entered or depth >= 1
        # `offset` keeps the subject line out of this: an `elif` subject is
        # its own `then` branch, and flipping on it would credit everything
        # it does to an `else` that has not started.
        if offset and depth == 1 and re.match(r"^(?:else|elif)\b", text):
            branch = "else"
            condition = re.match(r"^elif\s+(.*?)(?:;\s*then\b|$)", text)
            if condition and _bare_assertion(condition.group(1)):
                gated = True
        body = text
        head = re.match(r"^(?:el)?if\s+(.*?)(?:;\s*then\b|$)", text)
        if head and text.startswith(("if", "elif")):
            # The condition is not the branch; a matcher in it is the subject.
            body = text[head.end(1) :]
        # A one-line `if` carries both branches in `body`, and crediting an
        # `exit` to the wrong one inverts the polarity -- worse than the
        # `decorative` it replaces. Split before deciding.
        inline = re.split(r";\s*(?:else|elif)\b", body, maxsplit=1)
        if len(inline) == 2:
            for part, which in zip((piece.strip() for piece in inline), ("then", "else")):
                note(which, part)
        else:
            note(branch, body)
        if depth <= 0:
            break
    if depth > 0:
        return "undecided", "the `if` has no matching `fi` in this script"
    if fails["then"] and not fails["else"]:
        if not alone["then"]:
            return "undecided", (
                "the matcher is one side of an either-or: the `then` branch asserts too, "
                "so a match here is not on its own what fails the step"
            )
        return "needs-no-match", None
    if fails["else"] and not fails["then"]:
        if not alone["else"]:
            return "undecided", (
                "the matcher is one side of an either-or: the `else` branch asserts too, "
                "so the step fails only when neither pattern matches"
            )
        return "needs-match", None
    if fails["then"] and fails["else"]:
        return "undecided", "either branch of the `if` can fail the step"
    if not entered:
        return "undecided", "the `if` structure could not be read, so no branch was examined"
    return "decorative", None


def _bare_assertion(text: str) -> bool:
    """Whether `text` holds a matcher run for its verdict, under `set -e`."""
    for _, segment in pipeline_parts(text):
        head = _matcher_head(segment)
        if head is None:
            continue
        words = _split(head[0])
        if words is None:
            continue
        _, _, _, quiet, producing = parse_matcher(words)
        if quiet and not producing:
            return True
    return False


def _split(text: str) -> list[str] | None:
    try:
        return shlex.split(text)
    except ValueError:
        return None


def scan(script: str) -> list[Assertion]:
    """Every matcher command in `script` whose status reaches the step.

    A matcher inside a function body is not one of them, and is skipped here
    rather than read -- logbook#66. Whether such a matcher decides the step
    depends on where the function is *called*: bare under `set -e` its
    verdict reaches the step, inside an `if` condition it does not, and an
    uncalled function asserts nothing at all. This module does not work that
    out, so it declines, and `unread.scan` announces what was declined. What
    it must not do is the thing it did before: read some of them, by accident,
    on whichever body lines happened to start with a matcher.
    """
    # One-line compounds come apart first -- logbook#107 -- so that what is
    # read below is always a body on lines of its own.
    pieces = unfolded(script, logical_lines(script))
    written = [(lineno, shown) for lineno, _, shown in pieces]
    lines = clause_bodies([(lineno, text) for lineno, text, _ in pieces])
    spans = function_spans(script)
    found: list[Assertion] = []
    #: How many compound commands are open at the start of each line, and
    #: which keywords opened them. Only `_reaches_the_end` reads these: the
    #: two disagree when a brace group or subshell is open, and it declines.
    depth = 0
    blocks: list[str] = []

    for index, (lineno, text) in enumerate(lines):
        before, depth = depth, depth + nesting_delta(text)
        depth = max(depth, 0)
        enclosing = tuple(blocks)
        for word in block_events(text):
            if word in _BLOCK_OPEN:
                blocks.append(word)
            elif blocks:
                blocks.pop()
        if not any(name in text for name in MATCHERS):
            continue
        if in_function(spans, lineno):
            continue
        # The clause's own `;;` is not part of the last command on it.
        text = _TRAILING_TERMINATOR.sub("", text)

        polarity: str | None = None
        undecided: str | None = None
        reason: str | None = None
        bare = False
        condition = text

        head = re.match(r"^(?:el)?if\s+(.*?)(?:;\s*then\b|$)", text)
        loop = re.match(r"^(?:while|until)\s+(.*?)(?:;\s*do\b|$)", text)
        if head and text.startswith(("if", "elif")):
            condition = head.group(1)
            polarity, undecided = _branch_polarity(lines, index)
        elif loop:
            # The keyword has to come off the front, exactly as the `if` path
            # takes its condition out. Left on, `_matcher_head` reads `while`
            # as the program, no matcher is found, no `Assertion` is appended,
            # and the sentence built on the next line is thrown away with the
            # loop variable -- logbook#77.
            condition = loop.group(1)
            undecided = "the matcher is a loop condition, not a verdict"
            polarity = "undecided"

        if polarity is None:
            parts = re.split(r"\s(\|\||&&)\s", condition, maxsplit=1)
            if len(parts) == 3:
                condition, operator, consequence = parts
                if operator == "||":
                    if _SWALLOW.search(f"|| {consequence}"):
                        polarity = "swallowed"
                    elif _FAILING.search(consequence) or _bare_assertion(consequence):
                        polarity = "needs-match"
                    else:
                        polarity = "decorative"
                elif _FAILING.search(consequence) or _bare_assertion(consequence):
                    polarity = "needs-no-match"
                else:
                    # `set -e` ignores a failure anywhere in an `&&` list but
                    # its last command -- so the matcher's status reaches the
                    # step only as the list's own, when the list is the last
                    # thing the script runs. Same rule as a bare `!`, and the
                    # line `! grep -q X f && echo ok` was written for. Inside
                    # an `if` that means last in its branch, with the `if`
                    # itself last -- logbook#101.
                    ends, following = _reaches_the_end(lines, index, before, enclosing)
                    if ends:
                        polarity = "needs-match"
                    elif ends is None:
                        polarity, undecided = "undecided", _LIST_NESTED
                    else:
                        # Not "it chooses which branch runs": the status is
                        # thrown away by what comes next, so say what that is.
                        polarity = "decorative"
                        reason = _LIST_INERT.format(next=_shown(following))
            else:
                # A bare command under `bash -e`: a non-zero status ends the step.
                polarity = "needs-match"
                bare = True

        if bare and condition.lstrip().startswith("!"):
            polarity, undecided, reason = _bang_position(lines, index, before, enclosing)

        negated_pipeline = False
        condition = condition.strip()
        while condition.startswith("!"):
            negated_pipeline = not negated_pipeline
            condition = condition[1:].strip()

        parts = pipeline_parts(condition)
        for position, (offset, segment) in enumerate(parts):
            head_match = _matcher_head(segment)
            if head_match is None:
                continue
            command, negated_command = head_match
            words = _split(command)
            if words is None:
                continue
            pattern, fixed, anchored, quiet, producing = parse_matcher(words)

            # Rule 1 and 3: not every matcher is an assertion.
            if producing:
                continue
            if _in_substitution(text, offset + segment.index(command.split()[0])):
                continue
            if not quiet and (_redirects_stdout(segment) or position != len(parts) - 1):
                continue

            this = polarity
            if negated_command != negated_pipeline:
                this = {"needs-match": "needs-no-match", "needs-no-match": "needs-match"}.get(
                    this, this
                )
            why = undecided
            if position != len(parts) - 1 and this in LIVE:
                this = "masked"
                why = "its exit status is discarded by the rest of the pipeline"

            found.append(
                Assertion(
                    line=lineno,
                    text=written[index][1],
                    program=words[0].split("/")[-1],
                    pattern=pattern,
                    polarity=this or "undecided",
                    fixed=fixed,
                    anchored=anchored,
                    undecided=why,
                    reason=reason if this == "decorative" else None,
                )
            )
    return found


#: A command that ends the script with the status of the one before it, so
#: a `!` command followed by one of these is still the step's verdict.
_PASSES_STATUS = re.compile(r'^(?:exit|return)(?:\s+"?\$\?"?)?\s*;?\s*$')

_BANG_INERT = (
    "a command negated with `!` is exempt from `set -e`, so it can only fail the "
    "step as the script's last command, and this one is followed by `{next}`"
)

_BANG_NESTED = (
    "a command negated with `!` is exempt from `set -e`, so only its position "
    "decides whether it fails the step, and inside a loop, or after a `case` "
    "clause's `;;&`, that depends on which iteration or clause runs last"
)

_LIST_INERT = (
    "a matcher on the left of `&&` is exempt from `set -e`, so it can only fail the "
    "step as the script's last status, and this list is followed by `{next}`"
)

_LIST_NESTED = (
    "a matcher on the left of `&&` is exempt from `set -e`, so it reaches the step "
    "only as the script's last status, and inside a loop, or after a `case` "
    "clause's `;;&`, that depends on which iteration or clause runs last"
)


def _bang_position(
    lines: list[tuple[int, str]], index: int, depth: int, enclosing: tuple[str, ...]
) -> tuple[str, str | None, str | None]:
    """`(polarity, undecided, reason)` for a bare `!` command -- logbook#94.

    `set -e` does not act on a pipeline preceded by `!`. That is POSIX, and it
    is bash, and `pipefail` does not change it. So `! grep -q X f` fails a
    step for exactly one reason: it is the last command the script runs, and
    its status becomes the script's. Put `echo done` after it and the line's
    status is thrown away whatever the pattern does -- the step passes when
    `X` is there, which is the one thing the line was written to stop.

    Polarity is returned *before* the `!` is applied, as everywhere else in
    `scan`: `needs-match` for a command that does reach the step, which the
    `!` then turns into `needs-no-match`.

    The last-command case keeps its verdict. It is how most negated
    assertions are written, and calling it `decorative` would replace this
    false negative with a false positive on a working line -- logbook#73's
    complaint.

    "Last" inside an `if` is worked out by `_reaches_the_end`; inside a loop
    or after a `case` clause's `;;&` it declines rather than guess.
    """
    ends, following = _reaches_the_end(lines, index, depth, enclosing)
    if ends is None:
        return "undecided", _BANG_NESTED, None
    if ends:
        return "needs-match", None, None
    return "decorative", None, _BANG_INERT.format(next=_shown(following))


def _shown(command: str) -> str:
    """`command`, short enough to quote inside a sentence."""
    return command if len(command) <= 40 else command[:37] + "..."


#: What a part of a command list starts with, for `_reaches_the_end`.
_CLOSES_IF = re.compile(r"^fi$")
_ENDS_BRANCH = re.compile(r"^(?:else|elif)\b")
_CANNOT_FOLLOW = re.compile(r"^(?:(?:fi|done|esac|then|do|in)\b|;)")


def _reaches_the_end(
    lines: list[tuple[int, str]], index: int, depth: int, enclosing: tuple[str, ...]
) -> tuple[bool | None, str | None]:
    """Whether the first command on `lines[index]`, when it runs, sets the script's status.

    Returns `(answer, the command that runs after it)`, the second only when
    the answer is no. `None` is "cannot tell", and the caller declines.

    The rule is bash's: an `if` hands out the status of the last command it
    ran, so a command that is last in its branch is the `if`'s status, and the
    `if` is in turn last in whatever holds it, or not. So the walk goes
    forward, and:

    * an ordinary command at the same level ends it -- *no*, unless it is an
      `exit` that passes `$?` on. That holds inside any block: a command
      followed in its own loop body is thrown away on every iteration;
    * `else`/`elif` ends this branch, so everything up to the matching `fi`
      is skipped -- it is the branch that did not run;
    * `fi` closes an `if` whose status this now is, so the walk carries on
      one level out;
    * running off the end of the script at the top level is *yes*.

    A `case` is the same walk with its own three words, logbook#102:

    * `;;` ends this clause and the `case` with it -- the other clauses are
      the ones that did not run, so they are skipped to the `esac`, and the
      command is the `case`'s status exactly as it would be the `if`'s;
    * `;&` runs the next clause's body, so the first command in it follows --
      and if that body is empty, the empty list's status of 0 does;
    * `;;&` tests the next clause's patterns, and whether anything runs
      after it depends on the value being matched -- `None`;
    * `esac` straight after the command closes a last clause that had no
      `;;`, which bash allows.

    The patterns themselves are already gone: `scan` hands this the lines
    `clause_bodies` made, so `y)` is not a command that follows.

    `depth` and `enclosing` describe the start of the line: how many blocks
    are open by `nesting_delta`'s count, and which keywords opened them.
    Leaving a loop is `None` -- a loop's status is its last *iteration*'s.
    A disagreement between the two counts means a brace group or subshell
    is open, and that is `None` too. Before logbook#101 the `&&` rule asked
    none of this and called a nested list `decorative`, which is wrong for
    one that is last.
    """
    if depth != len(enclosing):
        return None, None
    stack = list(enclosing)
    following = raw_command_parts(lines[index][1])[1:]
    stream = following + [
        part for _, text in lines[index + 1 :] for part in raw_command_parts(text)
    ]
    skipping = 0
    fell_through = False
    for part in stream:
        if skipping:
            skipping += nesting_delta(part)
            if skipping <= 0:
                skipping = 0
                stack.pop()
            continue
        if stack and stack[-1] == "case":
            if part in (";;", ";;&") and fell_through:
                # bash runs the empty body it fell into, and an empty list's
                # status is 0: `x) grep -q ok f && echo x;&` then `y) ;;`
                # passes whatever the file holds. Checked against bash 5.3.
                return False, "an empty clause it falls through into"
            if part == ";;":
                skipping = 1
                continue
            if part == ";&":
                fell_through = True
                continue
            if part == ";;&":
                return None, None
            if part == "esac":
                stack.pop()
                fell_through = False
                continue
        if _CLOSES_IF.match(part) and stack and stack[-1] == "if":
            stack.pop()
            continue
        if _ENDS_BRANCH.match(part) and stack and stack[-1] == "if":
            skipping = 1
            continue
        if _CANNOT_FOLLOW.search(part) or _ENDS_BRANCH.match(part):
            return None, None
        if _PASSES_STATUS.match(part):
            return True, None
        return False, part
    if stack:
        return None, None
    return True, None
