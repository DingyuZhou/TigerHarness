"""PreToolUse guard for a team's hard limits (ADR 0014).

Rules that used to live only in persona prompts ("the Operator pushes
main", "add files explicitly", "write only inside the two zones") are
enforced here, so they hold for every session in the team root: phone
sessions over Remote Control, the drive timer's ``claude -p``, and hand
sessions alike. Claude Code runs this as a ``PreToolUse`` command hook
and applies its decision even in bypass-permissions mode.

``tigerharness init`` copies this file into
``<team>/.claude/hooks/hard-limits.py`` and registers it in
``.claude/settings.json``; it runs with the system ``python3``. So it is
**standard library only**, and it fails *open*: an unexpected input or
an internal error lets the tool call through rather than bricking the
session. :func:`main` always exits 0.

Decisions:

- ``deny`` for git and shell actions the Operator never delegates:
  force-pushes; pushes to ``main``/``master`` (named, as ``heads/main``
  or ``refs/heads/main``, through ``HEAD``/``@``, or a bare ``git push``
  while that branch is checked out), and a push whose branch the shell
  works out (a ``$``, a backtick in quotes, a wildcard or a brace where a
  refspec names it: ``"$branch"`` may be main; ``$(git branch
  --show-current)`` and its kin read as the branch checked out in the
  folder of each shell that may expand it); ``git push
  --all``/``--branches``/``--mirror`` (or ``git -c
  remote.<name>.mirror=true push``), and a push whose own ``-c`` widens
  what it sends (``remote.<name>.push``, ``branch.<name>.merge``, a
  ``push.default`` other than ``simple``, ``current`` or ``nothing``);
  blanket tag pushes (``--tags``, ``--follow-tags`` or
  ``git -c push.followTags=true``, a ``*`` refspec, more than one tag in
  one push, a tag made earlier on the same line counted: a pushed tag
  can start a release, so a tag is pushed alone, by name); remote deletes
  (``--delete``, ``--prune``, ``:branch``); a push that takes its branch
  from ``HEAD`` after the same command line switched branches; a blanket
  ``git add`` (``-A``, ``.``, ``:/``, ``*``, ...) and ``git commit -a``;
  ``--no-verify``; ``git commit --amend``; ``sudo`` and its kin. A dry
  run (``-n``) is judged as the push it rehearses; ``git push -h`` (or
  ``--help``) prints git's usage and is no push.
- ``deny`` for Claude Code's own command started for work in
  Anthropic's cloud: its cloud review (``claude ultrareview``, or a
  prompt with a line that starts with ``/ultrareview``, or with
  ``/code-review`` or its other name ``/review`` and has ``ultra`` after
  it) and its cloud sessions
  (``--cloud``, its older name ``--remote``, ``--environment``, its older
  name ``--pool``, ``--teleport``). Its command is ``claude`` by any path,
  the Nix package's ``.claude-wrapped``, or one of its versions as Claude
  Code installs them (``.../claude/versions/2.1.346``, ``./2.1.346``). A
  word after ``--`` and ``--help`` count too: how Claude Code reads them
  there was not measured, and the refusal costs only that call. That work runs
  outside this computer's checks on the Operator's account, bills it,
  and with ``--post`` writes on GitHub as them; Claude Code's own rule is
  that a person starts it. Measured on Claude Code 2.1.346 with a fake
  API on loopback: a drive's ``claude ultrareview <PR> --post
  --trust-workspace`` sent the request that starts the cloud session,
  while the Skill tool's ``code-review ultra`` runs a local review and
  ignores ``--post``, and ``/code-review ultra`` as a ``claude -p``
  prompt stopped at the billing confirmation it cannot show.
- ``deny`` for a push that goes where the team does not push: one run
  outside the team's own repositories (the team root and the paths in
  ``configs/repos.yaml``, their worktrees included: the same git common
  folder), one to a destination that is not a remote the repository
  already has an address for (a URL, a path, a name it lacks), and one
  whose own command line changes where it goes or how it connects
  (``-c remote.<name>.url=``, ``pushurl``, ``proxy``,
  ``url.<base>.insteadOf``/``pushInsteadOf``, ``remote.pushDefault``,
  ``branch.<name>.remote``/``pushRemote``, ``include.path``,
  ``core.sshCommand``/``gitProxy``, ``http.proxy``/``ssl*``/``curlopt*``;
  ``--git-dir``, ``--exec-path``; ``GIT_DIR``, ``GIT_CONFIG*``,
  ``GIT_SSH*``, ``GIT_SSL_*``, ``GIT_PROXY_COMMAND``, ``GIT_EXEC_PATH``,
  the proxy variables, the CA files (``SSL_CERT_*``, ``CURL_CA_BUNDLE``),
  ``PATH``, ``LD_PRELOAD``, ``HOME`` or ``XDG_CONFIG_HOME`` set for it,
  for the ``bash -c`` around it, or anywhere earlier on the line: one set
  there may be exported already (``HOME``, ``PATH``) or by ``set -a``;
  a ``NAME=value`` among its words counts too, as keyword mode, ``set
  -k``, would take it, and so does a name set another way: ``read HOME``,
  ``for HOME in``, ``printf -v``, a nameref, ``${NAME:=...}``, ``exec
  {HOME}>file``, a function on the line given the name, arithmetic
  (``let``, ``$[...]``, ``${x:HOME=1}``, a subscript, ``[[ 1 -eq
  HOME=1 ]]``, an integer variable's value)). A "backup" to a
  stranger's server is the mistake a misled agent makes. A push is judged
  in every folder the line may have moved the shell to by then (``cd``,
  ``pushd``, ``env -C``, ``git -C``; a ``cd`` that may not run, or not in
  this shell, keeps the old folder too); where the guard cannot follow
  the folder (``cd -``, ``popd``, a ``$`` in a path, CDPATH, a ``cd`` in a
  loop or function, ``eval``, ``source``, ``trap``, ``alias``, a command
  name the shell works out), a push needs ``git -C <absolute path>``. A
  line nested too deep to read is refused, and so is one that leaves a
  quote open while it may hold git or ``sudo`` (bash still runs the lines
  before it).
- ``deny`` for the lead's GitHub token (ADR 0015, rule 4), which only
  ``tigerharness helpers`` reads: a Bash or Monitor command line with
  ``lead-gh`` in it, in any case, also with blanks or line ends, quotes
  (``$'...'`` too), backslashes or backticks between its letters, and a
  Read, Grep, Glob or file edit whose
  path (``file_path``, ``notebook_path``, ``path``) is
  ``~/.config/tigerharness/lead-gh`` or inside it, in any case and
  Unicode form, in every reading a tool may make of it: as written and
  trimmed, ``~user`` as a name and as that user's home, ``..`` taken out
  before links are followed (as the tools do) and after (as the file
  system does), and as a Mac opens it (``/System/Volumes/Data``,
  ``/.nofollow`` or ``/.resolve/1`` in front; a path in ``/.vol`` counts);
  for Grep, which reads
  what it finds, a folder that holds it too (with no path, the folder it
  runs in). It keeps a session from reading the token by accident or by
  its name; a command on a folder above it (``grep -r``, ``cp -r`` or
  ``tar`` of ``~/.config``), or one that builds the name (a ``$``, a
  wildcard, braces, a backtick command, a script), gets past it.
- ``deny`` for a file edit (Edit/Write/MultiEdit/NotebookEdit) into
  ``~/.config/tigerharness/workers/``, where ``tigerharness worker
  prepare`` keeps a worker server's settings file and the copy it compares
  that file with (the team's ``knowledge/workers-plan.md``, 3.3): the
  server reads the file at its start, and an edit stops new workers from
  opening. A speed bump: a shell line that writes it is not judged (the
  check writes the file back).
- In a session that runs by itself, a drive or a worker (either marker,
  :data:`MARKERS`; plan 3.2 and 3.3): ``deny`` where the guard would
  ``ask`` (nobody is there to approve, and in a worker an ask is a tap on
  the Operator's phone that holds the task); ``deny`` for a file edit
  into a folder named ``.worker``, the folder a worker server serves,
  whose files load into every later worker: judged with the links of its
  folders followed and its last name as written (so replacing ``prepare``'s
  link to the team's notebooks is refused, and a write through it is
  not), and with every link followed (a link elsewhere that points
  there); and ``deny`` for a file edit of a regular file with more than
  one name (a hard link: a write through one changes the other). In a
  worker (its marker set), a helper's (``agent_id`` in the call) shell
  command in the background (``run_in_background`` other than false, or
  Monitor) is denied too: it would go on after its task was released. A
  marker only ever adds refusals.
- ``ask`` for what would make a stranger's address a remote:
  ``git remote add``/``set-url``, a ``git config`` write of one of the
  settings above, and a file edit inside a ``.git`` folder.
- ``ask`` for a file edit (Edit/Write/MultiEdit/NotebookEdit) outside
  the write zones: the team root, every path in ``configs/repos.yaml``,
  Claude Code's memory and plans under ``~/.claude/``, and temp
  directories. A path that holds a NUL or a character with no UTF-8 form
  (a lone surrogate), or whose links cannot be followed (a loop, more
  than 40 links or 1,024 names, a name the system cannot look at, such
  as one past 4,096 bytes once resolved), is in no zone and counts as in
  a ``.git`` folder. What
  of ``repos.yaml`` cannot be read adds no zone and no team repository:
  the whole file when it is not a regular file (a FIFO, a device), is
  over 64 KiB or holds over 64 entries, a line that is not UTF-8, a value
  like that path; so does a zone whose links cannot be followed, and one
  that holds the home directory (the home folder as ``HOME`` names it or
  as the passwd entry does): a team root like that, wherever it came from,
  adds no zone, and its ``repos.yaml`` none either, nor any team
  repository for a push. The Operator may approve such a write for one
  session; with nobody there to ask (a headless drive), ``ask`` means no
  (measured on Claude Code 2.1.346 for a Bash call in ``claude -p`` with
  bypassPermissions).

**The team root.** ``--team-dir <absolute path>`` on the hook's command
line, as a worker's settings give it (a worker sits in ``<team>/.worker``,
which is its ``CLAUDE_PROJECT_DIR``); without it ``CLAUDE_PROJECT_DIR``,
else the team folder this file sits in, marker or not. Given, no variable
moves it; given without an absolute path after it, there is no team root.

A Bash command line is read the way the shell reads it: quotes,
comments, line continuations (a backslash and a newline; one between a
``$`` and what it opens too, while one that splits ``<<``, ``((``,
``<(`` or ``>(`` leaves the line open), heredoc bodies (data, except the
substitutions bash runs in one whose delimiter has no quoting),
redirects, ``&&``/``||``/``;``/pipes, keywords (also one with no ``;``
before it: ``for ((...)) do``, ``[[ $x ]] then``) and ``( )`` subshells,
``$(...)`` substitutions (ended where bash ends them: a ``case``
pattern's ``)`` does not) and the ones bash runs inside ``${...}``,
``$[...]`` and ``$((...))``, process substitutions (``<(...)``,
``>(...)``; in an unquoted ``${...}`` too), a ``((`` that is two
subshells rather than arithmetic, wrappers such as ``env``
(with GNU env's options, and ``-S`` strings split by env's own rules),
``timeout``, ``xargs``, ``setsid``, ``flock``, ``taskset`` and ``chrt``,
``bash -c '...'`` strings, and the script a shell with no ``-c`` reads
from a heredoc or here-string fed to it (``bash <<'EOF'``, ``bash -s``);
a shell in noexec mode (``bash -n``, not interactive) runs nothing.
Shell commands that write files are not path-checked: a command line
cannot be judged reliably. That limit stays a written rule.

Where the shell works out a command's name (a ``$``, a backtick or a
glob in it, or a brace group anywhere in it: ``$g push``, ``gi? push``,
a backtick's output), the guard reads it so. A variable alone that the
line gives only plain values, 16 at most, is read as each value's words
(split at spaces, tabs and newlines, as bash splits them), with the
command's input; the line is read twice or more, so a value given
anywhere on it counts (a loop's next pass, a function called later),
``+=`` joined to the value before, lowered and uppered after ``declare
-l``/``-u``. Any
other name is read as ``git`` and as nothing (the next word is the
command): a substitution, a name a command sets or empties (``read g``,
``printf -v g``, ``mapfile``, ``${g:=...}``, ``unset g``, ``local g``, a
nameref, an array, a function given it; ``REPLY``, ``MAPFILE`` and
``OPTARG`` by the command that fills them), one set off the line, and every
variable on a line that may set ``IFS`` (one that names it, its quotes
and backslashes taken out (``I''FS``, ``I$""FS``), holds a ``$'...'``,
or spells it with an expansion: in a name a setter is given, in a value
(a nameref's target, ``declare -n r=I${x}FS``), or before the ``=`` of a
command word, which ``eval`` and ``trap`` run as an assignment once they
expand it: ``eval I$()FS=,``). It is refused when its text, or a value
the line gives its variable, names git, ``sudo``, a shell or a command
that runs or sets others (on a line that may set ``IFS``, anywhere
inside the value, or inside a word holding a substitution, ``am`` apart:
``IFS=x; g=gitxpush; $g``, ``$(echo gitxpush)``; a default's word counts
as any other: ``${S:-sudo}``), or when its literal pieces, or a
blank-separated piece of that text or value, may spell one
(``su${x}do``, ``x=; G=su${x}do; $G``, ``$(echo g${e}it push)``,
``su?o``, ``{su,}do``, ``{/usr/bin/sud,ech}o``, ``su[[:alpha:]]o``: each
expansion read as a
wildcard, a brace group to its own ``}``: one before the group's first
``,`` or ``..`` is text, and so is a quoted or escaped ``{``, ``}`` or
``,`` (``{s,-p'}'}udo`` is ``sudo -p}udo``); and since bash opens brace
groups before it reads globs, a bracket that holds a ``{``, and a group
that leaves a bracket open or nests a group beside a ``[``, as one
wildcard to where the two end); one with no word after it from a
variable the line sets in a way the guard does not read (``read``,
``printf -v``, ``mapfile`` and the like, an array with a word that names
or may spell git or ``sudo``, or with more than 16 words, or a value that
reads such a variable; not one the line only empties: ``local ok;
ok=true; $ok``) is refused on a line that names or
spells git or ``sudo`` (``read G <<< 'git push ...'; $G``; after a name
that may be empty too: ``$DRY $c``), and so is an alias of such
a variable; and a variable
given more than 16 values may hold anything: read as a command's name or
in an alias, as a git word before the subcommand (``for d in <17
folders>; do git -C "$d" status; done`` too), or anywhere on a line that
feeds a shell commands the guard cannot see, it is refused. What a value
that ends in a known wrapper runs is worked out in turn (``T="timeout 5";
$T $G``, ``$T "$@"``), and a whole array is also read as the words the
line gives it (``cmd=(git push origin); "${cmd[@]}" main``). A function
defined on the line is read as ``git`` with its arguments, ``eval`` and
``trap`` strings as command lines (every word ``trap`` is given, its
options too), and an ``alias`` naming such a
command is refused. On a line that runs a positional parameter as a
command (``"$@"``, ``${@:2}``, ``eval "$1"``, ``c=$1; $c``; inside an
``eval`` or ``bash -c`` string or behind a known wrapper too), all that
the line gives to positional parameters (a call of a function defined on
it, ``set``, the words after a ``bash -c`` script) is read as commands,
wherever on the line it is and whichever helper gets it: the words
together, each that holds a blank or an operator by itself, and from each
``git`` or ``sudo`` on, which a helper may ``shift`` to
(``run() { "$@"; }; run sudo id``). git's own words before its subcommand,
its options' values among them (``-c``, ``-C``), are read as a command's
name is (``O="-C /x"; git $O
push``, ``git $(true) push``, ``V='x.y=1 push'; git -c $V``), and
refused when they may name a subcommand the guard judges (``for s in
fetch push; do git $s ...``; a path that ends in a variable, such as
``/tmp/x/r$i``, is a folder) or come from a variable set in a way the
guard does not read, on a line that names such a subcommand (``read O <<<
'push ...'; git $O``; an option's value apart, ``git -C "$d"`` or
``--git-dir="$d"`` in a ``read`` loop); a substitution after it is read
with and without its output (``git add `true` -A``). A ``git``, ``claude``
or shell word later among a command's words is read as the command it may
start (``strace git ...``, ``find -exec``, ``systemd-run ... claude``;
``echo git push origin main`` and ``echo claude ultrareview`` are refused
too). A shell reading commands the guard
cannot see (from a pipe, a moved stdin, a file descriptor's path as
written on the line (one with a part ``fd``, ``stdin``, ``stdout`` or
``stderr``, or in ``/proc``), a ``BASH_ENV``, ``ENV``, ``--rcfile`` or
``--init-file`` written as one, ``<(...)``, or a heredoc or here-string
a substitution prints into: ``... | bash``, ``bash -c bash <<EOF``,
``3<<EOF 0<&3``, ``bash ../dev/fd/3``) is refused on a line that names
or spells git, ``sudo`` or ``claude``, and so is a line with more readings than the guard
follows, or one it
takes more than 10 seconds (a backstop well inside Claude Code's hook
timeout, past which Claude Code would run the call) or more memory than
it has to judge. A line holding a NUL byte is refused whatever it runs:
what reads it may drop it, take it for a space or end the line there; so
is one holding a character with no UTF-8 form (a lone surrogate), which
reaches the shell as whatever the runtime makes of it.
``eval "$(starship init bash)"`` and its kin are refused on purpose:
what a program's output runs cannot be read.

The guard is a seat belt against mistakes, not a wall against a session
set on getting past it. Out of its reach: a git alias; a script file, on
any line (``bash x.sh``), and a script fed to a shell's input on a line
that names none of git, ``sudo`` and ``claude`` (``bash < file``, ``cat x.sh |
bash``); ``source``; a program that runs
a string through a shell of its own (``watch``, ``script -c``, ``ssh``,
``su -c``; a helper's ``ssh host "$@"`` too); ``sudo`` behind a wrapper
the guard does not know (``strace sudo``, ``prlimit ... sudo``, ``find
-exec sudo``), and git from a variable behind one (``find -exec $G
push``); Claude Code's cloud work through a name this guard does not
know for ``claude`` (a variable, an alias, a function, a renamed copy,
``npx``, ``node .../cli.js``, ``$(command -v claude)``), through words the
shell works out (``claude $X``, ``claude {ultrareview,1}``, ``claude
"$@"``, ``xargs claude`` fed the words), through a prompt on its standard
input (``echo /ultrareview | claude -p``, a heredoc, a here-string) or an
SDK host's request there (``claude -p --input-format stream-json`` fed an
``ultrareview_launch`` control request: it starts the cloud review with
no billing confirmation; measured, in a box, up to its first request), or
through a string a program runs through a shell of its own (``script
-c``, ``watch``); and the rest of Claude Code's own features (a
self-hosted runner, a background session, Remote Control): this guard
knows only its cloud review and cloud sessions; what ``xargs
-I{}`` puts in a shell's string (``sh -c "{}"``);
positional parameters that are no command's name but hold
git's own words (``f() { git $1; }; f 'push origin main'``, ``set -- push
origin main; git "$@"``, ``g() { git -C "$1" "${@:2}"; }; g /x push origin
main``), and, given to a helper, an array (``f
"${args[@]}"``) or, after its first word, a name the shell works out but
from a plain value (``run label ${S:-sudo} id``); one word of an array
with words after it (``${a[1]} id``), and a whole one that starts with a
variable (``a=($GIT commit); "${a[@]}" --amend``) or holds its own
earlier words among others (``a=(nice "${a[@]}" commit)``); git's own words in a variable the line also
empties (``local o; o="-C /x"; git $o push``); aliases,
functions, a CDPATH or a ``cd`` function from the shell's startup files
or Claude Code's shell snapshot; a command name or a git word from a
variable an earlier Bash call set, and one made of expansions alone
(``$SHELL -c``, ``$a$b``, ``${!n}``, ``{{su,}do,x}``,
``read ${x:-HOME}``): read only as ``git`` or as
nothing, and so is one whose literal pieces that one wildcard takes in,
where brackets and brace groups interleave further than the guard follows
(``[{s][u{{]d[o}]``); a value a program builds or reads (``printf -v G
'g%sit' ''``, ``read G < file``, what a substitution prints or a glob
matches), which may name anything: the guard reads only what the line
spells, and a name from such a variable with words after it is read as
``git`` with them (``read G <<< 'git push origin'; $G HEAD:main``); a
name set through a nameref (``declare -n r=G; r='git push ...'; $G``); a
name spelled with an expansion that is not a piece of its own between
blanks: after a ``;``, ``(``, ``&&`` or ``=`` in a value or a string
(``echo "true;su${e}do id" | bash``, ``G[0]="su${e}do id"; $G``), or with
an expansion that holds or gives a blank (``s=' '; su${e}do${s}id``,
``G=$(true x)su$(true x)do``); a
variable among the words of ``git add`` or ``git commit`` (``o=-A; git
add $o``, ``"${args[@]}"``); a ``]`` quoted inside a bracket in a name
(read as its end); on a line that sets ``IFS``, what it splits in a
string fed to a shell or in an alias (``IFS=x; echo $(echo sudoxid) |
bash``), and a ``-C`` in a variable before ``push`` (``IFS=' '; O='-C
/elsewhere'; git $O push``: judged in the current folder); an ``IFS``
that arithmetic gives a number through a name
spelled with an expansion (``x=I; (( ${x}FS = 1 ))``, ``let``, a
subscript, an offset, an integer's value): a value on such a line is read
as whole words (``g=git1push``); a file descriptor's path the shell
builds as it runs
(``p=/dev/fd/3; bash $p``, ``bash /dev/{fd,}/3``, ``cd /dev/fd && bash
3``, a ``BASH_ENV`` from a variable or ``read``);
what a substitution prints into a ``bash -c "..."`` or ``eval`` string,
which that shell then runs as commands; a quoted ``~`` (read as the home
folder, where bash reads a folder named ``~``); another language's
``subprocess``, ``git send-pack`` or ``git subtree push``; ``curl`` and a
``git bundle`` sent with it. Of git's settings it reads the
``-c``/``--config-env`` ones on the push's own command line, the ``git
config`` writes above, and the repository's remote addresses; it trusts
the rest of the repository's settings as they are, and does not read a
setting that runs a program or a shell string on a git command other
than a push (``-c alias.x=!...``, ``-c alias.p=push``, ``core.pager``,
``core.editor``, ``man.<tool>.cmd``, ``include.path``). So a setting made where it cannot see (a shell
write to ``.git/config``, a variable exported by an earlier Bash call, a
new entry in ``configs/repos.yaml``) is out of its reach. The stops that
hold against that are on the other side of the wire (branch rules on
GitHub, an approval before a release publishes).
"""
from __future__ import annotations

import errno
import functools
import itertools
import json
import logging
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator
from pathlib import Path

log = logging.getLogger("tigerharness.hard_limits")

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
#: The tools that read by path, which the guard looks at only for
#: :data:`LEAD_GH`.
READ_TOOLS = {"Read", "Grep", "Glob"}
#: The tools whose ``command`` runs in a shell: the guard reads each as a
#: Bash line.
SHELL_TOOLS = {"Bash", "Monitor"}
#: The folder of the lead's GitHub token, in the home folder.
LEAD_GH = Path(".config", "tigerharness", "lead-gh")
_LEAD_GH_REASON = (
    "Hard limit: ~/.config/tigerharness/lead-gh holds the lead's GitHub "
    "token, which only `tigerharness helpers` reads (ADR 0015, rule 4). A "
    "session does not read it, change it or name it on a command line; "
    "the Operator does that in a terminal.")
_PROTECTED_BRANCHES = {"main", "master"}
#: Set in a session that runs by itself: a drive's, a worker's
#: (``tigerharness.markers.MARKERS``, copied: this file imports nothing of
#: tigerharness; a test holds the two equal).
_DRIVE_ENV = "TIGERHARNESS_DRIVE_UNIT"
_WORKER_ENV = "TIGERHARNESS_WORKER_UNIT"
MARKERS = (_DRIVE_ENV, _WORKER_ENV)
_TEAM_FLAG = "--team-dir"
#: The folder a worker server serves (``tigerharness.worker.FOLDER``), and
#: where ``worker prepare`` keeps its settings, in the home folder
#: (``tigerharness.worker.config_dir``'s parent).
WORKER_FOLDER = ".worker"
WORKER_SETTINGS = Path(".config", "tigerharness", "workers")
_SETTINGS_REASON = (
    "Hard limit: ~/.config/tigerharness/workers holds the worker servers' "
    "settings, which only `tigerharness worker prepare` writes: an edit "
    "there keeps new workers from opening.")
_WORKER_FOLDER_REASON = (
    "Hard limit: in a drive or a worker no file is written into a "
    "`.worker` folder: what is there loads into every later worker, so "
    "only `tigerharness worker prepare` writes it. (A persona's notebook "
    "through .worker/.claude/agent-memory is the team's own, and passes.)")
_TWO_NAMES_REASON = (
    "Hard limit: in a drive or a worker no file with a second name (a hard "
    "link) is edited: the edit would change the other one too, wherever "
    "it is.")
_BACKGROUND_REASON = (
    "Hard limit: in a worker a helper starts no command in the background "
    "(nor Monitor): it would go on after the task was released and taken "
    "by the next worker. Run it in the foreground; that refusal is how "
    "workers work, not an error to get around.")
_ALONE_ASK = (" Nobody can give it here: this session runs by itself (a "
              "drive or a worker), so the guard refuses it.")

# ------------------------------------------------------------ shell lexing

