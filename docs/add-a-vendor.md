# Add an AI vendor

You have an AI tool that TigerHarness does not know, and you want a team to
run on it. This page takes you from nothing to a pull request. You write one
folder, its **adapter**, and one line in a list. You change nothing else.

[vendors.md](vendors.md) has the picture and what each word means. This page
uses a pretend tool, Acme, whose whole adapter is in
[examples/vendor/](../examples/vendor/): copy it, then make it yours.

## 1. Can the tool do it?

Compare it with the two lists in [vendors.md](vendors.md#required). Find the
answers in the tool's docs, then **try each one by hand**, since docs are
often behind the program:

| Look for | You need it for |
|---|---|
| The command that does one job and ends (`acme run "..."`), its output for a program (JSON), its exit codes | `trial`, `command`, `ended` |
| A hook: a command of yours that the tool runs **before** each tool call, and that can say no. What it gets on its input, how it says no, and what the tool does when it says nothing, crashes, or takes too long | `guard` |
| The tool's full list of tools, and the names of their inputs. Write a hook that only saves what it gets, and have the tool use each of them once | `guard` |
| Whether its sub-agents' calls reach the hook too, and what marks them | `guard` |
| How to see which login is in use, and what makes it bill an API key | `billing` |
| The name of its process, and a session id in its shells' environment | `session` |
| Its own sandbox. If commands run in one with processes of its own, the journal cannot see who holds a task: that sandbox has to be off for a job | `trial`, `command` |

No hook that can say no? Then it cannot run a team. It can still give second
opinions: such an adapter needs only `find`, `billing` and `ask`.

## 2. May it?

A team works when nobody is watching, on a login meant for a person. Read the
vendor's own terms before you write code. Look for these words: *automated*,
*scripted*, *non-interactive*, *programmatic*, *unattended*; what a
subscription covers and what needs an API key; how many jobs one login may
run at once.

Write what you found at the top of your adapter's `__init__.py`: the address
of the page, the day you read it, and one sentence on what it says. If it is
not clear, write that, and ask the vendor. Terms that forbid it end the matter
for unattended work, whatever the tool can do.

## 3. Copy the example

```bash
git clone https://github.com/DingyuZhou/TigerHarness.git && cd TigerHarness
uv sync --extra all
git checkout -b add-acme
```

Put your tool's name in place of `acme`, here and in the files. It is one
lower-case word, and a Python name (`my_tool`, not `my-tool`).

```bash
cp -r examples/vendor/adapter src/tigerharness/vendors/acme
cp examples/vendor/test_vendor_acme.py tests/test_vendor_acme.py
```

Then the one line, at the end of `VENDORS` in
`src/tigerharness/vendors/__init__.py`:

```python
    "acme": Vendor("acme", backend="acme", cli="acme"),
```

The first word is what people write in a team's roster. Then come your folder;
the name of the backend that `tigerharness ask` would start (nothing reads it
until you write `ask`); and the program. `aliases=("acme-cli",)` adds other
spellings.

See the example work before you change it. Acme is a script, so this costs
nothing:

```bash
PATH="$PWD/examples/vendor:$PATH" uv run tigerharness vendor test acme --yes
```

It ends with `Passed`.

## 4. Fill in the answers, one at a time

In your folder's `__init__.py`, `ADAPTER` lists every answer, each with what
it is for. The files beside it hold Acme's. The exact shapes, with every
argument, are in `src/tigerharness/vendors/answers.py`.

Start with the three answers that the test itself needs, `find`, `billing` and
`trial`, and delete the other lines from `ADAPTER` for now (keep the files).
Then go round:

1. `uv run tigerharness vendor test acme --keep`. It builds a throwaway team,
   gives your tool two short jobs, looks at what happened, and prints one line
   for each feature. This uses a little of your plan.
2. Take the first line that says **do not run alone**, write the answer it
   needs, and put its line back.
3. When you cannot tell why, look in the folder that `--keep` left:
   `work.out` and `guard.out` hold what the tool said, `work.jsonl` and
   `guard.jsonl` each call its hook saw.

| The line | The answer | The example's file |
|---|---|---|
| (the test does not start) | `find`, `billing`, `trial` | `__init__.py`, `login.py`, `trial.py` |
| runs commands and edits files | `trial`: the flags that let it work without asking | `trial.py` |
| reads the team's rules and a persona's file | `trial`: the tool has to read `AGENTS.md` in the folder it is started in, by itself or since you tell it to | `trial.py` |
| calls the guard before every command and file edit | `guard`, and the hook in `trial` | `guard.py` |
| a second hook that says yes changes nothing | your tool's: one "no" has to be enough | |
| a guard that crashes stops the call | your tool's: look for a setting that makes a broken hook stop the call | `trial.py` |
| runs a job by itself, and says how it ended | `ended` | `job.py` |
| lets the journal see whether its job still runs | `session` | `session.py` |
| its own checks before a job pass | `ready` | `job.py` |
| the adapter is complete | what it names: `command`, `ready` | `job.py` |
| | `setup` | `setup.py` |
| plan limits, a live view, the cost | `limits`, `events`, `cost`: leave out what the tool does not have | `job.py` |

An answer you leave out is `None`: "not there". For an optional one, the team
goes without, and the test says what that means. Nothing stands in for a
required one: the tool then runs no unattended work.

A line that stays at **do not run alone** because of the tool, not your code,
is a finding, not a failure. Say it in your pull request. An adapter that
cannot run a team yet is still welcome, and `tigerharness vendor list` says
what it lacks.

## 5. The guard

`guard` is safety code: it is all that stands between a misled job and a
forced push. There is one guard, with one set of rules, for every vendor. You
write a **translator**, and it never decides:

- `calls` turns your tool's hook call into the guard's words: `Bash` with a
  `command`; `Write` with a `file_path`; `Read` with a `file_path`; `cwd`;
  and `agent_id` for a sub-agent's call. It returns a list, one call for each
  thing your tool would do.
- `answer` turns what the guard said into what your tool reads as a no, or as
  "go on".

The rules for both:

- **What you cannot read is a no.** A tool that is not in your list, a missing
  field, a patch that you cannot take apart completely: raise.
- **An edit that touches several files** is one `Write` for each file; a move
  is two, one for each end. One no stops it all.
- **An "ask" is a no** where your tool has no way to ask the person.
- **Any error is a no, and so is a slow answer.** Many tools run the call when
  the hook crashes or takes too long, so the hook catches everything itself,
  and gives up before the tool gives up on it (`judged` in the example).
- **Tools that reach outside** (a web search on the vendor's servers, apps
  connected to an account, input typed into a running shell) often do not
  reach the hook at all. Turn them off on the command line.

## 6. The tests

`tests/test_vendor_acme.py` is the example's: make it yours. The tests never
start the real tool and need no login. Test the guard most: a forbidden
command, a forbidden edit, an ask, an unknown tool, a call that makes no
sense, a slow answer. Use hook calls that your tool really made: `--keep`
leaves them in `*.jsonl`. Take out what is yours: names, paths, ids.

```bash
uv run pytest -n auto --cov=tigerharness --cov-report=term-missing
```

The project's floor is 100%: a line without a test fails it. Two tests watch
over the borders: only your folder may name your vendor, and no adapter may
use another's code (`tests/test_core_names_no_vendor.py`).

## 7. The pull request

Put these in it:

- the output of `tigerharness vendor test`, with the tool's version;
- what the vendor's terms say on unattended use, with the address and the day;
- each line that is not `works`, and whose it is: the tool's, or yet to do;
- what the tool does when its hook crashes, hangs or says nothing.

The reviewer looks at, in this order:

1. **The guard.** They try to get past it: tools you did not list, odd paths,
   sub-agents, a hook that dies. It is reviewed as a security change, whoever
   wrote it.
2. **Who pays.** "Cannot tell" has to be a no, and no message may show a key.
3. **What it starts, and with which environment.** Nothing may run before the
   guard, or switch it off.
4. **The borders:** one folder, one line, your tests. A change to the core is
   a pull request of its own, unless the shape of an answer does not fit your
   tool: then say what is missing.

What we will not take:

- **An adapter loaded from somewhere else**: another package, a team's folder,
  a setting. It builds the command of a job that nobody watches, so loading
  one is running a stranger's code. Adapters live here, reviewed
  ([ADR 0019](adr/0019-any-ai-vendor-plugs-in.md), section 4).
- **Unattended work on a pay-per-use key** without the user's own word. The
  `billing` of an adapter that cannot tell says no.
- **A guard of its own.** A rule that is missing goes into the one guard, for
  every vendor.
- **A `works` that the vendor test did not see.**
