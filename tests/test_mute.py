"""Captures that end the step before the check written for them -- logbook#109.

The bash test at the bottom is the one that matters. Every shape reported
here is run under real `bash -e` over input with nothing in it to match, and
must fail without its check printing; every shape *not* reported must reach
its check. A shape this module only declines to read (a capture inside an
`if`, say) is in neither list -- it is a known miss, not a claim.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from deadassert import analyse, mute, report

#: `MARK` is what the check prints. Seeing it means the check ran.
CHECK = 'test "$n" -eq 8 || { echo MARK; exit 1; }'

REPORTED = {
    "the issue": f"n=$(grep -c refused out.txt)\n{CHECK}",
    "quoted": f'n="$(grep -c refused out.txt)"\n{CHECK}',
    "backticks": f"n=`grep -c refused out.txt`\n{CHECK}",
    "rg": f"n=$(rg -c refused out.txt)\n{CHECK}",
    "last in a pipeline": f"n=$(cat out.txt | grep -c refused)\n{CHECK}",
    "plain grep, -n check": 'n=$(grep refused out.txt)\n[ -n "$n" ] || { echo MARK; exit 1; }',
    "an if as the check": 'n=$(grep refused out.txt)\nif [ -z "$n" ]; then echo MARK; exit 1; fi',
    "arithmetic check": "n=$(grep -c refused out.txt)\n(( n == 8 )) || { echo MARK; exit 1; }",
    "-v": 'n=$(grep -vc "" out.txt)\n[[ $n -gt 0 ]] || { echo MARK; exit 1; }',
    "jq -e": 'n=$(jq -e .refused out.json)\n[ "$n" = 8 ] || { echo MARK; exit 1; }',
    "lines between": f'n=$(grep -c refused out.txt)\necho "counted"\nls >/dev/null\n{CHECK}',
    "-e back on": f"set +e\nset -euo pipefail\nn=$(grep -c refused out.txt)\n{CHECK}",
}

NOT_REPORTED = {
    "|| true outside": f"n=$(grep -c refused out.txt) || true\n{CHECK}",
    "|| true inside": f"n=$(grep -c refused out.txt || true)\n{CHECK}",
    "export": f"export n=$(grep -c refused out.txt)\n{CHECK}",
    "set +e": f"set +e\nn=$(grep -c refused out.txt)\n{CHECK}",
    "set +o errexit": f"set +o errexit\nn=$(grep -c refused out.txt)\n{CHECK}",
    "not last in a pipeline": f"n=$(grep -c refused out.txt | head -1)\n{CHECK}",
    "jq without -e": 'n=$(jq .refused out.json)\n[ "$n" = 8 ] || { echo MARK; exit 1; }',
    # bash takes the status of the last substitution, which is echo's.
    "two substitutions, matcher first": f"n=$(grep -c refused out.txt)$(echo)\n{CHECK}",
    "in a heredoc": f"cat <<EOF > /dev/null\nn=$(grep -c refused out.txt)\nEOF\n{CHECK}",
}


def one(script: str, shell_line: str = "bash") -> mute.Mute:
    found = mute.scan(script, shell_line)
    assert len(found) == 1, found
    return found[0]


@pytest.mark.parametrize("name", REPORTED)
def test_reported(name):
    item = one(REPORTED[name])
    assert item.name == "n"
    assert item.check > item.line


@pytest.mark.parametrize("name", NOT_REPORTED)
def test_not_reported(name):
    assert mute.scan(NOT_REPORTED[name]) == []


class TestWhy:
    def test_count(self):
        assert one(REPORTED["the issue"]).why == (
            "grep -c prints 0 and exits 1 when nothing matches"
        )

    def test_invert(self):
        assert one(REPORTED["-v"]).why == "grep -vc prints 0 and exits 1 when every line matches"

    def test_plain(self):
        assert one(REPORTED["plain grep, -n check"]).why == "grep exits 1 when nothing matches"

    def test_jq(self):
        assert one(REPORTED["jq -e"]).why == "jq -e exits 1 when its last output is false or null"


class TestWhatIsLeftAlone:
    def test_no_check_after_it(self):
        # Probably meant to end the step; logbook#70's business, not this one.
        assert mute.scan('n=$(grep -c refused out.txt)\necho "$n"') == []

    def test_a_check_of_some_other_variable(self):
        assert mute.scan('n=$(grep -c refused out.txt)\ntest "$m" -eq 8') == []

    def test_a_check_after_the_variable_is_captured_again(self):
        script = 'n=$(grep -c refused out.txt)\nn=$(wc -l < out.txt)\ntest "$n" -eq 8'
        assert mute.scan(script) == []

    def test_grep_q_captures_nothing(self):
        assert mute.scan(f"n=$(grep -q refused out.txt)\n{CHECK}") == []

    def test_negated_matcher(self):
        assert mute.scan(f"n=$(! grep -c refused out.txt)\n{CHECK}") == []

    def test_two_substitutions(self):
        # Declined, not cleared: bash takes the last one's status, and this
        # module does not take the assignment apart.
        assert mute.scan(f"n=$(echo 1)$(grep -c refused out.txt)\n{CHECK}") == []

    def test_inside_an_if(self):
        script = f"if true; then\n  n=$(grep -c refused out.txt)\nfi\n{CHECK}"
        assert mute.scan(script) == []

    def test_inside_a_function(self):
        script = f"f() {{\n  n=$(grep -c refused out.txt)\n  {CHECK}\n}}\nf"
        assert mute.scan(script) == []


class TestShell:
    @pytest.mark.parametrize(
        "shell_line", ["bash", "sh", "", "bash -e {0}", "bash -eo pipefail {0}"]
    )
    def test_with_errexit(self, shell_line):
        one(REPORTED["the issue"], shell_line)

    @pytest.mark.parametrize("shell_line", ["bash {0}", "sh -x {0}", "zsh"])
    def test_without_errexit(self, shell_line):
        assert mute.scan(REPORTED["the issue"], shell_line) == []

    def test_set_turns_it_on_under_a_shell_without_it(self):
        one(f"set -e\nn=$(grep -c refused out.txt)\n{CHECK}", "bash {0}")


@pytest.mark.parametrize(
    "script,reported",
    [(s, True) for s in REPORTED.values()] + [(s, False) for s in NOT_REPORTED.values()],
)
def test_bash_agrees(tmp_path, script, reported):
    """Over input with nothing to match, a reported capture ends the step mutely.

    And one that is not reported lets the check run. Not skipped when bash
    or jq is missing, for the reason `test_bang.test_bash_agrees` gives.
    """
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    if "jq" in script:
        assert shutil.which("jq"), "jq is not on PATH"
    (tmp_path / "out.txt").write_text("all clear\n")
    (tmp_path / "out.json").write_text('{"refused": null}\n')
    ran = subprocess.run([bash, "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert ran.returncode != 0, "the check is written to fail here either way"
    assert ("MARK" not in ran.stdout) == reported, ran.stdout


def _workflow(tmp_path, body: str, shell_line: str | None = None):
    lines = ["on: push", "jobs:", "  t:", "    runs-on: ubuntu-latest", "    steps:"]
    if shell_line:
        lines.append(f"      - shell: {shell_line}")
        lines.append("        run: |")
    else:
        lines.append("      - run: |")
    lines.extend(f"          {line}" for line in body.split("\n"))
    target = tmp_path / ".github" / "workflows"
    target.mkdir(parents=True)
    (target / "ci.yml").write_text("\n".join(lines) + "\n")
    return analyse.analyse(str(tmp_path))


class TestOutput:
    def test_lines_are_the_workflow_files(self, tmp_path):
        result = _workflow(tmp_path, f"echo hi\n{REPORTED['the issue']}")
        assert [(w, k) for w, _, k, _ in result.mute] == [("ci.yml:8", "ci.yml:9")]

    def test_not_a_finding_and_not_in_the_exit_code(self, tmp_path):
        result = _workflow(tmp_path, REPORTED["the issue"])
        assert result.findings == []
        text = report.text(result)
        assert "fails before its check:\n  ci.yml:7  n=$(grep -c refused out.txt)\n" in text
        assert "the check of $n on ci.yml:8 never runs" in text

    def test_no_assertions_does_not_say_nothing_to_check(self, tmp_path):
        # A capture is not counted as an assertion (logbook#70), so a script
        # whose only check is this one reads as having none. It must not
        # also read as `Nothing to check.` over a line that ends the step.
        result = _workflow(tmp_path, REPORTED["the issue"])
        first = report.text(result).split("\n")[0]
        assert "Nothing to check." not in first
        assert first.endswith(
            "Captures are not counted as assertions, and 1 of them can end the step "
            "before the check written for it, listed below."
        )

    def test_quiet_leaves_it_out(self, tmp_path):
        script = "grep -q oops out.txt && exit 1\n" + REPORTED["the issue"]
        result = _workflow(tmp_path, script)
        assert result.findings
        assert "fails before" not in report.text(result, quiet=True)

    def test_json(self, tmp_path):
        import json

        result = _workflow(tmp_path, REPORTED["the issue"])
        [item] = json.loads(report.as_json(result))["mute"]
        assert item["where"] == "ci.yml:7"
        assert item["check"] == "ci.yml:8"
        assert item["command"] == "n=$(grep -c refused out.txt)"

    def test_custom_shell_without_e(self, tmp_path):
        result = _workflow(tmp_path, REPORTED["the issue"], "bash {0}")
        assert result.mute == []