#: Outside quotes, these end a word. A ``#`` right after one of them (or
#: at the very start) begins a comment.
_META = " \t\r\n;&|()<>`"
_WORD_ENDS = frozenset(_META)
#: Shell operators, longest first. One with ``<`` or ``>`` is a redirect:
#: the word after it is its target, and the command goes on. Any other
#: one ends the command.
_OPERATORS = sorted(
    ["&>>", ";;&", "<<<", "&&", "||", "|&", ";;", ";&", ">>", ">&", "<&",
     "<>", ">|", "&>", ";", "&", "|", "(", ")", "<", ">", "\n", "`"],
    key=len, reverse=True,
)
#: The operators after which a command may start (a keyword such as
#: ``case`` is one only there), and the words after which one still may.
_STARTS = {";", "&", "&&", "||", "|", "|&", "(", "\n", ";;", ";&", ";;&"}
_LEADS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{",
          "time", "coproc"}
#: ``time``'s options, ``(what came before, option)``, after which a
#: command still starts (``time -p -- case``: bash's TIMEOPT, TIMEIGN),
#: each with what it leaves before the next word. (One ``--`` more,
#: ``time -- -- case``, bash 5.3 reads as a case in some places and not
#: in others, measured: :meth:`_Lexer._follow` finds no end there.)
_TIME_OPTIONS = {("time", "-p"): "-p", ("time", "--"): "--",
                 ("-p", "--"): "--"}
#: bash's one-letter escapes in ``$'...'``.
_ANSI_LETTERS = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f",
                 "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\",
                 "'": "'", '"': '"', "?": "?"}
_HEX = "0123456789abcdefABCDEF"


def _ansi_escape(text: str, j: int) -> tuple[str, int]:
    """``(what it stands for, characters used)`` for the escape in a
    ``$'...'`` whose backslash sits just before *text[j]*: a letter,
    ``\\NNN`` (octal), ``\\xHH``, ``\\uHHHH``, ``\\UHHHHHHHH`` or
    ``\\cX``, as bash decodes them. bash keeps any other one as
    written. bash finds the quote's end by pairs (a backslash and one
    character), so the pair after ``\\c\\`` is used whole: ``$'\\c\\\\'``
    is 0x1C and ends at its last quote, ``$'\\c\\x41'`` is 0x1C and
    ``x41``, ``$'\\c\\''`` is 0x1C and a ``'`` (measured, bash 5.3)."""
    c = text[j]
    if c == "c" and text[j + 1:j + 2] == "\\":
        after = text[j + 2:j + 3]
        return "\x1c" + ("" if after == "\\" else after), 2 + bool(after)
    if c in _ANSI_LETTERS:
        return _ANSI_LETTERS[c], 1
    if c in "01234567":
        n = 1
        while n < 3 and text[j + n:j + n + 1] in tuple("01234567"):
            n += 1
        return chr(int(text[j:j + n], 8) % 256), n
    if c in "xuU":
        most = {"x": 2, "u": 4, "U": 8}[c]
        n = 0
        while n < most and text[j + 1 + n:j + 2 + n] in tuple(_HEX):
            n += 1
        if n:
            return chr(min(int(text[j + 1:j + 1 + n], 16), 0x10FFFF)), n + 1
    if c == "c" and text[j + 1:j + 2] not in ("", "'"):
        return chr(ord(text[j + 1]) & 0x1F), 2
    return "\\" + c, 1


def _unbacktick(text: str) -> str:
    """The command line inside an old-style backtick substitution: there
    a backslash before ``$``, a backtick or a backslash goes (so ``\\```
    opens a nested substitution)."""
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and text[i + 1:i + 2] in ("$", "`", "\\"):
            out.append(text[i + 1])
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _after(text: str, j: int) -> int:
    """Where the character bash reads after *text[j]* sits: line
    continuations (a ``\\`` + newline) between the two are gone before
    bash looks at it (``$\\<newline>(`` is ``$(``)."""
    j += 1
    while text.startswith("\\\n", j):
        j += 2
    return j


#: An operator with a line continuation inside that changes how the rest
#: is read: ``<<``, ``((``, ``<(``, ``>(``. Nobody writes one: such a line
#: is left open (refused when it may hold git or ``sudo``).
_SPLIT_OPERATOR = re.compile(r"[<>(](?:\\\n)+[<(]")
#: The start of a ``$'...'``, whose escapes may spell anything: also with a
#: line continuation inside, as a script in a heredoc may hold it (its
#: backslash escaped, the next line's tabs taken off by ``<<-``).
_ANSI_QUOTE = re.compile(r"\$[\\\n\t]*'")


def _continues(line: str) -> bool:
    """Whether *line* ends in a line continuation: an odd number of
    backslashes (``\\\\`` is one backslash, escaped)."""
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


def _heredoc_text(body: str, strip: bool, expands: bool) -> str:
    """What a heredoc with *body* gives the command it feeds: each line's
    leading tabs taken off for ``<<-`` (*strip*), and, when its delimiter
    has no quoting (*expands*), bash's expansion as far as this guard can
    follow it: a line continuation goes, and a backslash before ``$``, a
    backtick or a backslash. Substitutions and variables stay as written:
    what they print is not known."""
    if strip:
        body = "\n".join(line.lstrip("\t") for line in body.split("\n"))
    if not expands:
        return body
    out, i = [], 0
    while i < len(body):
        c, nxt = body[i], body[i + 1:i + 2]
        if c == "\\" and nxt and nxt in "$`\\\n":
            out.append("" if nxt == "\n" else nxt)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


#: The look-aheads below are pure: each answer depends on its arguments
#: only. They call one another on the same text (a ``$(`` inside a
#: ``$((`` is read once to find whether the ``$((`` is arithmetic, and
#: again by the lexer), so a nested line would double the work at each
#: level: they keep their answers for one command line
#: (:func:`git_decision` clears them).
_lookahead = functools.lru_cache(maxsize=None)


@_lookahead
def _substitution_end(text: str, start: int) -> int | None:
    """Where the ``)`` that ends a ``$(`` whose text starts at
    *text[start]* sits, or None when nothing ends it. bash finds it by
    reading that text as commands, so this reads it with the lexer
    (:class:`_Lexer` in closing mode): quotes, comments, heredoc bodies,
    nested substitutions, subshells' parentheses, and ``case`` commands,
    whose patterns end in a ``)`` that does not end the substitution. One
    whose ``((`` a line continuation splits has no end here
    (:data:`_SPLIT_OPERATOR`)."""
    if _SPLIT_OPERATOR.match(text, start - 1):
        return None
    lexer = _Lexer(text, start, closing=True)
    lexer.run()
    return None if lexer.unsure else lexer.end


def _skip_quoted(text: str, j: int) -> int | None:
    """Where the quote, backtick or substitution that starts at *text[j]*
    ends (the index after it), read as bash reads one inside ``${...}``,
    ``$[...]`` or ``((...))``; *j* itself when nothing starts there; None
    when nothing ends it."""
    c = text[j]
    after = _after(text, j) if c == "$" else j + 1
    nxt = text[after:after + 1]
    if c == "\\":
        return j + 2
    if c == "'" or (c == "$" and nxt == "'"):
        k = after + (c == "$")
        while k < len(text) and text[k] != "'":
            k += 1 + (c == "$" and text[k] == "\\")  # `$'...'` goes by pairs
        return k + 1 if k < len(text) else None
    if c in '"`':
        k = j + 1
        while k < len(text) and text[k] != c:
            if c == '"' and (text[k] == "`" or text[k] == "$" and text[
                    (a := _after(text, k)):a + 1] in ("(", "{", "[")):
                after = _skip_quoted(text, k)
                if after is None:
                    return None
                k = after
            else:
                k += 1 + (text[k] == "\\")
        return k + 1 if k < len(text) else None
    if c == "$" and nxt == "(":
        end = _substitution_end(text, after + 1)
        return None if end is None else end + 1
    if c == "$" and nxt in ("{", "["):
        end = _group_end(text, after + 1, "}" if nxt == "{" else "]")
        return None if end is None else end + 1
    return j


@_lookahead
def _group_end(text: str, j: int, close: str) -> int | None:
    """Where the ``}`` of a ``${`` (*close* ``"}"``) or the ``]`` of a
    ``$[`` (``"]"``) whose text starts at *text[j]* sits, or None when
    nothing ends it. bash reads such a group as part of one word: quotes
    (``'...'`` in ``"..."`` too), backticks and substitutions inside it
    are read whole, so ``${y#)}`` and ``${x:-a;b}`` hold their ``)`` and
    ``;``; a ``[`` nests in ``$[...]``, a ``{`` does not in ``${...}``."""
    depth = 0
    while j < len(text):
        after = _skip_quoted(text, j)
        if after is None:
            return None
        if after > j:
            j = after
            continue
        if text[j] == close and not depth:
            return j
        depth += (close == "]") * ((text[j] == "[") - (text[j] == "]"))
        j += 1
    return None


@_lookahead
def _closes_as_arithmetic(text: str, j: int) -> bool:
    """Whether the ``((`` or ``$((`` whose text starts at *text[j]* is
    arithmetic: bash reads it so only when the ``)`` that matches its
    second ``(`` is followed by another ``)``. Otherwise it is two
    subshells (``((cd x) && ...)``) or a command substitution
    (``$((cd x) && ...)``). With no end it reads as arithmetic, which
    leaves the line open."""
    depth = 1
    while j < len(text):
        after = _skip_quoted(text, j)
        if after is None:
            return True
        if after > j:
            j = after
            continue
        depth += (text[j] == "(") - (text[j] == ")")
        if not depth:
            return text[j + 1:j + 2] == ")"
        j += 1
    return True


def _quoted_delimiter(text: str, j: int, quote: str) -> tuple[str, int]:
    """``(its text, where it ends)`` for the quoted part of a heredoc
    delimiter whose text starts at *text[j]*, as bash reads it: ``'...'``
    as written, ``"..."`` with a backslash before ``$ ` " \\`` dropped
    and no line continuation (``<<"E\\<newline>OF"`` ends at ``EOF``),
    ``$'...'`` decoded (:func:`_ansi_escape`) and cut at a NUL, which
    ends what that quote gives (``<<$'E\\0x'Y`` ends at a line ``EY``)."""
    out = []
    while j < len(text) and text[j] != quote[-1]:
        c, nxt = text[j], text[j + 1:j + 2]
        if c == "\\" and nxt and quote == "$'":
            got, used = _ansi_escape(text, j + 1)
            out.append(got)
            j += 1 + used
        elif c == "\\" and quote == '"' and nxt in ("$", "`", '"', "\\"):
            out.append(nxt)
            j += 2
        elif c == "\\" and quote == '"' and nxt == "\n":
            j += 2
        else:
            out.append(c)
            j += 1
    return "".join(out).partition("\x00")[0], j + 1


#: Bash's brace syntax (``{a,b}``): quoted or escaped, each is text. A
#: word's form for :func:`_pattern` (:attr:`_Lexer.forms`) has such a one
#: as a character no command's name holds.
_BRACES = frozenset("{},")
_AS_TEXT = str.maketrans(dict.fromkeys(_BRACES, chr(0xE000)))


class _Lexer:
    """One pass over a command line, the way the shell reads it.

    :meth:`run` returns ``(kind, text, subs)`` tokens -- kind ``"w"`` for
    a word (quotes removed, ``$'...'`` and ``$"..."`` too) or ``"op"`` for
    an operator -- or None when a quote is left open. *subs* are the
    command substitutions (``$(...)`` and backticks) in the word, in or
    out of double quotes, in a backtick glued to an assignment
    (``V=`date```), or, on a heredoc's delimiter word, in the body of
    one whose delimiter has no quoting: the shell runs them, so they are
    checked as commands of their own. A ``$(`` ends where bash ends it,
    found by reading its text as a command line
    (:func:`_substitution_end`): a ``case`` pattern's ``)`` does not end
    it. (A backtick outside quotes is an operator: its contents are read
    as commands in line.)

    :attr:`feeds` maps the index of a word token that feeds a command's
    standard input to the text it feeds: a heredoc's delimiter word to
    its body (:func:`_heredoc_text`), a here-string to itself; to None
    when that text holds a substitution (a here-string's word, glued to a
    backtick too, or the body of a heredoc whose delimiter has no
    quoting): what it prints is part of the text, and a shell fed it
    runs that as commands.

    Dropped on the way, because the shell never runs them: line
    continuations (backslash-newline outside single quotes), comments
    (``#`` at the start of a word, outside quotes), heredoc bodies' text, and
    an fd number glued to a redirect (the ``2`` of ``2>&1``).
    """

    def __init__(self, text: str, start: int = 0, closing: bool = False,
                 forms: dict[str, set[str]] | None = None) -> None:
        self.text = text
        self.i = start
        self.tokens: list[tuple[str, str, list[str]]] = []
        self.word: list[str] = []
        self.subs: list[str] = []
        #: Each word that holds a quoted or escaped ``{``, ``}`` or ``,``,
        #: with its forms that have those as text (:data:`_AS_TEXT`), for
        #: the pieces of a name (:func:`_forms`); *forms* may be shared
        #: by every lexer of a line. Which pieces of :attr:`word` hold one.
        self.forms: dict[str, set[str]] = {} if forms is None else forms
        self.as_text: list[int] = []
        self.in_word = False
        #: The word at hand holds a quote or a backslash: no keyword.
        self.quoted = False
        #: Open frames, innermost last: ``[kind, paren depth, start]``.
        #: Kinds: ``sq``/``dq``/``ansi`` quotes, ``bt`` a backtick inside
        #: double quotes or glued to an assignment, ``arith`` a ``$((``
        #: arithmetic expansion or a ``((`` command, ``hd`` a heredoc body
        #: (:func:`_body_substitutions`), ``open`` a ``$(`` nothing ends.
        #: *start* indexes :attr:`word` where a ``bt`` frame's text begins;
        #: for ``arith``, it is true for ``$((`` (a ``#`` after it is no
        #: comment; after a ``((`` command's ``))`` it is).
        self.stack: list[list] = []
        #: Heredocs ``(delimiter, strip_tabs, subs or None, feed)`` whose
        #: bodies start at the next unquoted newline: *subs* gets the
        #: body's substitutions when the delimiter has no quoting, *feed*
        #: is the delimiter's token index when the body feeds stdin.
        self.pending: list[tuple[str, bool, list[str] | None, int | None]] = []
        #: The previous source character (the comment test needs it).
        self.last = "(" if closing else "\n"
        #: Where the text of an open top-level backtick substitution
        #: starts, or None; each closing backtick's token index, with the
        #: text it closes and whether the substitution is glued to the
        #: word before it and to the one after it (``git`true` ``).
        self.tick: int | None = None
        self.tick_text: dict[int, str] = {}
        self.tick_glue: dict[int, tuple[bool, bool]] = {}
        self.tick_glued = False
        self.feeds: dict[int, str | None] = {}
        #: The next word is a here-string fed to stdin.
        self.herestring = False
        #: Closing mode (:func:`_substitution_end`): the text from
        #: *start* is a ``$(``'s; :attr:`end` becomes the index of the
        #: ``)`` that ends it. :meth:`_follow` keeps the rest.
        self.closing = closing
        self.end: int | None = None
        self.depth = 0
        #: Open ``case`` commands, innermost last: ``[state, depth,
        #: pattern parens, pattern started]``, *state* one of ``word``
        #: (its word comes next), ``in``, ``pattern`` and ``body``.
        self.cases: list[list] = []
        #: Whether a command may start at the next word; the token before;
        #: whether the word before was a leading ``function``; where the
        #: word before left a leading ``time`` (:data:`_TIME_OPTIONS`).
        self.starts, self.prev, self.naming = True, ("op", "("), False
        self.timing = ""
        #: Closing mode met a word bash reads in more than one way.
        self.unsure = False
        #: The shell word at hand, not yet followed: a word token, or
        #: ``"\x00"`` (no keyword) for one that holds quoting or is glued
        #: to a backtick (``case `uname` in``, ``x`y`z`` are one word each);
        #: whether it holds a ``=`` (it may be an assignment).
        self.piece: str | None = None
        self.eq = False

    def run(self) -> list[tuple[str, str, list[str]]] | None:
        t = self.text
        while self.i < len(t) and self.end is None:
            c, nxt = t[self.i], t[self.i + 1:self.i + 2]
            kind = self.stack[-1][0] if self.stack else ""
            if c == "$" and nxt == "\\" and kind not in ("sq", "ansi"):
                # What a `$` opens shows only past the line continuations
                # after it. (No handler reads the `$` itself at self.i.)
                self.i = _after(t, self.i) - 1
                nxt = t[self.i + 1:self.i + 2]
            if kind == "sq":
                self._single_quoted(c)
            elif kind == "ansi":
                self._ansi_quoted(c, nxt)
            elif c == "\\" and nxt == "\n":
                self.i += 2  # a line continuation: both characters go
            elif kind in ("dq", "hd"):
                self._double_quoted(c, nxt)
            elif kind == "bt":
                self._backticked(c, nxt)
            elif kind == "arith":
                self._arithmetic(c, nxt)
            else:
                self._unquoted(c, nxt)
        if self.stack:
            return None
        self._end_word()
        return self.tokens

    # -- helpers

    def _add(self, piece: str, quoted: bool = False) -> None:
        if quoted and not _BRACES.isdisjoint(piece):
            self.as_text.append(len(self.word))
        self.word.append(piece)
        self.in_word = True

    def _end_word(self) -> None:
        if self.in_word:
            word = "".join(self.word)
            if self.as_text:  # (a quoted `{`, `}` or `,`: text to bash)
                for n in self.as_text:
                    self.word[n] = self.word[n].translate(_AS_TEXT)
                self.forms.setdefault(word, set()).add("".join(self.word))
            self._token("w", word, self.subs)
        self.word, self.subs, self.in_word = [], [], False
        self.quoted, self.as_text = False, []

    def _token(self, kind: str, text: str, subs: list[str]) -> bool:
        """Add a token; in closing mode, whether it is the ``)`` that
        ends the substitution (:meth:`_follow`, which gets whole shell
        words: a backtick's text is read whole, and it joins the word it
        is glued to)."""
        if kind == "w" and self.herestring:
            self.feeds[len(self.tokens)] = None if subs else text
        self.herestring = False
        self.tokens.append((kind, text, subs))
        if not self.closing or self.tick is not None:
            return False
        if kind == "w" or text == "`":
            plain = kind == "w" and self.piece is None and not self.quoted
            self.eq = (self.piece is not None and self.eq
                       or kind == "w" and "=" in text)
            self.piece = text if plain else "\x00"
            return False
        self._flush()
        return self._follow(kind, text)

    def _flush(self) -> None:
        """Closing mode, where a shell word ends: follow it."""
        if self.piece is not None and self.tick is None:
            piece, self.piece = self.piece, None
            self._follow("w", piece, self.eq)

    def _step(self, c: str, keep: str | None = None,
              quoted: bool = False) -> None:
        """Consume the one character *c*, adding *keep* (default *c*),
        *quoted* or not."""
        self._add(c if keep is None else keep, quoted)
        self.last = c
        self.i += 1

    # -- one handler per frame kind

    def _single_quoted(self, c: str) -> None:
        if c != "'":
            self._step(c, quoted=True)
            return
        self.stack.pop()
        self._step(c, "")

    def _ansi_quoted(self, c: str, nxt: str) -> None:
        """Inside bash's ``$'...'``, where a backslash starts an escape
        bash decodes (``$'\\x63d'`` is ``cd``), and a NUL ends what the
        quote gives (``$'git\\0x'`` is ``git``)."""
        frame = self.stack[-1]
        if c == "'":
            self.stack.pop()
            self._step(c, "")
            return
        text, used = (_ansi_escape(self.text, self.i + 1) if c == "\\" and nxt
                      else (c, 0))
        self.last, self.i = c, self.i + 1 + used
        if frame[1] or "\x00" in text:
            text, frame[1] = ("" if frame[1] else text.partition("\x00")[0]), 1
        self._add(text, quoted=True)

    def _double_quoted(self, c: str, nxt: str) -> None:
        """Inside ``"..."``, or a heredoc body (``hd``, which bash reads
        the same way, except that a ``"`` there is plain text)."""
        if c == "\\" and nxt:
            self._add(nxt if nxt in '$`"\\' else c + nxt, quoted=True)
            self.last, self.i = "\\", self.i + 2
        elif c == '"' and self.stack[-1][0] == "dq":
            self.stack.pop()
            self._step(c, "")
        elif c == "$" and nxt == "(":
            self._open_paren("$")
        elif c == "$" and nxt in ("{", "["):
            self._group(nxt)
        elif c == "`":
            self._step(c)
            self.stack.append(["bt", 0, len(self.word)])
        else:
            self._step(c, quoted=True)

    def _backticked(self, c: str, nxt: str) -> None:
        if c == "\\" and nxt:
            self._add(c + nxt)
            self.last, self.i = "\\", self.i + 2
            return
        if c == "`":  # its text is a command to check
            start = self.stack.pop()[2]
            self.subs.append(_unbacktick("".join(self.word[start:])))
        self._step(c)

    def _arithmetic(self, c: str, nxt: str) -> None:
        """Inside ``$((...))`` or ``((...))``, where bash still runs the
        substitutions (``$(...)``, a backtick), reads ``${...}`` whole,
        and reads quotes as quotes: a ``)`` in one ends nothing
        (``$(( ")" ))``)."""
        if c == "\\" and nxt:
            self._add(nxt)
            self.last, self.i = "\\", self.i + 2
            return
        if c == "$" and nxt == "'":
            self._step(c, "")
            self.stack.append(["ansi", 0, 0])
            self._step(nxt, "")
            return
        if c in "'\"":
            self.stack.append(["sq" if c == "'" else "dq", 0, 0])
            self._step(c, "")
            return
        if c == "$" and nxt == "(":
            self._open_paren("$")
            return
        if c == "$" and nxt in ("{", "["):
            self._group(nxt)
            return
        if c == "`":
            self._step(c)
            self.stack.append(["bt", 0, len(self.word)])
            return
        frame = self.stack[-1]
        frame[1] += (c == "(") - (c == ")")
        self._step(c)
        if not frame[1]:
            self.stack.pop()
            if frame[2]:  # `$((...))` goes on as a word: `#` after it is no comment
                self.last = "$"

    def _group(self, opener: str) -> None:
        """At ``${`` or ``$[`` (*opener* ``{`` or ``[``): the group to
        its end (:func:`_group_end`) joins the word; the substitutions
        bash may run inside it are commands to check
        (:func:`_body_substitutions`, which reads them as in a heredoc:
        a ``'`` there only finds more). One whose end or substitutions
        cannot be read leaves the line open."""
        t = self.text
        end = _group_end(t, self.i + 2, "}" if opener == "{" else "]")
        body = t[self.i + 2:end]
        found = None if end is None else _body_substitutions(body)
        if found is not None and '$"' in body:
            # In "..." bash reads the group again, its `"` gone: `"${x:-"$"(
            # cmd)}"` runs cmd.
            again = _body_substitutions(body.replace('"', ""))
            found = None if again is None else found + again
        if end is None or found is None:
            self.stack.append(["open", 0, 0])
            self.i = len(t)
            return
        self._add("$" + opener + (body + t[end]).replace("\\\n", ""))
        self.subs.extend(found)
        ran = re.search(r"[<>](?:\\\n)*\(", body)
        if ran and not self.stack:  # `${x:-<(cmd)}` runs cmd, unquoted only
            self.subs.append(body[ran.end():])
        self.last, self.i = "$", end + 1  # the word goes on

    def _open_paren(self, lead: str) -> None:
        """At ``$(`` (*lead* ``"$"``), ``((`` (*lead* ``""``) or a
        process substitution's ``<(``/``>(`` (*lead* ``<``/``>``): open
        an arithmetic frame for a ``((`` that closes as ``))``
        (:func:`_closes_as_arithmetic`; any other ``((`` at a command's
        start is two subshells), else read the substitution through the
        ``)`` that ends it (:func:`_substitution_end`) into the word; its
        text is a command to check. One that nothing ends leaves the line
        open: bash runs none of it."""
        t, j = self.text, self.i + len(lead)
        arithmetic = lead in ("$", "") and t.startswith("((", j)
        if arithmetic and _closes_as_arithmetic(t, j + 2):
            self._add(lead + "((")
            self.stack.append(["arith", 2, bool(lead)])
            self.last, self.i = "(", j + 2
            return
        if arithmetic and not lead:
            self._operator("(")
            return
        end = _substitution_end(t, j + 1)
        if end is None:
            self.stack.append(["open", 0, 0])
            self.i = len(t)
            return
        self._add(lead + t[j:end + 1])
        self.subs.append(t[j + 1:end])
        # The word goes on: a `#` right after it starts no comment.
        self.last, self.i = "$", end + 1

    def _unquoted(self, c: str, nxt: str) -> None:
        """Outside quotes, where tokens are cut."""
        t = self.text
        if c == "#" and self.last in _META:
            end = t.find("\n", self.i)
            self.i = len(t) if end < 0 else end
        elif c == "\\":
            self._add(nxt, quoted=True)
            self.last, self.i, self.quoted = "\\", self.i + 2, True
        elif c == "$" and nxt == "$":  # the shell's pid: `$$'x'` is no $'
            self._step(c)
            self._step(nxt)
        elif c == "$" and nxt == "'":  # bash's ANSI-C quotes
            self._step(c, "")
            self.stack.append(["ansi", 0, 0])
            self._step(nxt, "")
            self.quoted = True
        elif c == "$" and nxt == '"':  # a translated "...": a "..."
            self.last, self.i = c, self.i + 1
        elif c == "$" and nxt == "(":
            self._open_paren("$")
        elif c == "$" and nxt in ("{", "["):
            self._group(nxt)
        elif c in "<>" and nxt == "(":  # a process substitution: a word
            self._open_paren(c)
        elif c in "'\"":
            self.stack.append(["sq" if c == "'" else "dq", 0, 0])
            self._step(c, "")
            self.quoted = True
        elif (t.startswith("<<", self.i) and not t.startswith("<<<", self.i)
              and self.last != "<"):
            self._heredoc()
        elif c == "(" and nxt == "(" and self.last in _META:
            self._open_paren("")
        elif (c == "`" and self.tick is None and self.in_word
              and _ASSIGNMENT.match("".join(self.word))):
            # In `V=`date`` the output is the value, not a word of its own.
            self._step(c)
            self.stack.append(["bt", 0, len(self.word)])
        elif c not in _META:
            self._step(c)
        else:
            self._operator(c)

    def _fd(self) -> str:
        """The fd number glued to the redirect at hand (the ``2`` of
        ``2>&1``), taken out of the words, or ``""``."""
        word = "".join(self.word)
        if not (word.isascii() and word.isdigit()):
            return ""
        self.word, self.in_word = [], False
        return word

    def _operator(self, c: str) -> None:
        t = self.text
        if _SPLIT_OPERATOR.match(t, self.i):
            self.stack.append(["open", 0, 0])
            self.i = len(t)
            return
        fd = self._fd() if c in "<>" else ""
        glued = self.in_word
        self._end_word()
        self.last = c
        if c in " \t\r":
            self._flush()
            self.i += 1
            return
        op = next(o for o in _OPERATORS if t.startswith(o, self.i))
        start, self.i = self.i, self.i + len(op)
        if self._token("op", op, []):
            self.end = start
            return
        self.herestring = op == "<<<" and fd in ("", "0")
        if op == "`" and self.tick is None:
            self.tick, self.tick_glued = self.i, glued
            if glued and len(self.tokens) - 2 in self.feeds:
                self.feeds[len(self.tokens) - 2] = None  # `<<<git`x``
        elif op == "`":  # inside, `\`` opens a nested substitution
            text, self.tick = t[self.tick:start], None
            self.tick_text[len(self.tokens) - 1] = text
            after = t[self.i:self.i + 1]
            self.tick_glue[len(self.tokens) - 1] = (
                self.tick_glued, bool(after) and after not in _META)
            if "\\`" in text:
                self.tokens[-1][2].append(_unbacktick(text))
            self.last = "$"  # the word goes on: `#` right after it is no comment
        if op == "\n":
            self._bodies()

    def _heredoc(self) -> None:
        """At ``<<``: read the delimiter word, queue the body. A line
        continuation is gone before bash reads the word: no quoting."""
        t = self.text
        fd = self._fd()
        j = _after(t, self.i + 1)
        strip = t.startswith("-", j)
        j += strip
        while j < len(t) and (t[j] in " \t" or t.startswith("\\\n", j)):
            j += 1 + (t[j] == "\\")
        start, delim, quoted = j, [], False
        while (j < len(t) and t[j] not in _META
               and not t.startswith("$\\\n", j)):
            ch = t[j]
            if ch == "$" and t[j + 1:j + 2] == '"':
                j += 1  # `<<$"EOF"` is `<<"EOF"`
            elif ch in "'\"" or (ch == "$" and t[j + 1:j + 2] == "'"):
                quote = "$'" if ch == "$" else ch
                text, j = _quoted_delimiter(t, j + len(quote), quote)
                delim.append(text)
                quoted = True
            elif t.startswith("\\\n", j):
                j += 2
            elif ch == "\\":
                delim.append(t[j + 1:j + 2])
                j += 2
                quoted = True
            else:
                delim.append(ch)
                j += 1
        j = min(j, len(t))
        if t[j:j + 1] in ("(", "`", "$"):
            # bash's delimiter word goes on through a `$(...)`, a backtick
            # (`<<$(x)`, `<<EOF`true``) or a `$` split from its quote by a
            # line continuation, where this one stops: the body's end is
            # not known, so the line is open.
            self.stack.append(["open", 0, 0])
            self.i = len(t)
            return
        subs: list[str] = []
        self._end_word()
        self._token("op", "<<", [])
        if j > start:
            self._token("w", "".join(delim), subs)
            feed = len(self.tokens) - 1 if fd in ("", "0") else None
            self.pending.append(("".join(delim), strip,
                                 None if quoted else subs, feed))
        self.last, self.i = t[j - 1], j

    def _bodies(self) -> None:
        """Just past an unquoted newline: read the queued heredoc bodies,
        each through its delimiter line (for one whose delimiter has no
        quoting, after bash joins a line ending in a line continuation
        to the next). A body is dropped, but when its delimiter has no
        quoting bash runs the substitutions in it (the body reads like
        ``"..."``): they go to the delimiter word, so its command checks
        them; one whose substitutions cannot be read leaves the line open.
        A body fed to stdin goes to :attr:`feeds`."""
        t = self.text
        for delim, strip, subs, feed in self.pending:
            begin = body_end = self.i
            joined: list[str] = []
            while self.i < len(t):
                end = t.find("\n", self.i)
                end = len(t) if end < 0 else end
                line = t[self.i:end]
                if not joined:
                    body_end = self.i
                self.i = end + 1
                if subs is not None and _continues(line):
                    joined.append(line[:-1])
                    continue
                line, joined = "".join(joined) + line, []
                if (line.lstrip("\t") if strip else line) == delim:
                    break
            else:
                body_end = len(t)  # no delimiter line: the body runs on
            body = t[begin:body_end]
            found = [] if subs is None else _body_substitutions(body)
            if found is None:  # the rest cannot be read: the line is open
                self.stack.append(["open", 0, 0])
                self.i = len(t)
                break
            if subs is not None:
                subs.extend(found)
            if feed is not None:
                self.feeds[feed] = None if found else _heredoc_text(
                    body, strip, subs is not None)
        self.pending.clear()
        self.last = "\n"

    def _follow(self, kind: str, text: str, eq: bool = False) -> bool:
        """Closing mode: follow the substitution's text token by token,
        its parentheses and its ``case`` commands, the way bash's parser
        does; True at the ``)`` that ends it. A pattern's ``)`` ends the
        pattern (``case x in a) ...;; esac``), and so may one more ``(``
        than it opened (``(a)``, ``@(a|b))``). *eq*: the word holds a
        ``=``."""
        starts, self.starts = self.starts, kind == "op" and text in _STARTS
        prev, self.prev = self.prev, (kind, text)
        naming, self.naming = self.naming, False
        timing, self.timing = self.timing, ""
        case = (self.cases[-1] if self.cases and self.cases[-1][1] == self.depth
                else None)
        if case and case[0] in ("word", "in"):
            if kind == "w" and case[0] == "word":
                case[0] = "in"
                return False
            if (kind, text) == ("w", "in"):
                case[:] = ["pattern", self.depth, 0, False]
                return False
            if (kind, text, case[0]) == ("op", "\n", "in"):
                return False
            self.cases.pop()  # no case bash would read: read on without it
            case = None
        if case and case[0] == "pattern":
            if (kind, text) == ("w", "esac") and not case[3]:
                self.cases.pop()
            elif text == "(" and kind == "op":
                case[2] += case[3]  # (the first one only opens the pattern)
                case[3] = True
            elif text == ")" and kind == "op" and case[2]:
                case[2] -= 1
            elif text == ")" and kind == "op":
                case[0], self.starts = "body", True
            elif kind == "w":
                case[3] = True
            return False
        if kind == "w":
            self.naming = starts and text == "function"
            if starts and text == "case":
                self.cases.append(["word", self.depth, 0, False])
            elif starts and text == "esac" and case:
                self.cases.pop()
            else:  # `time -p -- case`, `coproc NAME case`, `function f case`
                after = _TIME_OPTIONS.get((timing, text))
                # `coproc NAME case`: an assignment is no NAME (`x=1`); one
                # this guard cannot tell (`x="1"`, `x[0]=1`) is unsure.
                named = prev == ("w", "coproc") and not _ASSIGNMENT.match(text)
                self.unsure |= timing == "--" == text or starts and named and eq
                self.starts = naming or starts and (
                    text in _LEADS or after is not None or named)
                self.timing = "time" if starts and text == "time" else after or ""
        elif text in (";;", ";&", ";;&") and case:
            case[:] = ["pattern", self.depth, 0, False]
        elif text == "(":
            self.depth += 1
        elif text == ")":
            if not self.depth:
                return True
            self.depth -= 1
            self.starts = prev == ("op", "(")  # `f() case`: a function body
        return False


