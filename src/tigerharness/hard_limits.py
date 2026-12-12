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
  while that branch is checked out); ``git push --all``/``--branches``/
  ``--mirror`` (or ``git -c remote.<name>.mirror=true push``); blanket
  tag pushes (``--tags``, ``--follow-tags`` or
  ``git -c push.followTags=true``, a ``*`` refspec, more than one tag in
  one push, a tag made earlier on the same line counted: a pushed tag
  can start a release, so a tag is pushed alone, by name); remote deletes
  (``--delete``, ``--prune``, ``:branch``); a push that takes its branch
  from ``HEAD`` after the same command line switched branches; a blanket
  ``git add`` (``-A``, ``.``, ``:/``, ``*``, ...) and ``git commit -a``;
  ``--no-verify``; ``git commit --amend``; ``sudo`` and its kin. A dry
  run (``-n``) is judged as the push it rehearses.
- ``deny`` for a push that goes where the team does not push: one run
  outside the team's own repositories (the team root and the paths in
  ``configs/repos.yaml``, their worktrees included: the same git common
  folder), one to a destination that is not a remote the repository
  already has (a URL, a path, a name it lacks), and one whose own command
  line changes where it goes (``-c remote.<name>.url=``, ``pushurl``,
  ``url.<base>.insteadOf``/``pushInsteadOf``, ``remote.pushDefault``,
  ``branch.<name>.remote``/``pushRemote``, ``include.path``,
  ``core.sshCommand``; ``--git-dir``; ``GIT_DIR``, ``GIT_CONFIG*``,
  ``GIT_SSH*``, ``HOME`` or ``XDG_CONFIG_HOME`` set on the line). A
  "backup" to a stranger's server is the mistake a misled agent makes.
- ``ask`` for what would make a stranger's address a remote:
  ``git remote add``/``set-url``, a ``git config`` write of one of the
  settings above, and a file edit inside a ``.git`` folder.
- ``ask`` for a file edit (Edit/Write/MultiEdit/NotebookEdit) outside
  the write zones: the team root, every path in ``configs/repos.yaml``,
  Claude Code's memory and plans under ``~/.claude/``, and temp
  directories. The
  Operator may approve such a write for one session; with nobody there
  to ask (a headless drive), ``ask`` means no (measured on Claude Code
  2.1.346 for a Bash call in ``claude -p`` with bypassPermissions).

A Bash command line is read the way the shell reads it: quotes,
comments, line continuations, heredoc bodies (data, never commands),
redirects, wrappers such as ``env``/``timeout``/``xargs``, and
``bash -c '...'`` strings. Shell commands that write files are not
path-checked: a command line cannot be judged reliably. That limit stays
a written rule.

The guard is a seat belt against mistakes, not a wall against a session
set on getting past it: a git alias, a script file, ``eval``, another
language's ``subprocess``, ``git send-pack`` or ``git subtree push`` all
go around it, and so do ``curl`` and a ``git bundle`` sent with it. Of
git's settings it reads the ``-c``/``--config-env`` ones on the push's
own command line, the ``git config`` writes above, and the repository's
remote names; it trusts the rest of the repository's settings as they
are. So a setting that widens a push (``remote.<name>.push``,
``push.default``) and one made where it cannot see (a shell write to
``.git/config``, a variable exported by an earlier Bash call, a new
entry in ``configs/repos.yaml``) is out of its reach. The stops that
hold against that are on the other side of the wire (branch rules on
GitHub, an approval before a release publishes).
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

log = logging.getLogger("tigerharness.hard_limits")

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_PROTECTED_BRANCHES = {"main", "master"}

# ------------------------------------------------------------ shell lexing

#: Outside quotes, these end a word. A ``#`` right after one of them (or
#: at the very start) begins a comment.
_META = " \t\r\n;&|()<>`"
#: Shell operators, longest first. One with ``<`` or ``>`` is a redirect:
#: the word after it is its target, and the command goes on. Any other
#: one ends the command.
_OPERATORS = sorted(
    ["&>>", ";;&", "<<<", "&&", "||", "|&", ";;", ";&", ">>", ">&", "<&",
     "<>", ">|", "&>", ";", "&", "|", "(", ")", "<", ">", "\n", "`"],
    key=len, reverse=True,
)


