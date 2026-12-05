"""logbook#94: `! cmd` is exempt from `set -e`, so its position decides it.

A negated assertion fails its step only as the script's last command. Anything
after it overwrites a status that `set -e` never acted on, and the line stops
checking anything -- while reading exactly like the one that works.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from deadassert import analyse, shell

from .test_analyse import repo


def one(script: str) -> shell.Assertion:
    found = shell.scan(script)
    assert len(found) == 1, f"expected one assertion, got {found}"
    return found[0]


class TestPosition:
    def test_followed_by_a_command_it_cannot_fail(self):
        found = one("! grep -qE 'oops' out.txt\necho done")
        assert found.polarity == "decorative"
        assert "exempt from `set -e`" in found.reason
        assert "followed by `echo done`" in found.reason

    def test_last_command_keeps_its_verdict(self):
        """The control: the shape logbook's charts.yaml shipped, and it worked."""
        assert one("echo checking\n! grep -qE 'oops' out.txt").polarity == "needs-no-match"

    def test_alone_keeps_its_verdict(self):
        assert one("! grep -qE 'oops' out.txt").polarity == "needs-no-match"

    def test_followed_on_the_same_line(self):
        assert one("! grep -qE 'oops' out.txt; echo done").polarity == "decorative"

    def test_a_negated_pipeline_is_the_same(self):
        found = one("! cat out.txt | grep -qE 'oops'\necho done")
        assert found.polarity == "decorative"

    @pytest.mark.parametrize("after", ["exit", 'exit "$?"', "exit $?"])
    def test_an_exit_that_passes_the_status_on_keeps_it_live(self, after):
        assert one(f"! grep -qE 'oops' out.txt\n{after}").polarity == "needs-no-match"

    def test_an_exit_with_its_own_status_does_not(self):
        assert one("! grep -qE 'oops' out.txt\nexit 0").polarity == "decorative"

    def test_pipefail_changes_nothing(self):
        """The first wrong guess. The exemption is for `!`, not for pipelines."""
        live = "set -euo pipefail\n! grep -qE 'oops' out.txt"
        dead = "set -euo pipefail\n! grep -qE 'oops' out.txt\necho done"
        assert one(live).polarity == "needs-no-match"
        assert one(dead).polarity == "decorative"

    def test_a_comment_or_blank_line_after_it_is_not_a_command(self):
        assert one("! grep -qE 'oops' out.txt\n\n# done\n").polarity == "needs-no-match"


class TestOnlyTheBareShape:
    """`!` in a condition or a list is already read by its own rule."""

    def test_if_not_is_unchanged(self):
        script = "if ! grep -qF 'good' out.txt; then\n  exit 1\nfi\necho done"
        assert one(script).polarity == "needs-match"

    def test_not_and_exit_is_unchanged(self):
        script = "! grep -qF 'good' out.txt && exit 1\necho done"
        assert one(script).polarity == "needs-match"

    def test_an_un_negated_bare_grep_is_unchanged(self):
        """`set -e` does act on this one, wherever it is."""
        assert one("grep -qF 'good' out.txt\necho done").polarity == "needs-match"


class TestAList:
    """An `&&` list is exempt from `set -e` except for its last command.

    So the matcher on its left reaches the step the same way a bare `!` does:
    as the list's status, when the list is the last thing the script runs.
    Jen's shape on deadassert#8, and `main` got it wrong too -- not via
    `_bang_position` but the `&&` rule, which called every non-failing
    right-hand side `decorative` wherever the list stood.
    """

    def test_negated_and_last_is_live(self):
        assert one("! grep -q oops out.txt && echo x").polarity == "needs-no-match"

    def test_negated_and_followed_is_decorative(self):
        assert one("! grep -q oops out.txt && echo x\necho done").polarity == "decorative"

    def test_followed_on_the_same_line(self):
        assert one("! grep -q oops out.txt && echo x; echo done").polarity == "decorative"

    def test_un_negated_and_last_is_live(self):
        assert one("echo checking\ngrep -q ok out.txt && echo x").polarity == "needs-match"

    def test_un_negated_and_followed_is_decorative(self):
        assert one("grep -q ok out.txt && echo x\necho done").polarity == "decorative"

    def test_an_exit_that_passes_the_status_on(self):
        assert one("grep -q ok out.txt && echo x\nexit $?").polarity == "needs-match"

    def test_the_finding_says_what_follows(self):
        """Not "it chooses which branch runs" -- there is no branch."""
        found = one("grep -q ok out.txt && echo x\necho done")
        assert "left of `&&` is exempt from `set -e`" in found.reason
        assert "followed by `echo done`" in found.reason

    def test_inside_an_if_it_names_what_follows_the_if(self):
        found = one("if true; then\n  grep -q ok f && echo x\nfi\necho done")
        assert "followed by `echo done`" in found.reason

    def test_or_is_decorative_even_last(self):
        """`A || echo x` is 0 either way -- the `||` rule, untouched."""
        assert one("! grep -q oops out.txt || echo x").polarity == "decorative"