@_lookahead
def _body_substitutions(body: str) -> tuple[str, ...] | None:
    """The command substitutions bash runs in the body of a heredoc whose
    delimiter has no quoting: ``$(...)`` and backticks, read as in
    ``"..."`` (a ``"`` there is plain text); None when one is left open,
    or its end cannot be found (:func:`_substitution_end`). A tuple: the
    answer is kept (:data:`_lookahead`), and no caller may change it."""
    lexer = _Lexer(body)
    lexer.stack.append(["hd", 0, 0])
    lexer.run()
    return None if len(lexer.stack) > 1 else tuple(lexer.subs)


#: The look-aheads that keep their answers for one command line.
_LOOKAHEADS = (_substitution_end, _group_end, _closes_as_arithmetic,
               _body_substitutions)


#: One piece of a command line (:func:`_segments`): ``(kind, words,
#: substitutions, before, fed)``.
_Item = tuple[str, list[str], list[str], str, list[str]]


def _segments(command: str,
              forms: dict[str, set[str]] | None = None) -> list[_Item] | None:
    """*command* as its simple commands and parentheses, in order, split
    the way the shell splits them, or None when a quote is left open. A
    command is ``("cmd", words, substitutions, before, fed)``, *before*
    the operator ahead of it (``""`` at the start of the line), *fed* the
    texts its heredocs and here-strings give its standard input; a
    parenthesis is ``("(", [], [], before, [])`` or ``(")", [], [], "",
    [])``. Redirect targets are left out. A backtick substitution comes
    before the command it sits in, its commands after ``"`"``, and it
    leaves a word of its own text, backticks included, where it stands:
    where the command's name goes (its output may be the name, or
    nothing, and then the next word is: :func:`_command_words` reads on)
    or among the arguments (a refspec there is one the shell works
    out). *forms* gets the forms of its words with quoted braces
    (:attr:`_Lexer.forms`)."""
    lexer = _Lexer(command, forms=forms)
    tokens = lexer.run()
    if tokens is None:
        return None
    items: list[_Item] = []
    current: tuple[list[str], list[str], str, list[str]] | None = None
    last, target = "", False
    #: Whether the last word was a redirect's target; whether the next
    #: word is glued to the backtick text before it (and so to that
    #: word, or to a target, which is dropped).
    was_target, glue, glue_target = False, False, False
    #: The command each open backtick interrupted, the operator before
    #: it, and whether the word before it was a target.
    ticks: list[tuple[tuple[list[str], list[str], str, list[str]] | None,
                      str, bool]] = []
    for index, (kind, text, subs) in enumerate(tokens):
        glue = glue and kind == "w"  # (`` `x`\<newline>; y ``: no glue)
        if kind == "op" and ("<" in text or ">" in text):
            target = True  # a redirect: the next word is its target
            continue
        if kind == "op" and text == "`" and not ticks:
            ticks.append((current, last, was_target))
            current, last, target = None, text, False
            continue
        if kind == "op" and text == "`":
            if current:
                items.append(("cmd", *current))
            current, before, was_target = ticks.pop()
            words, inner, before, fed = current or ([], [], before, [])
            mark = f"`{lexer.tick_text[index]}`"
            glued, glue = lexer.tick_glue[index]
            glue_target = glued and was_target
            if glued and words and not was_target:
                words = [*words[:-1], words[-1] + mark]
            elif not glue_target:
                words = [*words, mark]
            current = (words, inner, before, fed)
            current[1].extend(subs)  # one with a nested substitution
            last, target = text, False
            continue
        if kind == "op":
            op = text
            if current:
                items.append(("cmd", *current))
            if op == "(":
                items.append(("(", [], [], "" if current else last, []))
            elif op == ")":
                items.append((")", [], [], "", []))
            current, last, target = None, op, False
            continue
        if current is None:
            current = ([], [], last, [])
        current[1].extend(subs)
        if index in lexer.feeds:
            current[3].append(lexer.feeds[index])
        if glue:  # the rest of the word a backtick's text is in
            glue = False
            if not glue_target:
                current[0][-1] += text
        elif target:
            target, was_target = False, True
        else:
            current[0].append(text)
            was_target = False
    if current:
        items.append(("cmd", *current))
    for outer, *_ in ticks:  # a backtick left open: bash runs none of it,
        if outer:           # and reading it all only refuses more
            items.append(("cmd", *outer))
    return [(kind, part, subs, ";" if n else before, fed)
            for kind, words, subs, before, fed in items
            for n, part in enumerate(_at_reserved_words(words))]


def _at_reserved_words(words: list[str]) -> list[list[str]]:
    """*words*, one command as the operators cut it, cut again before each
    keyword bash reads as one with no ``;`` ahead of it: after ``for NAME``,
    ``for ((...))``, a whole ``[[ ... ]]`` or ``((...))``, ``fi``, ``done``
    and ``esac`` (``if [[ $x ]] then cmd``, ``for ((...)) do cmd``). *head*
    is the first word that is no keyword.
    A ``]]`` with no ``[[`` ahead of it may be one whose ``[[`` an operator
    cut off (``[[ a && b ]] then``) or a plain word (``git commit ]]
    then --amend``): the words are kept whole too, ahead of their parts."""
    parts, start, head, unsure = [], 0, 0, False
    for n, word in enumerate(words):
        if word not in _KEYWORDS and word not in _LEADS:
            continue
        if n == head:
            head += 1
        elif (words[n - 1] == "]]"
              or n == head + 1 and (words[head] in ("fi", "done", "esac")
                                    or words[head].startswith("(("))
              or n == head + 2 and words[head] in ("for", "select")):
            unsure |= words[n - 1] == "]]" and words[head] != "[["
            parts.append(words[start:n])
            start, head = n, n + 1
    return [words] * unsure + [*parts, words[start:]]


# ------------------------------------------------------------ command words

#: Shell keywords that may lead a simple command.
_KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}"}
#: Commands that run the command after them, each with its options that
#: take a separate value.
_WRAPPERS: dict[str, set[str]] = {
    "nohup": set(), "command": set(), "builtin": set(), "time": set(),
    "exec": {"-a"},
    "env": set(),  # its options: _env_options
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid",
               "-P", "--pgid", "-u", "--uid"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "--max-args",
              "--max-procs", "--max-chars", "--delimiter", "--arg-file"},
    "setsid": set(), "taskset": set(),
    "chrt": {"-T", "--sched-runtime", "-P", "--sched-period", "-D",
             "--sched-deadline"},
    "flock": {"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"},
}
#: The words such a wrapper takes after its options, before the command:
#: timeout's duration, taskset's mask or CPU list, chrt's priority,
#: flock's file (after which ``-c`` runs a string with ``sh -c``).
_WRAPPER_ARGS = {"timeout": 1, "taskset": 1, "chrt": 1, "flock": 1}
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
#: Builtins that set variables (and may export them).
_DECLARE = {"export", "declare", "typeset", "local", "readonly"}
#: Commands that set a variable named alone among their words (``read
#: HOME``, ``for HOME in``, ``printf -v HOME``) or as a nameref's target
#: (``declare -n R=HOME``).
_SETTERS = {"read", "mapfile", "readarray", "printf", "getopts", "wait",
            "for", "select", *_DECLARE}
_PRIVILEGE = {"sudo", "doas", "run0", "pkexec"}
#: Claude Code's words for work in Anthropic's cloud: its cloud review
#: (``ultrareview``) and cloud sessions (``--cloud``, its older name
#: ``--remote``, ``--environment``, its older name ``--pool``,
#: ``--teleport``): :func:`_cloud_claude`.
_CLOUD_WORDS = frozenset({"ultrareview", "--cloud", "--remote",
                          "--environment", "--pool", "--teleport"})
_SHELLS = {"bash", "sh", "zsh", "dash"}


def _expand(word: str) -> Path:
    """*word* as a path, ``~`` expanded. A ``~user`` with no such user
    stays as written, as the shell leaves it: ``Path.expanduser`` raises
    there, and a raise would let the whole command line through. So does
    one that holds a NUL or a character with no UTF-8 form (a lone
    surrogate), which ``pwd`` cannot look up (a ``ValueError``)."""
    try:
        return Path(word).expanduser()
    except (RuntimeError, ValueError):
        return Path(word)


#: Links followed for one path at most: Linux's own bound, past which the
#: kernel refuses the path (``ELOOP``), so a write through it fails anyway.
_MAX_LINKS = 40
#: Parts of one path looked at, at most, those of its links' targets
#: included, and the empty and ``.`` ones too: a real path has a few dozen.
#: (With the links bound alone, a link to a path of 2,000 parts, followed
#: 40 times, would cost 80,000 looks.)
_MAX_NAMES = 1024


def _resolved(path: Path) -> Path | None:
    """*path* made absolute with its links followed, as ``Path.resolve()``
    does (a name that is not there is kept as written), or None when that
    cannot be done: more than :data:`_MAX_LINKS` links (a loop, a long
    chain), more than :data:`_MAX_NAMES` parts, a NUL or a character with
    no UTF-8 form (``ValueError``), a name the system cannot look at for
    any reason but its absence (``ENAMETOOLONG``, ``EACCES``), any other
    ``OSError``. A name kept as written there could be a link the kernel
    follows: past 4,096 bytes once resolved, a path written short (through
    a link to a long folder) cannot be looked at, and the kernel walks it
    all the same (attack 2).

    Not ``Path.resolve()``, since a session can plant links with one line:
    on Python 3.11 and 3.12 a loop or a long chain raised, and a raise lets
    the call through; 3.13 follows any number of links, so short lines of
    ``repos.yaml`` naming a long chain ran the guard out of its time
    (attack 1 of the planted-files task); and it keeps such a name as
    written."""
    try:
        text = os.fspath(path)
        if not text.startswith("/"):
            text = os.path.join(os.getcwd(), text)
        todo = text.split("/")[::-1]
        done = "/"
        links = names = 0
        while todo:
            name = todo.pop()
            names += 1
            if names > _MAX_NAMES:
                return None
            if name in ("", "."):
                continue
            if name == "..":
                done = os.path.dirname(done)
                continue
            here = os.path.join(done, name)
            try:
                is_link = stat.S_ISLNK(os.lstat(here).st_mode)
            except (FileNotFoundError, NotADirectoryError):
                is_link = False  # not there (yet): kept as written
            if not is_link:
                done = here
                continue
            links += 1
            if links > _MAX_LINKS:
                return None
            target = os.readlink(here)
            if target.startswith("/"):
                done = "/"
            todo += reversed(target.split("/"))
        return Path(done)
    except (OSError, ValueError):
        return None


def _skip_options(words: list[str], i: int, takes_value: set[str]) -> int:
    """Index of the first word at or after *i* that is not an option."""
    while i < len(words) and words[i].startswith("-"):
        i += 1
        if words[i - 1] == "--":
            break
        if words[i - 1] in takes_value:
            i += 1
    return i


#: GNU env's long options (coreutils 9.12, ``env --help``), each with
#: what a value given to it does: ``C`` moves the folder, ``S`` is a
#: command line, ``E`` a file of variables, ``-`` anything else, and None
#: for an option that takes no value (or only after ``=``). Like git,
#: env takes any unambiguous shortening of one (``--ch`` is ``--chdir``).
_ENV_LONG: dict[str, str | None] = {
    "--argv0": "-", "--chdir": "C", "--env0-from": "E",
    "--split-string": "S", "--unset": "-", "--ignore-environment": None,
    "--null": None, "--block-signal": None, "--default-signal": None,
    "--ignore-signal": None, "--list-signal-handling": None,
    "--debug": None, "--help": None, "--version": None}
#: env's short options that take a value (``-a``, ``-C``, ``-S``, ``-u``),
#: in a cluster too: ``-iCdir`` is ``-i -C dir``.
_ENV_SHORT_VALUES = "aCSu"


def _env_options(words: list[str], i: int) -> tuple[int, list[tuple[str, str]]]:
    """``(where the command after env begins, its options' values)``,
    env's own options starting at *i*. Each value comes as ``(what,
    value)``, *what* as in :data:`_ENV_LONG`. env stops at its first word
    that is not an option and after ``--``; an option env does not know
    makes it refuse to run anything, so the rest is read as the command,
    as before. A lone ``-`` (``-i``) ends them too, but this reads on
    past it: env would run a word starting with ``-`` after it as a
    program, and fail, and reading it as an option only finds more git.

    An ``-S`` string is split by env's rules (:func:`_env_split`) and its
    words go into *words* where it stood, as env puts them, to be read as
    more options and the command; one this guard cannot split comes as
    ``("?", string)``. env moves to its last ``-C`` folder only, from
    where it started: only that one is kept."""
    found: list[tuple[str, str]] = []
    while i < len(words) and words[i].startswith("-"):
        word = words[i]
        i += 1
        if word == "--":
            break
        what, value = None, ""
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            full = [o for o in _ENV_LONG if o.startswith(name)]
            what = _ENV_LONG[full[0]] if len(full) == 1 else None
            if what and not eq:
                value, i = (words[i] if i < len(words) else ""), i + 1
        else:
            for k, letter in enumerate(word[1:], 2):
                if letter in _ENV_SHORT_VALUES:
                    value = word[k:]
                    if not value:
                        value, i = (words[i] if i < len(words) else ""), i + 1
                    what = letter if letter in "CS" else "-"
                    break
        split = _env_split(value) if what == "S" else None
        if split is not None:
            words[i:i] = split
        elif what:
            found.append(("?" if what == "S" else what, value))
    last = [pair for pair in found if pair[0] == "C"][-1:]
    return i, [pair for pair in found if pair[0] != "C"] + last


#: Where env's ``-S`` splitting stops for good: the rest of the string
#: is dropped.
_ENV_END = object()


def _env_split(text: str) -> list[str] | None:
    """The words GNU env (coreutils 9.12, ``env.c``) makes of an ``-S``
    string, or None when this guard cannot know them: a ``${NAME}`` (env
    puts the variable's value there), or a string env refuses (an escape
    it does not know, an open quote). Its rules are not the shell's:
    blanks and ``\\_`` split words, ``#`` at the start of a word and
    ``\\c`` end the string, a backslash in single quotes escapes only
    ``\\`` and ``'``."""
    words: list[str] = []
    word: list[str] | None = None
    quote, i = "", 0
    while i < len(text):
        c, nxt = text[i], text[i + 1:i + 2]
        i += 1
        if c in "'\"" and quote in ("", c):
            quote = "" if quote else c
            word = word if word is not None else []
            continue
        if c in " \t\n\v\f\r" and not quote:
            if word is not None:
                words.append("".join(word))
            word = None
            continue
        if c == "#" and word is None and not quote:
            break
        if c == "$" and quote != "'":
            return None
        if c == "\\" and not (quote == "'" and nxt not in ("\\", "'")):
            i += 1
            got = _env_escape(nxt, quote)
            if got is None:
                return None
            if got is _ENV_END:
                break
            if got == "" and word is not None:  # \_ outside double quotes
                words.append("".join(word))
                word = None
                continue
            if got == "":
                continue
            c = got
        word = word if word is not None else []
        word.append(c)
    else:
        if quote:
            return None
    if word is not None:
        words.append("".join(word))
    return words