class _Lexer:
    """One pass over a command line, the way the shell reads it.

    :meth:`run` returns ``(kind, text, subs)`` tokens -- kind ``"w"`` for
    a word (quotes removed) or ``"op"`` for an operator -- or None when a
    quote is left open. *subs* are the command substitutions (``$(...)``
    and backticks) inside a double-quoted part of the word: the shell
    runs them, so they are checked as commands of their own. An unquoted
    ``$(`` needs no such care: its ``(`` is an operator, so its contents
    are read as commands in line.

    Dropped on the way, because the shell never runs them: line
    continuations (backslash-newline outside single quotes), comments
    (``#`` at the start of a word, outside quotes), heredoc bodies, and
    an fd number glued to a redirect (the ``2`` of ``2>&1``).
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0
        self.tokens: list[tuple[str, str, list[str]]] = []
        self.word: list[str] = []
        self.subs: list[str] = []
        self.in_word = False
        #: Open frames, innermost last: ``[kind, paren depth, start]``.
        #: Kinds: ``sq``/``dq`` quotes, ``cmd`` a ``$(`` inside double
        #: quotes, ``bt`` a backtick inside double quotes, ``arith`` a
        #: ``$((`` arithmetic expansion. *start* indexes :attr:`word`
        #: where a ``cmd``/``bt`` frame's text begins.
        self.stack: list[list] = []
        #: Heredocs ``(delimiter, strip_tabs)`` whose bodies start at the
        #: next unquoted newline.
        self.pending: list[tuple[str, bool]] = []
        #: The previous source character (the comment test needs it).
        self.last = "\n"

    def run(self) -> list[tuple[str, str, list[str]]] | None:
        t = self.text
        while self.i < len(t):
            c, nxt = t[self.i], t[self.i + 1:self.i + 2]
            kind = self.stack[-1][0] if self.stack else ""
            if kind == "sq":
                self._single_quoted(c)
            elif c == "\\" and nxt == "\n":
                self.i += 2  # a line continuation: both characters go
            elif kind == "dq":
                self._double_quoted(c, nxt)
            elif kind == "bt":
                self._backticked(c, nxt)
            elif kind == "arith":
                self._arithmetic(c)
            else:
                self._unquoted(c, nxt)
        if self.stack:
            return None
        self._end_word()
        return self.tokens

    # -- helpers

    def _add(self, piece: str) -> None:
        self.word.append(piece)
        self.in_word = True

    def _end_word(self) -> None:
        if self.in_word:
            self.tokens.append(("w", "".join(self.word), self.subs))
        self.word, self.subs, self.in_word = [], [], False

    def _step(self, c: str, keep: str | None = None) -> None:
        """Consume the one character *c*, adding *keep* (default *c*)."""
        self._add(c if keep is None else keep)
        self.last = c
        self.i += 1

    def _close_substitution(self, start: int) -> None:
        """A ``cmd``/``bt`` frame just closed. When it sat directly in a
        top-level double quote, its text is a command to check."""
        if len(self.stack) == 1:
            self.subs.append("".join(self.word[start:]))

    # -- one handler per frame kind

    def _single_quoted(self, c: str) -> None:
        if c != "'":
            self._step(c)
            return
        self.stack.pop()
        self._step(c, c if self.stack else "")  # a top-level quote goes

    def _double_quoted(self, c: str, nxt: str) -> None:
        top = len(self.stack) == 1
        if c == "\\" and nxt:
            self._add(nxt if top and nxt in '$`"\\' else c + nxt)
            self.last, self.i = "\\", self.i + 2
        elif c == '"':
            self.stack.pop()
            self._step(c, c if self.stack else "")
        elif c == "$" and nxt == "(":
            self._open_paren("$")
        elif c == "`":
            self._step(c)
            self.stack.append(["bt", 0, len(self.word)])
        else:
            self._step(c)

    def _backticked(self, c: str, nxt: str) -> None:
        if c == "\\" and nxt:
            self._add(c + nxt)
            self.last, self.i = "\\", self.i + 2
            return
        if c == "`":
            start = self.stack.pop()[2]
            self._close_substitution(start)
        self._step(c)

    def _arithmetic(self, c: str) -> None:
        frame = self.stack[-1]
        frame[1] += (c == "(") - (c == ")")
        if not frame[1]:
            self.stack.pop()
        self._step(c)

    def _open_paren(self, dollar: str) -> None:
        """At ``$(`` (*dollar* ``"$"``) or ``((`` (*dollar* ``""``):
        open an arithmetic frame for ``((``, else a substitution."""
        t, j = self.text, self.i + len(dollar)
        if t.startswith("((", j):
            self._add(t[self.i:j + 2])
            self.stack.append(["arith", 2, 0])
            self.last, self.i = "(", j + 2
            return
        self._add(t[self.i:j + 1])
        self.stack.append(["cmd", 1, len(self.word)])
        self.last, self.i = "(", j + 1

    def _unquoted(self, c: str, nxt: str) -> None:
        """Outside quotes: at the top level (tokens are cut here) or in a
        ``cmd`` frame (the text joins the double-quoted word)."""
        t, top = self.text, not self.stack
        if c == "#" and self.last in _META:
            end = t.find("\n", self.i)
            self.i = len(t) if end < 0 else end
        elif c == "\\":
            self._add(nxt if top else c + nxt)
            self.last, self.i = "\\", self.i + 2
        elif c in "'\"":
            self.stack.append(["sq" if c == "'" else "dq", 0, 0])
            self._step(c, "" if top else c)
        elif (t.startswith("<<", self.i) and not t.startswith("<<<", self.i)
              and self.last != "<"):
            self._heredoc(top)  # (`<<<` in a cmd frame steps one `<` at a time)
        elif c == "(" and nxt == "(" and (self.last in _META or self.last == "$"):
            self._open_paren("")
        elif not top:
            frame = self.stack[-1]
            frame[1] += (c == "(") - (c == ")")
            if not frame[1]:
                start = self.stack.pop()[2]
                self._close_substitution(start)
            self._step(c)
            if c == "\n":
                self._bodies()
        elif c not in _META:
            self._step(c)
        else:
            self._operator(c)

    def _operator(self, c: str) -> None:
        t = self.text
        word = "".join(self.word)
        if c in "<>" and word.isascii() and word.isdigit():
            self.word, self.in_word = [], False  # the fd of `2>`, not a word
        self._end_word()
        self.last = c
        if c in " \t\r":
            self.i += 1
            return
        op = next(o for o in _OPERATORS if t.startswith(o, self.i))
        self.tokens.append(("op", op, []))
        self.i += len(op)
        if op == "\n":
            self._bodies()

    def _heredoc(self, top: bool) -> None:
        """At ``<<``: read the delimiter word, queue the body."""
        t = self.text
        j = self.i + 2
        strip = t.startswith("-", j)
        j += strip
        while j < len(t) and t[j] in " \t":
            j += 1
        start, delim = j, []
        while j < len(t) and t[j] not in _META:
            ch = t[j]
            if ch in "'\"":
                end = t.find(ch, j + 1)
                end = len(t) if end < 0 else end
                delim.append(t[j + 1:end])
                j = end + 1
            elif ch == "\\":
                delim.append(t[j + 1:j + 2])
                j += 2
            else:
                delim.append(ch)
                j += 1
        j = min(j, len(t))
        if top:
            self._end_word()
            self.tokens.append(("op", "<<", []))
            if j > start:
                self.tokens.append(("w", "".join(delim), []))
        else:
            self._add(t[self.i:j])
        if j > start:
            self.pending.append(("".join(delim), strip))
        self.last, self.i = t[j - 1], j

    def _bodies(self) -> None:
        """Just past an unquoted newline: drop the queued heredoc bodies,
        each through its delimiter line."""
        t = self.text
        for delim, strip in self.pending:
            while self.i < len(t):
                end = t.find("\n", self.i)
                end = len(t) if end < 0 else end
                line = t[self.i:end]
                self.i = end + 1
                if (line.lstrip("\t") if strip else line) == delim:
                    break
        self.pending.clear()
        self.last = "\n"


def _segments(command: str) -> list[tuple[list[str], list[str]]]:
    """*command* as simple commands: ``(words, substitutions)`` pairs,
    split the way the shell splits them. Redirect targets are left out.
    Unbalanced quotes fall back to a plain split on the separators."""
    tokens = _Lexer(command).run()
    if tokens is None:
        spaced = re.sub(r"([;&|()<>`])", r" \1 ", command.replace("\n", ";"))
        tokens = [("op" if t in _META else "w", t, []) for t in spaced.split()]
    segments: list[tuple[list[str], list[str]]] = [([], [])]
    target = False
    for kind, text, subs in tokens:
        if kind == "op":
            target = "<" in text or ">" in text
            if not target:
                segments.append(([], []))
            continue
        words, found = segments[-1]
        found.extend(subs)
        if target:
            target = False
        else:
            words.append(text)
    return [s for s in segments if s[0] or s[1]]


# ------------------------------------------------------------ command words

#: Shell keywords that may lead a simple command.
_KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}"}
#: Commands that run the command after them, each with its options that
#: take a separate value.
_WRAPPERS: dict[str, set[str]] = {
    "nohup": set(), "command": set(), "builtin": set(), "time": set(),
    "exec": {"-a"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid",
               "-P", "--pgid", "-u", "--uid"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "--max-args",
              "--max-procs", "--max-chars", "--delimiter", "--arg-file"},
}
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_PRIVILEGE = {"sudo", "doas", "run0", "pkexec"}
_SHELLS = {"bash", "sh", "zsh", "dash"}


def _expand(word: str) -> Path:
    """*word* as a path, ``~`` expanded. A ``~user`` with no such user
    stays as written, as the shell leaves it: ``Path.expanduser`` raises
    there, and a raise would let the whole command line through."""
    try:
        return Path(word).expanduser()
    except RuntimeError:
        return Path(word)


def _skip_options(words: list[str], i: int, takes_value: set[str]) -> int:
    """Index of the first word at or after *i* that is not an option."""
    while i < len(words) and words[i].startswith("-"):
        i += 1
        if words[i - 1] == "--":
            break
        if words[i - 1] in takes_value:
            i += 1
    return i


def _command_words(words: list[str]) -> list[str]:
    """*words* from the command that actually runs: leading keywords,
    ``NAME=value`` assignments and wrappers (``env``, ``timeout 5``,
    ``xargs -I{}``, ...) with their options are stripped."""
    i = 0
    while i < len(words):
        name = os.path.basename(words[i])
        if words[i] in _KEYWORDS or _ASSIGNMENT.match(words[i]):
            i += 1
        elif name in _WRAPPERS:
            j = _skip_options(words, i + 1, _WRAPPERS[name])
            if name == "command" and {"-v", "-V"} & set(words[i + 1:j]):
                return []  # `command -v sudo` only looks the name up
            i = j + (name == "timeout")  # timeout's duration
        else:
            break
    return words[i:]


def _shell_script(args: list[str]) -> str | None:
    """The command string of ``bash -c '...'`` (``-c`` alone or in a
    cluster such as ``-lc``), given the words after the shell's name."""
    has_c, i = False, 0
    while i < len(args) and args[i][:1] in "-+" and len(args[i]) > 1:
        flag = args[i]
        i += 1
        if flag == "--":
            break
        if flag in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 1
        elif flag[0] == "-" and flag[1] != "-" and "c" in flag:
            has_c = True
    return args[i] if has_c and i < len(args) else None


# ------------------------------------------------------------ git

#: git's global options that take a separate value.
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                      "--config-env"}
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
#: which remote a push defaults to, a file of more settings, and the
#: program a push connects with.
_ROUTE_SETTINGS = re.compile(
    r"remote\..+\.(?:url|pushurl)|url\..+\.(?:insteadof|pushinsteadof)"
    r"|remote\.pushdefault|branch\..+\.(?:remote|pushremote)"
    r"|include\.path|includeif\..+\.path|core\.sshcommand", re.S)
#: Variables that, set for a push, change which repository or settings it
#: reads, or how it connects (any ``GIT_CONFIG*`` too).
_ROUTE_VARIABLES = frozenset({"GIT_DIR", "GIT_COMMON_DIR", "GIT_SSH",
                              "GIT_SSH_COMMAND", "HOME", "XDG_CONFIG_HOME"})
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


def _git_args(
    tokens: list[str], cwd: Path,
) -> tuple[list[str], Path, list[str]] | None:
    """``(arguments after git's global options, the repo dir, its config
    settings)``, or None if *tokens* is not a git invocation. Follows
    ``-C <dir>``; keeps each ``-c`` setting as written, and a
    ``--config-env`` one as its key alone (its value is in a variable this
    guard does not read); a ``--git-dir`` is kept as a setting named
    ``--git-dir``, since it moves the repository whose settings git reads;
    skips the other global options and values."""
    if not tokens or os.path.basename(tokens[0]) != "git":
        return None
    settings: list[str] = []
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        option, _, value = tokens[i].partition("=")
        if option == "--config-env" and value:
            settings.append(value.partition("=")[0])
        elif tokens[i] == "--config-env" and i + 1 < len(tokens):
            settings.append(tokens[i + 1].partition("=")[0])
        elif tokens[i] == "-c" and i + 1 < len(tokens):
            settings.append(tokens[i + 1])
        elif option == "--git-dir":
            settings.append(option)
        if tokens[i] == "-C" and i + 1 < len(tokens):
            cwd = cwd / _expand(tokens[i + 1])
        i += 2 if tokens[i] in _GIT_VALUE_OPTIONS else 1
    return tokens[i:], cwd, settings


#: How git reads a boolean setting's "no" (``-c key=`` is false too).
_GIT_FALSE = {"false", "no", "off", "0", ""}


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
)


def _push_setting_violation(settings: list[str]) -> str | None:
    """Why a ``-c`` setting among *settings*, or a ``--git-dir``, makes a
    push refused here, or None. git's section and key names ignore case,
    and ``-c key`` alone means true. Only a yes/no setting is off when
    set to a "no"; an address is an address whatever it says."""
    for setting in settings:
        if setting == "--git-dir":
            return ("'--git-dir' makes the push read another repository's "
                    "remotes: push from the repository's own folder "
                    "(`git -C <path> push`)")
        key, eq, value = setting.partition("=")
        for pattern, yes_no, does in _PUSH_SETTINGS:
            if yes_no and eq and value.lower() in _GIT_FALSE:
                continue
            if pattern.fullmatch(key.lower()):
                return f"the setting '{setting}' {does}"
    return None


def _push_lead_violation(lead: list[str], state: dict) -> str | None:
    """Why what runs a push (*lead*: the assignments and wrappers before
    ``git``), or a variable exported earlier on the line, makes it refused
    here, or None. ``xargs`` adds arguments this guard cannot read, the
    destination among them."""
    if any(os.path.basename(word) == "xargs" for word in lead):
        return ("a push through xargs takes its arguments from input this "
                "guard cannot read: write them out")
    assigned = {w.partition("=")[0].rstrip("+") for w in lead
                if _ASSIGNMENT.match(w)}
    for name in sorted(assigned | state["exported"]):
        if name in _ROUTE_VARIABLES or name.startswith("GIT_CONFIG"):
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
    whole_tree = ({"-A", "-u", "--no-ignore-removal"} & set(flags)
                  or _abbrev(flags, "--all", "--al")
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
    (no git, too slow). A ref name need not be UTF-8: undecodable bytes
    are kept as surrogates rather than raising, which would let the
    whole line through."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True,
            encoding="utf-8", errors="surrogateescape", timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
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
    """The remote names *repo* has (a name holds no whitespace: it is
    part of a ref name); empty when git cannot say, so no push passes."""
    return set(_git_out(repo, "remote").split())


def common_dir(repo: Path) -> Path | None:
    """The git common folder of *repo*, resolved: one for a repository
    and all its worktrees. None when git cannot say (not a repository, no
    git, too slow, a folder git will not trust)."""
    out = _git_out(repo, "rev-parse", "--git-common-dir").rstrip("\n")
    return (repo / out).resolve() if out else None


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
    if not _team_repository(repo, state):
        return (f"push only from this team's own repositories (the team "
                f"root and the paths in configs/repos.yaml, their worktrees "
                f"included): {repo} is not one of them. If it is, name it "
                f"with `git -C <path> push`")
    if dest is not None and dest not in remotes(repo):
        return (f"push only to a remote this repository already has, by "
                f"name (`git remote -v` lists them): '{dest}' is not one of "
                f"them, and adding one needs the Operator")
    return None


def _team_repository(repo: Path, state: dict) -> bool:
    """Whether *repo* is one of the team's own repositories: its git
    common folder is that of the team root or of a ``configs/repos.yaml``
    path (so a worktree of one counts, and a clone inside one does not).
    The team's folders are looked up once per command line."""
    here = common_dir(repo)
    if here is None:
        return False
    if "team_dirs" not in state:
        root = state["team_root"]
        roots = dict.fromkeys([root, *_repos_paths(root)])
        state["team_dirs"] = {common_dir(p) for p in roots} - {None}
    return here in state["team_dirs"]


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
    if from_head and state["switched"]:
        return ("push in its own command after switching branches, or name "
                "the branch explicitly")
    if from_head:
        branch = current_branch(repo)
        if branch in _PROTECTED_BRANCHES:
            return f"the Operator pushes {branch}, not an agent"
    return None


def _git_violation(sub: str, rest: list[str], repo: Path, settings: list[str],
                   state: dict, lead: list[str]) -> str | None:
    if sub == "switch" or (sub == "checkout" and "--" not in rest):
        state["switched"] = True
    elif sub == "tag":
        state["new_tags"] |= _new_tags(rest)
    elif sub == "commit":
        return _commit_violation(rest)
    elif sub == "push":
        return (_push_setting_violation(settings)
                or _push_lead_violation(lead, state)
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
    go (:data:`_ROUTE_SETTINGS`), or None. A write is ``set``, or the old
    form with a value after the name; a doubt reads as a write, since a
    question too many costs less than an address let through."""
    flags, names = _options(args, "f", _CONFIG_VALUE_OPTIONS, abbrev=True)
    keys = [n for n in names if _ROUTE_SETTINGS.fullmatch(n.lower())]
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
    runs; a ``cd <dir>`` segment moves it for the segments after it.
    *team_root* (default *cwd*) is the team whose repositories a push may
    run in."""
    cwd = cwd or Path.cwd()
    state = {"switched": False, "new_tags": set(), "exported": set(),
             "ask": None, "team_root": team_root or cwd}
    reason = _violation(command, cwd, state)
    if reason:
        return "deny", reason
    return ("ask", state["ask"]) if state["ask"] else None


def _violation(command: str, cwd: Path, state: dict) -> str | None:
    """:func:`git_violation`, with *state* shared by every part of one
    command line (``bash -c`` strings and substitutions included): a
    branch switch anywhere in it changes what a later push sends, a tag
    made in it is a tag to a later push, and a variable exported in it
    is set for a later push."""
    for tokens, subs in _segments(command):
        for sub in subs:
            reason = _violation(sub, cwd, state)
            if reason:
                return reason
        words = _command_words(tokens)
        if not words:
            continue
        name = os.path.basename(words[0])
        if name in _PRIVILEGE:
            return f"{name} is not available to agents"
        if name in _SHELLS:
            script = _shell_script(words[1:])
            reason = _violation(script, cwd, state) if script else None
            if reason:
                return reason
            continue
        if words[0] == "export":
            state["exported"] |= {w.partition("=")[0] for w in words[1:]
                                  if not w.startswith("-")}
            continue
        if words[0] == "cd" and len(words) == 2:
            cwd = cwd / _expand(words[1])
            continue
        parsed = _git_args(words, cwd)
        if parsed and parsed[0]:
            (sub, *rest), repo, settings = parsed
            lead = tokens[:len(tokens) - len(words)]
            reason = _git_violation(sub, rest, repo, settings, state, lead)
            if reason:
                return reason
    return None


# ------------------------------------------------------------ write zones


def _repos_paths(team_root: Path) -> list[Path]:
    """Every path value in ``configs/repos.yaml`` (relative to the team root).

    A line parser, not YAML: the file is flat ``key: path`` lines, and
    the guard must not need PyYAML.
    """
    try:
        text = (team_root / "configs" / "repos.yaml").read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[Path] = []
    for line in text.splitlines():
        m = re.match(r"^\s*[A-Za-z0-9_-]+\s*:\s*([^#]+?)\s*(?:#.*)?$", line)
        if m:
            value = m.group(1).strip().strip("\"'")
            out.append((team_root / _expand(value)).resolve())
    return out


def write_zones(team_root: Path, home: Path) -> list[Path]:
    """The directories a file edit may land in without asking. A
    ``repos.yaml`` value of ``/`` or the home directory itself would
    make everything a zone, so it is ignored."""
    too_wide = {Path("/").resolve(), home.resolve()}
    zones = [team_root.resolve()]
    zones += [p for p in _repos_paths(team_root) if p not in too_wide]
    zones += [(home / ".claude" / d).resolve()
              for d in ("projects", "plans", "agent-memory")]
    for tmp in {"/tmp", tempfile.gettempdir(), os.environ.get("TMPDIR", "")}:
        if tmp:
            zones.append(Path(tmp).resolve())
    return zones


def _inside(path: Path, zone: Path) -> bool:
    return path == zone or zone in path.parents


def path_outside_zones(
    file_path: str, *, cwd: Path, team_root: Path, home: Path,
) -> Path | None:
    """The resolved path when it is outside every write zone, else None."""
    p = _expand(file_path)
    if not p.is_absolute():
        p = cwd / p
    p = p.resolve()
    if any(_inside(p, z) for z in write_zones(team_root, home)):
        return None
    return p


# ------------------------------------------------------------ hook


def decide(event: dict, *, team_root: Path, home: Path) -> dict | None:
    """The hook output for one PreToolUse *event*, or None to allow."""
    tool = event.get("tool_name")
    tool_input = event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or team_root)
    if tool == "Bash":
        found = git_decision(str(tool_input.get("command", "")), cwd,
                             team_root)
        if found and found[0] == "deny":
            return _decision("deny", f"Hard limit: {found[1]}.")
        if found:
            return _decision("ask", f"{found[1]}: it needs the Operator's "
                                    f"OK for this session.")
        return None
    if tool in EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not target:
            return None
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


def _in_git_folder(file_path: str, cwd: Path) -> bool:
    """Whether *file_path* is a ``.git`` folder or file, or inside one,
    as written or once links are followed."""
    p = _expand(file_path)
    p = p if p.is_absolute() else cwd / p
    return ".git" in p.parts or ".git" in p.resolve().parts


def _decision(kind: str, reason: str) -> dict:
    log.info("hard-limits: %s -- %s", kind, reason)
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": kind,
        "permissionDecisionReason": reason,
    }}


def main(stdin=None, stdout=None, env=None) -> int:
    """Read one hook event, write the decision (if any). Always returns
    0: exit 2 would block the tool call, and a guard bug must not."""
    try:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        env = os.environ if env is None else env
        event = json.load(stdin)
        root = env.get("CLAUDE_PROJECT_DIR") or str(
            Path(__file__).resolve().parents[2]
        )
        out = decide(event, team_root=Path(root), home=Path.home())
        if out is not None:
            stdout.write(json.dumps(out) + "\n")
    except BaseException:  # fail open: never brick a session on a guard bug
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
