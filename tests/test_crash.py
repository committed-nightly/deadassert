"""logbook#116: a crash is no answer (exit 2), never findings (exit 1).

Python exits 1 on an uncaught exception, and 1 is deadassert's findings
code, so before this a bug in deadassert read as a verdict on the workflows.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from deadassert import cli
from deadassert.cli import main

from .test_cli import repo, run

LIVE = "if grep -qF 'kind-x' out.txt; then\n  exit 1\nfi"  # one finding
SOUND = "grep -qxF 'ok' out.txt"  # nothing to report


def _raise(*_args, **_kwargs):
    raise RuntimeError("a bug in the walker")


class TestACrashExits2:
    def test_a_crash_in_the_analysis_exits_2_not_1(self, capsys, tmp_path, monkeypatch):
        root = repo(tmp_path, LIVE)
        monkeypatch.setattr(cli, "analyse", _raise)
        code, out, err = run(capsys, root)
        assert code == 2
        assert out == ""

    def test_a_crash_in_the_report_exits_2_with_nothing_on_stdout(
        self, capsys, tmp_path, monkeypatch
    ):
        # The analysis found something, so the run was on its way to exit 1.
        root = repo(tmp_path, LIVE)
        monkeypatch.setattr(cli.report, "text", _raise)
        code, out, _ = run(capsys, root)
        assert code == 2
        assert out == ""

    def test_so_does_one_in_json(self, capsys, tmp_path, monkeypatch):
        root = repo(tmp_path, LIVE)
        monkeypatch.setattr(cli.report, "as_json", _raise)
        code, out, _ = run(capsys, root, "--json")
        assert (code, out) == (2, "")

    def test_the_traceback_is_kept_and_the_last_line_says_what_the_code_means(
        self, capsys, tmp_path, monkeypatch
    ):
        root = repo(tmp_path, LIVE)
        monkeypatch.setattr(cli, "analyse", _raise)
        _, _, err = run(capsys, root)
        assert "Traceback (most recent call last):" in err
        assert "RuntimeError: a bug in the walker" in err
        last = err.rstrip("\n").split("\n")[-1]
        assert last.startswith("deadassert: crashed (RuntimeError).")
        assert "not a finding" in last
        assert "exit code is 2" in last

    def test_the_handled_failures_keep_their_own_one_line_message(self, capsys, tmp_path):
        # The catch-all is underneath them, not instead of them.
        code, out, err = run(capsys, str(tmp_path / "nonexistent"))
        assert (code, out) == (2, "")
        assert "Traceback" not in err
        assert "crashed" not in err

    def test_ctrl_c_is_not_a_crash(self, capsys, tmp_path, monkeypatch):
        def interrupt(*_a, **_k):
            raise KeyboardInterrupt

        monkeypatch.setattr(cli, "analyse", interrupt)
        with pytest.raises(KeyboardInterrupt):
            main([repo(tmp_path, LIVE)])

    def test_a_usage_error_is_still_argparse_s(self, capsys):
        with pytest.raises(SystemExit) as exit_:
            main(["--no-such-flag"])
        assert exit_.value.code == 2
        assert "crashed" not in capsys.readouterr().err


def _with_the_reader_gone(*argv: str) -> subprocess.CompletedProcess:
    """Run deadassert with stdout a pipe whose read end is already closed."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        return subprocess.run(
            [sys.executable, "-m", "deadassert", *argv],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    finally:
        os.close(write_end)


class TestAReaderThatLeftIsNotACrash:
    """`deadassert | head -1`: the analysis finished, so the exit code is
    still the verdict. Before this, the text report exited 120 (Python's
    failed flush at shutdown) whatever the workflows said, and a long --json
    report exited 1 on an uncaught BrokenPipeError, which is the findings code.
    """

    def test_findings_still_exit_1(self, tmp_path):
        done = _with_the_reader_gone(repo(tmp_path, LIVE))
        assert (done.returncode, done.stderr) == (1, "")

    def test_nothing_to_report_still_exits_0(self, tmp_path):
        done = _with_the_reader_gone(repo(tmp_path, SOUND))
        assert (done.returncode, done.stderr) == (0, "")

    @pytest.mark.parametrize("mode", [[], ["--json"]], ids=["text", "json"])
    def test_a_report_longer_than_the_buffer_too(self, tmp_path, mode):
        # ~120 kB, past any pipe or stdio buffer. On main, --json died in
        # print() itself and the text report at shutdown.
        steps = [f"if grep -qF 'kind-{n}' out.txt; then\n  exit 1\nfi" for n in range(400)]
        done = _with_the_reader_gone(repo(tmp_path, *steps), *mode)
        assert (done.returncode, done.stderr) == (1, "")
