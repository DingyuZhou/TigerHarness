# Contributing to tigerharness

## Development setup

```bash
git clone https://github.com/DingyuZhou/TigerHarness.git
cd TigerHarness
uv sync --extra all
```

## Running tests

```bash
# All tests, on every core (one process a core, pytest-xdist)
uv run pytest -n auto

# With coverage report
uv run pytest -n auto --cov=tigerharness --cov-report=term-missing

# Single module (without -n: starting the processes costs more than a
# short run wins, and -s and --pdb need one process)
uv run pytest tests/journal/test_worklog.py -v

# The random walks over the journal's task states, for longer: seeds 0
# to 999 (the suite walks the first 40)
JOURNAL_FUZZ=0-999 uv run pytest -q tests/journal/test_state_fuzz.py
```

Coverage threshold: **100%** line + branch (enforced in `pyproject.toml`'s `[tool.coverage.report] fail_under = 100`). Current: **100.00%**.

> **Side by side:** with `-n`, the tests of one file run in several
> processes, split differently each time. A test must not need what
> another one left, nor write anywhere but its own `tmp_path`, and a time
> bound must hold on a busy computer: a limit on how much work the code
> does counts CPU time (`time.thread_time()`, or `time.process_time()`
> in a child), not the clock. One `--cov` run per folder at a time: a
> second one deletes the first one's coverage files, which then fails
> at, say, 36% with every test passing.

> **Memory:** each process of a run, and what it starts, may take 1.5 GB
> (`tests/conftest.py`, `cap_memory`), so a test or fixture that fills
> memory for ever fails with a `MemoryError`, and the computer is safe. In
> a thread, or in code that keeps running through a `MemoryError`, the run
> may report it worse: a warning, or a crashed worker.

> **Trap:** plain `uv run pytest` does NOT enforce the floor -- the
> gate only fires with `--cov` (second command above). A green plain
> run proves tests pass, not that coverage holds. CI runs the gated
> form.

> **Env-independent:** the suite is safe to run from inside an agent
> session or a drive -- a top-level `tests/conftest.py` autouse fixture
> scrubs the env vars a session may carry (`SCRUBBED_ENV_VARS`: Slack
> credentials, the drive and Remote Control unit markers, ...) before
> each test, so you get CI's clean
> result without any manual `env -u ...` dance.
> Every run also starts from the same surroundings, on your computer and
> in CI (`tests/one_computer.py`): the programs on its own list only, an
> empty home folder, UTC, and folders listed in reverse order of name. A
> test that needs another program gets "not found" until it is on that
> list.

## Code review

Every change is reviewed against the
[code review standard](docs/code-review-standard.md) — numbered,
citable sections covering correctness, tests, error paths, atomicity,
docs, security, scope, dependencies, self-critique, commit hygiene,
and review verdicts. Read it before opening a PR; reviewers cite it
by section ("standard §2").

## Project structure

```
src/tigerharness/
    __init__.py              Top-level package
    cli.py                   Unified CLI entry point (init / dismiss / journal / remote-control / drive-timer / ask / vendor / notify / memory export)
    init.py                  Project scaffolding (tigerharness init; --refresh brings a team current)
    dismiss.py               Symmetric teardown (tigerharness dismiss)
    systemd.py               What tigerharness's systemd user units share (paths, quoting, the render stamp)
    units.py                 `tigerharness units`: every timer and service that works in a team's folder
    drive_timer.py           Journal drive timer: systemd units gated by `journal due`
    drive_slots.py           The drive limit every team on a computer shares
    drive_feed.py            The drives' status feed in the Slack log channel
    usage_guard.py           Pauses drives when the AI plan is nearly used up
    hard_limits.py           The PreToolUse guard init copies into each team (standard library only)
    stop_check.py            The PostToolUse stop check init copies into each team (standard library only)
    ask.py                   `tigerharness ask`: one question to a vendor's tool, reading only
    schedule.py              `tigerharness schedule`: tasks that repeat
    whats_new.py             `tigerharness whats-new`: what an update brought that a team can switch on
    work_hours.py            `journal hours`: when unattended work may run
    board_message.py         The board in one Slack message
    report.py                `tigerharness report`: a bug report, ready to post
    local_reports.py         The same between two teams of one computer
    markers.py               Whether this process runs in a drive or a worker
    wait_loop.py             The wait that spends no tokens
    vendor_trial.py          `tigerharness vendor`: the list, and the test that has a
                             vendor's tool try each feature in a throwaway team
    vendor_trial_hook.py     The hook of that test (standard library only)
    vendors/                 AI vendors (ADR 0019): the list of adapters, and which
                             vendor a persona is on (configs/personas.yaml)
        answers.py           What an adapter answers
        billing.py           The shape of a login check's answer; each vendor's check
                             (what would bill an API) is <name>/billing.py
        claude/, codex/      One vendor's own code each; nothing else imports them.
                             Its agent_sdk backend is there too (claude_p.py,
                             codex_exec.py). Claude's has the extras:
                             remote_control.py (phone sessions), worker*.py,
                             board_watch.py (the SessionStart hook init copies
                             into each team; standard library only)
    shims/                   Fill in for a feature a vendor's tool lacks
    layout.py                Where a team's persona files, notebooks and skills are
    team_text.py             What the files of every new team say (text only)
    _moved.py                The small file a moved module leaves at its old path
                             (board_watch.py, worker.py ... beside it are such files)
    memory_export.py         `tigerharness memory export`: 0.6.x tiger-memory stores ->
                             native agent-memory notebooks
    _create_once.py          Write a file only if it is not there yet
    _logging.py              Logging setup (TIGERHARNESS_LOG_LEVEL); tests/test_logging_audit.py enforces its use
    py.typed                 PEP 561 type stub marker
    _bundled_skills/         The SKILL.md set `tigerharness init` installs
                             into a team. Hash-gated by init.py's two
                             manifests; the only skill tree in this repo
    agent_sdk/               Backend-agnostic agent SDK (swappable runtimes)
        types.py             AgentConfig + AgentBackend Protocol (the interface)
        factory.py           get_backend / register_backend / list_backends
        retry.py             run_with_retry (exponential backoff)
        errors.py            Exception hierarchy
        backends/            _base.py, what backends share; the backends
                             themselves are the adapters'
    helpers/                 Several computers on one project, through GitHub
    slack_bridge/            Outbound Slack (the package keeps its name for `python -m` callers)
        notify.py            Outbound DM/file CLI (`tigerharness notify`)
        notify_health.py     Transport-health sidecar for notify
    journal/                 File-based subscription backend (kind=task)
        cli.py               The 14 verbs (`journal --help`): new, list, status, sweep,
                             due, claim, release, stop, resume, answer, step-done,
                             abort, after, parallel
        models.py            status.json schema + state machine (old kind=workflow loads as retired)
        scaffold.py          Task scaffolding + persona roster / alias helpers
        sweep.py             Lazy sweep (archive + idle/busy/crashed/retired classify)
        due.py               `journal due`: the drive timer's read-only gate
        deps.py              `after`: the tasks a task waits for
        board.py             journal/board.json: how many tasks at once
        owner.py             Which process holds a claim, and is it alive (/proc)
        lock.py              The per-task flock every state change holds
        important.py         The important mark
        limit.py             The limit on tasks at once, for drives and workers
        cost.py              What a task cost
        operator_words.py    The Operator's recorded words
        final_check.py       `journal final-check`
        ids.py               Task ids
        paths.py             Journal root resolution (team root / TIGERHARNESS_JOURNAL_DIR)
        worklog.py           Persona-stamped worklog notes
        operating_template.py  OPERATING.md contract shipped into each journal
tests/
    agent_sdk/               Agent SDK tests (incl. test_codex_exec.py)
    slack_bridge/            Notify tests
    journal/                 Journal backend tests
    test_drive_timer*.py     Drive timer tests
    test_remote_control*.py  Remote Control unit tests
    test_hard_limits.py      The hard-limits guard
    test_release_workflow.py The release and CI workflows (pins, the PyPI gate)
    test_board_watch.py      The board watch
    test_vendors.py          Vendor / policy resolution tests
    test_adapters.py         What each adapter answers, and the shims
    test_vendor_trial.py     The vendor test, on a stand-in tool (vendor_tool.py)
    test_example_vendor.py   The example of a new vendor, added as its page says
    test_core_names_no_vendor.py  The core names no vendor and imports no adapter
    test_init.py             Scaffolder tests
    test_skill_hash_guard.py The registry of shipped versions (what refresh updates)
    test_docs_refs_guard.py  Docs cross-reference guard
    test_main_modules.py     __main__.py entrypoint tests
examples/
    tigers/                  Sample team written by `tigerharness init`
                             (regenerate after scaffold or skill changes; see "Examples" below)
    vendor/                  A pretend AI tool and its adapter, to copy
                             (docs/add-a-vendor.md; tests/test_example_vendor.py runs it)
    env.example              Standalone team configs/.env template (the notify bot token + user id)
test-bridge/                 A product of its own (ADR 0020): a virtual machine tests a site in the
                             browser of the Mac it runs on. Nothing here imports tigerharness, nor
                             the other way round. No coverage gate of its own
    pyproject.toml           Its package, `test-bridge`, and its command, `bridge`
    src/test_bridge/         The program for both sides; new/ is what `bridge new` writes
    sample/                  A small site to try it on
    tests/                   Run with the others: a stand-in for each browser (stand_ins/), a real
                             ssh server, and a real Chrome, Playwright and Puppeteer (clients/) if
                             they are there
docs/
    INDEX.md                 Docs home: one-hop router + must-not-miss rules (start here)
    overall.md               Redirect stub to INDEX.md
    vendors.md               AI vendors: the core, the adapters, the shims, the vendor test
    add-a-vendor.md          A new AI vendor, from the example to the pull request
    new-team-setup.md        A new team, step by step, with a check per step
    agent_sdk.md             Agent SDK reference (backends, per-persona vendors)
    ask.md                   `tigerharness ask`: a second vendor's opinion
    drive-timer.md           The journal drive timer (+ the billing guard)
    remote-control.md        The team's Remote Control server
    journal.md               Journal / subscription backend, end to end (+ the worklog)
    journal-instant-resume.md  How a crashed / idle task resumes
    journal-operator-questions.md  Parking a task on an Operator question
    subscription-backend.md  Rails / billing + the status.json schema
    notify.md                Outbound Slack: `tigerharness notify`
    upgrading.md             Moving a team from 0.6.x or 0.7 to the newest release
    release-notes.md         What is new in the newest release (the GitHub Release's text)
    native-personas.md       Agent files, notebooks, and `memory export`
    code-review-standard.md  The review standard
    adr/                     Architecture Decision Records 0001-0020
                             (annotated list in docs/INDEX.md)
```

Skills live in exactly one place: `src/tigerharness/_bundled_skills/`.
That is the set `tigerharness init` installs into a team.

A team's copy of a skill, a hook or `OPERATING.md` is refreshed only when
its hash is registered in `src/tigerharness/_shipped/` (one file per
version: see `src/tigerharness/shipped.py`). You register nothing when you
change one of those files: the landing (`develop.py land`) registers each
version it puts live, and refuses any other change to `_shipped/`, so two
branches that change the same file never conflict over hashes.
`tests/test_skill_hash_guard.py` checks that every version teams hold is
registered; if it names a file to add, the change reached `develop` or
`main` without a landing (a pull request into `main`), and you add that
file in the same pull request. To retire a skill, delete its folder and
name it in `init._RETIRED_SKILLS`.

## Examples

`examples/tigers/` is not hand-edited: it is the literal output of the
scaffolder, so a reader sees exactly what `tigerharness init` writes.
Regenerate it whenever a scaffold template, `.gitignore` template, the
hard-limits guard, the board watch, the stop check or a bundled skill
changes:

```bash
tmp=$(mktemp -d)
for p in chief scout; do
  uv run tigerharness init --team tigers --persona "$p" --yes --no-slack \
    --no-remote-control --no-drive-timer --dir "$tmp"
done
rm -rf examples/tigers && cp -a "$tmp/tigers" examples/tigers
rm examples/tigers/.claude/settings.local.json   # an absolute path into $tmp
git checkout examples/tigers/configs/repos.yaml  # its project: line is this machine's
git add examples/tigers                          # stages deletions under it too
```

The `--no-*` flags matter: without them `init` writes a Slack `.env`
template, and installs a Remote Control unit into your real
`~/.config/systemd/user` and starts it. (`--no-drive-timer` only spells
out the default.) With them `init` calls no `systemctl` at all.
`.claude/settings.local.json` holds the absolute path of the default
persona's notebook, which is why it is gitignored and removed here.
`env.example` next to it is a hand-maintained reference.

A helper on a work order (branch `helper/issue-<n>`) cannot push the
sample's `.claude/` files, `AGENTS.md` or `CLAUDE.md`: it leaves them out
and names them in the pull request as left to do. Whoever lands the branch
writes them first. `tests/test_examples.py` compares the skills and
`AGENTS.md`: it skips on such a branch, with a warning at the end of
pytest's output, and fails everywhere else, the landing's own run included.
Both name each file that differs. No test compares the sample's hooks,
`settings.json`, agent files and `CLAUDE.md`.

## Adding a new module

1. Create `src/tigerharness/<module>/` with `__init__.py`.
2. Add tests in `tests/<module>/`.
3. If it has CLI commands, add a `cli.py` and wire into `src/tigerharness/cli.py`.
4. If it has optional dependencies, add an extra in `pyproject.toml`.
5. Write a module README in `docs/<module>.md` and route it from
   `docs/INDEX.md` (`tests/test_docs_refs_guard.py` fails until you do).
6. Run `uv run pytest -n auto --cov=tigerharness --cov-report=term-missing` and verify coverage.
7. A new **AI vendor** is one entry in `VENDORS`
   (`src/tigerharness/vendors/__init__.py`) and a folder beside it, its
   adapter. [docs/add-a-vendor.md](docs/add-a-vendor.md) goes through it, from
   an example to copy to the pull request.
8. Code that names a vendor goes into its adapter:
   `tests/test_core_names_no_vendor.py` fails for a core file that does, and
   lists the few that may, each with its reason.
9. A new thing that **a team has to switch on** (a command to run, a line to
   write) gets its line in `THINGS` (`src/tigerharness/whats_new.py`) and in the
   table of [docs/upgrading.md](docs/upgrading.md#switch-on-what-is-new), in the
   same change: an update tells each team from that list, once. Otherwise
   nobody hears of it. `tests/test_whats_new.py` holds every line to a command
   and a page that exist.

## Adding a custom persona

Run `tigerharness init` -- it walks you through picking (or creating) a
team and scaffolds the persona inside it. Non-interactive:

```bash
tigerharness init --persona analyst --team tigers --yes --no-remote-control
cd tigers   # journal commands run from the team folder
tigerharness journal new --persona analyst --prd brief.md
```

The team folder structure is documented in
[new-team-setup.md](docs/new-team-setup.md#what-init-creates) and in
`examples/tigers/`. Each persona lives at
`<team>/.claude/agents/<name>.md` (edit this) and keeps its notebook in
`<team>/.claude/agent-memory/<name>/` (see `docs/native-personas.md`).
The generated `<team>/configs/personas.yaml` is the team registry (the
yaml shape is documented in its own preamble comment).

`init` also writes `<team>/configs/repos.yaml` -- the team's
path-indirection map (`team_root: .` plus `project:`, the relative
path to the tigerharness checkout, auto-detected case-insensitively
from directories near the team dir -- the scan walks up to 3 levels,
checking each level's immediate children for a matching
`pyproject.toml`; a miss writes a commented placeholder to fill in). Team prose and config should reference paths
relative to the team root -- sessions launch there -- so the same
checked-in team repo works on any machine. Existing teams adopt
`repos.yaml` automatically the next time `init` adds a persona.

## Code style

- Python 3.11+
- Type hints on all public APIs
- Docstrings on all modules and public functions
- No hardcoded paths -- everything via env vars or config
- Tests use `tmp_path` fixtures for filesystem isolation
- Mock external services (Slack, Anthropic, subprocess) in tests

## Commit conventions

```
<prefix>: <imperative summary, 72 chars max>

<body>
```

Prefix: `feat:`, `fix:`, `test:`, `docs:`, `refactor:`

## Running a single sub-package

```bash
# Journal backend
tigerharness journal --help

# Slack notify
tigerharness notify --help

# Memory export (0.6.x tiger-memory stores -> notebooks)
tigerharness memory export --help
```

## Building

```bash
uv build
# Creates dist/tigerharness-<version>-py3-none-any.whl
```

## Releasing

Releases are published to PyPI by [`.github/workflows/release.yml`](.github/workflows/release.yml),
which fires whenever a `v*` tag is pushed. It uses **PyPI Trusted
Publishing** (OIDC) — no API token in any secret, no manual
`twine upload`. Between a pushed tag and PyPI (GitHub runs `release.yml`
as the tagged commit has it, so a tag on an older or edited commit runs
that copy):

- The job runs in the `pypi` environment: once the Operator has done
  [the approval gate](#the-approval-gate-the-operators-one-time-setup),
  every release waits for their approval in GitHub.
- A step refuses to publish a tag whose commit is not on `main`. It
  catches honest mistakes, on commits that carry it.
- The lock for every commit is the PyPI publisher bound to the `pypi`
  environment (the approval gate, step 2): PyPI then refuses a run
  outside it.
- Every action the workflows run is pinned to a full commit SHA, its
  version in a comment. To move a pin, take the commit from
  `git ls-remote https://github.com/<owner>/<repo>` (for an annotated
  tag, its `^{}` line) and check every `with:` key against that commit's
  `action.yml`.

The team's hard-limits guard refuses `git push --tags`, `--follow-tags`
and `git -c push.followTags=true push`, and counts a tag made earlier on
the same command line: push the one tag by name. It refuses `--mirror`
and `git -c remote.<name>.mirror=true push` too. Those two keys,
`push.followTags` and `remote.<name>.mirror`, are the only git config it
reads, and only as `-c` or `--config-env` on the push's own command line.
Other settings that widen a push (`remote.<name>.push`,
`push.default`), and any setting made elsewhere (a `git config` write, a
config file, a `GIT_CONFIG_*` variable), are out of its reach: keep them
unset where agents work.

### One-time setup (per project)

Trusted Publishing only works after the publisher is registered on the
PyPI side. This is a one-time manual step.

1. Visit https://pypi.org/manage/project/tigerharness/settings/publishing/
   (must be logged in as a PyPI maintainer of the project).
2. Under **"Add a new publisher"** → **GitHub**, fill in *exactly*:
   - **PyPI Project Name:** `tigerharness`
   - **Owner:** `DingyuZhou`  *(GitHub URL slug — no spaces, exact case)*
   - **Repository name:** `TigerHarness`
   - **Workflow name:** `release.yml`
   - **Environment name:** `pypi`
3. Click **Add**.

If you forget this step, the workflow's "Publish to PyPI" step fails
with a 4xx from PyPI. The build step before it still succeeds, so the
wheel is built correctly — re-run the workflow after registering.

### The approval gate: the Operator's one-time setup

Until this is done, a pushed `v*` tag publishes without asking: GitHub
creates the `pypi` environment on the first run, with no rules. And the
on-main check runs only on commits that carry it: a tag on any older
commit, on any branch, publishes with no check at all. Do it in this
order:

1. **GitHub** → the repository → **Settings** → **Environments** →
   **New environment** named `pypi` (or open it, if a release already
   made it).
   - Tick **Required reviewers** and add yourself.
   - Leave **Prevent self-review** off: this machine pushes with your
     key, so GitHub counts you as the one who started every run, and with
     it on nobody could approve.
   - So never give an agent's machine a GitHub token that can approve
     deployments: with self-review allowed, a session holding one could
     approve its own release through GitHub's API.
   - Under **Deployment branches and tags**, choose **Selected branches
     and tags** and add a tag rule, `v*`.
   - Save.
2. **PyPI**, with the first release whose tagged commit carries the
   on-main check and `environment: pypi` (anything on `main` after this
   change): as soon as `main` has it, before you push that tag. Earlier,
   a release from `main` would be refused; later, the gap above stays
   open. In the publishing settings above, add the GitHub publisher
   again (owner, repository and workflow as above) with **Environment
   name** `pypi`, then remove the old one with no environment. While the
   old one stays, a run outside the environment is still accepted.
3. Check: the next release run shows "Waiting for review" in **Actions**
   until you approve it there (web or the GitHub app).

### Per-release recipe

```bash
# 1. Bump the version in pyproject.toml (the only place it lives:
#    tigerharness.__version__ reads the installed metadata, and uv.lock
#    is not tracked).
$EDITOR pyproject.toml          # e.g. 0.9.0 -> 0.9.1

# 2. Commit the bump on a branch, open + merge a PR, then on main:
git checkout main && git pull --ff-only

# 3. Tag the merge commit (it must be on main). The tag name must match `v*`.
git tag -a v0.9.1 -m "v0.9.1 -- short summary"
git push origin v0.9.1          # this one tag, never --tags

# 4. Approve the run (the Operator): Actions -> the run -> Review
#    deployments -> pypi -> Approve. Then watch it:
# https://github.com/DingyuZhou/TigerHarness/actions/workflows/release.yml

# 5. Once green, confirm on PyPI:
curl -fsS https://pypi.org/pypi/tigerharness/0.9.1/json >/dev/null && echo OK

# 6. Publish the release notes: on GitHub, Releases -> Draft a new release ->
#    choose the tag, and paste them in.
```

Release notes go in the GitHub Release for the tag (pyproject's
`Changelog` URL points there); there is no CHANGELOG file. Their text is
[docs/release-notes.md](docs/release-notes.md), written anew for each release,
with full links and one line per paragraph, since GitHub shows every line end.
Ready to paste:

```bash
sed '1,/^# /d' docs/release-notes.md
```

A release that needs team-side steps also gets them in
[docs/upgrading.md](docs/upgrading.md). The README and the docs name an install
from PyPI (`'tigerharness[all]>=0.9'`): when `main` tells a newcomer to use
something that release lacks, release first, and raise the number.

The workflow takes ~1-2 minutes. After it lands, downstream consumers
can bump with `uv lock --upgrade-package tigerharness` (or
`uv add -U tigerharness` if they want the version constraint widened).

### Versioning policy

SemVer, in its 0.x form: tigerharness has not reached 1.0, so the minor
number is the one that breaks. A downstream pin of `~=0.9.0` allows only
`0.9.x`, which is the safe pin; `~=0.9` would also take a breaking 0.10.

- **Patch** (`0.9.x`): bug fixes, doc improvements, and new commands,
  flags or sub-packages that change nothing existing.
- **Minor** (`0.x.0`): breaking changes to the CLI surface, the
  generated team layout, `status.json`, or the roster schema. A minor
  release that needs team-side steps gets a migration doc.
- **1.0.0** waits until the CLI surface has run live long enough that
  the Operator is ready to promise it; from then on the usual rules
  apply (major breaks, minor adds, patch fixes).

### Re-running a failed release

The workflow triggers on tag push, so the cleanest re-trigger is via
the GitHub UI: open the failed run and click **"Re-run failed jobs"**
(once the approval gate is set up, it waits for approval again).
Avoid deleting + re-pushing the tag — anyone who fetched the original
will see history churn.