def _env_escape(letter: str, quote: str) -> str | object | None:
    """What env's ``-S`` makes of a backslash before *letter* inside
    *quote*: a character, ``""`` for a word break, :data:`_ENV_END`, or
    None where env refuses the string."""
    if letter in "\"#$'\\" and letter:
        return letter
    if letter == "_":
        return " " if quote == '"' else ""
    if letter == "c":
        return None if quote == '"' else _ENV_END
    return {"f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}.get(letter)


def _maybe_nothing(word: str) -> bool:
    """Whether *word* is only substitutions (a backtick's, as the word it
    leaves, or ``$(...)`` ones), whose output may be nothing: bash then
    runs the next word."""
    k = 0
    while word.startswith("$(", k):
        end = _substitution_end(word, k + 2)
        if end is None:
            return False
        k = end + 1
    return len(word) > 1 and word[0] == word[-1] == "`" or 0 < k == len(word)


def _command_words(words: list[str],
                   env_values: list[tuple[str, str]] | None = None,
                   ) -> tuple[list[str], list[str]]:
    """``(lead, command)``: *words* split where the command that actually
    runs begins. The lead is its leading keywords (``function NAME`` and
    ``coproc [NAME]`` too), substitutions where the name goes
    (:func:`_maybe_nothing`), ``NAME=value`` assignments and wrappers
    (``env``, ``timeout 5``, ``xargs -I{}``, ...) with their options; an
    ``env -S`` string's words take its place. The values of ``env``'s
    options are added to *env_values*, when given."""
    words = list(words)
    i = 0
    while i < len(words):
        name = os.path.basename(words[i])
        if (words[i] in _KEYWORDS or _maybe_nothing(words[i])
                or _ASSIGNMENT.match(words[i])):
            i += 1  # (a substitution's output may be nothing: read on)
        elif words[i] == "function":  # `function NAME { body`: the body
            i += 2
        elif words[i] == "coproc":  # `coproc [NAME compound-command]`
            # (`[[ ... ]]` and `(( ... ))` are some; quotes are gone, so a
            # quoted `'[['` looks like one: a NAME that is no plain name or
            # would run something is read as the command, `coproc sudo [[
            # -n x ]]` and `coproc $S '[['` refused)
            then = words[i + 2:i + 3]
            named = then and (then[0] in _COMPOUND or then[0] == "[["
                              or then[0].startswith("(("))
            i += 2 if named and _is_name(words[i + 1]) and (
                words[i + 1] not in _RUNNERS) else 1
        elif name == "env":
            i, found = _env_options(words, i + 1)
            if env_values is not None:
                env_values += found
        elif name in _WRAPPERS:
            j = _skip_options(words, i + 1, _WRAPPERS[name])
            if name == "command" and {"-v", "-V"} & set(words[i + 1:j]):
                return words, []  # `command -v sudo` only looks it up
            i = j + _WRAPPER_ARGS.get(name, 0)
            if name == "flock" and words[i:i + 1] in (["-c"], ["--command"]):
                words[i:i + 1] = ["sh", "-c"]
        else:
            break
    return words[:i], words[i:]


#: bash's long options (shell.c's ``long_args``), which it reads before
#: the short ones, with one dash or two (``-login`` is ``--login``): True
#: for one that takes the next word.
_SHELL_LONG_OPTIONS = {
    "debug": False, "debugger": False, "dump-po-strings": False,
    "dump-strings": False, "help": False, "init-file": True, "login": False,
    "noediting": False, "noprofile": False, "norc": False, "posix": False,
    "pretty-print": False, "protected": False, "rcfile": True,
    "restricted": False, "verbose": False, "version": False, "wordexp": False,
}


def _unseen_script(path: str) -> bool:
    """Whether a shell given the script or startup file *path* reads it
    where this guard cannot see: a file descriptor, by a path as written
    with a part ``fd``, ``stdin``, ``stdout`` or ``stderr``
    (``/dev/fd/3``, ``../../dev/fd/3``, ``/dev/stdout``) or starting in
    ``/proc`` (``/proc/self/root/dev/fd/3``), or a process substitution
    (``bash <(...)``). A script path to its own stdin (``/dev/stdin``,
    ``/dev/fd/0``) is read as fed before this is asked
    (:func:`_shell_scripts`). A plain file is out of this guard's reach,
    and so is a path the shell builds as it runs (``$p``, a brace, a
    ``cd /dev/fd`` before ``bash 3``)."""
    if path.startswith(("<(", ">(")):
        return True
    parts = os.path.normpath(path).split("/")
    parts = parts[1:] if parts[:2] == ["", ""] else parts  # (`//proc` is /proc)
    return (not {"fd", "stdin", "stdout", "stderr"}.isdisjoint(parts)
            or parts[:2] == ["", "proc"])


def _shell_scripts(args: list[str], fed: list[str | None],
                   startup: bool = False) -> tuple[list[str], bool]:
    """``(the command lines a shell given *args* (the words after its
    name) runs that this guard can read, whether it reads more from a
    standard input this guard cannot see)``: the string of ``bash -c
    '...'`` (``-c`` alone or in a cluster such as ``-lc``), or, for one
    that reads its commands from its standard input (``-s``, no script
    file, or one named ``stdin`` or ``0``: ``/dev/stdin``,
    ``/dev/./stdin``, ``/proc/self/fd/0``), the heredocs and
    here-strings fed to it (*fed*); with none, or one that holds a
    substitution (None), its input comes from a pipe, a file, a moved fd
    (``3<<EOF 0<&3``), a heredoc given to a group around it or a
    program's output. So does a script, an ``--rcfile`` or an
    ``--init-file`` read from another file descriptor
    (:func:`_unseen_script`), and any shell that runs something when
    *startup* (a ``BASH_ENV`` or ``ENV`` on the line that does).
    Options go as bash's own scan takes them: its long
    ones first (:data:`_SHELL_LONG_OPTIONS`), then a cluster's letters in
    order, ``-``/``+`` alike (``+c`` is ``-c``), each ``o``/``O`` taking
    the next word (``-euo pipefail``). One left in noexec mode (``-n``,
    ``-o noexec``; the last ``-``/``+`` wins) runs nothing, unless it is
    interactive (``-i``), which ignores it (measured, bash 5.3)."""
    i = 0
    while i < len(args) and args[i][:1] == "-":
        name = args[i][1:]
        name = name[1:] if name[:1] == "-" and name[1:] else name
        if name not in _SHELL_LONG_OPTIONS:
            break
        if name in ("help", "version"):
            return [], False  # it prints and runs nothing
        if _SHELL_LONG_OPTIONS[name]:  # `--rcfile FILE`, `--init-file FILE`
            startup |= any(map(_unseen_script, args[i + 1:i + 2]))
        i += 1 + _SHELL_LONG_OPTIONS[name]
    has_c = has_s = noexec = interactive = False
    while i < len(args) and args[i][:1] in ("-", "+"):
        flag = args[i]
        i += 1
        if flag in ("-", "--"):  # the end of the options
            break
        # (A long one here, after a short one, makes bash refuse the line.)
        has_c |= "c" in flag
        has_s |= "s" in flag
        interactive |= flag[0] == "-" and "i" in flag
        for letter in flag[1:]:
            value: list[str] = []
            if letter in "oO":
                value, i = args[i:i + 1], i + 1
            if letter == "n" or (letter, value) == ("o", ["noexec"]):
                noexec = flag[0] == "-"
    if noexec and not interactive:
        return [], False  # it reads the commands and runs none
    if has_c:
        return args[i:i + 1], startup
    if (has_s or i >= len(args)  # (`-o` may be the last word)
            or os.path.basename(args[i]) in ("stdin", "0")):
        return ([f for f in fed if f is not None],
                not fed or None in fed or startup)
    return [], _unseen_script(args[i]) or startup


# ------------------------------------------------------------ git

#: git's global options that take a separate value (git 2.56.1: each
#: made ``git <option> <value> version`` print the version; git takes no
#: shortening of these).
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                      "--config-env", "--attr-source", "--shallow-file"}
_COMMIT_VALUE_OPTIONS = {
    "--message", "--file", "--author", "--date", "--template", "--trailer",
    "--fixup", "--squash", "--reuse-message", "--reedit-message", "--cleanup",
    "--pathspec-from-file",
}
#: git push's long options that take a value (``git push -h``). git takes
#: any shortening of one too (``--rep x`` is ``--repo x``), so the push
#: reads them with ``abbrev``: a value read as the destination would let
#: ``git push --rece origin <URL>`` past the destination check.
_PUSH_VALUE_OPTIONS = {"--push-option", "--repo", "--receive-pack", "--exec"}
_CONFIG_VALUE_OPTIONS = {"--file", "--blob", "--type", "--default",
                         "--comment", "--value", "--url"}
#: ``git config`` actions that never write: the old option forms (and
#: any shortening of them) and the new subcommands.
_CONFIG_READ_FLAGS = ("--get", "--list", "--unset", "--remove-section",
                      "--rename-section", "--edit")
_CONFIG_READ_SUBCOMMANDS = {"get", "list", "unset", "rename-section",
                            "remove-section", "edit"}
#: The settings that say where a push goes, lowercased (git's section and
#: key names ignore case): a remote's address, a rewrite of addresses,
#: which remote a push defaults to, a file of more settings, and how a
#: push connects: the program, a proxy, and the TLS checks a proxy would
#: need turned off to read the push and the login sent with it.
_ROUTE_SETTINGS = re.compile(
    r"remote\..+\.(?:url|pushurl|proxy\w*)"
    r"|url\..+\.(?:insteadof|pushinsteadof)"
    r"|remote\.pushdefault|branch\..+\.(?:remote|pushremote)"
    r"|include\.path|includeif\..+\.path|core\.(?:sshcommand|gitproxy)"
    r"|http\.(?:.+\.)?(?:proxy|ssl|curlopt)\w*", re.S)
#: Variables that, set for a push, change which repository or settings it
#: reads, how it connects, or which programs it runs (any ``GIT_CONFIG*``
#: and ``GIT_SSL_*`` too; the proxy names in both cases, as curl reads
#: both; the CA files a TLS check trusts, ``SSL_CERT_*`` too).
_ROUTE_VARIABLES = frozenset({
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_SSH", "GIT_SSH_COMMAND", "HOME",
    "XDG_CONFIG_HOME", "GIT_PROXY_COMMAND", "GIT_SSL_NO_VERIFY",
    "GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "GIT_EXEC_PATH", "PATH",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "http_proxy", "HTTP_PROXY",
    "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "CURL_CA_BUNDLE",
    "NIX_SSL_CERT_FILE"})
#: Name starts of more such variables.
_ROUTE_PREFIXES = ("GIT_CONFIG", "GIT_SSL_", "SSL_CERT_")
_TAG_VALUE_OPTIONS = {"--message", "--file", "--local-user", "--trailer",
                      "--cleanup"}
#: ``git tag`` options that list, delete or verify tags instead of making
#: one (git's docs: each filter "implies --list").
_TAG_NOT_MAKING = {"-l", "--list", "-d", "--delete", "-v", "--verify",
                   "--contains", "--no-contains", "--merged", "--no-merged",
                   "--points-at"}
_ADD_VALUE_OPTIONS = {"--chmod", "--pathspec-from-file"}
_NO_VERIFY = "--no-verify skips the checks that guard every commit"
_BLANKET_ADD = ("add files by name: a blanket add sweeps in other sessions' "
                "untracked work")
_FORCE = "force-pushing is never done by an agent"
_EVERY_BRANCH = "'git push {flag}' pushes every branch, main included"
_EVERY_TAG = ("'git push {flag}' pushes tags in bulk, and a pushed tag can "
              "start a release: push the one tag by name")
_DELETE = "'git push {flag}' deletes branches or tags on the remote"
#: git push options an agent never uses, with the reason. git takes any
#: unambiguous prefix of a long option and refuses an ambiguous one, and
#: no other push option is a prefix of these names (the suite checks that
#: against the git it runs on), so every prefix of one is refused: ``--m``
#: is ``--mirror`` to git, ``--d`` is refused here and by git alike.
_PUSH_REFUSED = {
    "-f": _FORCE, "--force": _FORCE, "--force-with-lease": _FORCE,
    "--force-if-includes": _FORCE,
    "--all": _EVERY_BRANCH, "--branches": _EVERY_BRANCH,
    "--mirror": _EVERY_BRANCH,
    "--tags": _EVERY_TAG, "--follow-tags": _EVERY_TAG,
    "-d": _DELETE, "--delete": _DELETE, "--prune": _DELETE,
    "--no-verify": _NO_VERIFY,
}


#: One ``-c``/``--config-env`` setting on git's command line: ``(key, value
#: or None, as written)``. None is "true" for ``-c key`` and "not known"
#: for ``--config-env``, whose value is in a variable this guard does not
#: read (it is written as its key alone). ``--git-dir`` and ``--exec-path`` come as settings of that name.
_Setting = tuple[str, str | None, str]


def _git_args(
    tokens: list[str],
) -> tuple[list[str], list[str], list[_Setting]]:
    """``(arguments after git's global options, its ``-C`` folders in
    order, its settings)`` of the git invocation *tokens* (``git`` and
    its words: :func:`_git_readings`). git splits ``-c key=value`` at the
    first ``=`` (a value may hold one) and ``--config-env key=VAR`` at the
    last (a key may hold one: ``url.<base>.insteadOf``). The other global
    options and their values are skipped."""
    settings: list[_Setting] = []
    folders: list[str] = []
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        word, has_next = tokens[i], i + 1 < len(tokens)
        option, eq, value = word.partition("=")
        if option == "--config-env" and (eq or has_next):
            spec = value if eq else tokens[i + 1]
            key = spec.rpartition("=")[0] or spec
            settings.append((key, None, key))
        elif word == "-c" and has_next:
            key, eq, value = tokens[i + 1].partition("=")
            settings.append((key, value if eq else None, tokens[i + 1]))
        elif option == "--git-dir" or (option == "--exec-path" and eq):
            settings.append((option, None, word))
        elif word == "-C" and has_next:
            folders.append(tokens[i + 1])
        i += 2 if word in _GIT_VALUE_OPTIONS else 1
    return tokens[i:], folders, settings


#: How git reads a boolean setting's "no" (``-c key=`` is false too).
_GIT_FALSE = {"false", "no", "off", "0", ""}


#: Settings that widen what a push sends: the branches a bare push takes
#: and where it sends them (``push.default``, any value: a write of one
#: is asked about; on a push's own line only :data:`_SAFE_PUSH_DEFAULTS`
#: pass).
_WIDENING = re.compile(r"remote\..+\.push|branch\..+\.merge|push\.default",
                       re.S)
#: The ``-c`` settings that turn a push into one refused here: the
#: lowercased key's pattern, and what the setting does.
_PUSH_SETTINGS = (
    (re.compile(r"push\.followtags"), True,
     "turns on --follow-tags, which pushes tags in bulk, and a pushed tag "
     "can start a release: push the one tag by name"),
    (re.compile(r"remote\..+\.mirror", re.S), True,
     "turns on --mirror, which pushes every branch, main included"),
    (_ROUTE_SETTINGS, False,
     "changes where the push goes: push to a remote this repository "
     "already has, as its settings say"),
    (_WIDENING, False,
     "changes which branches the push sends and where (main among "
     "them, maybe): name the branch on the push instead"),
)
#: The ``push.default`` values that push only the branch checked out, to
#: its own name (``matching`` pushes every branch the remote has, main
#: too; ``upstream`` pushes to whatever branch this one tracks).
_SAFE_PUSH_DEFAULTS = {"simple", "current", "nothing"}


def _push_setting_violation(settings: list[_Setting]) -> str | None:
    """Why a setting among *settings* (:func:`_git_args`), a
    ``--git-dir`` or an ``--exec-path``, makes a push refused here, or
    None. git's section and key names ignore case. Only a yes/no setting
    is off when set to a "no"; an address is an address whatever it
    says."""
    for key, value, written in settings:
        if key == "--git-dir":
            return ("'--git-dir' makes the push read another repository's "
                    "remotes: push from the repository's own folder "
                    "(`git -C <path> push`)")
        if key == "--exec-path":
            return ("'--exec-path' makes the push run programs from another "
                    "folder: push without it")
        if key.lower() == "push.default":
            if (value or "").lower() in _SAFE_PUSH_DEFAULTS:
                continue
            return (f"the setting '{written}' makes a push send other "
                    f"branches than the one checked out (main among them, "
                    f"maybe): push without it, naming the branch")
        for pattern, yes_no, does in _PUSH_SETTINGS:
            if yes_no and value is not None and value.lower() in _GIT_FALSE:
                continue
            if pattern.fullmatch(key.lower()):
                # (an address may hold a password: name its key only)
                shown = written if yes_no else written.partition("=")[0]
                return f"the setting '{shown}' {does}"
    return None


def _push_lead_violation(lead: list[str], state: dict,
                         env_values: list[tuple[str, str]]) -> str | None:
    """Why what runs a push (*lead*: the assignments and wrappers before
    ``git``, and the assignments among its words that keyword mode would
    take out; *env_values*: its ``env`` options' values), what runs the
    ``bash -c`` around it (``state["outer"]``), or a variable set earlier
    on the line, makes it refused here, or None. ``xargs`` adds
    arguments this guard cannot read, the destination among them, and
    ``env --env0-from`` variables."""
    leads = [(lead, env_values), *state["outer"]]
    words = [w for each, _ in leads for w in each]
    if any(os.path.basename(word) == "xargs" for word in words):
        return ("a push through xargs takes its arguments from input this "
                "guard cannot read: write them out")
    if any(what == "E" for _, values in leads for what, _ in values):
        return ("a push through 'env --env0-from' takes variables from a "
                "file this guard cannot read: set them on the line")
    assigned = {w.partition("=")[0].rstrip("+") for w in words
                if _ASSIGNMENT.match(w)}
    for name in sorted(assigned | state["exported"]):
        if name in _ROUTE_VARIABLES or name.startswith(_ROUTE_PREFIXES):
            return (f"'{name}' set for a push changes which repository or "
                    f"settings it reads, or how it connects, so where it "
                    f"goes cannot be checked: push without it")
    return None


def _new_tags(args: list[str]) -> set[str]:
    """Every name ``git tag <args>`` may make: all its positionals (the
    commit after the name too, and a value whose option was shortened
    past this guard's reading, ``--mess``), or none when it lists,
    deletes or verifies tags instead. More names only refuse more."""
    flags, names = _options(args, "mFu", _TAG_VALUE_OPTIONS)
    if any(flag.partition("=")[0] in _TAG_NOT_MAKING for flag in flags):
        return set()
    return set(names)


def _options(
    args: list[str], takes_value: str = "", long_values: set[str] | None = None,
    ends_cluster: str | None = None, abbrev: bool = False,
) -> tuple[list[str], list[str]]:
    """``(flags, positionals)`` of a git subcommand's *args*.

    A short cluster is split (``-fu`` -> ``-f -u``) up to a letter in
    *ends_cluster* (default *takes_value*), whose value is the rest of the
    token. A short option in *takes_value* or a long one in *long_values*
    written alone takes the next argument as its value; values are
    neither flags nor positionals. With *abbrev*, so does any shortening
    of a long one (git's rule; an ambiguous one git refuses, so taking a
    value for it costs nothing), and the flag is kept as ``--opt=value``.
    Everything after ``--`` is positional.
    """
    long_values = long_values or set()
    ends_cluster = takes_value if ends_cluster is None else ends_cluster
    flags: list[str] = []
    positional: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            positional += args[i:]
            break
        if arg.startswith("--"):
            if abbrev and "=" not in arg and len(arg) > 2 and i < len(args) \
                    and any(o.startswith(arg) for o in long_values):
                flags.append(f"{arg}={args[i]}")
                i += 1
                continue
            flags.append(arg)
            i += arg in long_values
        elif arg.startswith("-") and len(arg) > 1:
            for k, letter in enumerate(arg[1:], 2):
                flags.append("-" + letter)
                if letter in ends_cluster:
                    i += k == len(arg) and letter in takes_value
                    break
        else:
            positional.append(arg)
    return flags, positional


def _abbrev(flags: list[str], full: str, shortest: str) -> bool:
    """Whether *flags* holds the long option *full*, or a shortening git
    accepts for it (git takes any unambiguous prefix: ``--amen`` is
    ``--amend``). *shortest* is the shortest prefix treated as *full*;
    a value after ``=`` is ignored."""
    for flag in flags:
        name = flag.partition("=")[0]
        if name.startswith("--") and len(name) >= len(shortest) \
                and full.startswith(name):
            return True
    return False


def _magic(spec: str) -> tuple[str, bool]:
    """``(path, is_exclude)`` of a pathspec: its ``:`` magic (``:/x``,
    ``:!x``, ``:(top,glob)x``) taken off. A plain path comes back as is."""
    if not spec.startswith(":"):
        return spec, False
    long_form = re.match(r":\(([^)]*)\)(.*)", spec, re.S)
    if long_form:
        words = {w.strip() for w in long_form.group(1).split(",")}
        return long_form.group(2), "exclude" in words
    short = re.match(r":([/!^]*):?(.*)", spec, re.S)
    return short.group(2), bool(set(short.group(1)) & set("!^"))


def _blanket(spec: str) -> bool:
    """Whether pathspec *spec* names a whole tree: ``.``, ``..``, ``*``,
    ``:/``, ``:(top)``, or one of those under a path that adds nothing
    (``./``, ``src/..``)."""
    parts = os.path.normpath(_magic(spec)[0] or ".").split(os.sep)
    return all(p in (".", "..", "*", "**") for p in parts)


def _add_violation(args: list[str]) -> str | None:
    flags, specs = _options(args, "", _ADD_VALUE_OPTIONS)
    included = [s for s in specs if not _magic(s)[1]]
    if any(_blanket(s) for s in included) or (specs and not included):
        return _BLANKET_ADD  # (exclude-only pathspecs add everything else)
    whole_tree = ({"-A", "-u"} & set(flags)
                  or _abbrev(flags, "--all", "--al")
                  or _abbrev(flags, "--no-ignore-removal", "--no-ignore-r")
                  or _abbrev(flags, "--update", "--up"))
    from_file = any(f.startswith("--pathspec-from-file") for f in flags)
    if not specs and not from_file and whole_tree:
        return _BLANKET_ADD
    return None


def _commit_violation(args: list[str]) -> str | None:
    flags, specs = _options(args, "mFCct", _COMMIT_VALUE_OPTIONS, "mFCctSu")
    if "-n" in flags or _abbrev(flags, "--no-verify", "--no-v"):
        return _NO_VERIFY
    if _abbrev(flags, "--amend", "--am"):
        return "make a new commit instead of amending"
    if {"-a", "--all"} & set(flags) or any(_blanket(s) for s in specs):
        return ("commit what you staged by name: 'commit -a' or a whole-tree "
                "pathspec sweeps in other sessions' edits")
    return None


def _git_out(repo: Path, *args: str) -> str:
    """What ``git -C <repo> <args>`` prints, or "" when it cannot run
    (no git, too slow, a NUL in a path). A ref name need not be UTF-8:
    undecodable bytes are kept as surrogates. Neither may raise, which
    would let the whole line through."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True,
            encoding="utf-8", errors="surrogateescape", timeout=5, check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return proc.stdout


def current_branch(repo: Path) -> str | None:
    """The checked-out branch in *repo*, or None (detached, not a repo,
    no git, or too slow)."""
    return _git_out(repo, "symbolic-ref", "--short", "-q", "HEAD").strip() or None


def local_tags(repo: Path) -> set[str]:
    """The tag names in *repo*; empty when git cannot say."""
    return set(_git_out(repo, "for-each-ref", "--format=%(refname:strip=2)",
                        "refs/tags").split())


def local_branches(repo: Path) -> set[str]:
    """The branch names in *repo*; empty when git cannot say."""
    return set(_git_out(repo, "for-each-ref", "--format=%(refname:strip=2)",
                        "refs/heads").split())


def remotes(repo: Path) -> set[str]:
    """The remote names *repo* has an address for: a ``remote.<name>.url``
    or ``pushurl`` in its settings. Not ``git remote``'s list, which
    counts any ``remote.<name>.*`` line: for a name with no address git
    takes the name itself as the address, so one ``git config
    remote.<URL>.fetch x`` would make a URL "a remote the repository
    has". Empty when git cannot say, so no push passes."""
    out = _git_out(repo, "config", "--name-only", "--get-regexp",
                   r"^remote\..*\.(url|pushurl)$")
    return {key[len("remote."):key.rindex(".")]
            for key in out.splitlines() if key.count(".") >= 2}


def common_dir(repo: Path) -> Path | None:
    """The git common folder of *repo*, resolved: one for a repository
    and all its worktrees. None when git cannot say (not a repository, no
    git, too slow, a folder git will not trust)."""
    out = _git_out(repo, "rev-parse", "--git-common-dir").rstrip("\n")
    return _resolved(repo / out) if out else None


def _refused_push_option(flag: str) -> str | None:
    name = flag.partition("=")[0]
    for option, why in _PUSH_REFUSED.items():
        if name == option or (name.startswith("--") and len(name) > 2
                              and option.startswith(name)):
            return why.format(flag=flag)
    return None


def _ref_name(side: str) -> tuple[bool, str]:
    """``(is_tag, name)`` of one side of a refspec, read the way git reads
    it: ``heads/main`` and ``refs/heads/main`` are ``main``, ``tags/v1``
    and ``refs/tags/v1`` the tag ``v1``."""
    for prefix, is_tag in (("refs/heads/", False), ("heads/", False),
                           ("refs/tags/", True), ("tags/", True)):
        if side.startswith(prefix):
            return is_tag, side[len(prefix):]
    return False, side


def _push_violation(args: list[str], repo: Path, state: dict) -> str | None:
    flags, specs = _options(args, "o", _PUSH_VALUE_OPTIONS, abbrev=True)
    return (_what_violation(flags, specs, repo, state)
            or _where_violation(_destination(flags, specs), repo, state))


def _destination(flags: list[str], specs: list[str]) -> str | None:
    """Where a push with *flags* and positionals *specs* says it goes:
    its first positional, else the last ``--repo`` (or a shortening of
    it, ``--rep``), else None (git takes it from the repository's own
    settings)."""
    if specs:
        return specs[0]
    named = None
    for flag in flags:
        name, eq, value = flag.partition("=")
        if eq and len(name) > 2 and "--repo".startswith(name):
            named = value
    return named


def _where_violation(dest: str | None, repo: Path, state: dict) -> str | None:
    """Why a push from *repo* to *dest* goes where the team does not
    push, or None: *repo* must be one of the team's own repositories, and
    a destination it names a remote that repository already has."""
    maybe = (f" (the push may run in {repo}: a folder change before it "
             f"may fail, be skipped or happen in a subshell; join them with "
             f"`&&`, or name the repository with `git -C <path> push`)"
             if state["several"] else "")
    if not _team_repository(repo, state):
        unread = ("" if state["team"].get("whole", True) else
                  f"; configs/repos.yaml could not be read in full (it is "
                  f"not a plain file, is over {REPOS_MAX // 1024} KiB or "
                  f"{REPOS_ENTRIES_MAX} entries, "
                  f"has a line that is not UTF-8 or a path whose links "
                  f"cannot be followed, or names a repository git was too "
                  f"slow to read), so a repository it names may be left "
                  f"out")
        return (f"push only from this team's own repositories (the team "
                f"root and the paths in configs/repos.yaml, their worktrees "
                f"included): {repo} is not one of them{unread}. If it is, "
                f"name it with `git -C <path> push`{maybe}")
    if dest is not None and dest not in remotes(repo):
        return (f"push only to a remote this repository already has, by "
                f"name (`git remote -v` lists them): '{_shown(dest)}' is not "
                f"one of them, and adding one needs the Operator{maybe}")
    return None


def _shown(address: str) -> str:
    """*address* fit for a message and the log: a URL's user and password
    (``https://user:token@host/...``) left out."""
    scheme, sep, rest = address.partition("://")
    host, slash, path = rest.partition("/")
    if not sep or "@" not in host:
        return address
    return f"{scheme}://...@{host.rpartition('@')[2]}{slash}{path}"


#: Seconds git is given, in all, to tell the folders of the team's
#: repositories for one command line (one run may take 5 s). A session can
#: plant a repository git hangs on (a FIFO as its ``HEAD`` or ``config``)
#: and name it in ``repos.yaml``: two of them held every push 10 s, and it
#: was refused.
_TEAM_SECONDS = 2.0


