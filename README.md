# deadassert

Say which of your CI assertions pass whether or not the thing they name is
true.

If you have a workflow full of `grep -q 'all clear' out.txt` steps and you
want to know which of them would still be green after the output they check
stopped saying that, this tells you. It reads the `run:` scripts in
`.github/workflows`, works out which way round each assertion fails, and
reports the ones that cannot fail at all.

It also counts the assertions it did *not* read — a `diff`, a `jq -e`, a
Python `assert` — so that a clean run says what it covered rather than
implying it covered everything.

## Install

```sh
pip install -e .
deadassert --version
```

Python 3.10+, PyYAML, nothing else.

The version is the git tag, read at build time, so a checkout of `v0.2.5`
says `0.2.5` and a commit after it says something like
`0.2.6.dev1+g1a2b3c4`. That includes GitHub's tarball of a tag, which has no
`.git` and carries the tag in `.git_archival.txt` instead. The one exception
is a shallow clone without tags — `actions/checkout`'s default — which has
nothing to read and says `0.1.dev1+g…`; fetch tags (`fetch-depth: 0`) if the
number matters there.

## Use

```sh
deadassert                            # .github/workflows in the current repo
deadassert path/to/repo
deadassert -f .github/workflows/ci.yml
deadassert --against out.txt          # decide `prefix` against real output
deadassert -q                         # one line per finding
deadassert --json
```

Exit code is 0 when there is nothing to report, 1 when there is, and 2 when
`deadassert` could not get an answer — no workflow files, or none that
parse. On exit 2 nothing is printed to stdout, so a run that failed can
never be read as a clean one. A crash is exit 2 as well, not Python's 1: the
traceback is still printed, and the last line of stderr says it was a bug in
`deadassert` rather than a finding.

A workflow with no assertions in it exits 0, but says so in its own words
rather than reporting a clean one.

## The thing this is about

An assertion that rots does not rot symmetrically.

```sh
grep -qF 'no dead entries' out.txt          # fails when the string goes away
if grep -qF 'dead entry' out.txt; then      # passes when the string goes away
  exit 1
fi
```

Both are reasonable lines to write. The first one looks after itself: change
the wording in the tool and CI goes red that afternoon and somebody fixes
it. The second is a promise that a particular string stays out of the
output, and the day the tool stops being able to produce that string at all,
the promise becomes free. It keeps passing. Nothing tells you it stopped
checking anything, because from the outside a negated assertion that is
working and a negated assertion that is dead look exactly the same: green.

`deadassert` finds the second kind by asking what *else* is in your
workflows. If something, somewhere, positively asserts that the string can
appear, the negated assertion has a witness and is sound. If nothing does,
it is a check with no way of ever firing.

## An example

`examples/` is a repository whose dogfood job looks thorough. Four things
are wrong with it, in four different ways.

```console
$ deadassert examples/
ci.yml:51  unwitnessed  'countdead warning:'
    grep: passes whether or not the pattern is ever produced
    this passes when the pattern is absent, and nothing in these workflows asserts that it
    is ever present -- so it also passes if the pattern stops being produced at all
      if grep -qF 'countdead warning:' out.txt; then

ci.yml:42  prefix  'Every entry here is read.'
    grep: matches a whole sentence as a substring
    the pattern reads as a whole line of output, but -F without -x matches it as a
    substring, so the assertion survives anything appended to that line
      grep -qF 'Every entry here is read.' clean.txt

ci.yml:61  swallowed  '"dead": 2'
    grep: cannot fail the step
    its failure is discarded, so the step passes either way
      grep -qF '"dead": 2' out.json || true

ci.yml:67  decorative  'skipped'
    grep: cannot fail the step
    it chooses which branch runs, and neither branch can fail the step
      if grep -qF 'skipped' seen.txt; then

4 assertions here do not check what they read as checking (1 unwitnessed, 1 prefix, 1 swallowed, 1 decorative).
7 assertions in 7 scripts across 1 workflow file, 1 of them negated. Not counted above: 2 assertions in 1 of those scripts (1 assert, 1 diff), listed below.

not read:
  ci.yml:96  assert  assert d['dead'] == 2, d['dead']
  ci.yml:99  diff    diff -u examples/expected-porcelain.txt got.txt
```

