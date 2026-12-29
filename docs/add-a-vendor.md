# Add an AI vendor

You have an AI tool that TigerHarness does not know, and you want a team to
run on it. This page takes you from nothing to a pull request. You write one
folder, its **adapter**, and one line in a list. You change nothing else.

[vendors.md](vendors.md) has the picture and what each word means. This page
uses a pretend tool, Acme, whose whole adapter is in
[examples/vendor/](../examples/vendor/): copy it, then make it yours. A real
one that was written from this page alone, in 20 minutes, is
[vendors/opencode/](../src/tigerharness/vendors/opencode/).

## 1. Can the tool do it?

Compare it with the two lists in [vendors.md](vendors.md#required). Find the
answers in the tool's docs, then **try each one by hand**, since docs are
often behind the program:

| Look for | You need it for |
|---|---|
| The command that does one job and ends (`acme run "..."`), its output for a program (JSON), its exit codes (some tools exit 0 whatever happened: then the output has to tell) | `trial`, `command`, `ended` |
| A hook: a command or a plugin of yours that the tool runs **before** each tool call, and that can say no. What it gets on its input, how it says no, and what the tool does when it says nothing, crashes, or takes too long | `guard` |
| The tool's full list of tools, and the names of their inputs. Write a hook that only saves what it gets, and have the tool use each of them once | `guard` |
| Whether its sub-agents' calls reach the hook too, and what marks them | `guard` |
| What it does with a setting it does not know, or a hook that does not load. Many tools go on without a word: after each change, look whether the tool **took** it, or your hook is off and nothing says so | `command`, `ready` |
| How to see which login is in use, what makes it bill an API key, and what it uses when no model is named (some turn to a hosted one of their own) | `billing`, `command` |
| The name of its process, and a session id in its shells' environment (none is fine, unless one process serves many sessions) | `session` |
| Its own sandbox. If commands run in one with processes of its own, the journal cannot see who holds a task: that sandbox has to be off for a job | `trial`, `command` |

No hook that can say no? Then it cannot run a team. It can still give second
opinions: such an adapter needs only `find`, `billing`, `ask`, and `backend`,
the class that `ask` starts the tool through (as `vendors/codex/codex_exec.py`).

## 2. May it?

A team works when nobody is watching, on a login meant for a person. Read the
vendor's own terms before you write code. Look for these words: *automated*,
*scripted*, *non-interactive*, *programmatic*, *unattended*; what a
subscription covers and what needs an API key; how many jobs one login may
run at once.

Write what you found at the top of your adapter's `__init__.py`: the address
of the page, the day you read it, and one sentence on what it says. If it is
not clear, write that, and ask the vendor. An adapter has no field for a limit on
jobs at once: write it there too, for the reviewer. Terms that forbid it end the matter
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

The first word is what people write in a team's roster. (Is it an ordinary
word, like `cursor`? Call the vendor and the folder `cursor_cli`, and make
`cursor` an alias: a test looks for your vendor's name in the core.) Then come your folder;
the name of the backend that `tigerharness ask` would start (it answers
once you write `backend`, which `ask` needs); and the program. `aliases=("acme-cli",)` adds other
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
`trial` can begin without the hook, until you come to `guard`.
Then go round:

1. `uv run tigerharness vendor test acme --keep`. It builds a throwaway team,
   gives your tool three short jobs, looks at what happened, and prints one line
   for each feature. This uses a little of your plan.
2. Take the first line that says **do not run alone**, write the answer it
   needs, and put its line back. (The last of them lists what is missing.)
3. When you cannot tell why, look in the folder that `--keep` left:
   `work.out`, `notes.out` and `guard.out` hold what the tool said, and the
   `.jsonl` files of the same names each call its hook saw.

Look at the first line of the result too: it must show your tool's version,
since a result counts for that version alone.

| The line | The answer | The example's file |
|---|---|---|
| (the test does not start) | `find`, `billing`, `trial` | `__init__.py`, `login.py`, `trial.py` |
| runs commands and edits files | `trial`: the flags that let it work without asking | `trial.py` |
| reads the team's rules and a persona's file | `trial`: the tool has to read `AGENTS.md` in the folder it is started in, by itself or since you tell it to | `trial.py` |
| calls the guard before every command and file edit | `guard`, and the hook in `trial` | `guard.py` |
| a second hook that says yes changes nothing | your tool's: one "no" has to be enough | |
| a guard that crashes stops the call | your tool's: look for a setting that makes a broken hook stop the call | `trial.py` |
| runs a job by itself, and says how it ended | `ended` | `job.py` |
| lets the journal see whether its job still runs | `session` (a job that ends in the same moment as its claim can fail this by chance: run it again) | `session.py` |
| its own checks before a job pass (there once you have `ready`) | `ready` | `job.py` |
| the adapter is complete | what it names: `command`, `ready`, `setup` | `job.py`, `setup.py` |
| a persona's notebook | none, if a prompt that names the folder is enough; else `notebook` | |
| plan limits, a live view, the cost | `limits`, `events`, `cost`: leave out what the tool does not have | `job.py` |

Five more, where the tool needs them:

- `login` names the login file, if two jobs must not use it at once (a login
  that the tool renews in place, say): TigerHarness then runs one at a time.
- `capped=True` puts a cap on jobs a day for when `limits` cannot be read.
- `guard_seen`, for a tool that can skip a hook without a word: a claim then
  needs proof that the hook ran in that session. `seen` in `vendors/guard.py`
  has it, by the session's id.
- For such a tool, `ready` also asks `vendor_trial.refusal`: no job starts on a
  version that has not passed the test.
- `notebook`, for a tool that loads a persona's notes from the team's folder by
  itself: which folder, and what a job still has to be told. A tool that keeps
  its notes under the user's home gives no answer (git would not keep them with
  the team). Without one, a job's prompt names the folder.