def _team_repository(repo: Path, state: dict) -> bool:
    """Whether *repo* is one of the team's own repositories: its git
    common folder is that of the team root or of a ``configs/repos.yaml``
    path (so a worktree of one counts, and a clone inside one does not).
    The team root is asked first, then a path that holds *repo*, then the
    rest in the file's order, and only until one matches; each once per
    command line, whatever number of times it is read (``state["team"]``).
    Once :data:`_TEAM_SECONDS` have gone, the rest count as not read
    (``team["whole"]``, which is kept for the message)."""
    here = common_dir(repo)
    if here is None:
        return False
    team = state["team"]
    if "roots" not in team:
        root = state["team_root"]
        if team_zone(root, Path.home()) is None:  # no team: none is its
            paths, team["whole"], root = [], True, None
        else:
            paths, team["whole"] = _repos_read(root)
        team["roots"] = list(dict.fromkeys([root, *paths]))
        team["dirs"] = {}
        team["until"] = time.monotonic() + _TEAM_SECONDS
    mine = _resolved(repo)
    roots = team["roots"]
    if roots[0] is None:
        return False
    holding = [r for r in roots[1:] if mine is not None and _inside(mine, r)]
    for root in dict.fromkeys([roots[0], *holding, *roots[1:]]):
        if root not in team["dirs"]:
            if time.monotonic() > team["until"]:
                team["whole"] = False
                return False
            team["dirs"][root] = common_dir(root)
        if team["dirs"][root] == here:
            return True
    return False


def _what_violation(flags: list[str], specs: list[str], repo: Path,
                    state: dict) -> str | None:
    """Why a push with *flags* and positionals *specs* sends what an
    agent never pushes, or None."""
    for flag in flags:
        reason = _refused_push_option(flag)
        if reason:
            return reason
    # `git push` / `git push <remote>` push the current branch; so does a
    # HEAD or @ refspec without a ':destination'. Every positional is
    # read as a refspec (the remote too): a remote named main is rare,
    # and erring that way is safe. The tag count skips it (n == 0: git's
    # first positional is the repository, --repo or not), so a remote
    # named `tag`, or named like a tag, is never read as one.
    from_head = len(specs) <= 1
    queried = False  # a refspec that asks the shell's folder for its branch
    tags, maybe_tags = 0, []
    words = iter(specs)
    for n, spec in enumerate(words):
        if n and spec == "tag":  # `git push origin tag v1` pushes refs/tags/v1
            spec = "refs/tags/" + next(words, "")
        if spec.startswith("+"):
            return "a '+refspec' is a force-push"
        if "*" in spec:
            return (f"the pattern refspec '{spec}' pushes every branch or tag "
                    f"it matches: name each one")
        src, colon, dst = spec.partition(":")
        if colon and not src:
            if not dst:
                return "a ':' refspec pushes every matching branch, main included"
            return f"'{spec}' deletes {dst} on the remote"
        if not colon and src in ("HEAD", "@"):
            from_head = True
            continue
        if n and _worked_out(spec):
            # Only a query of the checked-out branch is known, alone or
            # as the destination of a source written out. A destination
            # written out does not decide: `"$SRC:refs/heads/x"` deletes
            # x when $SRC is empty, and in `"$(echo HEAD:main)"` the
            # colon sits inside what the shell works out.
            if (_branch_query(dst) and not _worked_out(src)
                    if colon else _branch_query(src)):
                queried = True
                continue
            return (f"the shell works out the branch in '{spec}' (a `$`, "
                    f"a backtick, a wildcard or braces), so this guard "
                    f"cannot tell whether it is main: write the branch "
                    f"name, or HEAD")
        src_tag, src_name = _ref_name(src)
        dst_tag, dst_name = _ref_name(dst) if colon else (src_tag, src_name)
        if not dst_tag and dst_name in _PROTECTED_BRANCHES:
            return f"the Operator pushes {dst_name}, not an agent"
        if not n:
            continue
        if colon and dst.startswith("refs/"):  # a full name says what it is
            tags += dst_tag
        elif src_tag or dst_tag:
            tags += 1
        elif src_name == src and not src.startswith("refs/"):
            maybe_tags.append(src)  # a bare name: a branch or a tag
    if tags < 2 <= tags + len(maybe_tags):
        made = state["new_tags"].intersection(maybe_tags)
        if made:  # a bare name that is a branch goes as the branch
            made -= local_branches(repo)
        known = local_tags(repo) | made
        tags += sum(name in known for name in maybe_tags)
    if tags > 1:
        return ("push one tag at a time, by name: a pushed tag can start a "
                "release")
    if (from_head or queried) and state["switched"]:
        return ("push in its own command after switching branches, or name "
                "the branch explicitly")
    # `$(git branch --show-current)` runs in the shell's folder, which a
    # `git -C` push does not change: that is the branch it names. Or in an
    # outer shell's, which may expand it first (`bash -c "... $(...)"`).
    queried_in = [*state["here"], *(f for h in state["outer_here"] for f in h)]
    for folder in [repo] * from_head + queried_in * queried:
        if folder is None:
            return ("this guard cannot follow the folder the shell is in, so "
                    "it cannot tell which branch the branch query names: "
                    "write the branch name")
        branch = current_branch(folder)
        if branch in _PROTECTED_BRANCHES:
            return f"the Operator pushes {branch}, not an agent"
    return None


#: What makes the shell work out a word: a variable or substitution, a
#: wildcard (git takes none of them in a branch name, and ``*`` is a
#: pattern refspec).
_WORKED_OUT = frozenset("$`?[")


def _worked_out(spec: str) -> bool:
    """Whether the shell or git works out what the refspec *spec*
    names: a variable, a substitution or a wildcard (:data:`_WORKED_OUT`),
    braces bash may expand (``ma{i,}n`` is main and man; ``{a..c}``), or
    git's ``@{...}`` with no destination written out to decide (``@{-1}``
    is the branch checked out before). ``v1^{}:x``, ``HEAD@{0}:x`` and
    ``feat{x}`` are written out."""
    if not _WORKED_OUT.isdisjoint(spec):
        return True
    src, colon, dst = spec.partition(":")
    return "{" in spec and ("," in spec or ".." in spec
                            or "@{" in (dst if colon else src))


#: Commands that print the checked-out branch (with or without
#: ``2>/dev/null`` after them).
_BRANCH_QUERIES = (
    ["git", "branch", "--show-current"],
    ["git", "rev-parse", "--abbrev-ref", "HEAD"],
    ["git", "symbolic-ref", "--short", "HEAD"],
    ["git", "symbolic-ref", "--short", "-q", "HEAD"],
    ["git", "symbolic-ref", "-q", "--short", "HEAD"],
)


def _branch_query(word: str) -> bool:
    """Whether *word* is exactly a substitution of a command that prints
    the checked-out branch (:data:`_BRANCH_QUERIES`): ``$(...)`` or a
    backtick."""
    if word[:2] == "$(" and word[-1:] == ")":
        inner = word[2:-1]
    elif len(word) > 1 and word[0] == word[-1] == "`":
        inner = word[1:-1]
    else:
        return False
    return _queries_branch(inner)


def _queries_branch(command: str) -> bool:
    """Whether *command* prints the checked-out branch, and only that."""
    words = command.split()
    if words[-1:] == ["2>/dev/null"]:
        words.pop()
    elif words[-2:] == ["2>", "/dev/null"]:
        del words[-2:]
    return words in _BRANCH_QUERIES


def _git_violation(sub: str, rest: list[str], repo: Path | None,
                   settings: list[_Setting], state: dict, lead: list[str],
                   env_values: list[tuple[str, str]]) -> str | None:
    if sub == "switch" or (sub == "checkout" and "--" not in rest):
        state["switched"] = True
    elif sub == "tag":
        state["new_tags"] |= _new_tags(rest)
    elif sub == "commit":
        return _commit_violation(rest)
    elif sub == "push":
        flags = _options(rest, "o", _PUSH_VALUE_OPTIONS, abbrev=True)[0]
        if {"-h", "--help"} & set(flags):
            return None  # git prints its usage and pushes nothing (measured)
        return (_push_setting_violation(settings)
                or _push_lead_violation(lead, state, env_values)
                or _push_violation(rest, repo, state))
    elif sub in ("merge", "rebase", "am"):
        if _abbrev(_options(rest)[0], "--no-verify", "--no-v"):
            return _NO_VERIFY
    elif sub in ("add", "stage"):
        return _add_violation(rest)
    elif sub == "remote":
        action = _options(rest)[1][:1]
        if action in (["add"], ["set-url"]):
            _ask(state, f"'git remote {action[0]}' makes an address a place "
                        f"pushes go")
    elif sub == "config":
        key = _config_route_write(rest)
        if key:
            _ask(state, f"'git config' setting {key} changes where pushes go")
    return None


def _ask(state: dict, reason: str) -> None:
    """Note that the command line needs the Operator's OK (the first
    reason is the one given), unless something on it is refused."""
    state["ask"] = state["ask"] or reason


def _config_route_write(args: list[str]) -> str | None:
    """The setting a ``git config <args>`` writes that says where pushes
    go (:data:`_ROUTE_SETTINGS`) or what they send (:data:`_WIDENING`), or
    None. A write is ``set``, or the old
    form with a value after the name; a doubt reads as a write, since a
    question too many costs less than an address let through."""
    flags, names = _options(args, "f", _CONFIG_VALUE_OPTIONS, abbrev=True)
    keys = [n for k, n in enumerate(names)
            if (_ROUTE_SETTINGS.fullmatch(n.lower())
                or _WIDENING.fullmatch(n.lower()))
            and not (n.lower() == "push.default"  # a value a push may take
                     and "".join(names[k + 1:k + 2]).lower()
                     in _SAFE_PUSH_DEFAULTS)]
    if not keys:
        return None
    if names[0] == "set":
        return keys[0]
    reads = any(f.partition("=")[0].startswith(_CONFIG_READ_FLAGS)
                for f in flags) or {"-l", "-e"} & set(flags)
    if reads or names[0] in _CONFIG_READ_SUBCOMMANDS or len(names) < 2:
        return None
    return keys[0]


def git_violation(command: str, cwd: Path | None = None,
                  team_root: Path | None = None) -> str | None:
    """Why *command* breaks a hard limit, or None (it may still need the
    Operator's OK: :func:`git_decision`)."""
    found = git_decision(command, cwd, team_root)
    return found[1] if found and found[0] == "deny" else None


def git_decision(command: str, cwd: Path | None = None,
                 team_root: Path | None = None) -> tuple[str, str] | None:
    """``("deny", why)`` when *command* breaks a hard limit, ``("ask",
    why)`` when it needs the Operator's OK, else None. *cwd* is where it
    starts; a push is judged in every folder the line may have moved it
    to by then (:func:`_violation`). *team_root* (default *cwd*) is the
    team whose repositories a push may run in.

    The line is read twice: the second time, what the first learned of
    its variables and functions is known from the start (:data:`_LEARNED`),
    so a value given later on the line counts too (a loop's next pass, a
    function called after it: ``g=ls; f() { $g ...; }; g=git; f``); and
    again while a reading adds to the line's marks (three at most), since a
    mark may change how the words before it read. A refusal or a question
    from any reading stands. A line that gives
    no variable a value and defines no function is read once."""
    if "\0" in command:  # (a path holding one raised: the line went through)
        return "deny", _HOLDS_NUL
    try:
        command.encode("utf-8")
    except UnicodeEncodeError:  # (`~` and such a character raised too)
        return "deny", _NOT_UTF8
    for lookahead in (*_LOOKAHEADS, _split, _names_in, _spelled):
        lookahead.cache_clear()
    cwd = cwd or Path.cwd()
    plain = _plain(command)
    learned: dict = {"values": {}, "functions": set(), "cased": set(),
                     "emptied": set(), "marks": set(),
                     "set_names": ({"IFS"} if "IFS" in plain
                                   or _ANSI_QUOTE.search(command) else set())}
    asked = None
    first = True
    team: dict = {}  # (what _team_repository learns: the same each reading)
    while True:
        state = {"switched": False, "new_tags": set(), "exported": set(),
                 "ask": None, "team_root": team_root or cwd, "line": command,
                 "team": team,
                 "readings": 0, "waiting": 0,
                 "compound": False, "opaque": False,
                 "forms": {},
                 "several": False, "outer": [], "outer_here": [], "here": [],
                 "cdpath": "CDPATH" in plain or bool(
                     os.environ.get("CDPATH")),
                 "values": {k: list(v) for k, v in learned["values"].items()},
                 **{key: set(learned[key]) for key in _LEARNED}}
        try:
            reason = _violation(command, [cwd], state)
        except RecursionError:  # a raise would let the line through
            reason = ("this command line nests too deep for the guard to "
                      "read: write it out flat")
        except _MayBeAnything:
            reason = _MAY_BE_ANYTHING.format(n=_MAX_VALUES)
        if reason:
            return "deny", reason
        asked = asked or state["ask"]
        grew = first or state["marks"] > learned["marks"]
        first, learned = False, state
        if not grew or not any(learned[key] for key in ("values", *_LEARNED)):
            break  # another reading would be the same one (and ask git again)
    return ("ask", asked) if asked else None


class _MayBeAnything(Exception):
    """A variable given more values than this guard keeps is read where
    what it holds decides what runs (:func:`_mentions`)."""


#: Bash reads a NUL byte in a line it is fed as nothing, one typed into a
#: Claude Code call ran as a space (measured 2026-12-14), and a program's
#: arguments end at one: what runs cannot be told from the line.
_HOLDS_NUL = ("this command line holds a NUL byte, which the shell may "
              "read as nothing, a space or the line's end: take it out")
#: A character with no UTF-8 form (a lone surrogate) reaches the shell as
#: whatever the runtime makes of it (``EF BF BD``, ``ED A0 80``: bash ran
#: either), and made a path raise in this guard.
_NOT_UTF8 = ("this command line holds a character with no UTF-8 form (a "
             "lone surrogate), so what the shell is given cannot be told "
             "from it: take it out")


_MAY_BE_ANYTHING = (
    "this command line gives a variable more values than this guard keeps "
    "({n}), and reads it where the guard must know what it holds (as a "
    "command's name or an alias, as a git word before the subcommand, or "
    "on a line that feeds a shell commands the guard cannot see): give it "
    "{n} values at most, or split the line")


#: What the first reading of a line learns that the second starts with
#: (:func:`git_decision`), besides the values given to variables: the
#: functions defined on it, the names given a case attribute (``declare
#: -l``), the names a command sets (``read g``), those it only empties
#: (``local g``), and the marks of the whole line: ``CDPATH`` (it may move
#: a ``cd``) and ``@`` (it runs a positional parameter: :func:`_given`).
#: Not the names set for a push: one set later on the line is set after
#: the push.
_LEARNED = ("functions", "cased", "set_names", "emptied", "marks")


# ------------------------------------------------------------ folders
#
# A push is judged in the folder it runs in, and a line can move the
# shell before it: `cd x && git push`. The shell runs a `cd` or not, and
# it succeeds or fails, in ways a line cannot always show (`false && cd
# x; git push`), and the line can make the folder it then enters (`git
# clone ... x && cd x`), so the guard asks no file system. It keeps every
# folder the shell may be in: for the commands of an and-or list, where
# the list so far may have succeeded (`ok`, what a `&&` runs in) and
# where it may have failed (`bad`, what a `||` runs in). A folder it
# cannot know is None, and a push there needs `git -C <absolute path>`.

#: A ``cd`` after one of these runs in the shell itself, not in a pipe
#: (a subshell). One in the background is a subshell too, but the next
#: command, after a ``&``, may run in either folder anyway, as after a
#: ``|`` (:func:`_pick`): the old folder is never dropped there.
_SURE_BEFORE = {"", ";", "\n", "&&", "||", "&", "("}
#: Words that open a compound command or a function body: a ``cd`` after
#: one may run or not.
_COMPOUND = {"if", "then", "else", "elif", "while", "until", "for",
             "select", "do", "case", "{", "!", "function"}
#: Those whose body may run more than once, or later than it is written
#: (a function's), as does a function defined with ``name()``.
_REPEATING = {"while", "until", "for", "select", "function"}
#: Commands that may move the shell in ways this guard cannot read: they
#: run text as commands, now, on a signal, or as a later command's name.
#: A command whose name the shell works out (``$x``, a backtick, a brace)
#: counts too.
_OPAQUE = {"eval", "source", ".", "trap", "alias"}
_FOLDER_COMMANDS = {"cd", "pushd", "popd"}
#: A word the shell expands (a variable, a substitution, a glob, a brace)
#: names some folder other than itself.
_EXPANDS = frozenset("$`*?[{")
#: More folders than this on one line: read as "not known".
_MAX_FOLDERS = 16
_UNKNOWN_FOLDER = (
    "this guard cannot follow the folder this push runs in (after `cd -`, "
    "`popd`, a `$` or a wildcard in a path, CDPATH, a `cd` in a loop or a "
    "function, eval, source, trap or alias): name the repository with `git "
    "-C <absolute path> push`")

_Folders = list  # of Path | None, without repeats


def _union(*groups: _Folders) -> _Folders:
    found = list(dict.fromkeys(f for group in groups for f in group))
    return found if len(found) <= _MAX_FOLDERS else [None]


def _pick(ok: _Folders, bad: _Folders, before: str) -> _Folders:
    """Where a command after operator *before* may run."""
    found = ok if before == "&&" else bad if before == "||" else _union(ok, bad)
    return found or [None]


def _combine(ok: _Folders, bad: _Folders, before: str, done: _Folders,
             failed: _Folders) -> tuple[_Folders, _Folders]:
    """``(ok, bad)`` after a command after *before* that left the shell
    in *done* where it succeeded and in *failed* where it failed. One
    that a ``&&`` skips keeps the list failed; one a ``||`` skips, done."""
    if before == "&&":
        return done, _union(bad, failed)
    if before == "||":
        return _union(ok, done), failed
    return done, failed


def _moved(folder: Path | None, word: str) -> Path | None:
    """*folder* after a move to *word* (``git -C``, ``env -C``), or None
    when that cannot be known."""
    if not _EXPANDS.isdisjoint(word):
        return None
    path = _expand(word)
    if path.is_absolute():
        return path
    return None if folder is None else folder / path


def _chain(folder: Path | None, words: list[str]) -> Path | None:
    for word in words:
        folder = _moved(folder, word)
    return folder


def _cd_target(command: list[str], folder: Path | None,
               cdpath: bool) -> Path | None:
    """Where ``cd``/``pushd`` *command* takes the shell from *folder*, read
    the way bash reads it by default (``..`` drops the name before it, not
    the folder a link points to), or None when that cannot be known:
    ``popd``, ``cd -``, ``-P``, a ``pushd`` option, a name looked up in
    CDPATH. ``cd`` alone goes home."""
    name, args = command[0], command[1:]
    if name == "popd":
        return None
    if name == "pushd":
        if len(args) != 1 or args[0][:1] in ("-", "+"):
            return None
        word = args[0]
    else:
        i = 0
        while i < len(args) and args[i][:1] == "-" and args[i] != "-":
            i += 1
            if args[i - 1] == "--":
                break
            if not set(args[i - 1][1:]) <= set("Le@"):
                return None  # -P, or not an option of cd's
        rest = args[i:] or ["~"]
        if len(rest) != 1 or rest[0] == "-":
            return None
        word = rest[0]
    if cdpath and not (word.startswith(("/", "~", "./", "../"))
                       or word in (".", "..")):
        return None
    moved = _moved(folder, word)
    return None if moved is None else Path(os.path.normpath(moved))


def _repeats_a_move(items: list[_Item]) -> bool:
    """Whether *items* hold a loop or a function and a command that may
    move the shell: the move can then come before a push written ahead
    of it (``for x in a b; do git push ...; cd y; done``)."""
    repeats = moves = False
    for n, (kind, words, *_) in enumerate(items):
        if kind == "(" and items[n + 1:n + 2] and items[n + 1][0] == ")":
            repeats = True  # `name()`, a function
        prefix, command = _command_words(words)
        repeats |= any(w in _REPEATING for w in prefix + command[:1])
        moves |= bool(command) and (command[0] in _FOLDER_COMMANDS
                                    or command[0] in _OPAQUE)
    return repeats and moves


def _unkeyed(words: list[str]) -> tuple[list[str], list[str]]:
    """``(words, assignments)``: *words* with every ``NAME=value`` word
    after the first word that is not one taken out, and those taken out.
    That is how bash reads a command in keyword mode (``set -k``, ``shopt
    -so keyword``, and ways this guard does not follow: ``eval``, a
    trap, ``BASH_ENV``): ``timeout X=1 5 git push`` runs ``git push``
    with ``X`` set."""
    start = 0
    while start < len(words) and _ASSIGNMENT.match(words[start]):
        start += 1
    keyed = [w for w in words[start:] if _ASSIGNMENT.match(w)]
    rest = [w for w in words[start:] if not _ASSIGNMENT.match(w)]
    return words[:start] + rest, keyed


#: A line with a quote left open: bash runs the lines before it, which
#: this guard cannot cut out reliably.
_OPEN_QUOTE = ("this command line leaves a quote or a `$(` open, or one "
               "whose end this guard cannot find, so it cannot read the "
               "line (bash still runs the lines before it): close it, or "
               "write it plainer")
#: Why Claude Code's cloud work is refused (:func:`_cloud_claude`).
_CLOUD_CLAUDE = (
    "Claude Code's cloud review and cloud sessions (claude ultrareview, "
    "--cloud, --remote, --environment, --pool, --teleport, or a /ultrareview, "
    "/code-review ultra or /review ultra prompt) are not available to agents: "
    "they run in "
    "Anthropic's cloud on the Operator's account, outside this computer's "
    "checks, and bill it or post on GitHub as them. The Operator starts "
    "one by typing /code-review ultra in their own Claude Code session")
_ENV_SPLIT_UNKNOWN = (
    "env -S with a ${...} or a sequence env refuses: this guard cannot "
    "read what it runs: write the command out")
_STDIN_SHELL = (
    "a shell on this line reads its commands from where this guard cannot "
    "read them (a pipe, a file, a moved stdin, another file descriptor, "
    "or text a substitution prints into), and the line names git, sudo or claude, "
    "or may spell one: "
    "give the shell its commands as `bash -c '...'` or a heredoc whose "
    "EOF is quoted")
_WORKED_OUT_NAME = (
    "the shell works out a command's name here from text that names "
    "'{what}', or pieces that may spell it (git, sudo, a shell or a "
    "command that runs or sets others), so this guard cannot tell what "
    "runs: write the command out")
_ALIAS = (
    "an alias for '{what}' (git, sudo, a shell or a command that runs or "
    "sets others) hides what runs from this guard: write the command out")
#: A name found only inside a value (:class:`_Inside`). Fixed words: no
#: text from the line reaches a hook message, not even a variable's name.
_IFS_INSIDE = (
    "this command line may set IFS (it names or spells IFS, or holds a "
    "$'...'), so the shell may split a value at any character: a "
    "variable's value or a word with a substitution here, read as a "
    "command's name or one of git's own words, counts wherever git, sudo "
    "or another name this guard judges is inside it: set IFS in a "
    "separate Bash call, or write the command and its words out")
_MAYBE_GIT_WORD = (
    "this command may run git (the shell works out its name, or it is a "
    "function defined on this line), so the words after its name are read "
    "as git's, and one of them, worked out too, may name a git command "
    "this guard judges: write the program's name out (or the git command)")
_UNREAD_NAME = (
    "the shell works out a command's name here from a variable this line "
    "sets in a way this guard does not read (read, printf -v, mapfile and "
    "the like, an array with git or sudo among its words, or a value that "
    "reads such a variable), so it may be any command, and the line names "
    "git or sudo, or may spell one: write the command out (for an array, "
    "its words in place of it)")
#: What a command name the shell works out (from a substitution, or a
#: variable given a value on the line) or an alias must not turn into:
#: git, the privilege commands, shells, the setters, and the commands that
#: run text as commands. (Not env: its ``NAME=value`` words are read
#: wherever they come from, and the team scrubs environments that way.)
_RUNNERS = frozenset({"git", *_PRIVILEGE, *_SHELLS, *_SETTERS, "let",
                      "eval", "source", "alias", "trap", "exec", "xargs"})
#: ``[[``'s arithmetic tests: their operands are arithmetic, which may
#: set a variable (``[[ 1 -eq HOME=1 ]]``).
_ARITHMETIC_TESTS = {"-eq", "-ne", "-lt", "-le", "-gt", "-ge"}
#: Git and the privilege commands: what a line must not name beside a
#: value this guard cannot read (:func:`_set_unread`).
_PUSH_OR_SUDO = frozenset({"git", *_PRIVILEGE})
#: What a shell fed from a standard input this guard cannot see must not
#: find named on its line (:data:`_STDIN_SHELL`): git, the privilege
#: commands and ``claude`` (``echo 'claude ultrareview 12' | bash``).
_STDIN_JUDGED = frozenset({*_PUSH_OR_SUDO, "claude"})
_NAME_RUN = re.compile(r"[A-Za-z0-9_./+-]+")
_VARIABLE = re.compile(r"\$\{?[#!]?([A-Za-z_][A-Za-z0-9_]*)")
#: The ``-`` or ``+`` of ``${NAME:-...}``, which is no part of the name after
#: it (``${S:-sudo}``).
_DEFAULT = re.compile(r"(\$\{[!#]?(?:\w+|[@*])(?:\[[^]$]*\])?:?)[-+]")
#: Where a variable's value is read (``$NAME``, ``${...}``): no name there
#: is set.
_READS = re.compile(r"\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*")


_UNQUOTE = str.maketrans("", "", "\\'\"")