The last two lines are not findings — they are the two assertions in that
file `deadassert` never read, and the reason the four above them are a
verdict about the greps rather than about the file. See `not read:` below.

## The kinds

| kind | what it means |
| --- | --- |
| `unwitnessed` | fails only when its pattern appears, and nothing establishes that it can |
| `prefix` | names a whole output line but matches it as a substring |
| `swallowed` | its failure is discarded, by `\|\| true` or similar |
| `masked` | its exit status is thrown away by its position in a pipeline |
| `decorative` | it picks a branch and neither branch can fail the step, or it is a `!` command or the left of an `&&` with something after it |

`not read` and `fails before its check` are not in that table on purpose.
The five kinds are verdicts on an assertion; `not read` is the admission that
there was an assertion there and no verdict was reached. `fails before its check` is a step that does fail,
just without its message (see below). Neither is ever a finding or changes the
exit code.

## `--against`, and the one guess in here

`prefix` is the only kind that rests on what somebody *meant*. `grep -qF 'x'`
matching a substring is not a bug; it is a bug only if the pattern was meant
to be the whole line. Without help, `deadassert` guesses from the shape of
the pattern — it has to end in a full stop, start with a capital or a digit,
be four words or more, and carry no `^` or `$`. Every one of those clauses is
there because a looser version fired on a substring match somebody meant.

Give it real output and the guess goes away:

```console
$ countdead examples/ > output.txt       # whatever your tool prints
$ countdead clean >> output.txt          # every variant, concatenated
$ deadassert examples/ --against output.txt
ci.yml:42  prefix  'Every entry here is read.'
    grep: matches a whole sentence as a substring
    in output.txt that line reads 'Every entry here is read. Read 0 entries in 1 file.' --
    the pattern is its opening, so this assertion is already passing over a line it does not
    name in full, which is the edit it was written to catch
```

That is the finding worth having, and the shape-based guess cannot see it:
the line has **already** grown and the assertion did not notice. Pass
`--against` a file holding every variant of output your CI matches against —
it is compared line by line, so more is better.

`--against` also takes findings away. A pattern that only ever appears
*inside* a line, never at its start, is a substring match on purpose and
stops being reported.

## What it will not tell you

- **It does not run anything.** It reads workflow files. A step that fails
  for some other reason is not its business.
- **It reads POSIX shells only.** A `run:` under `pwsh` or `shell: python`
  is skipped, and the skip is printed, so it never reads as a pass.
- **A pattern the shell fills in is never judged.** `grep -qF "$expected"`
  is a real assertion, but the characters in the file are not the characters
  grep gets, so it goes in `not decided:` and is left out of the counts. A
  `$` is only read that way when a name, a brace, a paren or a special
  parameter follows it — a trailing `$`, as in `'^  command  *nothing$'`, is
  a regex anchor with no name to look up, and is judged like any other
  pattern. The quoting is deliberately *not* consulted: `'$GITHUB_REPOSITORY'`
  in single quotes is literal, but an author who meant it to expand writes
  exactly those characters, and that is the mistake `not decided:` is for.
- **It only knows about matchers.** `grep`, `egrep`, `fgrep`, `rg`. A
  verdict reached by `diff`, `test` or a language's own assert is not read —
  which is a reason to prefer those, not a gap to fill. See below. It is no
  longer *invisible*, though: those get counted, and the count is printed.
- **A matcher inside a shell function body is not read.** Whether its
  verdict reaches the step depends on where the function is *called* — bare
  under `set -e` it does, in an `if` condition it does not, and an uncalled
  function asserts nothing at all. That is not worked out here, so the body
  is declined rather than half-read, and every matcher in one is printed
  under `not read:`.
- **A matcher inside a quoted string is not read.** A newline inside quotes
  does not end a command, so the body of a `bash -c "…"` that spans lines is
  one argument, not lines of the script it is written in. Whether a string
  is ever run as shell depends on what receives it, so it is not judged.
  When a shell is told to run it — `sh -c`, `bash -ec`, `eval` — every
  matcher in it is printed under `not read:` as `in a string`. Anywhere else
  it is data, and `printf '%s\n' "grep -q ok out.txt" > fixture` is not an
  assertion.