class TestInsideAnIf:
    """logbook#101: an `if` hands out its last command's status.

    So a list or `!` command that is last in its branch is the `if`'s status,
    and reaches the step when the `if` is itself last. `main` called the
    first of these `decorative` -- the issue's shape -- and declined the `!`
    ones without looking.
    """

    @pytest.mark.parametrize(
        "script",
        [
            "if true; then\n  grep -q ok f && echo x\nfi",
            "if true; then\n  grep -q ok f && echo x; fi",
            "if true; then\n  grep -q ok f && echo x\nelse\n  echo y\nfi",
            "if true; then\n  grep -q ok f && echo x; else echo y; fi",
            "if false; then\n  echo y\nelse\n  grep -q ok f && echo x\nfi",
            "if true; then\n  if true; then\n    grep -q ok f && echo x\n  fi\nfi",
            "if true; then\n  grep -q ok f && echo x\nfi\nexit $?",
            "if true; then\n  grep -q ok f && echo x\nelif true; then\n"
            "  if true; then echo a; fi\n  echo b\nfi",
        ],
    )
    def test_last_in_a_last_if_is_live(self, script):
        assert one(script).polarity == "needs-match"

    @pytest.mark.parametrize(
        "script",
        [
            "if true; then\n  grep -q ok f && echo x\nfi\necho done",
            "if true; then\n  grep -q ok f && echo x\n  echo y\nfi",
            "if true; then\n  grep -q ok f && echo x; echo y\nfi",
            "if true; then\n  if true; then\n    grep -q ok f && echo x\n  fi\n  echo y\nfi",
            "if true; then\n  grep -q ok f && echo x\nelse\n  echo y\nfi\necho done",
            "for f in a; do\n  grep -q ok f && echo x\n  echo y\ndone",
        ],
    )
    def test_followed_is_decorative(self, script):
        assert one(script).polarity == "decorative"

    def test_a_negated_command_last_in_a_last_if_is_live(self):
        assert one("if true; then\n  ! grep -qE 'oops' out.txt\nfi").polarity == "needs-no-match"

    def test_a_negated_command_says_what_follows_the_if(self):
        found = one("if true; then\n  ! grep -qE 'oops' out.txt\nfi\necho done")
        assert found.polarity == "decorative"
        assert "followed by `echo done`" in found.reason


class TestNested:
    """Inside a loop "last" depends on the iteration, and after `;;&` on the value."""

    @pytest.mark.parametrize(
        "script",
        [
            "for f in a b; do\n  ! grep -qE 'oops' \"$f\"\ndone",
            "case x in\n  x)\n    ! grep -qE 'oops' out.txt\n    ;;&\n  *) echo y;;\nesac",
            "while true; do\n  if true; then\n    ! grep -qE 'oops' out.txt\n  fi\ndone",
        ],
    )
    def test_declined_with_a_reason(self, script):
        found = one(script)
        assert found.polarity == "undecided"
        assert "exempt from `set -e`" in found.undecided

    @pytest.mark.parametrize(
        "script",
        [
            'for f in a b; do\n  grep -q ok "$f" && echo x\ndone',
            "case x in\n  x) grep -q ok f && echo x;;&\n  *) echo y;;\nesac",
        ],
    )
    def test_a_list_is_declined_too(self, script):
        """`main` called these `decorative`. The last iteration's grep does decide."""
        found = one(script)
        assert found.polarity == "undecided"
        assert "left of `&&`" in found.undecided

    def test_an_open_subshell_is_declined(self):
        """`nesting_delta` counts the `(` and the keyword stack does not."""
        found = one("if true; then\n  (\n  ! grep -qE 'oops' out.txt\n  )\nfi")
        assert found.polarity == "undecided"

    def test_an_if_that_never_closes_is_declined(self):
        """bash will not run it at all, so "last" means nothing."""
        found = one("if true; then\n  grep -q ok f && echo x")
        assert found.polarity == "undecided"


