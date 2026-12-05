"""logbook#102: a `case` clause is a command list, with a pattern in front of it.

`x) grep -q ok f;;` was not read at all -- the program on that line is `x)` --
so a script whose one assertion is written that way was told `No assertions
here`. Behind that, `;;` was split as two `;` and dropped, so nothing could
tell the end of a clause from the next command, and every `case` was declined
wholesale wherever "is this the last command" mattered.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from deadassert import analyse, shell, unread

from .test_analyse import repo


def one(script: str) -> shell.Assertion:
    found = shell.scan(script)
    assert len(found) == 1, f"expected one assertion, got {found}"
    return found[0]


class TestTheIssue:
    def test_a_matcher_on_the_pattern_line_is_read(self):
        found = one("case x in\n  x) grep -q ok f;;\nesac")
        assert found.polarity == "needs-match"
        assert found.pattern == "ok"

    def test_it_reads_as_the_spread_form_does(self):
        inline = one("case x in\n  x) grep -q ok f;;\nesac")
        spread = one("case x in\n  x)\n    grep -q ok f\n    ;;\nesac")
        assert inline.polarity == spread.polarity == "needs-match"

    def test_the_whole_report_is_no_longer_empty(self, tmp_path):
        result = analyse.analyse(repo(tmp_path, "case x in\n  x) grep -q ok f;;\nesac"))
        assert [a.pattern for _, a in result.assertions] == ["ok"]

    def test_the_finding_quotes_the_line_as_written(self):
        # The pattern comes off for reading, not for showing: a reader sent to
        # this line looks for `x)` in the file.
        assert one("case x in\n  x) grep -q ok f;;\nesac").text == "x) grep -q ok f;;"

    def test_the_terminator_is_not_part_of_the_pattern(self):
        assert one("case x in\n  x) echo hi | grep -q ok;;\nesac").pattern == "ok"
        assert one("case x in\n  x) grep -qF ok f ;;\nesac").pattern == "ok"


class TestPatterns:
    @pytest.mark.parametrize(
        "pattern",
        ["x)", "a|b)", "a | b)", "(x)", "*.txt)", '"a b")', "'a)b')", "$name)", "[ab]*)"],
    )
    def test_each_pattern_form_comes_off(self, pattern):
        found = one(f"case $v in\n  {pattern} grep -q ok f;;\nesac")
        assert found.polarity == "needs-match"

    @pytest.mark.parametrize(
        "body",
        [
            # A subshell and a substitution start with `(` and `$(`; neither is
            # a pattern, and stripping one would hide the command behind it.
            "(cd sub && grep -q ok f)",
            "$(echo grep) -q ok f",
        ],
    )
    def test_a_body_line_is_not_a_pattern(self, body):
        lines = shell.clause_bodies(
            [(1, "case x in"), (2, "x)"), (3, body), (4, ";;"), (5, "esac")]
        )
        assert lines[2] == (3, body)

    def test_only_inside_a_case(self):
        # Outside one, `x)` is not a pattern; it is a syntax error, and not ours.
        assert shell.clause_bodies([(1, "x) grep -q ok f")]) == [(1, "x) grep -q ok f")]

    def test_not_in_a_block_nested_in_a_clause(self):
        lines = [(1, "case x in"), (2, "x) if true; then"), (3, "y) z"), (4, "fi;;"), (5, "esac")]
        assert shell.clause_bodies(lines)[2] == (3, "y) z")

    def test_a_keyword_as_a_pattern_opens_nothing(self):
        # `if)` is a legal pattern. Read as a command it opens a block that
        # never closes, and every line after it is mis-nested.
        found = one("case $v in\n  if) echo a;;\n  *) grep -q ok f;;\nesac")
        assert found.polarity == "needs-match"


class TestSplitter:
    def test_the_terminators_are_parts(self):
        assert shell.raw_command_parts("grep -q ok f;;") == ["grep -q ok f", ";;"]
        assert shell.raw_command_parts("grep -q ok f;&") == ["grep -q ok f", ";&"]
        assert shell.raw_command_parts("grep -q ok f;;&") == ["grep -q ok f", ";;&"]
        assert shell.raw_command_parts("echo a; grep -q ok f ;;") == [
            "echo a",
            "grep -q ok f",
            ";;",
        ]

    def test_command_parts_still_drops_them(self):
        # `_branch_polarity` reads these, and a `;;` is not a command.
        assert shell.command_parts("grep -q ok f;;") == ["grep -q ok f"]

    def test_a_one_line_case_is_still_one_command(self):
        text = "case $x in a) echo a;; esac"
        assert shell.raw_command_parts(text) == [text]


class TestLast:
    """`_reaches_the_end` through a `case`: logbook#101's rule, one block further."""

    def test_last_in_a_clause_that_ends_the_case(self):
        script = "case x in\n  x) grep -q ok f && echo x;;\n  y) echo y;;\nesac"
        assert one(script).polarity == "needs-match"

    def test_last_in_a_clause_followed_by_the_script(self):
        found = one("case x in\n  x) grep -q ok f && echo x;;\nesac\necho done")
        assert found.polarity == "decorative"
        assert "followed by `echo done`" in found.reason

    def test_followed_inside_its_own_clause(self):
        found = one("case x in\n  x) grep -q ok f && echo x; echo more;;\nesac")
        assert found.polarity == "decorative"
        assert "followed by `echo more`" in found.reason

    def test_fall_through_runs_the_next_body(self):
        found = one("case x in\n  x) grep -q ok f && echo x;&\n  y) echo y;;\nesac")
        assert found.polarity == "decorative"
        assert "followed by `echo y`" in found.reason

    def test_fall_through_into_an_empty_clause_resets_the_status(self):
        # Not "ends the case with this status", which is what this test first
        # said: bash runs the empty body, and its status is 0.
        found = one("case x in\n  x) grep -q ok f && echo x;&\n  y) ;;\n  z) echo z;;\nesac")
        assert found.polarity == "decorative"
        assert "empty clause" in found.reason

    def test_fall_through_off_the_last_clause_keeps_it(self):
        assert one("case x in\n  x) grep -q ok f && echo x;&\nesac").polarity == "needs-match"

    def test_fall_through_an_empty_clause_into_a_command(self):
        script = "case x in\n  x) grep -q ok f && echo x;&\n  y) ;&\n  z) echo z;;\nesac"
        found = one(script)
        assert found.polarity == "decorative"
        assert "followed by `echo z`" in found.reason

    def test_a_last_clause_with_no_terminator(self):
        assert one("case x in\n  x) grep -q ok f && echo x\nesac").polarity == "needs-match"

    def test_retesting_declines(self):
        found = one("case x in\n  x) grep -q ok f && echo x;;&\n  *) echo y;;\nesac")
        assert found.polarity == "undecided"

    def test_a_negated_command_last_in_a_clause(self):
        assert one("case x in\n  x) ! grep -q oops f;;\nesac").polarity == "needs-no-match"

    def test_a_case_last_in_an_if(self):
        script = "if true; then\n  case x in\n    x) ! grep -q oops f;;\n  esac\nfi"
        assert one(script).polarity == "needs-no-match"

    def test_a_case_nested_in_a_clause(self):
        script = (
            "case x in\n  x)\n    case y in\n      y) grep -q ok f && echo x;;\n    esac\n"
            "    echo after\n    ;;\nesac"
        )
        found = one(script)
        assert found.polarity == "decorative"
        assert "followed by `echo after`" in found.reason

    def test_a_loop_around_the_case_still_declines(self):
        script = "for v in a; do\n  case $v in\n    a) grep -q ok f && echo x;;\n  esac\ndone"
        assert one(script).polarity == "undecided"

    def test_an_if_on_the_pattern_line(self):
        assert one("case x in\n  x) if grep -q oops f; then exit 1; fi;;\nesac").polarity == (
            "needs-no-match"
        )