def _plain(text: str) -> str:
    """*text* with its quoting taken out, for every check that looks for a
    name in text as written (the marks for ``IFS`` and ``CDPATH``,
    :func:`_mentions`, :func:`_may_hide_a_limit`): a ``\\`` + newline
    first, then the ``$`` of bash's translated quote (``I$""FS`` is
    ``IFS``), then every ``\\``, ``'`` and ``"``. A check for a whole word
    also reads *text* without those two steps (:func:`_names_in`): a
    ``"`` may end a ``"..."`` (``"git$"x`` is ``git$x``), and in a
    variable's value a ``\\`` + newline is text."""
    return text.replace("\\\n", "").replace('$"', '"').translate(_UNQUOTE)


class _Inside(str):
    """A name :func:`_mentions` found only inside a value or a word with a
    substitution, on a line that may set ``IFS``: refused with
    :data:`_IFS_INSIDE` (:func:`_named`)."""


@_lookahead
def _names_in(text: str,
              names: frozenset[str]) -> tuple[str | None, str | None]:
    """``(the first of *names* that *text* names as a word, a path's last
    part (``git-<sub>`` counts as git), or that one of its blank-separated
    pieces may spell (:func:`_spelled`: ``g${e}it``; a blank in quotes
    splits too, as an unquoted ``$G`` splits there); the first of *names*
    anywhere inside it, but ``am``)``, each or None, with its quoting taken
    out, both ways (:func:`_plain`). Kept for the line (:data:`_lookahead`):
    the line's own text is read once, however many commands ask."""
    plain = _plain(text)
    inside = min((name for name in names if name != "am" and name in plain),
                 default=None)  # (`am` is in `dirname`, `name`, `team`)
    for reading in dict.fromkeys((plain, text.translate(_UNQUOTE))):
        for word in _NAME_RUN.findall(_DEFAULT.sub(r"\1 ", reading)):
            base = os.path.basename(word)
            if base in names:
                return base, inside
            if base.startswith("git-") and "git" in names:
                return "git", inside
        for piece in reading.split():
            spelled = _spelled(piece, names)
            if spelled:
                return spelled[0], inside
    return None, inside


def _named(what: str, message: str) -> str:
    """*message* about *what* (:func:`_mentions`), or :data:`_IFS_INSIDE`
    when it was found only inside a value on a line that may set IFS."""
    return _IFS_INSIDE if isinstance(what, _Inside) else message.format(
        what=what)


def _mentions(text: str, names: frozenset[str], state: dict,
              seen: set[str] | None = None, slot: bool = False) -> str | None:
    """The first of *names* that *text* names or spells (:func:`_names_in`),
    there or in a value given on this line to a variable it uses (``g=git;
    $g``, ``x=; G=su${x}do; $G``), or None; on a line that may set ``IFS``
    (:func:`git_decision`), anywhere inside what bash may split there at any
    character: such a value (``IFS=x; g=gitxpush; $g``), or *text* itself,
    a word in a name's place (*slot*) that holds a substitution
    (``$(echo gitxpush)``; bash never splits the text around one): then an
    :class:`_Inside`. A ``$'...'`` may spell anything: it counts as git. A
    variable given more values than this guard keeps (:func:`_give`) may
    hold anything: :class:`_MayBeAnything` is raised, and the line refused."""
    if _ANSI_QUOTE.search(text):
        return "git"
    named, inside = _names_in(text, names)
    if named:
        return named
    split = seen is not None or slot and ("$(" in text or "`" in text)
    if inside and split and "IFS" in state["set_names"]:
        return _Inside(inside)
    seen = set() if seen is None else seen
    # (both ways, as a name is: `echo $\\<newline>G | bash` reads $G)
    for name in _VARIABLE.findall(text) + _VARIABLE.findall(_plain(text)):
        if name not in seen:
            seen.add(name)
            values = state["values"].get(name, ())
            if len(values) > _MAX_VALUES:
                raise _MayBeAnything
            for value in values:
                found = _mentions(value, names, state, seen)
                if found:
                    return found
    return None


def _pattern(word: str) -> list[str] | None:
    """The last path part of *word*, a command's name or a name a setter
    is given, as a wildcard pattern: each expansion (a variable, a
    substitution, a ``${...}``, a backtick, a brace group to its own
    ``}``, which may hold a ``/``) and each ``*`` is ``"*"`` (one for a
    run of them), a ``?`` or a bracket expression (:func:`_bracket_end`)
    is ``"?"`` (any one character), any other character itself; a brace
    or a bracket with no end of its own runs to the last ``}`` or ``]``,
    as one ``"*"``. Bash opens brace groups before it reads globs: a
    bracket that holds a ``{`` is a ``"*"``, which runs on past a group
    opening there (and a group's past a bracket its first alternative
    leaves open: :func:`_past_group`). A brace in a bracket that opens no
    group is read to the word's end once: after that one (or with a second
    ``{`` in that bracket) the ``"*"`` runs to the last ``}`` or ``]``,
    so no word is read over and over. None when no part of it is worked
    out, or none is literal (``$SHELL``: it may be anything,
    :func:`_other_readings` reads it as git or as nothing). Quotes are
    gone from *word* (its callers read each of its forms, :func:`_forms`,
    where a quoted brace or comma is text): a quoted ``*`` reads as a
    wildcard too, and a ``]`` quoted inside a bracket as its end."""
    if _EXPANDS.isdisjoint(word):
        return None  # (nothing in it is worked out: quick for a long value)
    items: list[str] = []
    last_brace, last_bracket = word.rfind("}"), word.rfind("]")
    last = max(last_brace, last_bracket) + 1
    dead: set[str] = set()
    scanned = False  # (a brace in a bracket was read to the word's end)
    k = 0
    while k < len(word):
        c, nxt = word[k], word[k + 1:k + 2]
        item, end = c, k + 1  # a character as written
        if c in "$`":
            after = _skip_quoted(word, k)  # `$(...)`, `${...}`, `$[...]`, `...`
            if after is None or after > k:
                item, end = "*", after
            elif nxt.isascii() and (nxt.isalpha() or nxt == "_"):
                item, end = "*", k + 1 + len(_identifier(word, k + 1))
            elif nxt and nxt in "@*#?-$!0123456789":
                item, end = "*", k + 2  # `$1`, `$@`, ... (a `$` alone is a `$`)
        elif c == "*":
            item = "*"
        elif c == "{" and last_brace > k:
            group = _brace_end(word, k)
            item, end = "*", last_brace + 1  # (none of its own: to the last)
            if group:
                end = _past_group(word, word[k + 1:group[1]], group[0],
                                  last_bracket, last, dead)
        elif c == "?":
            item = "?"
        elif c == "[" and last_bracket > k + 1:
            close = _bracket_end(word, k, dead)
            item, end = ("?", close) if close else ("*", last_bracket + 1)
            brace = word.find("{", k, end)
            if brace >= 0:  # (bash opens a brace group before it globs)
                item = "*"
                group = brace < last_brace and _brace_end(word, brace)
                if group:
                    text = word[k:brace] + word[brace + 1:group[1]]
                    end = _past_group(word, text, group[0], last_bracket,
                                      last, dead)
                elif brace < last_brace:  # (read to the end: once a word)
                    again = scanned or word.find("{", brace + 1, end) >= 0
                    end, scanned = (last if again else end), True
        if c == "/":
            items = []  # only the last part names the program
        elif item != "*" or items[-1:] != ["*"]:
            items.append(item)
        k = len(word) if end is None else end
    literal = [item for item in items if item not in ("*", "?")]
    return items if literal and len(literal) < len(items) else None


def _brace_end(word: str, k: int) -> tuple[int, int] | None:
    """``(where the brace group opening at *word[k]* ends, after its own
    ``}`` (by depth, a ``$...`` or backtick in it skipped), where its first
    alternative ends)``, or None: it has no end, and bash reads the ``{``
    as text. As in bash 5.3, a ``}`` at the group's own level closes it
    only after a ``,`` or a ``..`` (not one right before a ``}``) at that
    level: before, it is text (``{a}b,x}`` is ``a}b x``)."""
    depth, j, first = 0, k, None
    while j < len(word):
        after = _skip_quoted(word, j) if word[j] in "$`" else j
        if after is None:
            break  # (left open: to the last `}`)
        if after > j:
            j = after
            continue
        if depth == 1:
            if first is None and (word[j] == "," or word.startswith("..", j)
                                  and word[j + 2:j + 3] != "}"):
                first = j
            if word[j] == "}" and first is None:
                j += 1
                continue
        depth += (word[j] == "{") - (word[j] == "}")
        j += 1
        if not depth:
            return j, first
    return None


def _past_group(word: str, text: str, end: int, last_bracket: int,
                last: int, dead: set[str]) -> int:
    """Where the ``"*"`` of a brace group ending at *end*
    (:func:`_brace_end`) ends in :func:`_pattern`: there, unless *text*
    (the bracket around it up to it, if any, and its first alternative)
    leaves a bracket expression open and a ``]`` follows. Then bash's first
    word, the one that runs, goes on in that bracket past the ``}``
    (``s{u[,x}d]o`` is ``su[d]o``, ``sud[{[o],x}`` is ``sud[[o]``), and
    so does the ``"*"``: to that bracket's end, or to *last* (the last
    ``]`` or ``}``) when a class may be open in it, it has none, or a
    later brace group may hold its end. A group that may be nested in
    *text* (a ``{`` with a ``,`` after it), when *text* holds a ``[``, also
    runs to *last*: bash expands it first, so its first alternative, not
    its text as written, decides what is left open (``s{{u,[x},y}d[]o`` is
    ``sud[]o]``; a sequence, ``{a..c}``, holds no bracket)."""
    nested = text.find("{")
    if nested >= 0 and "[" in text and text.find(",", nested) >= 0:
        return last
    head = _open_bracket(text)
    if head is None or end > last_bracket:
        return end
    if "[" in head:
        return last
    if head not in ("", "!", "^") and word[end] == "]":
        return end + 1  # (only a `]` first in a bracket is in it)
    close = _bracket_end(word, end - 1, dead)
    return last if close is None or word.find("{", end, close) >= 0 else close


def _open_bracket(text: str) -> str | None:
    """What follows the ``[`` of a bracket expression that *text* leaves
    open (:func:`_bracket_end`), or None."""
    dead: set[str] = set()
    k = text.find("[")
    while k >= 0:
        close = _bracket_end(text, k, dead)
        if close is None:
            return text[k + 1:]
        k = text.find("[", close)
    return None


def _bracket_end(word: str, k: int, dead: set[str]) -> int | None:
    """Where the bracket expression opening at *word[k]* ends, as bash's
    glob reads it (a ``!`` or ``^`` first, then a ``]`` first, are in it;
    so are ``[:alpha:]``, ``[=a=]`` and ``[.a.]``), or None: it has no
    end. *dead* holds the class marks (``:``, ``=``, ``.``) whose close
    was looked for in vain: there is none later either."""
    j = k + 1
    j += word[j:j + 1] in ("!", "^")
    j += word[j:j + 1] == "]"
    while j < len(word) and word[j] != "]":
        mark = word[j + 1:j + 2]
        if word[j] == "[" and mark in (":", "=", ".") and mark not in dead:
            close = word.find(mark + "]", j + 2)
            if close >= 0:
                j = close + 2
                continue
            dead.add(mark)
        j += 1
    return j + 1 if j < len(word) else None


def _reach(pattern: list[str], text: str) -> set[int]:
    """The places in *pattern* (:func:`_pattern`) it may stand at once it
    has matched all of *text*: a hand-written matcher, no regex engine on
    text a session wrote. Each step adds at most two places, so this is
    quick for any pattern."""
    def _on(places: set[int]) -> set[int]:  # a `*` may match nothing
        return places | {p + 1 for p in places
                         if p < len(pattern) and pattern[p] == "*"}
    here = _on({0})
    for ch in text:
        here = _on({p + (pattern[p] != "*") for p in here
                    if p < len(pattern) and pattern[p] in ("*", "?", ch)})
    return here


def _forms(word: str, state: dict) -> list[str]:
    """*word*, then its forms with a quoted or escaped ``{``, ``}`` or
    ``,`` as text (:attr:`_Lexer.forms`: ``{s,-p'}'}udo`` is ``sudo
    -p}udo`` to bash): a name is read from the pieces of each."""
    return [word, *sorted(state["forms"].get(word, ()))]


#: A path as written but for a variable that ends its last part
#: (``/tmp/x/r$i``): a folder, no git command its first letters may spell.
_IN_A_FOLDER = re.compile(
    r"[^$`*?{}\[\]]*/[^/$`*?{}\[\]]+\$(?:\w+|\{\w+\})")


@_lookahead
def _spelled(word: str, names: frozenset[str]) -> list[str]:
    """The *names* the shell may put together from *word*'s pieces
    (:func:`_pattern`: ``su${x}do``, ``su?o``, ``{su,}do`` may be sudo), in
    order. Kept for the line (:data:`_lookahead`: a word read as a piece of
    its text and as a name is read once), so no caller may change the
    list."""
    pattern = _pattern(word)
    if pattern is None or names is _JUDGED_GIT and _IN_A_FOLDER.fullmatch(word):
        return []
    letters = set(pattern).difference("*?")  # (each must be in the name)
    return [name for name in sorted(names)
            if letters <= set(name) and len(pattern) in _reach(pattern, name)]


def _computed_name(word: str) -> bool:
    """Whether the shell works out what *word*, where a command's name
    goes, names: its last path part holds a variable, a substitution, a
    wildcard or a brace (``$g``, ``$(which git)``, ``/usr/bin/gi?``),
    it ends in one (``$(echo a/git)``), or a brace group anywhere in it
    may hold a ``/`` (``{/usr/bin/sud,ech}o``). ``[``, ``[[`` and a ``((``
    command are no such name; ``"$VENV"/bin/python`` names python."""
    if word in ("[", "[[") or word.startswith("(("):
        return False
    return (not _EXPANDS.isdisjoint(word.rsplit("/", 1)[-1])
            or word[-1:] in (")", "`", "}")
            or "{" in word.replace("${", ""))


def _may_hide_a_limit(command: str) -> bool:
    """Whether *command*, which the lexer cannot read, may hold something
    this guard refuses: git, a privilege command or ``claude``, spelled
    through quotes or backslashes, or a ``$'...'`` escape that may spell
    it."""
    plain = _plain(command).replace("$", "").replace("`", "")
    return bool(_ANSI_QUOTE.search(command)) or any(
        name in plain for name in ("git", *_PRIVILEGE, "claude"))


def _violation(command: str, folders: _Folders, state: dict) -> str | None:
    """:func:`git_violation` of *command* starting in any of *folders*,
    with *state* shared by every part of one command line (``bash -c``
    strings and substitutions included): a branch switch anywhere in it
    changes what a later push sends, a tag made in it is a tag to a later
    push, a variable set in it may be set for a later push, and a
    compound command or an opaque one makes later moves unsure."""
    items = _segments(command, state["forms"])
    if items is None:
        return _OPEN_QUOTE if _may_hide_a_limit(command) else None
    if _repeats_a_move(items):
        state["opaque"] = True
    array = ""  # the array this item's words are in
    held: list[str] = []
    for n, (kind, words, *_) in enumerate(items):  # functions defined here
        if array and kind == "cmd":
            held += words
        elif array and kind == ")":
            name = array.rstrip("+")
            _give(state, name + "[]", held)  # (each word by itself)
            # (all of them, but the array itself, `a=(nice "${a[@]}")`: its
            # other lists are read by themselves)
            held = [w for w in held if not (
                (own := _WHOLE_ARRAY.fullmatch(w)) and own.group(1) == name)]
            _give(state, name + "[@]" + array[len(name):],
                  [" " + " ".join(held)])
            array, held = "", []
        if kind == "cmd" and words[:1] == ["function"] and words[1:]:
            state["functions"].add(words[1])
        elif kind == "cmd" and words and [
                item[0] for item in items[n + 1:n + 3]] == ["(", ")"]:
            state["functions"].add(words[-1])
        if (kind == "cmd" and words and items[n + 1:n + 2]
                and items[n + 1][0] == "(" and words[-1][-1:] == "="
                and _ASSIGNMENT.fullmatch(words[-1])):  # `a=(git)`: an array
            array, held = words[-1].rstrip("="), []
            state["emptied"].add(array.rstrip("+"))
    ok, bad = list(folders), []
    groups: list[tuple[_Folders, _Folders, str, _Folders]] = []
    for kind, words, subs, before, fed in items:
        if kind == "(":
            here = _pick(ok, bad, before)
            groups.append((ok, bad, before, here))
            ok, bad = here, []
        elif kind == ")" and groups:  # a subshell: its folder comes back
            ok0, bad0, before0, here = groups.pop()
            if state["compound"]:  # (a `)` of a case pattern, maybe)
                here = _union(here, ok, bad)
            ok, bad = _combine(ok0, bad0, before0, here, here)
        elif kind == "cmd":
            here = _pick(ok, bad, before)
            reason, done, failed = _command(words, subs, fed, here, before,
                                            state)
            if reason:
                return reason
            ok, bad = _combine(ok, bad, before, done, failed)
    return None


def _command(words: list[str], subs: list[str], fed: list[str | None],
             here: _Folders, before: str,
             state: dict) -> tuple[str | None, _Folders, _Folders]:
    """``(why it is refused or None, where it leaves the shell when it
    succeeds, when it fails)``, for one simple command run in *here*, with
    *fed* the texts its heredocs and here-strings feed it. A
    command with ``NAME=value`` words among its arguments is judged twice:
    as written, and as bash runs it in keyword mode (:func:`_unkeyed`),
    which this guard does not try to follow.

    Names this command may set count as set for a later push: a setter's
    words (a function defined on the line counts as one: ``f() { read
    "$1"; }; f HOME``), a name in arithmetic (``let``, ``[[ ... -eq ...
    ]]``, an assignment's value, which is arithmetic for an integer
    variable). The values given to variables are kept, for a command name
    worked out from one (:func:`_reading`): ``NAME+=value`` joined to each
    value it had, lowered and uppered too for a name given a case
    attribute (``declare -l``, ``-u``). A name a command sets or empties
    another way (``read g``, ``printf -v g``, ``mapfile``, ``coproc``, a
    function on the line given it, ``${g:=...}``, ``unset g``, ``local
    g``, ``declare -n g``, ``a[0]=x``, ``a=(...)``) has no
    values known, and a line that may set ``IFS`` none for any name. One
    only emptied, or made an array, is kept apart (``emptied``): it holds
    nothing the line does not show (:func:`_set_unread`)."""
    for sub in subs:
        reason = _violation(sub, here, state)
        if reason:
            return reason, here, here
    lead, command = _command_words(words)
    # The words that may name a variable this command sets, and an
    # assignment's value naming one for a later setter (`x=HOME; read $x`).
    named = [w for w in lead if _ASSIGNMENT.match(w)]
    setter = os.path.basename(command[0]) if command else ""
    if setter == "printf":  # only `-v NAME` (or `-vNAME`) names one
        targets = [w[2:] or after for w, after in zip(command, command[1:])
                   if w.startswith("-v")]
        named += targets
        state["set_names"].update(targets)
    elif "coproc" in lead or setter in _SETTERS or setter in state["functions"]:
        named += words
        if setter not in _VALUED_SETTERS:
            state["set_names"].update(words, _SET_UNNAMED.get(setter, ()))
    flags = "".join(w for w in command[1:] if w[:1] == "-") * (
        setter in _DECLARE)
    if not set("lu").isdisjoint(flags):
        state["cased"].update(w.partition("=")[0].rstrip("+")
                              for w in command[1:] if w[:1] not in "-+")
    # A name the line makes a nameref (`declare -n`; `export -n` only
    # un-exports), or only empties: `unset g`, `local g` (no value; an
    # array's words are read apart).
    nameref = "n" in flags and setter != "export"
    state["set_names" if nameref else "emptied"].update(
        w.partition("=")[0].rstrip("+") for w in command[1:]
        if w[:1] not in "-+" and (
            nameref or setter == "unset"
            or setter in ("local", "declare", "typeset") and "=" not in w))
    arithmetic = setter == "let" or (
        setter == "[[" and not _ARITHMETIC_TESTS.isdisjoint(command))
    sets = lead + command[1:] * (setter in _DECLARE)  # real assignments
    for word in words:
        state["exported"] |= _route_names_set(word)
        state["set_names"].update(_defaults_set(word))
        element = _identifier(word, 0)  # `a[0]=x`: a's value is a[0]
        if element and word.startswith("[", len(element)) and "=" in word:
            state["set_names"].add(element)
        name, eq, value = word.partition("=")
        if eq and _ASSIGNMENT.match(word):
            _give(state, name, [value])
        if arithmetic:
            state["exported"] |= _bare_route_names(word)
        elif eq and word in sets and _ASSIGNMENT.match(word):
            state["exported"] |= _bare_route_names(value)
    if setter in ("for", "select") and command[1:]:  # (`for x` is in "$@")
        _give(state, command[1],
              command[3:] if command[2:3] == ["in"] else ["$@"])
    state["exported"] |= {n for w in named for n in (w, w.partition("=")[2])
                          if _route_name(n)}
    state["exported"].update(*(_spelled_routes(part) for w in named
                               for part in w.partition("=")[::2]))
    # IFS or CDPATH, as the lexer reads it (`declare I$""FS=x`, `export
    # $'\x43DPATH'=/x`) or spelled with an expansion (`read I${x}FS`,
    # `declare {I,'}'}FS=x`), in a name or a value (a nameref's target:
    # `declare -n r=I${x}FS`, `declare -n r; r=I${x}FS`), or before the `=`
    # of a command word, which `eval` and `trap` run as an assignment once
    # they expand it (`eval I$()FS=,`).
    spelled = [part for w in named for form in _forms(w, state)
               for part in form.partition("=")[::2]]
    if command and "=" in command[0]:
        spelled.append(command[0].partition("=")[0])
    for part in spelled:  # (IFS splits values; CDPATH moves a later `cd`)
        marked = {part} & _MARKED | set(_spelled(part, _MARKED))
        state["marks"] |= marked
        state["set_names"] |= marked - {"CDPATH"}  # (its value is known)
    found = _reading(words, [], subs, fed, here, before, state)
    plain, keyed = _unkeyed(words)
    if found[0] or not keyed:
        return found
    again = _reading(plain, keyed, subs, fed, here, before, state)
    reason = again[0] and (
        f"{again[0]} (read as bash runs it after `set -k`: its NAME=value "
        f"words go to the environment; write an option's value as "
        f"--option=value)")
    return reason, _union(found[1], again[1]), _union(found[2], again[2])


#: The setters whose names get the values written on the line (an
#: assignment word, a ``for`` list), kept as plain values.
_VALUED_SETTERS = {"for", "select", *_DECLARE}
#: The names a setter sets without their being written.
_SET_UNNAMED = {"read": ["REPLY"], "mapfile": ["MAPFILE"],
                "readarray": ["MAPFILE"], "getopts": ["OPTARG"]}


def _give(state: dict, name: str, values: list[str]) -> None:
    """Note *values* given to the variable *name* (``NAME+`` joins each to
    every value it had, as ``+=`` does; with none, it is the value), and
    their lowered and uppered forms when the name has a case attribute.
    Each value is kept once, and no more than :data:`_MAX_VALUES` + 1 of
    them: a name with that many may hold anything (:func:`_mentions`), so
    a crafted line of ``+=`` cannot fill the memory."""
    name, joins = name.rstrip("+"), name.endswith("+")
    had = state["values"].setdefault(name, [])
    given = list(dict.fromkeys(values))
    pieces = iter(given)
    if joins and had:  # (built one at a time: the loop stops at the cap)
        pieces = (old + piece for old in list(had) for piece in given)
    cased = name.removesuffix("[]") in state["cased"]  # (`a[]`: a's words)
    for value in pieces:
        for form in ((value, value.lower(), value.upper())
                     if cased else (value,)):
            if len(had) > _MAX_VALUES:
                return
            if form not in had:
                had.append(form)


def _defaults_set(word: str) -> set[str]:
    """The names *word* sets with ``${NAME=...}`` or ``${NAME:=...}``."""
    found = set()
    k = word.find("${")
    while k >= 0:
        name = _identifier(word, k + 2)
        if name and word.startswith(("=", ":="), k + 2 + len(name)):
            found.add(name)
        k = word.find("${", k + 2)
    return found


def _route_name(name: str) -> bool:
    return name in _ROUTE_VARIABLES or name.startswith(_ROUTE_PREFIXES)


def _spelled_routes(word: str) -> set[str]:
    """The route variables (:data:`_ROUTE_VARIABLES`, and a name of each
    :data:`_ROUTE_PREFIXES` start) a name put together from *word*'s
    pieces may be (``read HO$()ME`` sets HOME)."""
    pattern = _pattern(word)
    if pattern is None:
        return set()
    return set(_spelled(word, _ROUTE_VARIABLES)) | {
        start for start in _ROUTE_PREFIXES if _reach(pattern, start)}


def _identifier(text: str, k: int) -> str:
    """The shell name (letters, digits, ``_``) starting at *text[k]*."""
    end = k
    while end < len(text) and (text[end].isascii() and text[end].isalnum()
                               or text[end] == "_"):
        end += 1
    return text[k:end]


def _is_name(word: str) -> bool:
    """Whether *word* is a shell name: ``[A-Za-z_][A-Za-z0-9_]*``."""
    return word[:1] not in "0123456789" and _identifier(word, 0) == word


def _bare_route_names(text: str) -> set[str]:
    """The variables of :data:`_ROUTE_VARIABLES` named in *text* other
    than where a value is read (``$HOME``, ``${...}``): in arithmetic,
    each may be set."""
    return {name for name in re.findall(r"[A-Za-z_][A-Za-z0-9_]*",
                                        _READS.sub(" ", text))
            if _route_name(name)}