class TestReported:
    def test_the_finding_says_why(self, tmp_path):
        result = analyse.analyse(repo(tmp_path, "! grep -qE 'oops' out.txt\necho done"))
        [finding] = result.findings
        assert finding.kind == "decorative"
        assert "exempt from `set -e`" in finding.detail
        assert "branch" not in finding.detail

    def test_it_is_not_counted_as_a_negated_assertion(self, tmp_path):
        result = analyse.analyse(
            repo(tmp_path, "! grep -qE 'oops' out.txt\necho done", "grep -qE 'oops' out.txt")
        )
        assert result.negated == 0

    def test_the_nested_reason_prints(self, tmp_path):
        result = analyse.analyse(repo(tmp_path, "for f in a; do\n  ! grep -qE 'x' f\ndone"))
        assert result.findings == []
        [(_, why)] = result.undecided
        assert "exempt from `set -e`" in why


#: Every top-level shape `TestPosition` decides, run for real. The point of the
#: tool is a claim about what `bash -e` does; this is `bash -e` being asked.
SHAPES = [
    "! grep -qE 'oops' out.txt",
    "echo checking\n! grep -qE 'oops' out.txt",
    "! grep -qE 'oops' out.txt\necho done",
    "! grep -qE 'oops' out.txt; echo done",
    "set -o pipefail\n! grep -qE 'oops' out.txt\necho done",
    "! cat out.txt | grep -qE 'oops'\necho done",
    "! grep -qE 'oops' out.txt\nexit",
    "! grep -qE 'oops' out.txt\nexit $?",
    "! grep -qE 'oops' out.txt\nexit 0",
    "! grep -qE 'oops' out.txt && echo x",
    "! grep -qE 'oops' out.txt && echo x\necho done",
    "! grep -qE 'oops' out.txt && echo x; echo done",
    "! grep -qE 'oops' out.txt || echo x",
    "grep -qE 'oops' out.txt && echo x",
    "grep -qE 'oops' out.txt && echo x\necho done",
    "grep -qE 'oops' out.txt\necho done",
    # logbook#101: inside an `if`.
    "if true; then\n  grep -qE 'oops' out.txt && echo x\nfi",
    "if true; then\n  grep -qE 'oops' out.txt && echo x; fi",
    "if true; then\n  grep -qE 'oops' out.txt && echo x\nfi\necho done",
    "if true; then\n  grep -qE 'oops' out.txt && echo x\n  echo y\nfi",
    "if true; then\n  grep -qE 'oops' out.txt && echo x\nelse\n  echo y\nfi",
    "if true; then\n  grep -qE 'oops' out.txt && echo x; else echo y; fi",
    "if false; then\n  echo y\nelse\n  grep -qE 'oops' out.txt && echo x\nfi",
    "if false; then\n  echo y\nelse\n  grep -qE 'oops' out.txt && echo x\nfi\necho done",
    "if true; then\n  if true; then\n    grep -qE 'oops' out.txt && echo x\n  fi\nfi",
    "if true; then\n  if true; then\n    grep -qE 'oops' out.txt && echo x\n  fi\n  echo y\nfi",
    "if true; then\n  grep -qE 'oops' out.txt && echo x\nfi\nexit $?",
    "if true; then\n  grep -qE 'oops' out.txt && echo x\nelif true; then\n"
    "  if true; then echo a; fi\n  echo b\nfi",
    "if true; then\n  ! grep -qE 'oops' out.txt\nfi",
    "if true; then\n  ! grep -qE 'oops' out.txt\nfi\necho done",
    "if true; then\n  ! grep -qE 'oops' out.txt\n  echo y\nfi",
    "for f in a; do\n  grep -qE 'oops' out.txt && echo x\n  echo y\ndone",
    "for f in a; do\n  ! grep -qE 'oops' out.txt\n  break\ndone",
]


@pytest.mark.parametrize("script", SHAPES)
def test_bash_agrees(tmp_path, script):
    """The step's outcome turns on `oops` exactly when deadassert says live.

    Run twice, with the pattern present and absent: a live line passes one
    and fails the other, whichever way round its polarity is. Asking only
    "does it fail with `oops` present" checked negated lines and nothing else.

    Not skipped when bash is missing: CI asserts nothing was skipped, and a
    runner with no bash is a broken runner, not a reason to stop checking.
    """
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    outcomes = []
    for content in ("oops\n", "fine\n"):
        (tmp_path / "out.txt").write_text(content)
        # `bash -e {0}` is what a `run:` block gets on Actions.
        ran = subprocess.run([bash, "-e", "-c", script], cwd=tmp_path, capture_output=True)
        outcomes.append(ran.returncode != 0)
    decides_the_step = outcomes[0] != outcomes[1]
    assert one(script).live == decides_the_step, outcomes