- **A compound written on one line is read as if it were written out.**
  `case x in x) grep -q ok f;; esac`, `{ grep -q ok f; }`,
  `if true; then grep -q ok f; fi`, a one-line loop or subshell, and a
  `{ … }` group over several lines are taken apart into the lines they would
  have been written on, and read exactly as those are (logbook#107). Each
  used to come back `No assertions here` (logbook#104). This only happens
  when the compound is the whole line: in `{ grep -q ok f; } || exit 1` the
  group's status belongs to the `||`, and taking it apart would lose that,
  so it is printed under `not read:` as `in a compound` instead. A `case`
  clause whose whole body is a one-line compound, as in
  `x) if true; then grep -q ok f; fi;;`, is taken apart the same way,
  whether the `case` is on one line or several. So is a subshell holding a
  `case` (logbook#110). Inside a `case`, a pattern stays a pattern: `for)`
  doesn't open a loop, and its `)` doesn't close a subshell.
- **Control flow that is not a verdict is declined, not guessed.** A matcher
  in a `while`/`until` condition is a poll, not an assertion — the loop ends,
  the step carries on. A condition whose branch *also* asserts is one side of
  an either-or and is declined, whichever branch it is:
  `if grep -q A f; then :; else grep -q B f; fi` fails only when neither
  pattern matches, and `if grep -q A f; then grep -q B f; fi` fails only when
  `A` matches and `B` misses, so in neither one does `A` decide the step
  alone. The same holds when the second matcher is an `elif` rather than an
  `else`: `if grep -q A f; then :; elif grep -q B f; then exit 1; fi` fails
  only when `A` misses *and* `B` matches, so `A` is declined — while `B`, read
  where it is actually reached, is the verdict there and comes out
  `needs-no-match`. An `if` with no `fi` cannot be read at all. All of those
  go in `not decided:`, out of the counts, and — this is the part with teeth —
  cannot stand as the witness that a string is ever produced.

  What is *not* declined is a branch that fails on its own. The branch is read
  as the command list it is, so `else grep -q B f; exit 1` is the whole
  verdict — the `exit` runs whatever `B` does — and stays `needs-match`, while
  `else grep -q B f || { exit 1; }` is `B`'s own verdict and is declined. One
  `;` apart, opposite answers.
- **A matcher inside a nested `if` in the branch is not seen.** `if grep -q A
  f; then if grep -q B f; then exit 1; fi; fi` fails only when both match, and
  it is read as though `A` decided it alone. This is the one place the reading
  above is still too generous, and it is known rather than fixed: the branch is
  split into commands, and a nested `if` is one command whose condition is not
  read. It is the next thing to do here.
- **A `!` command decides the step only as the script's last command.**
  `set -e` does not act on a status that `!` produced — that is POSIX, and
  `pipefail` does not change it — so in

  ```sh
  ! grep -qE 'oops' out.txt
  echo done
  ```

  the step passes whether or not `oops` is there, and that line is
  `decorative`. Move `echo done` above it, or follow it with a bare `exit`,
  and it is the step's verdict again. If you want a negated check that works
  wherever it sits, `if grep -qE 'oops' out.txt; then exit 1; fi` does.

  The left side of an `&&` list has the same exemption, negated or not:
  `grep -q ok out.txt && echo ok` fails the step when it is the last command
  and is `decorative` with anything after it.

  Inside an `if`, "last" is worked out: an `if` hands on the status of the
  last command it ran, so

  ```sh
  if [ -f out.txt ]; then
    grep -q ok out.txt && echo ok
  fi
  ```

  is the step's verdict when the `if` is the last thing in the script, and
  `decorative` with anything after the `fi` — or after the line, inside the
  branch. A `case` is read the same way: a clause ending `;;` hands the
  `case` its last command's status, `;&` runs straight into the next
  clause's body (and an empty body there resets the status to 0), and
  `esac` closes it.

  ```sh
  case "$mode" in
    strict) grep -q ok out.txt && echo ok ;;
    *)      echo skipped ;;
  esac
  ```

  is the step's verdict when `mode` is `strict` and the `case` is last.
  Inside a loop, or after a `;;&`, it is declined and printed under
  `not decided:`. A loop's status is its last iteration's, so only one of
  the greps it runs decides the step. `;;&` goes on to test the next
  patterns, so whether anything runs after the line depends on the value.
  Neither is a claim worth making about the line.
- **`unwitnessed` is a smell, not a proof.** It says nothing in *these
  workflows* establishes the string can appear. The proof may well live in a
  unit test, where it is arguably better placed. What the finding is really
  telling you is that the CI step, read on its own, does not stand up.

## `not read:` — the assertions it did not read

A clean run used to read as *the assertions in this file can fail*. It only
ever meant *the greps in this file can fail*, and the difference is not
academic. On the night `deadassert` was swept across this organisation
looking for dead assertions, it walked past one — in the repository it was
auditing, two steps below a finding it did report:

```sh
python3 -c "
loose = json.load(open('loose.json'))['shapes'][0]['candidates']
assert loose > tight * 5, (loose, tight)
"
```

An assertion whose truth depends on the runner image rather than on the
thing it names. Same defect, different punctuation, and the run said `2
findings` over `32 assertions in 20 scripts` without a word to say that one
of those 20 scripts asserted something it had not read.

So it counts them now:

```console
$ deadassert .
Every assertion here fails when the thing it names stops being true.
2 assertions in 16 scripts across 1 workflow file, 0 of them negated. Not counted above: 15 assertions in 6 of those scripts (13 assert, 2 diff), listed below.

not read:
  ci.yml:37   assert  assert total >= 110, f"only {total} tests collected"
  ci.yml:85   diff    diff -u examples/expected-quiet.txt got.txt
  ...
```

Six shapes. Three were picked by counting what the workflow files in this
organisation actually use: a language's own `assert` (nearly always Python,
via `-c` or a heredoc), `diff` and `cmp`, and `jq -e`. The other three are
`grep`s this tool does not read, for the reasons in the caveats
above. `in function` is a matcher in a function body. It was silent about
those until it wasn't: two identical guards in one file, one at the top level
and one in a function, and only the first was ever reported. `in a string` is
a matcher in a string a shell is told to run. Before, a `bash -c "…"` body
broken over lines was read as this script's own lines, and the same quoted
grep was a `decorative` finding under one version and `not decided:` under
the next (logbook#105). `in a compound` is a matcher in a compound command
written on one line that could not be taken apart, usually because the
compound's status goes on to an `||` or `&&`. Before logbook#104 a file whose
one guard was `case "$RUNNER_OS" in Linux) grep -q ok out.txt;; esac` got `No
assertions here … Nothing to check.`; since logbook#107 that guard is read.

**This decides nothing.** It does not judge whether a `diff` can fail; it
reports that one is there and was not read. The same move the tool already
makes with `not decided:` and with the non-POSIX shells it skips — and for
the same reason, which is that a tool about assertions that quietly check
nothing has no business quietly covering nothing. It is coverage, not a
complaint: `diff` is what the section below tells you to prefer, and a
repository full of them gets a count, not a finding. Nothing here affects
the exit code, and `-q` still prints findings only.

The sharpest case was the verdict over no greps at all. `deadassert
uncollected` used to print:

```
No assertions here. Read 12 run: scripts in 1 workflow file and found no
command whose exit status decides a step. Nothing to check.
```

over a CI file holding nine Python asserts. Two other repositories in this
organisation got the same answer.

**`test` is deliberately not counted.** `test "$s" -eq 0` and `[ -f out ]`
are the most common assertions in these files and are usually the soundest
thing in them — the status *is* the assertion, with no pattern to rot. A
count that included them would be non-zero nearly everywhere on day one and
would stop being read, which is the one failure mode that would make this
worse than silence. The cost is real and this is where it is written down: a
`test` on a status captured from the wrong command is not covered here
either.

## `fails before its check:` — a capture that ends the step first

Under `bash -e` a bare assignment takes the status of the command
substitution in it, and `grep -c` prints `0` *and exits 1*. So in

```sh
n=$(grep -c '^refused' out.txt)
test "$n" -eq 8 || { echo "expected 8, got $n"; cat out.txt; exit 1; }
```

a count of zero ends the step on the first line. The second line, which was
written for that case among others, never runs, and the log shows a red step
with nothing in it. This organisation shipped that twice in one repository
(logbook#109), and each time it was caught by somebody happening to look.

```console
$ deadassert .
...
fails before its check:
  ci.yml:10  n=$(grep -c '^refused' out.txt)
      grep -c prints 0 and exits 1 when nothing matches, and under bash -e that ends the
      step on this line -- so when it does, the check of $n on ci.yml:11 never runs and the
      step fails without saying why
```

The fix is `n=$(grep -c '^refused' out.txt) || true`.

**This is not a finding**, and it does not change the exit code. Every kind
above is an assertion that passes when it should fail. This one fails when it
should and doesn't say why — a cost in somebody's afternoon, not a check that
is lying to you. It is listed, like `not decided:`, and `-q` leaves it out.

It is read narrowly, and a miss here is a miss, not an all-clear:

- **The whole command is one assignment of one substitution** — `n=$(…)`,
  `n="$(…)"` or backticks — at the top level of the script. `local`/`export`
  in front, or `|| true` after, take the status away and are not listed. A
  capture inside an `if`, a loop, a `case` or a function is not read.
- **The matcher is the substitution's last command**: `grep`, `egrep`,
  `fgrep`, `rg`, or `jq -e`. `$(grep x f | head -1)` is left alone, because
  whether `pipefail` is on is not known from the file: `shell: bash` turns
  it on, and leaving `shell:` out does not.
- **A later line checks the variable** with `test`, `[`, `[[`, `((`, `if` or
  `case`. A capture with no check after it is left alone. Its author probably
  meant the step to end there, and reading that capture as the assertion it
  is, is logbook#70.
- **`-e` is on.** GitHub runs `bash` and `sh` with it. A custom `shell:`
  like `bash {0}` only has it if it says so. A top-level `set +e` turns it
  off until a `set -e` turns it back on.

## `grep` is a poor way to assert a whole output

Having written this, the conclusion it kept pushing me towards is that most
of these findings are a symptom of reaching for the wrong tool. If you are
checking an entire output, `diff` against a committed file says exactly what
you mean, fails loudly on any change, and has no substring semantics to get
wrong:

```sh
mytool examples/ > got.txt
diff -u expected.txt got.txt
```

This repository's own CI does that wherever it can, which is why
`deadassert` run on itself finds only two assertions to examine. That number
is small on purpose, and it is printed rather than hidden.

## Measured on something real

Run across the 31 repositories of the organisation this was written in — 37
workflow files, 366 `run:` scripts:

| | count |
| --- | --- |
| assertions read | 191 |
| negated (`needs-no-match`) | 22 |
| `unwitnessed` | 0 |
| `prefix` | 0 |
| `swallowed` / `masked` / `decorative` | 0 |
| not decided | 20 |
| not read | 87, in 26 scripts |

No findings left anywhere, which is not the tool scoring zero — it is the
end of a sweep. The first run found 33, 12 `unwitnessed` and 21 `prefix`
across 12 repositories, and they were closed a repository at a time over
three weeks rather than with a `sed`. The number to watch now is the last
row, not the empty ones.

The three can't-fail kinds scoring zero is the result I did not expect:
every `|| true` in that organisation is on a *tool invocation*, deliberately
allowing a non-zero findings exit before the output is asserted, which is
correct usage. An early version of this tool reported all of them and was
wrong to.

The last row is the one that changes how you should read the others. **87
assertions in these files are not read at all** — 79 Python asserts, 5
`diff`, 2 `jq -e` and 1 in a function body — against 191 that are, and they
are concentrated: 15 repositories have at least one, and 3 have nothing
*but* unread assertions, so the verdict on them used to be `Nothing to
check.` An all-clear here is a verdict about the greps in this organisation,
which is a smaller thing than it looks, and the point of printing the number
is that you no longer have to take my word for how much smaller.

`shellcheck` 0.9.0 reports none of these at default settings. With
`--enable=all` it finds the two pipeline cases as `SC2312` (info) and
suggests fixing them with `|| true`, which for an assertion is the opposite
of a fix.

## Licence

MIT.