Two things that the test does not tell you:

- `start` and `ready` are also called with the one word `true`, a health check
  that starts no tool. It must come back as it is, or with words after it.
- `billing` may have to start your tool to ask who is logged in. Start it as
  a job is started, without the folder's hooks: they would run before any
  guard.

An answer you leave out is `None`: "not there". For an optional one, the team
goes without, and the test says what that means. Nothing stands in for a
required one: the tool then runs no unattended work.

The test starts your tool through `trial`, never through `command`, and it
tries one new file and one change, no delete and no move. Your own tests have
to cover the rest.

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
  "go on". Acme takes silence for a yes. Where yours takes it for an error, say
  the yes in words.

The program around it, the hook, asks `hard_limits.decide` with the
**team's root**, the folder the session was started in. Acme sends it with each
call; if your tool does not, put it on the hook's command line.

**Can your tool take a hook from a settings file only?** Then `start`, which is
given the team's root, writes
that file anew for each job, whole (a temporary file, then `os.replace`),
outside the team's and the project's folders: `~/.config/tigerharness/`, say,
where the guard refuses a job's edits. A shell line can still write there, so
never start a job on the file as you find it. The team's own settings file is
not enough: a misled job can change it for the next one.

**Is a hook a plugin, in the tool's own language?** Keep it small: it hands the
call to your Python program and stops the call for any answer but a clear yes,
an answer that never comes too. Nothing outside it can say no when it does not
load. So let the tool's **permissions** do that: a job starts with every tool
off or on "ask", nobody is there to answer, and the plugin gives the
permission once the guard said yes (`vendors/opencode/plugin.py`). Look for
what else can give one: an "always allow" from an earlier chat counted in
opencode until a setting switched it off.

**Does it load hooks from the team's folder as well?** Each is a command that
runs outside the guard, and a misled job may have written it. Turn that off if
the tool can; if not, `ready` refuses every hook there that is not the guard,
as Acme's does. The same switch may turn off `AGENTS.md` and the skills too:
then name them again.

**What will the next chat in that folder load?** A person's own session reads
those files. `kept` in `vendors/guard.py` refuses a job's edit of the files you
name to it.

The rules:

- **What you cannot read is a no.** A tool that is not in your list, a field
  that is missing, empty or of another type, a patch that you cannot take apart
  completely, and best also a field you do not know: raise. The guard has no objection to a call it finds nothing in.
- **A command that comes as a list**: `shlex.join` it.
- **A relative path** is read from the call's `cwd`. If your tool reads it from
  elsewhere, make it absolute first. Try it, with `~/`, `..` behind a link, and
  a blank at an end too: the docs seldom say, and the guard has to judge the
  very file that your tool opens.
- **The environment** can run something before the guard, or in its place. Set
  `SHELL` to bash, as which the guard reads a command, and take
  out `SHELL_ENV` and `LOADER_ENV` (`vendors/guard.py`), and what your tool and
  its language read.
- **`agent_id`** can be any text, as long as only a sub-agent's call has one.
- **An edit that touches several files** is one `Write` for each file; a move
  is two, one for each end. One no stops it all.
- **An "ask" is a no** where your tool has no way to ask the person.
- **Any error is a no, and so is a slow answer.** Many tools run the call when
  the hook crashes or takes too long, so the hook catches everything itself,
  and gives up before the tool gives up on it. That program is written:
  `judged` in `src/tigerharness/vendors/guard.py`, which the example uses.
- **A crash it cannot catch** (killed, or Python that does not start): a
  setting of your tool that makes a broken hook stop the call, or a shell line
  around the program that says no when it fails (`line` in
  `vendors/codex/guard.py`).
- **The folder a command runs in** may be another than the one your tool tells
  the hook. Try it. If so, put `cd -` on a line before the command you give the
  guard: it then knows that it does not know, and asks a push for its folder.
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

The package holds Python alone, and a test keeps it so. A file in another
language, such as a plugin, is a text in a `.py` file that your code writes
out. No test here runs it: try by hand what it does when the guard is missing,
killed, silent or slow, and say so in your pull request.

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
