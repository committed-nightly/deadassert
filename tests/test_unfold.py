"""logbook#107: a compound written on one line is read, not just announced.

`shell.unfold` takes the line apart into the lines it would have been
written on, and `shell.scan` reads those with the walk it already uses for
the multi-line spelling. So the property that matters is agreement: every
one-line shape here gets exactly the verdict of the same script written out
over several lines, and real `bash -e` agrees with that verdict.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from deadassert import shell, unread

#: (one line, the same script written out, polarity bash should bear out)
PAIRS = [
    (
        "if true; then grep -q ok f; fi",
        "if true; then\n  grep -q ok f\nfi",
        "needs-match",
    ),
    (
        "if grep -q ok f; then echo yes; else exit 1; fi",
        "if grep -q ok f; then\n  echo yes\nelse\n  exit 1\nfi",
        "needs-match",
    ),
    (
        "if grep -q ok f; then exit 1; fi",
        "if grep -q ok f; then\n  exit 1\nfi",
        "needs-no-match",
    ),
    (
        "if false; then :; elif grep -q ok f; then echo y; else exit 1; fi",
        "if false; then\n  :\nelif grep -q ok f; then\n  echo y\nelse\n  exit 1\nfi",
        "needs-match",
    ),
    (
        "if true; then ! grep -q ok f; fi",
        "if true; then\n  ! grep -q ok f\nfi",
        "needs-no-match",
    ),
    (
        "if true; then ! grep -q ok f; echo after; fi",
        "if true; then\n  ! grep -q ok f\n  echo after\nfi",
        "decorative",
    ),
    (
        "case x in x) grep -q ok f;; esac",
        "case x in\n  x) grep -q ok f;;\nesac",
        "needs-match",
    ),
    (
        "case x in y) echo y;; x) grep -q ok f && echo found;; esac",
        "case x in\n  y) echo y;;\n  x) grep -q ok f && echo found;;\nesac",
        "needs-match",
    ),
    (
        "case x in x) grep -q ok f && echo found;; esac\necho after",
        "case x in\n  x) grep -q ok f && echo found;;\nesac\necho after",
        "decorative",
    ),
    (
        "case x in x) echo x;& y) grep -q ok f;; esac",
        "case x in\n  x) echo x;&\n  y) grep -q ok f;;\nesac",
        "needs-match",
    ),
    (
        "for i in 1 2; do grep -q ok f; done",
        "for i in 1 2; do\n  grep -q ok f\ndone",
        "needs-match",
    ),
    (
        "{ grep -q ok f; echo after; }",
        "{\n  grep -q ok f\n  echo after\n}",
        "needs-match",
    ),
    (
        "( grep -q ok f )",
        "(\n  grep -q ok f\n)",
        "needs-match",
    ),
    (
        "if true; then case x in x) grep -q ok f;; esac; fi",
        "if true; then\n  case x in\n    x) grep -q ok f;;\n  esac\nfi",
        "needs-match",
    ),
    # logbook#110: a compound straight after a pattern's `)`, and a pattern's
    # `)` inside a subshell. Both were declined and announced.
    (
        "case x in x) if true; then grep -q ok f; fi;; esac",
        "case x in\n  x)\n    if true; then\n      grep -q ok f\n    fi;;\nesac",
        "needs-match",
    ),
    (
        "case x in (x) if grep -q ok f; then exit 1; fi;; esac",
        "case x in\n  (x)\n    if grep -q ok f; then\n      exit 1\n    fi;;\nesac",
        "needs-no-match",
    ),
    (
        "case x in x) if grep -q ok f; then :; else exit 1; fi;& y) echo y;; esac",
        "case x in\n  x)\n    if grep -q ok f; then\n      :\n    else\n      exit 1\n"
        "    fi;&\n  y) echo y;;\nesac",
        "needs-match",
    ),
    (
        "case x in x) { grep -q ok f; echo after; };; esac",
        "case x in\n  x)\n    {\n      grep -q ok f\n      echo after\n    };;\nesac",
        "needs-match",
    ),
    (
        "( case x in x) grep -q ok f;; esac )",
        "(\n  case x in\n    x) grep -q ok f;;\n  esac\n)",
        "needs-match",
    ),
    (
        "( case x in (x) grep -q ok f;; esac; echo after )",
        "(\n  case x in\n    (x) grep -q ok f;;\n  esac\n  echo after\n)",
        "needs-match",
    ),
    # A pattern spelled like a keyword is a pattern. `for)` opened a loop.
    (
        "case for in for) grep -q ok f;; esac",
        "case for in\n  for) grep -q ok f;;\nesac",
        "needs-match",
    ),
    # Found on the way: the same one-line compound in a `case` written over
    # several lines. `unfold` saw `x) if ...` and declined it as not a
    # compound, so it was announced as well.
    (
        "case x in\n  x) if true; then grep -q ok f; fi;;\nesac",
        "case x in\n  x)\n    if true; then\n      grep -q ok f\n    fi;;\nesac",
        "needs-match",
    ),
    (
        "case x in\n  y) echo y;;\n  x) for i in 1; do grep -q ok f; done\n  ;;\nesac",
        "case x in\n  y) echo y;;\n  x)\n    for i in 1; do\n      grep -q ok f\n    done\n  ;;\nesac",
        "needs-match",
    ),
    # The terminator goes back on: `;&` runs `echo y` after the `&&` list,
    # so the list's status never reaches the step. With `;;` it would.
    (
        "case x in\n  x) if true; then grep -q ok f && echo found; fi;&\n  y) echo y;;\nesac",
        "case x in\n  x)\n    if true; then\n      grep -q ok f && echo found\n"
        "    fi;&\n  y) echo y;;\nesac",
        "decorative",
    ),
    (
        "case x in\n  x) if true; then grep -q ok f && echo found; fi;;\n  y) echo y;;\nesac",
        "case x in\n  x)\n    if true; then\n      grep -q ok f && echo found\n"
        "    fi;;\n  y) echo y;;\nesac",
        "needs-match",
    ),
    # And a group that opens on the line after its pattern, which `main`
    # announced however it was spelled.
    (
        "case x in\n  x)\n    { grep -q ok f; echo after; };;\nesac",
        "case x in\n  x)\n    {\n      grep -q ok f\n      echo after\n    };;\nesac",
        "needs-match",
    ),
]


def verdicts(script: str) -> list[tuple[str, str | None, str | None]]:
    return [(a.polarity, a.undecided, a.reason) for a in shell.scan(script)]


@pytest.mark.parametrize(("one_line", "written_out", "polarity"), PAIRS)
def test_one_line_reads_as_written_out(one_line, written_out, polarity):
    assert verdicts(one_line) == verdicts(written_out)
    assert [p for p, _, _ in verdicts(one_line)] == [polarity]


@pytest.mark.parametrize(("one_line", "written_out", "polarity"), PAIRS)
def test_nothing_left_to_announce(one_line, written_out, polarity):
    assert [i.kind for i in unread.scan(one_line)] == []


@pytest.mark.parametrize(("one_line", "written_out", "polarity"), PAIRS)
def test_bash_agrees(tmp_path, one_line, written_out, polarity):
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    expected = {
        "needs-match": {"present": False, "absent": True},
        "needs-no-match": {"present": True, "absent": False},
        "decorative": {"present": False, "absent": False},
    }[polarity]
    for script in (one_line, written_out):
        fails = {}
        for name, content in (("present", "ok\n"), ("absent", "nope\n")):
            (tmp_path / "f").write_text(content)
            ran = subprocess.run([bash, "-e", "-c", script], cwd=tmp_path, capture_output=True)
            fails[name] = ran.returncode != 0
        assert fails == expected, script


class TestUnfold:
    @pytest.mark.parametrize(
        ("text", "lines"),
        [
            ("{ grep -q ok f; }", ["{", "grep -q ok f", "}"]),
            ("( a; b )", ["(", "a", "b", ")"]),
            ("if a; then b; fi", ["if a; then", "b", "fi"]),
            ("if a; b; then c; else d; fi", ["if a; b; then", "c", "else", "d", "fi"]),
            (
                "if a; then b; elif c; then d; fi",
                ["if a; then", "b", "elif c; then", "d", "fi"],
            ),
            ("for i in 1 2; do a; b; done", ["for i in 1 2; do", "a", "b", "done"]),
            ("while a; do b; done", ["while a; do", "b", "done"]),
            (
                "case x in a|b) c;; (d) e;& *) f;;& g) h; esac",
                ["case x in", "a|b) c;;", "(d) e;&", "*) f;;&", "g) h", "esac"],
            ),
            # `logical_lines` joins a multi-line group with `; `, which puts a
            # stray `;` after a clause's `;;`.
            ("{ case x in x) a;;; esac; }", ["{", "case x in", "x) a;;", "esac", "}"]),
            (
                "{ if a; then { b; }; fi; }",
                ["{", "if a; then", "{", "b", "}", "fi", "}"],
            ),
            (
                "case x in x) if a; then b; fi;; esac",
                ["case x in", "x)", "if a; then", "b", "fi;;", "esac"],
            ),
            ("( case x in x) a;; esac )", ["(", "case x in", "x) a;;", "esac", ")"]),
        ],
    )
    def test_lines(self, text, lines):
        assert shell.unfold(text) == lines

    @pytest.mark.parametrize(
        "text",
        [
            # The compound's status goes to what follows, so the inside
            # does not stand alone.
            "{ grep -q ok f; } || exit 1",
            "if a; then grep -q ok f; fi && echo done",
            "for i in 1; do grep -q ok f; done > log",
            "{ a; }; { b; }",
            # Not compounds.
            "grep -q ok f",
            "echo if; echo fi",
            "f() { grep -q ok f; }",
            "(( i++ ))",
            "$(grep ok f)",
            # Unfinished, or not this module's to guess at.
            "if a; then b",
            "case x in x) a;; esac; echo",
            "( case x in x) a;; esac ) || exit 1",
            "case x in x) if a; then b; fi && c;; esac; echo",
        ],
    )
    def test_declined(self, text):
        assert shell.unfold(text) is None


class TestStillAnnounced:
    """What `unfold` declines is still listed under `not read:` -- logbook#104."""

    @pytest.mark.parametrize(
        "script",
        [
            "{ grep -q ok f; } || exit 1",
            "if true; then grep -q ok f; fi && echo done",
            # The clause's compound gives its status to the `||`, so a
            # clause line is only unfolded when its body is the compound.
            "case x in\n  x) { grep -q ok f; } || exit 1;;\nesac",
        ],
    )
    def test_announced(self, script):
        assert shell.scan(script) == []
        assert [i.kind for i in unread.scan(script)] == ["in a compound"]


class TestWhereItIs:
    def test_a_group_over_several_lines_reports_the_matchers_line(self):
        script = "echo a\n{\n  echo checking\n  grep -q ok f\n}"
        [found] = shell.scan(script)
        assert (found.line, found.text) == (4, "grep -q ok f")

    def test_a_one_line_compound_quotes_the_whole_line(self):
        [found] = shell.scan("echo a\ncase x in x) grep -q ok f;; esac")
        assert (found.line, found.text) == (2, "case x in x) grep -q ok f;; esac")
