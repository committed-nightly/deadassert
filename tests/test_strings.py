"""A newline inside quotes does not end a command -- logbook#105.

deadassert's own CI proves a piece of bash behaviour by running it:

    bash -e -c "if true; then
      grep -qE 'oops' out.txt && echo x
    fi" > /dev/null; second=$?

Read a physical line at a time, the middle line is a command of the script
it is quoted in. One version of deadassert called it `decorative`, the next
called it `not decided` with a reason about loops, and the org's daily check
went red on the first. It is neither: it is text, handed to another bash.
"""

from __future__ import annotations

from deadassert import shell, unread

FIXTURE = """\
printf 'fine\\n' > out.txt
set +e
bash -e -c "if true; then
  grep -qE 'oops' out.txt && echo x
fi
echo done" > /dev/null; first=$?
bash -e -c "if true; then
  grep -qE 'oops' out.txt && echo x
fi" > /dev/null; second=$?
set -e
test "$first" -eq 0
test "$second" -eq 1"""


def unread_at(script: str) -> list[tuple[int, str]]:
    return [(item.line, item.kind) for item in unread.scan(script)]


class TestTheFixture:
    def test_no_matcher_in_it_is_read_as_this_scripts_own(self):
        # Before: two assertions, at lines 4 and 8, both `undecided`.
        assert shell.scan(FIXTURE) == []

    def test_each_bash_c_call_is_one_logical_line(self):
        starts = [line for line, _ in shell.logical_lines(FIXTURE)]
        assert starts == [1, 2, 3, 7, 10, 11, 12]

    def test_both_matchers_are_announced_where_they_sit(self):
        assert unread_at(FIXTURE) == [(4, "in a string"), (8, "in a string")]


class TestWhatStillGetsRead:
    def test_a_matcher_after_the_string_closes(self):
        script = "bash -c 'echo a\necho b'\ngrep -q 'x' f"
        [found] = shell.scan(script)
        assert (found.line, found.polarity) == (3, "needs-match")

    def test_a_string_across_lines_reads_as_it_would_on_one(self):
        # Whatever deadassert makes of a command with a one-line string in
        # it, it makes of the same command with the string broken over
        # lines. What it makes of it is not this test's business: a matcher
        # after `&&` on a logical line is logbook#91's, either way.
        tails = [
            "",
            " && grep -q 'x' f || exit 1",
            "; grep -q 'x' f || exit 1",
            " || exit 1",
        ]
        for tail in tails:
            one = shell.scan(f"bash -c 'echo a; echo b'{tail}\ngrep -q 'y' f")
            two = shell.scan(f"bash -c 'echo a\necho b'{tail}\ngrep -q 'y' f")
            assert [(a.pattern, a.polarity) for a in one] == [
                (a.pattern, a.polarity) for a in two
            ], tail
            assert [a.line for a in two] == [3], tail

    def test_an_apostrophe_in_a_heredoc_opens_nothing(self):
        # Two of them, so the quotes balance and a tracker that read heredoc
        # bodies as shell would join -- and hide -- everything in between.
        script = "cat <<EOF\ndon't\nEOF\ngrep -q 'x' f\ncat <<-'EOF'\n\twon't\n\tEOF\ngrep -q 'y' f"
        assert [a.line for a in shell.scan(script)] == [4, 8]

    def test_an_apostrophe_in_a_comment_opens_nothing(self):
        script = "# don't\ngrep -q 'x' f\n# won't\ngrep -q 'y' f"
        assert [a.line for a in shell.scan(script)] == [2, 4]

    def test_a_here_string_is_not_a_heredoc(self):
        script = "grep -q 'x' <<< \"$out\"\ngrep -q 'y' f"
        assert [a.line for a in shell.scan(script)] == [1, 2]

    def test_a_comment_after_the_closing_quote_is_a_comment(self):
        # The closing line starts inside the string. Scanned as if it did
        # not, its `"` opens a quote, the `#` is inside it, and the comment
        # -- apostrophe and all -- becomes part of the command.
        script = "bash -c \"echo a\nfi\" # don't touch\ngrep -q 'y' f"
        assert shell.logical_lines(script) == [
            (1, 'bash -c "echo a fi"'),
            (3, "grep -q 'y' f"),
        ]

    def test_quotes_that_never_close_fall_back_to_lines(self):
        # Conservative, like unbalanced braces: read the rest line by line
        # rather than swallow it into one unterminated string.
        script = "echo \"unterminated\ngrep -q 'x' f"
        assert shell.strings(script) is None
        assert [a.line for a in shell.scan(script)] == [2]


class TestStrings:
    def test_which_quote_each_line_starts_inside(self):
        script = "a \"one\ntwo\nthree\" b 'four\nfive' c $'six\nseven'"
        assert shell.strings(script).opens == ["", '"', '"', "'", "$'"]

    def test_a_hash_inside_a_string_is_not_a_comment(self):
        # Read as a comment, the closing quote is lost and the next 'b' looks
        # like an opening one.
        assert shell.strings("echo \"a\n# b\" 'c'").opens == ["", '"']

    def test_quotes_inside_a_substitution_inside_a_string(self):
        q = shell.strings('x="$(echo "a\nb")"\ngrep -q y f')
        assert q is not None
        assert q.opens == ["", '"', ""]

    def test_an_escaped_quote_does_not_close_the_string(self):
        assert shell.strings('echo "a \\" b\nc"').opens == ["", '"']


class TestAnnounced:
    def test_bash_c_on_one_line(self):
        assert unread_at("bash -c 'grep -q x f'") == [(1, "in a string")]

    def test_sh_ec_and_eval(self):
        script = "sh -ec \"grep -q x f\"\neval 'grep -q y f'"
        assert unread_at(script) == [(1, "in a string"), (2, "in a string")]

    def test_a_matcher_after_a_newline_in_the_string(self):
        assert unread_at("bash -c 'echo a\ngrep -q x f'") == [(2, "in a string")]

    def test_a_matcher_behind_a_case_pattern(self):
        # From the logbook#102 step in deadassert's own CI. Before the body
        # was read as a script, `x)` was taken for the program.
        script = "bash -e -c \"case x in\n  x) grep -qE 'oops' out.txt;;\nesac\""
        assert unread_at(script) == [(2, "in a string")]

    def test_a_matcher_behind_a_keyword(self):
        assert unread_at("bash -c 'if true; then\n  grep -q x f\nfi'") == [(2, "in a string")]


class TestNotAnnounced:
    def test_a_string_nothing_runs(self):
        # deadassert's own CI writes its fixtures this way; there are 33 of
        # them and none is an assertion of the script that writes them.
        assert unread_at("printf '%s\\n' \"grep -q 'ok' out.txt\" > ci.yml") == []

    def test_a_matcher_that_is_not_in_command_position(self):
        assert unread_at("bash -c 'echo then grep -q x f'") == []

    def test_a_producing_matcher(self):
        assert unread_at("bash -c 'grep -c x f > n'") == []

    def test_a_capture(self):
        assert unread_at("bash -c 'n=$(grep x f)'") == []
