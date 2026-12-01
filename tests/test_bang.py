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


class TestNested:
    """Inside a compound command, "last" depends on the branch taken."""

    @pytest.mark.parametrize(
        "script",
        [
            "if true; then\n  ! grep -qE 'oops' out.txt\nfi",
            "if true; then\n  ! grep -qE 'oops' out.txt\nfi\necho done",
            "for f in a b; do\n  ! grep -qE 'oops' \"$f\"\ndone",
            "case x in\n  x)\n    ! grep -qE 'oops' out.txt\n    ;;\nesac",
        ],
    )
    def test_declined_with_a_reason(self, script):
        found = one(script)
        assert found.polarity == "undecided"
        assert "exempt from `set -e`" in found.undecided

    def test_a_block_that_has_closed_is_not_nesting(self):
        script = "if true; then\n  echo a\nfi\n! grep -qE 'oops' out.txt"
        assert one(script).polarity == "needs-no-match"

    def test_a_keyword_in_an_argument_opens_nothing(self):
        script = "echo if for while\n! grep -qE 'oops' out.txt"
        assert one(script).polarity == "needs-no-match"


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
        result = analyse.analyse(repo(tmp_path, "if true; then\n  ! grep -qE 'x' f\nfi"))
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
]


@pytest.mark.parametrize("script", SHAPES)
def test_bash_agrees(tmp_path, script):
    """The step fails on `oops` exactly when deadassert says the line is live.

    Not skipped when bash is missing: CI asserts nothing was skipped, and a
    runner with no bash is a broken runner, not a reason to stop checking.
    """
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    (tmp_path / "out.txt").write_text("oops\n")
    # `bash -e {0}` is what a `run:` block gets on Actions.
    ran = subprocess.run([bash, "-e", "-c", script], cwd=tmp_path, capture_output=True)
    fails_the_step = ran.returncode != 0
    assert one(script).live == fails_the_step, ran