#: Every shape above with a live or dead verdict, run for real -- the same
#: check as `test_bang.test_bash_agrees`, and stricter: a live line has to
#: fail the step on the side its polarity names.
SHAPES = [
    "case x in\n  x) grep -qE 'oops' out.txt;;\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt;;\nesac\necho done",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x;;\n  y) echo y;;\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x;;\nesac\necho done",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x; echo more;;\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x;&\n  y) echo y;;\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x;&\n  y) ;;\n  z) echo z;;\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x;&\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x;&\n  y) ;&\n  z) echo z;;\nesac",
    "case x in\n  x) grep -qE 'oops' out.txt && echo x\nesac",
    "case x in\n  x)\n    grep -qE 'oops' out.txt && echo x\n    ;;\nesac",
    "case x in\n  x) ! grep -qE 'oops' out.txt;;\nesac",
    "case x in\n  x) ! grep -qE 'oops' out.txt;;\nesac\necho done",
    "case x in\n  a|x) ! grep -qE 'oops' out.txt ;;\n  *) exit 3;;\nesac",
    "case x in\n  (x) grep -qE 'oops' out.txt && echo x;;\nesac",
    "if true; then\n  case x in\n    x) ! grep -qE 'oops' out.txt;;\n  esac\nfi",
    "if true; then\n  case x in\n    x) ! grep -qE 'oops' out.txt;;\n  esac\nfi\necho done",
    "case x in\n  x) if grep -qE 'oops' out.txt; then exit 1; fi;;\nesac",
    "case x in\n  x)\n    case y in\n      y) grep -qE 'oops' out.txt && echo x;;\n    esac\n"
    "    echo after\n    ;;\nesac",
    "case x in\n  x)\n    case y in\n      y) grep -qE 'oops' out.txt && echo x;;\n    esac\n"
    "    ;;\nesac",
]


@pytest.mark.parametrize("script", SHAPES)
def test_bash_agrees(tmp_path, script):
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    fails = {}
    for name, content in (("present", "oops\n"), ("absent", "fine\n")):
        (tmp_path / "out.txt").write_text(content)
        ran = subprocess.run([bash, "-e", "-c", script], cwd=tmp_path, capture_output=True)
        fails[name] = ran.returncode != 0
    if fails["present"] == fails["absent"]:
        expected = "decorative"
    elif fails["absent"]:
        expected = "needs-match"
    else:
        expected = "needs-no-match"
    assert one(script).polarity == expected, fails


class TestNotRead:
    """The `not read:` side had the same blind spot: `x)` hid a `diff` from it too."""

    @pytest.mark.parametrize(
        ("line", "kind"),
        [("x) diff a b;;", "diff"), ("x) cmp a b;;", "diff"), ("x) jq -e .a f;;", "jq -e")],
    )
    def test_a_command_on_the_pattern_line_is_announced(self, line, kind):
        [found] = unread.scan(f"case x in\n  {line}\nesac")
        assert (found.line, found.kind, found.text) == (2, kind, line)