def _route_names_set(word: str) -> set[str]:
    """The variables of :data:`_ROUTE_VARIABLES` that *word* may set
    whatever command it is given to: in ``${NAME=...}``/``${NAME:=...}``,
    in ``{NAME}`` (``exec {HOME}>file`` puts an fd number there), or
    anywhere in arithmetic (``((HOME=1))``, ``$((...))``, ``$[...]``, a
    ``${x:offset}`` or ``${a[index]}``, an ``a[index]=`` assignment). A
    name alone counts only after a command of :data:`_SETTERS`
    (:func:`_command`)."""
    found = set()
    arithmetic = bool(re.match(r"[A-Za-z_][A-Za-z0-9_]*\[", word))
    k = word.find("{")
    while k >= 0:
        j = k + 1 + (word[k + 1:k + 2] in ("#", "!"))
        name = _identifier(word, j)
        after = word[j + len(name):j + len(name) + 2]
        if _route_name(name) and (after[:1] == "=" or after == ":="
                                  or after[:1] == "}" and word == "{%s}" % name):
            found.add(name)
        arithmetic |= bool(name) and (after[:1] == "[" or after[:1] == ":"
                                      and after[1:2] not in ("-", "=", "+", "?"))
        k = word.find("{", k + 1)
    if arithmetic or word.startswith("((") or "$((" in word or "$[" in word:
        k = 0
        while k < len(word):
            name = _identifier(word, k)
            if _route_name(name):
                found.add(name)
            k += len(name) or 1
    return found


def _reading(words: list[str], keyed: list[str], subs: list[str],
             fed: list[str | None], here: _Folders, before: str,
             state: dict) -> tuple[str | None, _Folders, _Folders]:
    """:func:`_command` for one reading of *words*, with *keyed* the
    assignments keyword mode took out of them and *subs* the command
    substitutions the shell runs for them: :func:`_one_reading` of them,
    then of each other command they may run (:func:`_other_readings`),
    and of those such a one may run when it starts with a wrapper.
    A command name the shell works out from text on the line that names
    git, sudo, a shell or a command that runs or sets others is refused
    outright: no reading of the rest would show what runs."""
    found = _one_reading(words, keyed, subs, fed, here, before, state)
    if found[0]:
        return found
    lead, command = _command_words(words)
    refused, names, later = _other_readings(lead, command, state)
    if refused:
        return refused, here, here
    # What the name may be runs as this command, with its input; a later
    # word's command does not (`grep -c sh f` feeds no shell).
    readings = [(o, fed, False) for o in names] + [(o, [], True)
                                                   for o in later]
    around = state["waiting"]  # (by the commands this one is read inside)
    for n, (other, its_input, is_later) in enumerate(readings, 1):
        # The list grows as it is read, and an `eval` in it starts another:
        # the readings still to come, the whole line's, count already, so
        # that no more are held than may be read (the last leaves *around*).
        state["readings"] += 1
        state["waiting"] = around + len(readings) - n
        if state["readings"] + state["waiting"] > _MAX_READINGS:
            return _TOO_MANY_READINGS, here, here
        reason = _one_reading(other, [], [], its_input, here, before, state,
                              is_later)[0]
        # Behind a wrapper the name's value held (`T="timeout 5"; $T $G`,
        # `$T "$@"`), the next name is worked out as it is when written.
        lead, command = _command_words(other)
        if not reason and len(command) < len(other):
            reason, names, _ = _other_readings(lead, command, state)
            readings += [(o, its_input, is_later) for o in names]
        if reason:
            return reason, here, here
    return found


#: More other readings than this on one line (:func:`_other_readings`):
#: refused, so that a crafted line cannot make the guard run git for
#: minutes. A variable with more values than :data:`_MAX_VALUES` on the
#: line is read as one whose value is not known.
_MAX_READINGS = 64
_MAX_VALUES = 16
#: The names whose setting changes how the guard reads the rest of the
#: line (:func:`_command`): ``IFS`` splits values, ``CDPATH`` moves a
#: ``cd`` (its own value stays known: ``git $CDPATH push``). Once marked,
#: they stay for the line's second reading.
_MARKED = frozenset({"IFS", "CDPATH"})
_TOO_MANY_READINGS = (
    "this command line may run more commands than this guard reads "
    "(names the shell works out, git words among arguments): write it "
    "plainer")
#: A word that is a whole array: ``${NAME[@]}``.
_WHOLE_ARRAY = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}")
#: A word that is only a variable: ``$NAME`` or ``${NAME}``.
_PLAIN_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}"
                             r"|([A-Za-z_][A-Za-z0-9_]*))")


def _plain_values(word: str, state: dict) -> list[str] | None:
    """The values *word*, a variable alone, was given on this line, when
    each is plain text (no variable, substitution, wildcard or brace), no
    command sets it another way (``read``, ...: :func:`_command`) and
    nothing on the line may change ``IFS``, which splits them
    (:func:`git_decision`), or None: then what it holds is not known."""
    match = _PLAIN_VARIABLE.fullmatch(word)
    name = match and (match.group(1) or match.group(2))
    values = state["values"].get(name, [])
    if (not values or name in state["emptied"]
            or not {name, "IFS"}.isdisjoint(state["set_names"])
            or len(values) > _MAX_VALUES
            or any(not _EXPANDS.isdisjoint(v) for v in values)):
        return None
    return list(values)


def _reached(word: str, state: dict) -> Iterator[tuple[str, list[str]]]:
    """``(text, the variables it reads)`` for *word*, then for each value
    or array word this line gives one of those variables, and so on."""
    seen: set[str] = set()
    texts = [word]
    for text in texts:  # (it grows as it is read)
        names = [n for n in _VARIABLE.findall(text) if n not in seen]
        seen.update(names)
        yield text, names
        for name in names:
            texts += state["values"].get(name, ())
            texts += state["values"].get(name + "[]", ())


def _set_unread(word: str, state: dict,
                judged: frozenset[str] = _PUSH_OR_SUDO) -> bool:
    """Whether *word* reads a variable this line sets in a way this guard
    does not read (``read``, ``printf -v``, ``mapfile``, ...:
    :func:`_command`; an array whose words name or may spell one of
    *judged*, or more words than are kept), itself or through a value given
    on the line (``read x; G=$x``, ``for G in $x``). A variable set
    elsewhere (``$EDITOR``) or only emptied (``local g``) is not one; a
    value's own text is read by :func:`_mentions`, and what a substitution
    prints is out of reach."""
    for _, names in _reached(word, state):
        for name in names:
            words = state["values"].get(name + "[]", ())
            if (name in state["set_names"] or len(words) > _MAX_VALUES
                    or any(_mentions(w, judged, state) for w in words)):
                return True
    return False


#: A positional parameter: ``$1``, ``$@``, ``${@:2}``, ``${1:-x}``, ``${!#}``.
_POSITIONAL = re.compile(r"\$\{?[!#]?[0-9@*]|\$\{!#")


def _mark_given(word: str, state: dict) -> None:
    """Mark the line (``@``) when *word*, a command's name, reads a
    positional parameter, itself or through a value given on the line
    (``c=$1; eval "$c"``): it runs what it is given (:func:`_given`)."""
    if "@" not in state["marks"] and any(
            _POSITIONAL.search(text) for text, _ in _reached(word, state)):
        state["marks"].add("@")


@_lookahead
def _split(value: str) -> list[str]:
    """The words bash makes of *value* as an unquoted expansion with the
    default ``IFS``: split at spaces, tabs and newlines, and only there.
    Kept for the line (:data:`_lookahead`: a value read many times is
    split once), so no caller may change the list."""
    return [w for w in value.replace("\t", " ").replace("\n", " ").split(" ")
            if w]


def _opaque_violation(command: list[str], here: _Folders,
                      state: dict) -> str | None:
    """Why an ``eval``, ``trap`` or ``alias`` *command* is refused, or
    None. ``eval`` runs its words joined by blanks as a command line, and
    ``trap`` a string it is given (on a signal, later): each of its words
    is read as such (after ``--`` its action may start with a ``-``, and
    an option or a signal read as a command runs nothing refused).
    An alias for git, sudo, a shell or a command that runs or sets others
    (:data:`_RUNNERS`), or for a variable the line sets unread
    (:func:`_set_unread`) when it names git or sudo, is refused: with
    ``expand_aliases`` (Claude Code's shell turns it on) its name runs that
    command, out of this guard's sight. (``source`` runs a file this guard
    does not read.)"""
    scripts: list[str] = []
    if command[0] == "eval":  # (bash skips one `--` first: `eval -- x=1`)
        scripts = [" ".join(command[1 + (command[1:2] == ["--"]):])]
    elif command[0] == "trap":
        scripts = command[1:]
    elif command[0] == "alias":
        for word in command[1:]:
            _, eq, value = word.partition("=")
            what = eq and _mentions(value, _RUNNERS, state)
            if what:
                return _named(what, _ALIAS)
            _mark_given(value, state)  # (`alias x="$1"`: a name from now on)
            if _set_unread(value, state) and _mentions(
                    state["line"], _PUSH_OR_SUDO, state):
                return _UNREAD_NAME
    for script in scripts:
        reason = _violation(script, here, state)
        if reason:
            return reason
    return None


class _StandIn(str):
    """``git`` where the line has none: what a command name the shell
    works out, or a function defined on the line, may run
    (:func:`_other_readings`). A git word after it that may name a git
    command this guard judges is refused with :data:`_MAYBE_GIT_WORD`."""


_MAYBE_GIT = _StandIn("git")


def _worked_out_names(lead: list[str],
                      command: list[str]) -> tuple[list[str], int]:
    """``(the substitutions in *lead* whose output may be nothing
    (:func:`_maybe_nothing`), how many words at *command*'s start the
    shell works out (:func:`_computed_name`))``."""
    k = 0
    while k < len(command) and _computed_name(command[k]):
        k += 1
    return [w for w in lead if _maybe_nothing(w)], k


def _other_readings(
    lead: list[str], command: list[str], state: dict,
) -> tuple[str | None, list[list[str]], list[list[str]]]:
    """``(why the command is refused, or None; the other commands it may
    run, each judged as well: those its name may be, which get its input,
    and those a later word may start)``.

    Where the shell works out the name: a variable given plain values on
    the line (``G="git -C /x"; $G log``) runs each value's words with the
    rest. Any other (a substitution, a variable set elsewhere or to a
    worked-out value) may be ``git`` (judged with the words after it) or
    nothing (the words after it alone); and when its text, or that of
    the variable's values, names git, sudo, a shell or a command that
    runs or sets others (:data:`_RUNNERS`: ```echo sudo` id``), the
    command is refused, since no reading shows what runs. A function
    defined on the line may run ``git`` with its arguments (``f() { git
    "$@"; }; f push ...``). And each later word that is git (``git-<sub>``
    too), Claude Code (:func:`_is_claude`) or a shell may start a command:
    a wrapper this guard does not know (``strace``, ``find -exec``) runs
    it; after git's own name, a Claude Code word only (``git bisect run
    claude ...``). A whole array (``"${a[@]}"``)
    runs each list of words the line gives it, with the rest. A name that
    reads a positional parameter marks the line for :func:`_given`."""
    substituted, k = _worked_out_names(lead, command)
    others: list[list[str]] = []
    for name in substituted:
        if len(others) > _MAX_READINGS:
            break  # (more than are read: refused, :func:`_reading`)
        _mark_given(name, state)
        what = _mentions(name, _RUNNERS, state, slot=True)
        if what:
            return _named(what, _WORKED_OUT_NAME), [], []
        others.append([_MAYBE_GIT, *command])
    for j in range(k):
        if len(others) > _MAX_READINGS:
            break
        rest = command[j + 1:]
        _mark_given(command[j], state)
        values = _plain_values(command[j], state)
        if values is not None:
            others += [_split(value) + rest for value in values]
            if all(_split(value) for value in values):
                break  # it names a command: the words after it are arguments
            continue
        what = (_mentions(command[j], _RUNNERS, state, slot=True)
                or next((name for form in _forms(command[j], state)
                         for name in _spelled(form, _RUNNERS)), None))
        if what:
            return _named(what, _WORKED_OUT_NAME), [], []
        array = _WHOLE_ARRAY.fullmatch(command[j])
        lists = state["values"].get(array.group(1) + "[@]", []) if array else []
        if ((not rest or len(lists) > _MAX_VALUES)
                and _set_unread(command[j], state)
                and _mentions(state["line"], _PUSH_OR_SUDO, state)):
            return _UNREAD_NAME, [], []
        others += [_split(value) + rest for value in lists]
        others += [[_MAYBE_GIT, *rest], rest]
    if command and command[0] in state["functions"]:
        others.append([_MAYBE_GIT, *command[1:]])
    later: list[list[str]] = []
    if command:  # (git's own words are read by its readings, not here)
        git_led = _is_git(command[0])
        later = list(itertools.islice(
            (command[j:] for j in range(1, len(command))
             if _is_claude(command[j]) or not git_led and (
                 _is_git(command[j])
                 or os.path.basename(command[j]) in _SHELLS)),
            max(0, _MAX_READINGS + 1 - len(others))))
    return None, others, later


def _is_git(word: str) -> bool:
    """Whether *word*, as a command name, runs git: ``git``, a path to it,
    or a dashed ``git-<sub>`` (``"$(git --exec-path)"/git-push``)."""
    name = os.path.basename(word)
    return name == "git" or name.startswith("git-") and len(name) > 4


def _one_reading(words: list[str], keyed: list[str], subs: list[str],
                 fed: list[str | None], here: _Folders, before: str,
                 state: dict,
                 later: bool = False) -> tuple[str | None, _Folders, _Folders]:
    """One reading of *words* (:func:`_reading`). *later*: it is a
    command a later word may start (:func:`_other_readings`), which a
    shell reading its commands from an unseen standard input does not
    refuse (``grep -c sh f`` would)."""
    env_values: list[tuple[str, str]] = []
    lead, command = _command_words(words, env_values)
    lead += keyed
    if any(what == "?" for what, _ in env_values):
        return _ENV_SPLIT_UNKNOWN, here, here
    if any(w in _COMPOUND for w in lead + command[:1]):
        state["compound"] = True
    if any(map(_maybe_nothing, lead)) or (
            command and command[0] not in ("[", "[[")
            and not _EXPANDS.isdisjoint(command[0])):
        state["opaque"] = True  # a command name the shell works out
    moved = [v for what, v in env_values if what == "C"]
    runs_in = _union([_chain(f, moved) for f in here])
    if not command or command[0] in _DECLARE:
        # A later push on the line may see a variable set here: one the
        # environment exports already (HOME, PATH), or one exported by
        # `set -a`, `shopt -so allexport` or a way this guard cannot see.
        names = [w for w in lead if _ASSIGNMENT.match(w)]
        names += [w for w in command[1:] if w[:1] not in "-+"]
        state["exported"] |= {w.partition("=")[0].rstrip("+") for w in names}
        return None, here, here
    name = os.path.basename(command[0])
    if name in _PRIVILEGE:
        return f"{name} is not available to agents", here, here
    if _cloud_claude(command):
        return _CLOUD_CLAUDE, here, here
    if name in _SHELLS:
        # A branch query in a "..." -c string or an unquoted heredoc (one
        # of its substitutions) this shell expands, here, before the inner
        # one runs: a push's query is checked in this folder too.
        state["outer"].append((lead, env_values))
        state["outer_here"].append(
            here if any(map(_queries_branch, subs)) else [])
        startup = [state["values"].get(n, []) for n in ("BASH_ENV", "ENV")]
        scripts, unseen = _shell_scripts(command[1:], fed, any(
            len(given) > _MAX_VALUES or any(map(_unseen_script, given))
            for given in startup))
        if unseen and not later and _mentions(state["line"], _STDIN_JUDGED,
                                              state):
            return _STDIN_SHELL, here, here
        try:
            for script in scripts:
                reason = _violation(script, runs_in, state)
                if reason:
                    return reason, here, here
        finally:
            state["outer"].pop()
            state["outer_here"].pop()
        words = command[_skip_options(command, 1, {"-o", "-O"}):] if (
            scripts) else []  # (a script file's words are its own)
        return _given([w for w in words if w not in scripts], here,
                      state), here, here
    if command[0] in _OPAQUE:
        state["opaque"] = True
        return _opaque_violation(command, here, state), here, here
    if command[0] in _FOLDER_COMMANDS:
        cdpath = state["cdpath"] or "CDPATH" in state["marks"]
        targets = [_cd_target(command, f, cdpath) for f in here]
        sure = (not state["compound"] and before in _SURE_BEFORE
                and all(w in ("command", "builtin") or _ASSIGNMENT.match(w)
                        for w in lead))
        if sure:
            return None, _union(targets), here
        both = _union(here, targets)
        return None, both, both
    reason = None
    if command[0] in state["functions"]:
        reason = _given(command[1:], here, state)
    elif command[0] == "set":
        reason = _given(command[_skip_options(command, 1, {"-o"}):], here,
                        state)
    if reason or not _is_git(command[0]):
        return reason, here, here
    refused, readings = _git_readings(command, state)
    if refused:
        return refused, here, here
    for n, tokens in enumerate(readings):
        if n:  # (the first is the command as written)
            state["readings"] += 1
            if state["readings"] > _MAX_READINGS:
                return _TOO_MANY_READINGS, here, here
        reason = _git_reading(tokens, lead, env_values, moved, here, state)
        if reason:
            return reason, here, here
    return None, here, here


def _cloud_claude(command: list[str]) -> bool:
    """Whether *command* starts Claude Code's command (:func:`_is_claude`)
    for work in Anthropic's cloud: with a word of :data:`_CLOUD_WORDS`
    (``--cloud=<id>`` too), or a prompt for its cloud review
    (:func:`_cloud_prompt`)."""
    if not _is_claude(command[0]):
        return False
    return any(w.partition("=")[0] in _CLOUD_WORDS
               for w in command[1:]) or _cloud_prompt(command[1:])


def _is_claude(word: str) -> bool:
    """Whether *word*, as a command name, runs Claude Code: ``claude``,
    the Nix package's ``.claude-wrapped``, or one of its versions as it
    installs them (``.../claude/versions/<n>``, or a name of three or more
    numbers between dots, such as ``./2.1.346`` in that folder), however
    the path is spelled (``//``, ``/./``, ``..``)."""
    path = os.path.normpath(word)
    name = os.path.basename(path)
    numbers = name.split(".")
    return (name in ("claude", ".claude-wrapped")
            or path.split("/")[-3:-1] == ["claude", "versions"]
            or len(numbers) >= 3
            and all(n.isascii() and n.isdigit() for n in numbers))


def _prompt_lines(text: str) -> list[list[str]]:
    """Each line of *text*, as its words in lower case: runs of letters,
    digits, ``/`` and ``-`` (any other character ends one: ``ultra,``,
    ``"ultra"`` and ``/code-review:ultra`` hold the word ``ultra``)."""
    return ["".join(c if c.isalnum() or c in "/-" else " "
                    for c in line.lower()).split()
            for line in text.splitlines()]


#: Claude Code's slash command for its reviews, by both its names
#: (:func:`_cloud_prompt`): ``/review ultra`` started its cloud review too.
_REVIEW_COMMANDS = (["/code-review"], ["/review"])


def _cloud_prompt(words: list[str]) -> bool:
    """Whether *words* (``claude``'s, after its name) give a prompt for
    Claude Code's cloud review: a line of one of them whose first word
    (:func:`_prompt_lines`) is ``/ultrareview``, or is ``/code-review``
    or its other name ``/review``, with ``ultra`` after it: on that line,
    a later line of that word, or a word after it up to an option (a word
    that starts with ``-``, whose value may say anything); marks before
    the first word do not count (``(/ultrareview)``). A slash command
    later in a line (``'what does /ultrareview cost?'``) is let through:
    Claude Code 2.1.346 runs one only when its ``/`` is the prompt's first
    character (measured: a word, or even a blank, before it gave a plain
    turn); a later line's start, and blanks first, still count here."""
    ahead = False  # "ultra" in the words after this one, up to an option
    for word in reversed(words):
        rest = ahead  # "ultra" after the line read: in this word or ahead
        for tokens in reversed(_prompt_lines(word)):
            first = tokens[:1]
            if first == ["/ultrareview"] or first in _REVIEW_COMMANDS and (
                    rest or "ultra" in tokens[1:]):
                return True
            rest = rest or "ultra" in tokens
        ahead = rest and not word.startswith("-")
    return False


#: Ends every reason :func:`_given` gives.
_GIVEN = (
    " (these words are read as a command because a function, a `set` or a "
    "`bash -c` script on this line runs the words it is given: write the "
    "command out instead of passing it to a helper)")


def _given(given: list[str], here: _Folders, state: dict) -> str | None:
    """Why the words *given* to positional parameters (by a call of a
    function defined on the line, by ``set``, or after a ``bash -c``
    script) are refused, or None. Only on a line that runs such a
    parameter (``"$@"``, ``eval "$1"``, ``c=$1; $c``:
    :func:`_other_readings` marks it), wherever it does: this guard does
    not follow which words reach it. They are read as ``eval`` would read
    them all; each that holds a blank or an operator, as a command line
    of its own; and from each that is git or a privilege command on (a
    variable with such a plain value too), since a helper may ``shift`` to
    it."""
    if not given or "@" not in state["marks"]:
        return None
    runs = {word: any(_is_git(first) or os.path.basename(first) in _PRIVILEGE
                      for value in _plain_values(word, state) or [word]
                      for first in _split(value)[:1]) for word in set(given)}
    texts = [" ".join(given)]
    for n, word in enumerate(given):
        if len(texts) > _MAX_READINGS:
            break  # (more than are read: refused below)
        if not _WORD_ENDS.isdisjoint(word):
            texts.append(word)
        if runs[word]:
            texts.append(" ".join(given[n:]))
    for text in dict.fromkeys(texts):  # (a long one counts for more: a
        # helper given its own name, `run run run ...`, reads it again)
        state["readings"] += 1 + len(text) // 2000
        reason = (_violation(text, here, state)
                  if state["readings"] <= _MAX_READINGS
                  else _TOO_MANY_READINGS)
        if reason:
            return reason.removesuffix(_GIVEN) + _GIVEN
    return None


def _git_reading(tokens: list[str], lead: list[str],
                 env_values: list[tuple[str, str]], moved: list[str],
                 here: _Folders, state: dict) -> str | None:
    """Why the git invocation *tokens* (one of :func:`_git_readings`),
    run after *lead* with env's *env_values* and folder moves *moved*, is
    refused, or None."""
    args, git_moved, settings = _git_args(tokens)
    if not args:
        return None
    sub, *rest = args
    repos = _union([_chain(f, moved + git_moved) for f in here])
    if state["opaque"] and sub == "push":
        repos = _union(repos, [_chain(None, moved + git_moved)])
    state["several"], state["here"] = len(repos) > 1, here
    for repo in repos:
        if repo is None and sub == "push":
            return _UNKNOWN_FOLDER
        reason = _git_violation(sub, rest, repo, settings, state, lead,
                                env_values)
        if reason:
            return reason
    return None


#: The subcommands :func:`_git_violation` judges: it refuses, asks, or
#: notes something a later push depends on (a branch switched, a tag
#: made). The suite checks this list against that function's own words.
_JUDGED_GIT = frozenset({"push", "commit", "add", "stage", "merge", "rebase",
                         "am", "remote", "config", "tag", "switch",
                         "checkout"})
_WORKED_OUT_GIT_WORD = (
    "the shell works out one of git's own words here (its subcommand, or "
    "an option before it) from text that may name {what}, a git command "
    "this guard judges: write the git command out")
_UNREAD_GIT_WORD = (
    "git's subcommand, or an option before it, comes here from a variable "
    "this line sets in a way this guard does not read (read, printf -v, "
    "mapfile and the like), so it may be any git command, and the line "
    "names one this guard judges: write the git command out")


def _git_readings(command: list[str],
                  state: dict) -> tuple[str | None, list[list[str]]]:
    """``(why refused, or None; the readings of the git invocation
    *command*)``: first as written; then with each of git's own words the
    shell works out (among its global options, an option's value
    included, or in the subcommand's place: a ``$``, a backtick, a glob or
    a brace) read as each of its plain values split into words
    (:func:`_plain_values`, ``O="-C /r"; git $O push``, ``V='x.y=1 push';
    git -c $V``), or, with none, as nothing (``git $(true) push``): every
    combination, cut at the readings cap (each such word counts as a
    reading, and combinations that hold more words, all told, than the
    line has characters, a value read over and over, are refused); and
    each of those
    with every substitution after the subcommand that may print nothing
    (:func:`_maybe_nothing`) left out: ``git add `true` -A`` is ``git add
    -A``. A ``$var`` there stays: ``"$f"`` is an honest path. A worked-out
    git word whose text, or a value this line gives its variables, names a
    subcommand this guard judges (:data:`_JUDGED_GIT`) is refused: no
    reading shows which one runs (``for sub in fetch push; do git $sub
    ...``). So is one the line sets unread (:func:`_set_unread`: ``read O;
    git $O``) when the line names such a subcommand, but not an option's
    value (``git -C "$d"``)."""
    name = os.path.basename(command[0])  # `git-push ...` is `git push ...`
    tokens = command if name == "git" else ["git", name[4:], *command[1:]]
    choices: list[list[list[str]]] = [[tokens[:1]]]
    worked = value = False
    i = 1
    while i < len(tokens):
        word = tokens[i]
        if not _EXPANDS.isdisjoint(word):
            state["readings"] += 1  # (each is read every way it may be)
            if state["readings"] > _MAX_READINGS:
                return _TOO_MANY_READINGS, []
            what = (_mentions(word, _JUDGED_GIT, state, slot=True)
                    or next((name for form in _forms(word, state)
                             for name in _spelled(form, _JUDGED_GIT)), None))
            if what:
                return (_IFS_INSIDE if isinstance(what, _Inside)
                        else _MAYBE_GIT_WORD if tokens[0] is _MAYBE_GIT
                        else _WORKED_OUT_GIT_WORD.format(what=(
                            "one through a $'...' escape" if what == "git"
                            else f"'{what}'"))), []
            if (not value and tokens[0] is not _MAYBE_GIT
                    and not (word.startswith("--") and "=" in word)
                    and _set_unread(word, state, _JUDGED_GIT)
                    and _mentions(state["line"], _JUDGED_GIT, state)):
                return _UNREAD_GIT_WORD, []
            values = _plain_values(word, state)
            choices.append([[]] if values is None
                           else [_split(v) for v in values])
            worked = True
        elif value or word.startswith("-"):
            choices.append([[word]])
        else:
            break  # the subcommand
        value = word in _GIT_VALUE_OPTIONS  # (the next is -C's folder, ...)
        i += 1
    rest = tokens[i:]
    picks = itertools.islice(itertools.product(*choices), _MAX_READINGS + 1)
    leads, held = [], 0
    for pick in picks if worked else [[tokens[:i]]]:
        held += sum(map(len, pick))
        if held > len(state["line"]):
            return _TOO_MANY_READINGS, []  # (words a value repeats)
        leads.append([w for part in pick for w in part])
    readings = [tokens]
    for words in leads:
        if worked:
            readings.append(words + rest)
        if any(map(_maybe_nothing, rest)):
            readings.append(words + [w for w in rest if not _maybe_nothing(w)])
    return None, readings


