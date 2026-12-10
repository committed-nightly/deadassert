"""logbook#104 and logbook#107: a matcher inside a compound written on one line.

`shell.scan` reads a logical line from its first command. A compound whose
body sits on the same line as its opener -- a one-line `case`, a `{ ... }`
group, a one-line `if` -- leaves the matcher in the middle of a line, and it
was read by nothing: `No assertions here`, exit 0, over a grep that fails the
step. logbook#104 listed it under `not read:`. logbook#107 reads it: every
shape here is now an assertion, and nothing is left to announce. What
`shell.unfold` still declines is in `test_unfold.py::TestStillAnnounced`.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from deadassert import shell, unread


def unread_at(script: str) -> list[tuple[int, str]]:
    return [(item.line, item.kind) for item in unread.scan(script)]


#: Every shape announced here, each run under real `bash -e` below to show
#: that it is a verdict -- so what was missed was an assertion, not noise.
SHAPES = [
    # The two from the issue, verbatim.
    "case x in x) grep -q ok f;; esac",
    "{\n  case x in\n    x) grep -q ok f;;\n  esac\n}",
    # Same family, found while fixing it.
    "{ grep -q ok f; }",
    "{\n  echo checking\n  grep -q ok f\n}",
    "if true; then grep -q ok f; fi",
    "case x in y) echo y;; x) grep -q ok f;; esac",
    "case x in (x) grep -q ok f ;; esac",
    # A `|` in a pattern is not a pipe; split there first, `x)` hid the grep.
    "case x in a|x) grep -q ok f;; esac",
    "case x in 'a b' | x) grep -q ok f;; esac",
    "case x in x) grep -q ok f;& y) echo y;; esac\necho after",
    "for i in 1; do grep -q ok f; done",
    "( grep -q ok f )",
]


class TestTheIssue:
    @pytest.mark.parametrize("script", SHAPES)
    def test_scan_reads_it_and_nothing_is_announced(self, script):
        # Each was pinned `== []` under logbook#104, so that whichever change
        # taught `shell.scan` to read them would notice. This is that change.
        assert [a.polarity for a in shell.scan(script)] == ["needs-match"]
        assert unread_at(script) == []

    def test_the_line_is_the_matchers_own(self):
        # A brace group is one logical line; the reader wants the grep's line.
        [found] = shell.scan("{\n  case x in\n    x) grep -q ok f;;\n  esac\n}")
        assert (found.line, found.text) == (3, "x) grep -q ok f;;")

    def test_a_one_line_shape_keeps_its_whole_line(self):
        [found] = shell.scan("echo a\ncase x in x) grep -q ok f;; esac")
        assert (found.line, found.text) == (2, "case x in x) grep -q ok f;; esac")

    def test_a_comment_mentioning_the_command_is_not_the_line(self):
        script = "{\n  # grep -q ok f is the check\n  grep -q ok f\n}"
        assert [a.line for a in shell.scan(script)] == [3]

    def test_two_matchers_are_two(self):
        assert [(a.line, a.pattern) for a in shell.scan("{ grep -q a f; grep -q b f; }")] == [
            (1, "a"),
            (1, "b"),
        ]


@pytest.mark.parametrize("script", SHAPES)
def test_bash_agrees_it_is_a_verdict(tmp_path, script):
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    fails = {}
    for name, content in (("present", "ok\n"), ("absent", "nope\n")):
        (tmp_path / "f").write_text(content)
        ran = subprocess.run([bash, "-e", "-c", script], cwd=tmp_path, capture_output=True)
        fails[name] = ran.returncode != 0
    assert fails == {"present": False, "absent": True}


class TestNotAnnounced:
    """Every exclusion `shell.scan` makes for a matcher it does read, kept here.

    The rule is that this cannot disagree with `shell.scan`: a matcher that
    would not have been an assertion at the start of a line is not one in
    the middle of a compound either.
    """

    @pytest.mark.parametrize(
        "script",
        [
            "{ grep -c x f; }",
            "{ grep -o x f; }",
            "{ n=$(grep -q x f); }",
            "{ grep -q x f || true; }",
            "{ grep -q x f || :; }",
            "{ grep x f | wc -l; }",
            "{ grep x f > out; }",
            "{ echo 'grep -q x f'; }",
        ],
    )
    def test_not_an_assertion_anywhere(self, script):
        assert unread_at(script) == []

    def test_a_line_shell_scan_read_is_left_to_it(self):
        # The brace group is the matcher's consequence, and the matcher is read.
        script = "grep -q x f && { echo found; exit 1; }"
        assert [a.polarity for a in shell.scan(script)] == ["needs-no-match"]
        assert unread_at(script) == []

    def test_a_multi_line_case_is_read_not_announced(self):
        # logbook#102's shape. Read by shell.scan, so nothing to announce.
        script = "case x in\n  x) grep -q ok f;;\nesac"
        assert [a.polarity for a in shell.scan(script)] == ["needs-match"]
        assert unread_at(script) == []

    def test_a_function_body_is_announced_once_as_a_function(self):
        assert unread_at("check() { grep -q x f; }\ncheck") == [(1, "in function")]

    def test_a_string_a_shell_runs_is_announced_once_as_a_string(self):
        script = "bash -c 'case x in x) grep -q ok f;; esac'"
        assert unread_at(script) == [(1, "in a string")]


class TestDiffOnOneLine:
    """The issue's last paragraph: `diff` and `jq -e` had the same blind spot."""

    @pytest.mark.parametrize(
        ("script", "kind"),
        [
            ("case x in x) diff a b;; esac", "diff"),
            ("case x in x) jq -e .a f;; esac", "jq -e"),
            ("{\n  case x in\n    x) diff a b;;\n  esac\n}", "diff"),
            ("case x in y) :;; x) cmp a b;; esac", "diff"),
            ("case x in x) echo;;& *) diff a b;; esac", "diff"),
            ("case x in a|x) diff a b;; esac", "diff"),
        ],
    )
    def test_announced(self, script, kind):
        assert [k for _, k in unread_at(script)] == [kind]

    def test_a_pattern_is_only_a_pattern_in_a_case(self):
        # `x)` after an ordinary `;` is not a clause; nothing is stripped, and
        # the subshell's `)` does not hide the command in front of it.
        assert unread_at("echo a; diff a b") == [(1, "diff")]
        assert unread_at("(cd x; diff a b)") == [(1, "diff")]