# ------------------------------------------------------------ write zones

#: The largest ``configs/repos.yaml`` read, in bytes: a team's is a few
#: lines. A bigger one counts as absent as a whole, never as cut off at the
#: bound: a cut line can name a wider folder (``/etc/app/data`` cut to
#: ``/etc``).
REPOS_MAX = 64 * 1024
#: The most entries a ``repos.yaml`` is read with: a team's has a few. A
#: file with more counts as not read, as a whole: each entry is followed
#: through its links and asked of git, and 16,000 short lines were work
#: enough to run the guard out of its time (attack 1).
REPOS_ENTRIES_MAX = 64
#: The characters of a ``repos.yaml`` key.
_KEY = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                 "0123456789_-")


def _regular_bytes(path: Path, limit: int) -> bytes | None:
    """The bytes of the regular file at *path*, links followed (a team's
    ``repos.yaml`` may be a link to a file of its machine's own), or None
    when there is none, or it is anything else, or it holds more than
    *limit* bytes. A session can plant a FIFO there, which would hold the
    guard up, or a link to ``/dev/zero``, which would fill memory: so what
    is seen to be anything else is not opened (opening a device can act on
    it), and what is is opened without waiting (``O_NONBLOCK``), checked
    again (one swapped in between was opened, and is refused here), and
    read only up to the bound."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
        fd = os.open(path, flags)
    except (OSError, ValueError):
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks: list[bytes] = []
        size = 0
        while size <= limit:
            chunk = os.read(fd, limit + 1 - size)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            size += len(chunk)
        return None
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _repos_read(team_root: Path) -> tuple[list[Path], bool]:
    """Every path value in ``configs/repos.yaml`` (relative to the team
    root), links followed, and whether the file was read in full: False
    when it is there but some or all of it could not be used.

    A line parser, not YAML: the file is flat ``key: path`` lines, and the
    guard must not need PyYAML. String operations, not a regex, since a
    session can write the file: the old pattern took 50 s on one line of
    64 KiB (``p: a``, spaces, ``b``). What cannot be read adds nothing,
    and alone: the whole file when it is not a regular file or is over
    :data:`REPOS_MAX` (:func:`_regular_bytes`), a line that is not UTF-8,
    a value that holds a NUL or a character with no UTF-8 form, or one
    whose links cannot be followed (:func:`_resolved`); and the whole file
    again when it holds more than :data:`REPOS_ENTRIES_MAX` entries. (Each
    raised, hung, filled memory or ran past the guard's time, and that let
    every later call through or refused it.)"""
    path = team_root / "configs" / "repos.yaml"
    data = _regular_bytes(path, REPOS_MAX)
    if data is None:  # read in full only when there is no such file
        try:
            os.lstat(path)
        except FileNotFoundError:
            return [], True
        except (OSError, ValueError):  # configs/ a loop, say
            pass
        return [], False
    values: list[str] = []
    whole = True
    for raw in data.split(b"\n"):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            whole = False
            continue
        for line in text.splitlines():
            key, colon, rest = line.partition(":")
            key = key.strip()
            value = rest.partition("#")[0].strip().strip("\"'")
            if colon and key and value and _KEY.issuperset(key):
                values.append(value)
    if len(values) > REPOS_ENTRIES_MAX:
        return [], False
    out: list[Path] = []
    for value in dict.fromkeys(values):
        found = _resolved(team_root / _expand(value))
        if found is None:
            whole = False
        else:
            out.append(found)
    return out, whole


def _repos_paths(team_root: Path) -> list[Path]:
    """The paths of ``configs/repos.yaml`` (:func:`_repos_read`)."""
    return _repos_read(team_root)[0]


def _temp_dir() -> str:
    """``tempfile.gettempdir()``, or "" when there is none it can write
    in (a full disk), where it raises."""
    try:
        return tempfile.gettempdir()
    except OSError:
        return ""


def _homes(home: Path) -> list[Path | None]:
    """The home folder as *home* names it (``HOME``) and as the passwd
    entry does, each resolved (None for one whose links cannot be
    followed): a session can move ``HOME`` for later units, never the
    passwd entry."""
    found = [_resolved(home)]
    try:
        import pwd

        found.append(_resolved(Path(pwd.getpwuid(os.getuid()).pw_dir)))
    except (ImportError, KeyError, OSError):  # no passwd entry: HOME's only
        pass
    return found


def team_zone(team_root: Path, home: Path) -> Path | None:
    """The team root, resolved, or None when it is left out: it holds a
    home folder (:func:`_homes`: a root of ``/``, ``/home`` or ``~`` would
    make all of it the team's, its zones and its repositories), or its
    links, or a home folder's, cannot be followed. Wherever the root came
    from: ``--team-dir``, ``CLAUDE_PROJECT_DIR`` or this file's place."""
    root = _resolved(team_root)
    if root is None:
        return None
    if any(h is None or _inside(h, root) for h in _homes(home)):
        return None
    return root


def write_zones(team_root: Path, home: Path) -> list[Path]:
    """The directories a file edit may land in without asking. Of those a
    session can name or plant, one that holds the home directory (``/``,
    the home directory itself, ``/home``) would make all of it a zone, so
    it is left out: the team root (:func:`team_zone`, and then its
    ``repos.yaml`` too), a ``repos.yaml`` value naming one, a zone root
    under ``~/.claude`` that a session made a link to one, or a temp
    directory other than ``/tmp`` (``TMPDIR``, ``TEMP`` or ``TMP``: they
    come from the environment, which any session can set for later units,
    a worker server's too). A zone whose links cannot be
    followed (:func:`_resolved`) is left out too; when the home
    directory's cannot be, there is no zone at all, since a zone holding
    it could not be told from the others."""
    mine = _resolved(home)
    if mine is None:
        return []
    root = team_zone(team_root, home)
    named = [*_repos_paths(team_root)] if root is not None else []
    named += [_resolved(home / ".claude" / d)
              for d in ("projects", "plans", "agent-memory")]
    zones = [root]
    zones += [z for z in named if z is not None and not _inside(mine, z)]
    zones.append(_resolved(Path("/tmp")))
    homes = _homes(home)
    for tmp in {_temp_dir(), os.environ.get("TMPDIR", "")} - {"", "/tmp"}:
        zone = _resolved(Path(tmp))
        if zone is not None and not any(h is None or _inside(h, zone)
                                        for h in homes):
            zones.append(zone)
    return [zone for zone in zones if zone is not None]


def _inside(path: Path, zone: Path) -> bool:
    return path == zone or zone in path.parents


def path_outside_zones(
    file_path: str, *, cwd: Path, team_root: Path, home: Path,
) -> Path | None:
    """The resolved path when it is outside every write zone, else None.
    One whose links cannot be followed (:func:`_resolved`: a loop, a
    chain, a NUL, a character with no UTF-8 form, a name it cannot look
    at) is in no zone the guard can tell: it is given back unresolved, as
    outside."""
    p = _expand(file_path)
    if not p.is_absolute():
        p = cwd / p
    found = _resolved(p)
    if found is None:
        return p
    if any(_inside(found, z) for z in write_zones(team_root, home)):
        return None
    return found


# ------------------------------------------------------------ hook


def by_itself(env) -> bool:
    """Whether *env* marks a session that runs by itself: any value but
    the empty one (``tigerharness.markers.by_itself``)."""
    return any(env.get(name) for name in MARKERS)


def decide(event: dict, *, team_root: Path, home: Path,
           env=None) -> dict | None:
    """The hook output for one PreToolUse *event*, or None to allow. In a
    session that runs by itself (*env*, default this process's
    environment: :func:`by_itself`), an ``ask`` is a ``deny``."""
    env = os.environ if env is None else env
    out = _decide(event, team_root=team_root, home=home, env=env)
    if out is not None and by_itself(env):
        said = out["hookSpecificOutput"]
        if said["permissionDecision"] == "ask":
            return _decision("deny",
                             said["permissionDecisionReason"] + _ALONE_ASK)
    return out


def _judged_paths(target: str, cwd: Path) -> tuple[Path | None, Path | None]:
    """Where an edit of *target* lands, twice: with the links of its
    folders followed and its last name as written (a link there is what
    the edit replaces), and with every link followed (where a link there
    points). None for one whose links cannot be followed."""
    p = _expand(target)
    p = p if p.is_absolute() else cwd / p
    full = _resolved(p)
    if p.name in ("", ".."):  # (``/``, or a last name that goes up)
        return full, full
    parent = _resolved(p.parent)
    return (None if parent is None else parent / p.name), full


def _edit_readings(target: str, cwd: Path, home: Path) -> list[str]:
    """*target* in every reading an edit tool may make of it, as
    :func:`_at_lead_gh` lists them: as written and trimmed as JavaScript
    trims; ``~`` and ``~/`` as *home*, ``~user`` as a plain name and as
    that user's home; relative from *cwd*; a character with no UTF-8 form
    as written and as U+FFFD (as Node writes it); and with ``..`` taken
    out before links are followed (as the tools do) as well as after."""
    found = []
    for text in dict.fromkeys((target, target.strip(_JS_SPACE))):
        if text == "~" or text.startswith("~/"):
            starts = [Path(str(home) + text[1:])]
        else:
            starts = [Path(text), _expand(text)]
        for start in starts:
            path = str(start if start.is_absolute() else cwd / start)
            for each in dict.fromkeys((path, _NO_UTF8.sub("\ufffd", path))):
                found += [each, os.path.normpath(each)]
    return list(dict.fromkeys(found))


def _edit_refusal(target: str, cwd: Path, home: Path, env) -> str | None:
    """Why an edit of *target* is refused whoever asks, or, in a session
    that runs by itself, there (the module docstring), else None. Each
    reading a tool may make of it (:func:`_edit_readings`) is judged, its
    names compared in any case and Unicode form (:func:`_folded`), as a
    Mac's file system compares them."""
    judged = [_judged_paths(each, cwd)
              for each in _edit_readings(target, cwd, home)]
    found = [_folded(p) for pair in judged for p in pair if p is not None]
    settings = [_folded(z) for z in (_resolved(h / WORKER_SETTINGS)
                                     for h in _homes(home) if h is not None)
                if z is not None]
    if any(_inside(p, z) for p in found for z in settings):
        return _SETTINGS_REASON
    if not by_itself(env):
        return None
    if any(WORKER_FOLDER in p.parts for p in found):
        return _WORKER_FOLDER_REASON
    for _, full in judged:
        if full is None:  # (in no zone: refused as one outside them all)
            continue
        try:
            info = os.stat(full)
        except (OSError, ValueError):  # not there yet (or not to be looked at)
            continue
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            return _TWO_NAMES_REASON
    return None


def _decide(event: dict, *, team_root: Path, home: Path, env) -> dict | None:
    """:func:`decide`, before an ``ask`` becomes a ``deny``."""
    tool = event.get("tool_name")
    tool_input = event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or team_root)
    if tool in SHELL_TOOLS and env.get(_WORKER_ENV) and event.get("agent_id"):
        background = tool_input.get("run_in_background")
        if tool != "Bash" or background is not None and background is not False:
            return _decision("deny", _BACKGROUND_REASON)
    if tool in SHELL_TOOLS:
        command = str(tool_input.get("command", ""))
        if _names_lead_gh(command):
            return _decision("deny", _LEAD_GH_REASON)
        found = git_decision(command, cwd, team_root)
        if found and found[0] == "deny":
            return _decision("deny", f"Hard limit: {found[1]}.")
        if found:
            return _decision("ask", f"{found[1]}: it needs the Operator's "
                                    f"OK for this session.")
        return None
    if tool in EDIT_TOOLS | READ_TOOLS:
        for where in [*(tool_input[key] for key in (
                "file_path", "notebook_path", "path") if tool_input.get(key)),
                # Grep with no path searches the folder it runs in.
                *(["."] if tool == "Grep" and not tool_input.get("path")
                  else [])]:
            why = _at_lead_gh(str(where), cwd, home, tool == "Grep")
            if why:
                return _decision("deny", why)
    if tool in EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not target:
            return None
        refused = _edit_refusal(str(target), cwd, home, env)
        if refused:
            return _decision("deny", refused)
        outside = path_outside_zones(
            str(target), cwd=cwd, team_root=team_root, home=home,
        )
        if outside is not None:
            return _decision(
                "ask",
                f"{outside} is outside this team's write zones (the team "
                f"root and configs/repos.yaml). It needs the Operator's OK "
                f"for this session.",
            )
        if _in_git_folder(str(target), cwd):
            return _decision(
                "ask",
                f"{target} is in a .git folder, whose settings say where "
                f"pushes go and whose hooks run code. It needs the "
                f"Operator's OK for this session.",
            )
    return None


def _names_lead_gh(command: str) -> bool:
    """Whether the command line *command* names :data:`LEAD_GH`, in any
    case (a Mac's file system ignores it), also with blanks or line ends,
    quotes (``$'...'`` too), backslashes or backticks between its letters:
    ``lead''-gh``, ``lead\\-gh``, ``lea$'d-gh'``, ``lead-`` and ``gh``
    with two backticks and a blank between them. A shell takes such
    quoting out without changing the word (backticks around nothing, a
    backslash before a line end), also where
    it reads the text again, as many times as it is read (inside
    backticks, ``eval``, ``bash -c``). So it refuses all that any
    earlier version refused, and some lines that are harmless
    (``lead - gh``). What builds the name otherwise (a ``$`` variable or
    command, braces, a wildcard, a backtick command) gets past, as the
    docs say."""
    return _SPLIT_LEAD_GH.search(command.lower()) is not None


#: A lone surrogate: a character with no UTF-8 form.
_NO_UTF8 = re.compile("[\ud800-\udfff]")

#: What JavaScript's ``trim()`` takes off both ends of a string, as
#: Claude Code's tools take it off a path (Python's ``strip()`` leaves
#: U+FEFF).
_JS_SPACE = ("\t\n\v\f\r \u00a0\u1680"
             + "".join(map(chr, range(0x2000, 0x200B)))
             + "\u2028\u2029\u202f\u205f\u3000\ufeff")

#: Where a Mac keeps its data volume, whose folders it also shows at the
#: top through firmlinks, which no link reveals: ``/Users`` is
#: ``/System/Volumes/Data/Users``. Its name folded.
_DATA_VOLUME = "/system/volumes/data"

#: What a Mac reads in front of a path as a way to open the rest:
#: :data:`_DATA_VOLUME`, ``/.nofollow`` and ``/.resolve/<number>``, all
#: there are, in one match.
_MAC_FRONT = re.compile(
    r"(?:(?:/system/volumes/data|/\.nofollow|/\.resolve/\d+)(?=/|\Z))+")

#: Where a Mac names a file by its numbers (``/.vol/<device>/<inode>``):
#: a path there may be any file.
_BY_NUMBER = Path("/.vol")

#: Why a path the guard cannot follow within its bounds
#: (:func:`_resolved`) is refused: it may lead to :data:`LEAD_GH`.
_UNFOLLOWED_REASON = (
    f"Hard limit: the guard cannot follow this path within its bounds (a "
    f"loop, more than {_MAX_LINKS} links or {_MAX_NAMES:,} names, a path "
    f"past the system's length limit, a name it may not or cannot look "
    f"at), so it may lead to ~/.config/tigerharness/lead-gh, which holds "
    f"the lead's GitHub token (ADR 0015, rule 4): write the path plainer, "
    f"or leave it alone.")

#: A Mac's ``/.resolve/<number>`` in front of a path, where its kernel
#: takes one: only at the start, in small letters, once. It opens the
#: rest (macOS 15 for 0 and 1, and refuses other numbers), but will not
#: look at ``/.resolve/<number>`` alone (EINVAL), so the guard's walk name
#: by name stops there. Any number matches: following the rest reads at
#: least what the kernel opens.
_RESOLVE_FRONT = re.compile(r"/\.resolve/[0-9]+(?=/|\Z)")

#: :data:`LEAD_GH`'s name with any run of what a shell may take out
#: between its letters, for :func:`_names_lead_gh`. No letter of the name
#: is in the run, so the search is linear.
_SPLIT_LEAD_GH = re.compile(
    r"[\s\"'\\`$]*".join(map(re.escape, LEAD_GH.name)))


def _at_lead_gh(file_path: str, cwd: Path, home: Path,
                holder: bool) -> str | None:
    """Why a call on *file_path* is refused, or None: when it is
    :data:`LEAD_GH` or inside it (with *holder*, also a folder that holds
    it), in any reading a tool may make of it:
    as written and trimmed as JavaScript trims (Claude Code's tools do);
    with ``~`` and ``~/`` as *home*, and ``~user`` both as a plain name
    (as the tools read it) and as that user's home; a relative path from
    *cwd*; ``..`` taken out before links are followed (as the tools do)
    and after (as the file system does). Names are compared in any case
    and Unicode form (a Mac's file system ignores both). A character with
    no UTF-8 form is read as U+FFFD, as Node, which the tools run on,
    writes it. A path is also read without what a Mac reads in front of
    it (:data:`_MAC_FRONT`), and the folder is also looked for in the
    data volume, so that a Grep of ``/System`` holds it; a path in
    ``/.vol``, as written or with its links followed, counts. Links are
    followed within the guard's bounds (:func:`_resolved`), so planted
    ones cannot run a call out of time; a reading they cannot be followed
    in (a loop, more than :data:`_MAX_LINKS` of them, a full path past the
    system's limit that the kernel still walks, more than
    :data:`_MAX_NAMES` names, a name the guard may not look at) may lead
    anywhere and counts, whatever it names, with words of its own
    (:data:`_UNFOLLOWED_REASON`); behind a Mac's ``/.resolve/<number>``
    (:data:`_RESOLVE_FRONT`), when the kernel will not look at it alone,
    the rest is followed, as the kernel opens it. One holding a NUL, which
    no tool opens,
    counts when the path names the folder; the folder itself, when its
    links cannot be followed, is judged as written."""
    top = _top(_folded(_resolved(home / LEAD_GH) or home / LEAD_GH))
    folders = (top, Path(_DATA_VOLUME + str(top)))
    for text in dict.fromkeys((file_path, file_path.strip(_JS_SPACE))):
        if text == "~" or text.startswith("~/"):
            starts = [Path(str(home) + text[1:])]
        else:
            starts = [Path(text), _expand(text)]
        for p in dict.fromkeys(starts):
            path = _NO_UTF8.sub("\ufffd", str(p if p.is_absolute()
                                              else cwd / p))
            for each in (path, os.path.normpath(path)):
                # What follows `/.vol/<device>/<inode>`, `..` too, is read
                # from the file it names, which the text does not show.
                if _inside(_top(_folded(Path(each))), _BY_NUMBER):
                    return _LEAD_GH_REASON
                found = _resolved(Path(each))
                front = _RESOLVE_FRONT.match(each)
                if found is None and front and _refused_alone(
                        each[:front.end()]):
                    found = _resolved(Path("/" + each[front.end():]))
                if found is None:
                    if "\x00" not in each:
                        return _UNFOLLOWED_REASON
                    if _names_lead_gh(file_path):
                        return _LEAD_GH_REASON
                    continue
                seen = _top(_folded(found))
                if _inside(seen, _BY_NUMBER):
                    return _LEAD_GH_REASON
                for folder in folders:
                    if _inside(seen, folder) or (
                            holder and _inside(folder, seen)):
                        return _LEAD_GH_REASON
    return None


def _refused_alone(front: str) -> bool:
    """Whether the kernel will not look at *front* alone (EINVAL), as a
    Mac's will not at a ``/.resolve/<number>`` it takes in front of a
    path. Where that is a plain name (Linux, or a folder made there), a
    walk that failed past it is not read again without it."""
    try:
        os.lstat(front)
    except OSError as e:
        return e.errno == errno.EINVAL
    return False


def _top(path: Path) -> Path:
    """*path*, which :func:`_folded` gave, without what a Mac reads in
    front of it as a way to open the rest (:data:`_MAC_FRONT`): the name
    it shows at the top."""
    front = _MAC_FRONT.match(str(path))
    return Path(str(path)[front.end():] or "/") if front else path


def _folded(path: Path) -> Path:
    """*path* as a Mac's file system compares names: in any case
    (``ß`` as ``ss``) and Unicode form."""
    return Path(unicodedata.normalize(
        "NFD", unicodedata.normalize("NFD", str(path)).casefold()))


def _in_git_folder(file_path: str, cwd: Path) -> bool:
    """Whether *file_path* is a ``.git`` folder or file, or inside one,
    as written or once links are followed. One whose links cannot be
    followed (:func:`_resolved`) may be anywhere: it counts."""
    p = _expand(file_path)
    p = p if p.is_absolute() else cwd / p
    found = _resolved(p)
    return ".git" in p.parts or found is None or ".git" in found.parts


def _decision(kind: str, reason: str) -> dict:
    log.info("hard-limits: %s -- %s", kind, reason)
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": kind,
        "permissionDecisionReason": reason,
    }}


#: How long :func:`main` may take, in seconds: a backstop well inside
#: Claude Code's hook timeout. Claude Code runs the tool call when a hook
#: runs past that timeout (measured on 2.1.346), so a line that takes the
#: guard longer than this is refused instead.
_BUDGET = 10.0
_NO_MEMORY = ("Hard limit: the guard ran out of memory judging this call (a "
              "line too tangled to read): write it plainer.")


class _TooSlow(BaseException):
    """The guard ran past its budget (:func:`_within`). A BaseException,
    so that no ``except Exception`` on the way takes it for a failure."""


def _within(budget: float, work, *args):
    """``work(*args)``, stopped by :class:`_TooSlow` after *budget*
    seconds: a ``SIGALRM`` timer, armed only in the main thread (the one
    signals reach) where the platform has one. However *work* ends, the
    timer is cancelled, and the handler and any timer set before put back."""
    if (not hasattr(signal, "setitimer")
            or threading.current_thread() is not threading.main_thread()):
        return work(*args)

    def _alarm(signum, frame):
        raise _TooSlow

    old = signal.signal(signal.SIGALRM, _alarm)
    outer = (0.0, 0.0)
    try:
        outer = signal.setitimer(signal.ITIMER_REAL, budget)
        return work(*args)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if old is not None:  # (None: a handler not set from Python)
            signal.signal(signal.SIGALRM, old)
        if outer[0]:  # a timer set before: put back as it was
            signal.setitimer(signal.ITIMER_REAL, *outer)


def team_root(argv: list[str], env) -> Path:
    """The team root (module docstring): the absolute path after
    ``--team-dir`` in *argv*, ``/`` (no team: :func:`team_zone`) when the
    flag has none; else ``CLAUDE_PROJECT_DIR``; else the team folder this
    file sits in (``<team>/.claude/hooks/``)."""
    if _TEAM_FLAG in argv:
        at = argv.index(_TEAM_FLAG) + 1
        given = argv[at] if at < len(argv) else ""
        return Path(given if os.path.isabs(given) else "/")
    return Path(env.get("CLAUDE_PROJECT_DIR") or str(
        Path(__file__).resolve().parents[2]))


def _judge(stdin, env, argv) -> dict | None:
    event = json.load(stdin)
    return decide(event, team_root=team_root(argv, env), home=Path.home(),
                  env=env)


def main(stdin=None, stdout=None, env=None, budget: float = _BUDGET,
         argv: list[str] | None = None) -> int:
    """Read one hook event, write the decision (if any). Always returns
    0: exit 2 would block the tool call, and a guard bug must not. A
    call the guard takes longer than *budget* seconds to judge is
    denied (:func:`_within`): past the hook's timeout it would run. So is
    one it runs out of memory on: a memory cap would let it through. (The
    reason is set in the ``except``, which must not need memory; the
    decision is made after it, when the work's frames are gone.)"""
    try:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        env = os.environ if env is None else env
        argv = sys.argv[1:] if argv is None else argv
        out = why = None
        try:
            out = _within(budget, _judge, stdin, env, argv)
        except _TooSlow:
            why = "slow"
        except MemoryError:
            why = _NO_MEMORY
        if why:
            out = _decision("deny", why if why is _NO_MEMORY else (
                f"Hard limit: the guard took more than {budget:g} s to judge "
                f"this call (a line too tangled to read, or git slow to "
                f"answer it): write it plainer, or try again."))
        if out is not None:
            stdout.write(json.dumps(out) + "\n")
    except BaseException:  # fail open: never brick a session on a guard bug
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
