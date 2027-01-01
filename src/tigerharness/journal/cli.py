"""``tigerharness journal`` CLI: queue (``new``, ``after``), give a queued or
running task more words (``tell``), inspect
(``list`` / ``status`` / ``due`` / ``operator-ok``), drive (``sweep`` / ``claim`` /
``step-done`` / ``release``), stop and restart (``stop`` / ``resume``),
close or reopen (``abort`` / ``answer``) journal tasks, and set how many
run at once (``parallel``) and how much of the plan the team's
drives may use (``usage``). ``cost`` lists what each task cost.

Wired into ``tigerharness journal`` (or ``python -m
tigerharness.journal``). The driver skill calls ``journal sweep`` as
its first action, whatever vendor's agent reads it.

``kind=workflow`` tasks and their compile verbs were removed by ADR
0014. An older journal's workflow tasks still load: the sweep files them
as retired, ``claim``, ``step-done``, ``release`` and ``answer`` refuse
them (a rewrite would drop the keys tigerharness 0.6.2 needs to finish
one), and ``abort`` closes them.
"""

from __future__ import annotations

import logging

import argparse
import contextlib
import json
import os
import secrets
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Sequence

from tigerharness import layout
from tigerharness.journal.ids import is_safe_task_id
from tigerharness.journal.lock import (
    WAIT_S, after_lock, task_lock, worker_claim_lock,
)
from tigerharness.journal.models import (
    ABORTED_PREFIX,
    JournalModelError,
    State,
    Status,
    _utcnow_iso,
    read_status,
)
from tigerharness.journal.paths import (
    JournalPathError,
    JournalPaths,
    _is_team_dir,
    default_journal_root,
)
from tigerharness.journal.scaffold import (
    JournalScaffoldError,
    _normalize_persona_key,
    _write_atomic,
    new_task,
    read_team_alias_map,
    resolve_default_persona,
    validate_personas,
)
from tigerharness.journal.sweep import (
    age_seconds,
    age_text,
    at_claim_cap,
    in_progress_class,
    is_paused,
    other_tools,
    sweep,
)
from tigerharness.journal import important as _important
from tigerharness.journal import (
    board, cost, deps, operator_words, owner as _owner, tell, worklog,
)
from tigerharness import (
    drive_timer, markers, notebooks, shims, usage_guard, vendor_waits,
    vendors, work_hours,
)
from tigerharness._logging import ALSO_PRINTED
from tigerharness.drive_timer import INSIDE_ENV as DRIVE_UNIT_ENV
from tigerharness.vendors.answers import Adapter
from tigerharness.vendors.billing import BillingCheck

if TYPE_CHECKING:  # pragma: no cover
    from tigerharness.vendors.answers import Workers

log = logging.getLogger("tigerharness.journal.cli")

def _paths_from_args(args: argparse.Namespace) -> JournalPaths:
    """Resolve the journal root. ``--journal-dir`` wins over the env."""
    if args.journal_dir:
        root = Path(args.journal_dir).expanduser().resolve()
    else:
        root = default_journal_root()
    return JournalPaths(root=root)


def _per_user_fallback(args: argparse.Namespace) -> bool:
    """Whether a command reads the per-user journal only because nothing
    named another: no --journal-dir, no $TIGERHARNESS_JOURNAL_DIR, and the
    cwd is not a team root."""
    if args.journal_dir:
        return False
    if os.environ.get("TIGERHARNESS_JOURNAL_DIR", "").strip():
        return False
    return not _is_team_dir(Path.cwd())


def _note_per_user(args: argparse.Namespace, paths: JournalPaths) -> None:
    """Say, on stderr, that the journal read is the per-user one
    (:func:`_per_user_fallback`): run in the wrong folder, a command that
    shows the queue would otherwise call a full one empty."""
    if _per_user_fallback(args):
        print(f"note: read the per-user journal, {paths.root}, because "
              f"{Path.cwd()} is not a team folder. To see a team's tasks, "
              f"run this from the team's folder.", file=sys.stderr)


def _refuse_per_user_setting(args: argparse.Namespace, what: str) -> int:
    """0, or 2 once it said why: a team setting is not written into the
    per-user journal only because the command ran in the wrong folder
    (:func:`_per_user_fallback`). It would succeed, and set nobody's."""
    if not _per_user_fallback(args):
        return 0
    print(f"error: refusing to set {what} in the per-user journal at "
          f"{default_journal_root()}: {Path.cwd()} is not a team folder (no "
          f"configs/personas.yaml). Run it in the team's folder, or pass "
          f"--journal-dir. Nothing was changed.", file=sys.stderr)
    return 2


def _my_vendor(paths: JournalPaths) -> str | None:
    """Whose plan, pause and mark count for the session that runs this
    command: its vendor's, when a teammate works on that one and the team
    does not, else the team's own (None)."""
    mine = _owner.claiming_vendor()
    return usage_guard.other(paths, mine.name if mine else None)


def _vendor(paths: JournalPaths) -> Adapter:
    """The adapter of the vendor whose tool runs the team's work."""
    return vendors.adapter(usage_guard.vendor_of(paths))


def _retired_refusal(status: Status, verb: str) -> str:
    """The message ``claim``, ``step-done``, ``release`` and ``answer``
    give for a task of a kind this version no longer runs
    (``models.RETIRED_KINDS``). They refuse rather than rewrite it: the
    rewrite would drop the compile keys 0.6.2 needs to load it."""
    return (
        f"task {status.id!r} is kind={status.kind}, which this tigerharness "
        f"no longer runs (ADR 0014 removed the workflow compiler); "
        f"refusing to {verb}. To finish it, drive it with tigerharness "
        f"0.6.2, the last release that runs kind=workflow "
        f"(pip install 'tigerharness[all]==0.6.2'). To close it unfinished, run "
        f"`tigerharness journal abort {status.id}`."
    )


# ---------------------------------------------------------------------------
# new
# ---------------------------------------------------------------------------

def cmd_new(args: argparse.Namespace) -> int:
    """Scaffold a ``kind=task`` from a PRD (``new_task``)."""
    guard_rc = _refuse_xdg_fallback_for_scheduling(args)
    if guard_rc is not None:
        return guard_rc
    return _cmd_new_task(args, _paths_from_args(args))


def _refuse_xdg_fallback_for_scheduling(
    args: argparse.Namespace,
) -> int | None:
    """``journal new`` must never silently land work in the per-user
    XDG journal (the 2026-06-12 misplaced-task class). When no explicit
    --journal-dir / $TIGERHARNESS_JOURNAL_DIR is given and the cwd is
    not a team root, refuse with exit 2 naming the cwd and the fix.
    Explicit overrides are honored -- the operator said where."""
    if not _per_user_fallback(args):
        return None
    print(
        f"error: refusing to schedule into the per-user journal at "
        f"{default_journal_root()}: cwd {Path.cwd()} is not a team root "
        f"(no configs/personas.yaml). Run from the team's root, or "
        f"pass --journal-dir explicitly to opt in.",
        file=sys.stderr,
    )
    return 2


def _cmd_new_task(args: argparse.Namespace, paths: JournalPaths) -> int:
    if not args.prd:
        print("error: --prd is required", file=sys.stderr)
        return 2
    persona = args.persona
    persona_came_from_default = False
    cwd = Path.cwd()
    team_root = cwd if (cwd / "configs" / "personas.yaml").is_file() else None
    if not persona:
        # Fall back to the team's default_persona from personas.yaml
        # if available. The team root is the cwd convention.
        if team_root is not None:
            default = resolve_default_persona(team_root)
            if default:
                persona = default
                persona_came_from_default = True
        if not persona:
            print(
                "error: --persona is required (no default_persona "
                "configured in the team's configs/personas.yaml)",
                file=sys.stderr,
            )
            return 2

    # An unattended drive adopts the persona by reading its agent file, so
    # a typo queued here is found out only then: --persona goes through
    # the roster, aliases included, and the default must have that file.
    if not persona_came_from_default:
        canonical, why = _resolve_persona(paths, persona, "--persona")
        if canonical is None:
            print(f"error: {why}", file=sys.stderr)
            return 2
        persona = canonical
    if team_root is not None and persona_came_from_default:
        missing = validate_personas(team_root, {persona})
        if missing:
            print(
                f"error: default_persona {persona!r} (from "
                f"{team_root / 'configs' / 'personas.yaml'}) has no "
                f"agent file at "
                f"{layout.agent_file(team_root, persona)}. Fix "
                "the typo in personas.yaml's default_persona, or add the "
                "persona via `tigerharness init --persona <name>`.",
                file=sys.stderr,
            )
            return 2
    prd_path = Path(args.prd).expanduser()
    if not prd_path.exists():
        print(f"error: PRD not found: {prd_path}", file=sys.stderr)
        return 2
    prd_text = prd_path.read_text(encoding="utf-8")
    after = list(args.after or [])
    try:
        deps.check_new_after(paths, None, after)
    except deps.DepError as exc:
        print(f"error: --after: {exc}. Nothing was created.", file=sys.stderr)
        return 2
    mark, refused = _new_mark(args, paths)
    if refused:
        return refused
    # Before the task: a refusal after it would leave the task queued, and
    # running the command again with the brief fixed would queue it twice.
    unclear = _unclear_operator_words(prd_text, args.operator_words)
    if unclear:
        print(f"error: --operator-words: {unclear}. Nothing was created.",
              file=sys.stderr)
        return 2
    # Before the task, so it is not grandfathered: made later, the folder
    # would list it as queued before it.
    cannot = _ensure_operator_folder(paths)
    if cannot:
        print(f"error: {cannot}. Nothing was created.", file=sys.stderr)
        return 1
    try:
        result = new_task(
            prd_text=prd_text,
            persona=persona,
            paths=paths,
            title=args.title,
            max_sessions=args.max_sessions,
            autonomy=args.autonomy,
            slug=args.slug,
            after=after,
            important=mark,
        )
    except (JournalScaffoldError, JournalModelError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(f"Scaffolded: {result.task_id}")
    print(f"  title:        {result.status.title}")
    print(f"  persona:      {result.status.persona}")
    print(f"  kind:         {result.status.kind}")
    print(f"  max_sessions: {result.status.max_sessions}")
    if after:
        print(f"  after:        {', '.join(after)} (starts once they are done)")
    if mark is not None:
        print("  important:    yes (the board takes it before the others)")
    print(f"  task_dir:     {result.task_dir}")
    _record_brief(paths, result.task_id, prd_text, args.operator_words)
    print()
    print(
        "The team's drive timer picks it up if one is installed; or open "
        f"{_vendor(paths).title} here and ask it to work the journal (the "
        "`drive-journal` skill)."
    )
    return 0


def _new_mark(args: argparse.Namespace,
              paths: JournalPaths) -> tuple[str | None, int]:
    """The important mark ``journal new`` gives its task, as ``(text or
    None, exit code)``; a code that is not 0 refuses the task, after
    printing why. ``--important`` is a person's call, refused inside a
    drive; ``--important-if`` copies the mark of the tasks it names, when
    one has it (:mod:`tigerharness.journal.important`). Inside a drive it
    copies only the mark of the drive's own task, so that a drive puts
    first only the approval of its own important work, never a task of
    its choosing behind an unrelated mark; the other ids give none, and a
    note says so (the task is still made: an approval queued unmarked
    beats none). Nor, in a drive, does a mark that is itself a copy: one
    important task's approval is important, not every task its drives
    queue after it. A worker (:mod:`tigerharness.markers`) is refused
    ``--important`` too, and copies only the mark of the task its session
    holds by the journal's claims (its unit names no task), by the same
    rules."""
    sources = list(dict.fromkeys(args.important_if or []))
    odd = [t for t in sources if not is_safe_task_id(t)]
    if odd:
        print(f"error: --important-if: not a task id: "
              f"{', '.join(map(repr, odd))}. Nothing was created.",
              file=sys.stderr)
        return None, 2
    unit = os.environ.get(DRIVE_UNIT_ENV, "")
    if args.important:
        if markers.by_itself():
            print(f"error: --important: {_important.IN_DRIVE}",
                  file=sys.stderr)
            return None, 1
        return _important.record("journal new --important",
                                 _utcnow_iso()), 0
    alone = markers.by_itself()
    if (unit or alone) and sources:
        if unit:
            # The team folder as the drive timer named the unit
            # (resolved): the journal's, the one --journal-dir names
            # before a link in it is followed, or the folder a drive runs
            # in.
            teams = [paths.root.parent, Path.cwd().resolve()]
            if args.journal_dir:
                teams.append(Path(args.journal_dir).expanduser().absolute()
                             .parent.resolve())
            own = next(filter(None, (drive_timer.drive_task(team, unit)
                                     for team in teams)), None)
            where = f"drive {own}"
        else:
            # A worker: its unit names no task, so its own task is the one
            # this session holds by the journal's claims (`worker take`
            # claimed it for the session).
            me = _owner.current_owner()
            own = None if me is None else _held_by(paths, me)
            where = f"a worker's task {own}"
        others = [t for t in sources if t != own]
        if others:
            log.info("new: in %s, --important-if %s copies nothing", where,
                     others)
            print(f"note: --important-if: a drive or a worker copies only "
                  f"the mark of its own task ({own or 'none here'}), so "
                  f"{', '.join(others)} gave none.", file=sys.stderr)
        sources = [t for t in sources if t == own]
        folder = _important.folder_of(paths, own) if sources else None
        if folder is not None and not _important.set_by_person(folder):
            log.info("new: in %s, its mark is a copy; not copied", where)
            print(f"note: --important-if: the mark of {own} is itself a "
                  f"copy, and a drive or a worker does not copy one again.",
                  file=sys.stderr)
            sources = []
    marked = [t for t in sources if _important.is_important(paths, t)]
    if not marked:
        return None, 0
    log.info("new: important, as %s is", ", ".join(marked))
    return _important.record(_important.COPIED, _utcnow_iso(), marked), 0


def _ensure_operator_folder(paths: JournalPaths) -> str:
    """Make ``journal/operator/`` and its list of grandfathered tasks if
    they are not there yet (:func:`operator_words.ensure`): "", or why it
    cannot. Once made, it returns at once, so a drive's box (where the
    folder is read-only) never fails here. A command that went on without
    it would lose what the list keeps: a task claimed then is parked
    again for an answer given the old way, and one queued then is listed
    later as queued before."""
    try:
        operator_words.ensure(paths)
    except OSError as exc:
        log.warning("cannot make %s: %s", operator_words.folder(paths), exc,
                    extra=ALSO_PRINTED)
        return (f"cannot make {paths.root.name}/{operator_words.FOLDER}/, "
                f"where the Operator's words are kept: {exc}")
    return ""


def _unclear_operator_words(prd_text: str, wanted: bool,
                            what: str = "brief") -> str:
    """Why ``--operator-words``, run outside a drive, would keep nothing
    from this brief (or *what* it is), else "". A drive's flag is no
    refusal: it keeps nothing by rule (:func:`_record_brief` says so)."""
    if not wanted or markers.by_itself():
        return ""
    try:
        said = operator_words.brief_quote(prd_text)
    except operator_words.UnclearQuote as exc:
        why = str(exc).replace("the brief", f"the {what}")
        return (f"{why}, so what Markdown shows as the Operator's quote is "
                f"unclear. {exc.fix}")
    if said is None:
        return (f"the {what} has no \"Operator's original message "
                f"(verbatim)\" section quoting them (`>` lines). Without the "
                f"flag the {what} is queued as context, not their words")
    return ""


def _record_brief(paths: JournalPaths, task_id: str, prd_text: str,
                  wanted: bool, what: str = "brief",
                  command: str = "new") -> None:
    """With ``--operator-words``, outside a drive, keep what the brief's
    verbatim section quotes as the Operator's words (checked clear by
    :func:`_unclear_operator_words` before the task was made). So for
    *what* ``journal`` *command* was given. Never by
    default: a program that queues tasks unattended (an approval hand-off,
    say) may have put a teammate's text under that heading."""
    where = operator_words.shown(paths, task_id)
    if wanted and markers.by_itself():
        print(f"  operator:     none: queued by a drive or a worker, so the "
              f"{what}'s quote "
              f"is not recorded as the Operator's words (only `journal "
              f"{command} --operator-words` from the Operator's own session "
              f"writes {where})")
        return
    try:
        said = operator_words.brief_quote(prd_text)
    except operator_words.UnclearQuote:
        said = None
    if said is None:
        return
    if not wanted:
        print(f"  operator:     none: the {what}'s quote is not recorded as "
              f"the Operator's words (only `journal {command} "
              f"--operator-words`, from the Operator's own session, writes "
              f"{where})")
        return
    try:
        operator_words.record_brief(paths, task_id, prd_text)
    except OSError as exc:
        log.warning("%s: %s: the %s's quote was not recorded: %s", command,
                    task_id, what, exc, extra=ALSO_PRINTED)
        print(f"  operator:     none: {where} cannot be written here ({exc}), "
              f"so the {what}'s quote is not the Operator's words")
        return
    print(f"  operator:     {where} (the {what}'s quote, as the Operator's "
          f"words):")
    for line in said.splitlines():
        print(f"                > {operator_words.printable(line)}")


def cmd_operator_ok(args: argparse.Namespace) -> int:
    """Read-only: the Operator's landing OKs for exactly this commit that
    still stand (``journal answer --ok``, and no later answer on that
    task). Exit 0 when there is one, 1 when there is none, 2 when the
    commit is not a whole 40-hex id."""
    tip = args.tip.strip().lower()
    if not operator_words.is_tip(tip):
        print(f"error: {args.tip!r} is not a whole commit id (40 hex "
              f"digits); an OK names exactly one commit.", file=sys.stderr)
        return 2
    paths = _paths_from_args(args)
    try:
        oks = operator_words.oks_for(paths, tip)
    except OSError as exc:
        print(f"error: cannot read {operator_words.folder(paths)}: {exc}",
              file=sys.stderr)
        return 2
    if args.format == "json":
        # "standing": an OK that a later answer ended is left out. 0.7's
        # first version listed those too, and said nothing about it.
        print(json.dumps({"tip": tip, "standing": True, "oks": [
            {"task": e.task_id, "at": e.at, "id": e.id, "answer": e.text}
            for e in oks]}, indent=2))
    elif oks:
        for e in oks:
            print(f"OK for {tip}: task {e.task_id}, answered {e.at}, in "
                  f"{operator_words.shown(paths, e.task_id)}")
    else:
        print(f"No OK from the Operator for {tip} stands in "
              f"{operator_words.folder(paths)} (a later answer on the same "
              f"task ends one).")
    return 0 if oks else 1


# ---------------------------------------------------------------------------
# tell  (more words for a task that is queued or at work)
# ---------------------------------------------------------------------------

_NEW_TASK = ("Nobody reads its brief any more: queue a new task for this "
             "(`tigerharness journal new --prd <brief.md>`).")


def cmd_tell(args: argparse.Namespace) -> int:
    """``journal tell`` under the task's lock: see :func:`_tell_locked`."""
    try:
        if args.note == "-":
            data = sys.stdin.buffer.read(operator_words.MAX_READ + 1)
        else:
            with open(Path(args.note).expanduser(), "rb") as handle:
                data = handle.read(operator_words.MAX_READ + 1)
        words = data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read --note {args.note!r}: {exc}. Nothing was "
              f"written.", file=sys.stderr)
        return 2
    if not words.strip():
        print(f"error: --note {args.note!r} is empty. Nothing was written.",
              file=sys.stderr)
        return 2
    paths = _paths_from_args(args)
    return _run_locked(paths, args.task_id,
                       lambda: _tell_locked(args, paths, words))


def _tell_locked(args: argparse.Namespace, paths: JournalPaths,
                 words: str) -> int:
    """Add *words* to the end of an unfinished task's brief
    (:mod:`tigerharness.journal.tell`), and have the session at work on it,
    if there is one, hear of it. The task's status does not change.

    In a drive or a worker only for the task that session holds itself: what
    it read on the way must not reach another task as part of its brief."""
    status = _load_task(paths, args.task_id)
    if status is None:
        if paths.task_exists(args.task_id, archived=True):
            print(_NEW_TASK, file=sys.stderr)
        return 1
    if status.retired:
        print(f"error: {_retired_refusal(status, 'add to its brief')}",
              file=sys.stderr)
        return 1
    alone = markers.by_itself()
    if alone:
        me = _owner.current_owner()
        if (me is None or status.owner != me
                or status.state is not State.IN_PROGRESS):
            held = _held_by(paths, me) if me else None
            log.warning("tell refused: %s is not this session's (%s is set)",
                        status.id, alone, extra=ALSO_PRINTED)
            print(f"error: a session in a drive or a worker adds only to the "
                  f"brief of the task it holds itself ({held or 'none here'}"
                  f"), not to {status.id}'s. Nothing was written.",
                  file=sys.stderr)
            return 1
    if status.state is State.DONE:
        print(f"error: {_named(status)} is finished. {_NEW_TASK} Nothing "
              f"was written.", file=sys.stderr)
        return 1
    unclear = _unclear_operator_words(words, args.operator_words, "note")
    if unclear:
        print(f"error: --operator-words: {unclear}. Nothing was written.",
              file=sys.stderr)
        return 2
    # Before the words, as `new` does: made later, the folder would list
    # the task as queued before it, and a quote in the note as theirs.
    cannot = _ensure_operator_folder(paths)
    if cannot:
        print(f"error: {cannot}. Nothing was written.", file=sys.stderr)
        return 1
    ok = (_standing_tip(paths, status.id)
          if args.operator_words and not alone else None)
    try:
        tell.append(paths, status.id, words, _teller(args))
    except OSError as exc:
        log.warning("tell refused: %s: %s", status.id, exc, extra=ALSO_PRINTED)
        print(f"error: cannot add to the brief of {status.id}: {exc}. "
              f"Nothing was written.", file=sys.stderr)
        return 1
    log.info("tell: added to the brief of %s", status.id)
    print(f"Added to the brief of {_named(status)}.")
    _record_brief(paths, status.id, words, args.operator_words, "note",
                  "tell")
    if ok and _standing_tip(paths, status.id) is None:
        print(f"Their new words end the Operator's OK to land {ok}: nothing "
              f"lands on it now; for a new one the task has to ask again.")
    print(_who_hears(paths, status))
    return 0


def _standing_tip(paths: JournalPaths, task_id: str) -> str | None:
    """The commit of the task's landing OK, while one stands and can be
    read."""
    with contextlib.suppress(OSError):
        ok = operator_words.standing_ok(paths, task_id)
        return ok.keys["ok"] if ok else None
    return None


def _teller(args: argparse.Namespace) -> str:
    """Whose words they are, for their heading: one line. Without ``--by``
    it says "the Operator" only for words that came with their flag, since a
    teammate's session runs this too; and a drive's always say that they are
    a drive's."""
    name = operator_words.printable(" ".join((args.by or "").split()))[:80]
    if markers.by_itself():
        drive = "the drive or worker that works this task"
        return f"{name}, in {drive}" if name else drive
    return name or ("the Operator" if args.operator_words
                    else "a session a person opened")


def _who_hears(paths: JournalPaths, status: Status) -> str:
    """Have the session whose claim on *status* stands hear of its brief's
    new part; what ``tell`` prints of it. A claim whose process is gone
    counts: its session may be resumed, and then goes on under it."""
    trouble = ""
    if status.session_ref is not None:
        try:
            tell.mark(paths, status)
        except OSError as exc:
            # The words are there: failing now would have them written twice.
            trouble = str(exc)
            log.warning("tell: cannot leave word for the session that holds "
                        "%s: %s", status.id, exc, extra=ALSO_PRINTED)
    if not _attended(status):
        return ("No session is at work on it: whoever takes it next reads "
                "the words in its brief."
                + (" The session that had it hears of them, should it go on."
                   if status.session_ref is not None and not trouble else ""))
    owner = status.owner
    assert owner is not None  # attended, so claimed
    at_work = f"A session is at work on it ({_owner.describe(owner)})"
    if trouble:
        return (f"{at_work}, but it does not hear of this by itself: "
                f"{trouble}. Tell it, or stop and resume the task.")
    if status.stop_asked:
        return (f"{at_work}, which was asked to stop, and hears that alone: "
                f"the next one reads the whole brief.")
    tool = _tool_at_work(paths, status.persona, owner)
    if tool and (_worker_of(paths, status) or _hook_tells(paths, tool)):
        return (f"{at_work}: it hears of it after one of its next tool "
                f"calls, or at its next `journal step-done`.")
    return (f"{at_work}: it hears of it at its next `journal step-done` or "
            f"`claim`, or before it can release the task as done."
            + (" `tigerharness init --refresh` brings the team's stop check "
               "up to date, which tells it sooner."
               if tool and tool.setup and tool.setup.hears_tell else ""))


def _tool_at_work(paths: JournalPaths, persona: str | None,
                  owner: _owner.Owner) -> Adapter | None:
    """The tool of the session *owner*: what its process runs, else, where
    that does not say (a sandbox with processes of its own), the tool that
    works *persona*'s tasks. None without a session id, by which a hook
    knows its session: a person at a terminal, say."""
    if not owner.session_id:
        return None
    found = (_owner.read_stat(owner.pid)
             if _owner.is_alive(owner) is _owner.Liveness.ALIVE else None)
    name = _owner.agent_name(found) if found else None
    tool = (vendors.adapter(name) if name
            else vendors.of_persona(paths.root.parent, persona))
    return None if isinstance(tool, vendors.NoTool) else tool


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

def _read_tray(tray: Path, ids: list[str]) -> tuple[list[Status], list[str]]:
    """The tasks of *tray* named by *ids*, as ``(statuses, malformed
    ids)``: malformed is a status.json that is unreadable or invalid (an
    ``id`` that is not its folder's name included). One that left the tray
    since it was listed is in neither."""
    rows: list[Status] = []
    malformed: list[str] = []
    for task_id in ids:
        try:
            rows.append(read_status(tray / task_id / "status.json", task_id))
        except FileNotFoundError:
            log.info("list: %s left %s/ while being read", task_id, tray.name)
        except (JournalModelError, OSError):
            malformed.append(task_id)
    return rows, malformed


def _not_in_active(paths: JournalPaths, task_id: str) -> str:
    """Why ``active/`` holds no task *task_id* (a safe id): the folder it
    is in instead, or that this journal has no such task."""
    parked = paths.needs_input_dir(task_id)
    if (parked / "status.json").is_file():
        with contextlib.suppress(JournalModelError, OSError):
            status = read_status(parked / "status.json", task_id)
            if not status.retired and (status.state is State.NEEDS_INPUT
                                       or _answer_cut_off(status)):
                return f"{_awaits_answer(status)} It is in {parked.parent}"
        return f"task {task_id} is in {parked.parent}, not in active/"
    closed = paths.task_dir(task_id, archived=True)
    if (closed / "status.json").is_file():
        return (f"task {task_id} is closed (finished, or aborted): it is in "
                f"{closed.parent}")
    return f"no task with id {task_id!r} in {paths.root}"


def _load_task(paths: JournalPaths, task_id: str) -> Status | None:
    """The task in ``active/``, or None after printing why not: no such
    task there, or a status.json that cannot be read or is invalid. Every
    command that changes a task refuses an invalid one rather than act on
    what it says."""
    try:
        path = paths.status_json(task_id)
    except JournalPathError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    if not path.is_file():
        print(f"error: {_not_in_active(paths, task_id)}", file=sys.stderr)
        return None
    try:
        return read_status(path, task_id)
    except (JournalModelError, OSError) as exc:
        log.warning("task %s is unreadable or invalid: %s", task_id, exc,
                    extra=ALSO_PRINTED)
        print(f"error: task {task_id!r} cannot be read or is invalid "
              f"({path}): {exc}", file=sys.stderr)
        return None


def _run_locked(paths: JournalPaths, task_id: str,
                body: Callable[[], int], wait_s: float | None = None) -> int:
    """Run *body* holding the task's lock (:mod:`.lock`), so its read,
    checks and write cannot interleave with another command's. Exit 1,
    changing nothing, when the lock cannot be had: an unsafe id, no
    journal, or another command holding it past the wait (*wait_s*, or
    the lock's own)."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(task_lock(paths, task_id, wait_s=wait_s))
        except JournalPathError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return body()


def _team_root_of(paths: JournalPaths) -> Path | None:
    """The team folder that owns this journal (``<team>/journal/``), or
    None when the journal does not sit in one."""
    candidate = paths.root.parent
    return candidate if (candidate / "configs" / "personas.yaml").is_file() else None


def _resolve_persona(paths: JournalPaths, given: str,
                     flag: str) -> tuple[str | None, str]:
    """A persona named on the command line, as ``(canonical, "")``, or
    ``(None, error)``.

    The name is resolved through the team roster, aliases included, so a
    worklog entry carries the persona's canonical name; a name the roster
    does not know is refused, because its note would be filed under a
    persona the team does not have. Outside a team folder there is no
    roster, and the name is taken as given. So it is, with a warning,
    when the roster cannot be read (PyYAML missing, or a malformed
    ``personas.yaml``): refusing every name then would stop every drive
    over a problem the drive cannot fix."""
    name = given.strip()
    if not name:
        return None, f"{flag} cannot be blank"
    team_root = _team_root_of(paths)
    if team_root is None:
        return name, ""
    roster = team_root / "configs" / "personas.yaml"
    aliases = read_team_alias_map(team_root)
    if not aliases:
        log.warning("cannot read the roster in %s; %s %r taken as given",
                    roster, flag, name, extra=ALSO_PRINTED)
        print(
            f"warning: cannot read the roster in {roster} (PyYAML missing, "
            f"or the file is malformed or lists nobody); taking {flag} "
            f"{name!r} as given",
            file=sys.stderr,
        )
        return name, ""
    canonical = aliases.get(_normalize_persona_key(name))
    if canonical is None:
        return None, (
            f"{flag} {name!r} is not on the roster in {roster}; that would "
            f"file work under a persona the team does not have"
        )
    return canonical, ""


def _resolve_driver(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Canonicalize ``args.driver`` in place (:func:`_resolve_persona`):
    0, or 2 after printing why the name is refused. No ``--driver`` (or an
    empty one) is left alone."""
    if not getattr(args, "driver", None):
        return 0
    name, error = _resolve_persona(paths, args.driver, "--driver")
    if name is None:
        print(f"error: {error}", file=sys.stderr)
        return 2
    args.driver = name
    return 0


def _state_cell(paths: JournalPaths, status: Status) -> str:
    """The STATE column of a task in ``active/``: its state, or the word
    for why no drive takes it, as the sweep tells them apart."""
    if is_paused(status):
        return "paused"
    if status.stop_asked:
        return "stopping"
    if status.retired:
        return status.state.value
    if (at_claim_cap(status) and not _attended(status)
            and status.state in (State.PENDING, State.IN_PROGRESS)):
        return "out of tries"
    if status.state is State.PENDING and deps.unmet(paths, status):
        return "waiting"
    return status.state.value


def _mark_word(task_id: str, marks: set[str],
               folders: dict[str, Path]) -> str:
    """The IMPORTANT cell of ``journal list``: ``yes`` for a mark a person
    set, ``copied`` for any other (copied from another task's by
    ``journal new --important-if``, or not written by a command)."""
    if task_id not in marks:
        return ""
    return "yes" if _important.set_by_person(folders[task_id]) else "copied"


def _marked_id(status: Status, marks: set[str]) -> str:
    """A task's id as the sweep shows it: ``[important]`` before it when
    the task is marked (:mod:`tigerharness.journal.important`). Before
    the id, where no title can reach, so a task titled "[important] ..."
    cannot pass for one."""
    return ("[important] " if status.id in marks else "") + status.id


#: Said wherever a task's other tool is shown.
_TOOL_NOTE = ("the `vendor:` of a task's persona in configs/personas.yaml "
              "asks for it. Only a session of that tool can claim these "
              "tasks; the drive timer starts one")


def _tool_words(tool: Adapter | vendors.NoTool) -> str:
    """The tool a task needs, or why there is none, for a person."""
    return (f"none ({tool.why})" if isinstance(tool, vendors.NoTool)
            else tool.title)


def _tools_json(tools: dict[str, Adapter | vendors.NoTool],
                waits: dict[str, str]) -> dict[str, object]:
    """The JSON's ``tools``, by task id, what they mean, and why a task
    waits for its tool; no such key when every task needs the team's own."""
    if not tools:
        return {}
    return {"tools": {
        tid: ({"vendor": None, "why": tool.why}
              if isinstance(tool, vendors.NoTool)
              else {"vendor": tool.name, "why": ""})
        for tid, tool in tools.items()}, "tools_note": _TOOL_NOTE,
        "waits_for_tool": waits}


def _for_this_session(paths: JournalPaths, result: SweepResult,
                      ) -> tuple[SweepResult, list[str]]:
    """*result* with only those tasks to start or resume that the session
    running this command may claim (:func:`tigerharness.vendors.refusal`),
    and the ids of the others. A person in a terminal, and a team with one
    vendor, get them all."""
    team_dir = paths.root.parent
    mine = (_owner.claiming_vendor() if vendors.may_name_one(team_dir)
            else None)
    if mine is None:
        return result, []
    view = result.for_session(mine.name)
    its = {s.id for s in view.resumable() + view.pending}
    return view, [s.id for s in result.resumable() + result.startable()
                  if s.id not in its]


def _waits_lines(waits: dict[str, str]) -> None:
    """Why tasks do not start now, for a person: a team with more than one
    vendor alone has any (:func:`tigerharness.vendor_waits.by_task`)."""
    if waits:
        print()
        print("Waiting for their tool, at the drive timer's last check "
              "(`tigerharness journal due` looks again and says more):")
        for tid, why in waits.items():
            print(f"  - {tid}: {why}")


def cmd_list(args: argparse.Namespace) -> int:
    """The tasks in ``active/``, then those parked in ``needs_input/``."""
    paths = _paths_from_args(args)
    rows, malformed = _read_tray(paths.active, paths.list_active_ids())
    seen = {s.id for s in rows}  # one parked since: shown as it was read
    parked, bad = _read_tray(
        paths.needs_input,
        [i for i in paths.list_needs_input_ids() if i not in seen])
    malformed += bad
    _note_per_user(args, paths)
    folders = {**{s.id: paths.active / s.id for s in rows},
               **{s.id: paths.needs_input / s.id for s in parked}}
    marks = {t for t, f in folders.items() if _important.marked(f)}
    tools = other_tools(paths, rows + parked)
    waits = vendor_waits.by_task(paths, rows, tools)

    if args.format == "json":
        # Status.to_dict() (not dataclasses.asdict) so each row has the
        # exact on-disk shape and round-trips through Status.from_json.
        print(json.dumps(
            {
                "journal": str(paths.root),
                "active": [s.to_dict() for s in rows],
                "needs_input": [s.to_dict() for s in parked],
                "malformed": malformed,
                "important": sorted(marks),
                **_tools_json(tools, waits),
            },
            indent=2,
        ))
        return 0

    if not rows and not parked and not malformed:
        print(f"No active tasks in {paths.root}.")
        return 0

    # A task in the tray waits for an answer whatever its status.json says
    # (an answer killed before its move left in_progress there), unless it
    # is done: an abort killed before its move.
    cells = [(s, _state_cell(paths, s)) for s in rows]
    cells += [(s, s.state.value if s.state is State.DONE
               else State.NEEDS_INPUT.value) for s in parked]
    wide = max([len("ID"), *(len(s.id) for s, _ in cells)])
    # The mark has a column of its own, where no title can reach; only
    # when a task is marked, so a team that marks none sees the old table.
    mark_head, mark_rule = ("IMPORTANT  ", "---------  ") if marks else ("", "")
    # So has the tool, in a team with more than one vendor.
    tool_cells = {tid: "none" if isinstance(tool, vendors.NoTool)
                  else tool.title for tid, tool in tools.items()}
    tool_wide = max(map(len, ["TOOL", *tool_cells.values()]))
    tool_head, tool_rule = (
        (f"{'TOOL':{tool_wide}}  ", "-" * tool_wide + "  ") if tools
        else ("", ""))
    print(
        f"{'ID':{wide}}  {'STATE':12}  {'KIND':8}  "
        f"{'PERSONA':12}  {tool_head}{mark_head}TITLE"
    )
    print(
        f"{'-'*wide}  {'-'*12}  {'-'*8}  "
        f"{'-'*12}  {tool_rule}{mark_rule}-----"
    )
    for s, state_cell in cells:
        persona_cell = s.persona if s.persona else "(none)"
        mark_cell = f"{_mark_word(s.id, marks, folders):9}  " if marks else ""
        tool_cell = (f"{tool_cells.get(s.id, ''):{tool_wide}}  " if tools
                     else "")
        print(
            f"{s.id:{wide}}  {state_cell:12}  {s.kind:8}  "
            f"{persona_cell:12}  {tool_cell}{mark_cell}"
            f"{operator_words.printable(s.title)}"
        )
    if tools:
        print()
        print(f"TOOL, where it is not the team's own: {_TOOL_NOTE}.")
        for tid, tool in tools.items():
            if isinstance(tool, vendors.NoTool):
                print(f"  - {tid}: {_tool_words(tool)}")
        _waits_lines(waits)
    retired = [s.id for s in rows + parked
               if s.retired and s.state is not State.DONE]
    if retired:
        print()
        print(
            f"Retired (kind=workflow; this version cannot run them): "
            f"{len(retired)}. Finish one with tigerharness 0.6.2, or close "
            f"it with `tigerharness journal abort <id>`."
        )
    if malformed:
        print()
        print(f"Malformed (status.json unreadable): {len(malformed)}")
        for tid in malformed:
            print(f"  - {tid}")
    return 0


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

def cmd_status(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    status = _load_task(paths, args.task_id)
    if status is None:
        return 1
    # Beside the JSON, which is the task's status.json as it is.
    for tool in other_tools(paths, [status]).values():
        print(f"note: tool: {_tool_words(tool)}. Not the team's own: "
              f"{_TOOL_NOTE}.", file=sys.stderr)
    print(json.dumps(status.to_dict(), indent=2))
    return 0


# ---------------------------------------------------------------------------
# sweep
# ---------------------------------------------------------------------------

def cmd_sweep(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    # --driver is recorded, nothing more: the JSON names the persona this
    # drive runs as, resolved through the roster like claim's. It once
    # drove the lane view (ADR 0012), which ADR 0014 removed; the flag
    # stays so a drive that still passes it keeps working.
    rc = _resolve_driver(args, paths)
    if rc:
        return rc
    driver = getattr(args, "driver", None)
    paths.ensure()
    _note_per_user(args, paths)
    result = sweep(paths, caller_says_why=True)  # it prints the misplaced
    now = time.time()
    try:
        parallel, board_error = board.read_parallel(paths)[0], None
    except board.BoardError as exc:
        # The drive timer's gate refuses on this; a drive by hand goes on
        # one task at a time, and says why.
        parallel, board_error = board.DEFAULT_PARALLEL, str(exc)
        print(f"warning: {exc} Working one task at a time until it is "
              f"fixed.", file=sys.stderr)
    offered, not_mine = _for_this_session(paths, result)
    if result.tools:  # the drive timer picks by the same places
        from . import limit

        offered = limit.as_claimed(offered)
    actionable = offered.actionable(parallel)
    waits = vendor_waits.by_task(paths, result.resumable() + result.pending,
                                 result.tools, now)

    if args.format == "json":
        payload = {
            "summary": result.to_summary(),
            "archived": result.archived,
            "pending": [s.id for s in result.pending],
            "in_progress_idle": [s.id for s in result.in_progress_idle],
            "in_progress_busy": [s.id for s in result.in_progress_busy],
            "in_progress_crashed": [s.id for s in result.in_progress_crashed],
            "owner_unknown": result.owner_unknown,
            "busy_age": {s.id: age_text(s, now)
                         for s in result.in_progress_busy},
            "waiting": {tid: [list(w) for w in waits]
                        for tid, waits in result.waits.items()},
            "at_cap": [s.id for s in result.at_cap],
            "blocked": [s.id for s in result.blocked],
            "needs_input": [s.id for s in result.needs_input],
            "paused": [s.id for s in result.paused],
            "stopping": [s.id for s in result.in_progress_busy
                         if s.stop_asked],
            "retired": [s.id for s in result.retired],
            "malformed": [
                {"task_id": m.task_id, "error": m.error}
                for m in result.malformed
            ],
            "actionable": [s.id for s in actionable],
            "parallel": parallel,
            "board_error": board_error,
            "misplaced": [
                {"task_id": tid, "recorded_root": root}
                for tid, root in result.misplaced
            ],
            "provenance_unknown": result.provenance_unknown,
            "important": sorted(result.important),
            **_tools_json(result.tools, waits),
            **({"not_for_this_session": not_mine} if not_mine else {}),
        }
        if driver:
            payload["driver"] = driver
        print(json.dumps(payload, indent=2))
        return 0

    print(result.to_summary()
          + (f" Works {parallel} tasks at once." if parallel > 1 else ""))
    if result.archived:
        print()
        print("Archived (moved to done/):")
        for tid in result.archived:
            print(f"  - {tid}")
    if actionable:
        print()
        print("Actionable (pick one of these next):")
        for s in actionable:
            print(f"  - {_marked_id(s, result.important)}  [{s.state.value}]  {operator_words.printable(s.title)}")
    elif offered.pending:
        print()
        print(f"Pending work waits: {len(result.in_progress_busy)} busy "
              f"task(s) fill this team's setting of {parallel} at once "
              f"(`tigerharness journal parallel` shows it).")
    if not_mine:
        print()
        print(f"Not for this session, which runs on another tool than these "
              f"tasks need (a claim is refused): {', '.join(not_mine)}")
    if result.tools:
        print()
        print(f"Another tool than the team's own ({_TOOL_NOTE}):")
        for tid, tool in result.tools.items():
            print(f"  - {tid}  {_tool_words(tool)}")
        _waits_lines(waits)
    if result.in_progress_busy:
        print()
        print("Busy (LEAVE ALONE -- a live session owns these):")
        for s in result.in_progress_busy:
            # Busy means the owner is alive or uncheckable, so it is set.
            print(f"  - {_marked_id(s, result.important)}  {operator_words.printable(s.title)}  "
                  f"(held by {_owner.describe(s.owner)}; last written "
                  f"{age_text(s, now)} ago)")
            if s.stop_asked:
                print("      the Operator asked to stop it: it pauses once "
                      "its session has finished the step it is on.")
            if s.id in result.owner_unknown:
                print(
                    f"      cannot tell whether that process still runs "
                    f"(another pid namespace, or /proc hides it), so it is "
                    f"never taken over automatically. If its session is "
                    f"gone, the Operator can run `tigerharness journal "
                    f"release {s.id}`."
                )
    if result.paused:
        print()
        print("Paused (the Operator stopped these; `tigerharness journal "
              "resume <id>` lets a drive take one again):")
        for s in result.paused:
            print(f"  - {_marked_id(s, result.important)}  {operator_words.printable(s.title)}")
    if result.waiting:
        print()
        print("Waiting (each starts once every task it names is done):")
        for s in result.waiting:
            waits = result.waits[s.id]
            print(f"  - {_marked_id(s, result.important)}  {operator_words.printable(s.title)}  (after "
                  + ", ".join(f"{dep}: {state}" for dep, state in waits) + ")")
            if deps.never(waits):
                print(f"      never starts by itself: a task it waits for "
                      f"was aborted, or is missing or unreadable. "
                      f"`tigerharness journal after {s.id} --clear` lifts "
                      f"the wait; `journal abort {s.id}` closes it.")
    if result.at_cap:
        print()
        print("At the claim cap (out of tries, so not picked; a person "
              "decides: `tigerharness journal release <id>` allows one more "
              "drive, `journal abort <id>` closes it):")
        for s in result.at_cap:
            print(f"  - {_marked_id(s, result.important)}  [{s.state.value}]  {operator_words.printable(s.title)}  "
                  f"({s.sessions}/{s.max_sessions} claims)")
    if result.blocked:
        print()
        print("Blocked (need human attention):")
        for s in result.blocked:
            print(f"  - {_marked_id(s, result.important)}  {operator_words.printable(s.title)}")
    if result.needs_input:
        print()
        print("Parked (needs_input/: waiting for the Operator's answer):")
        for s in result.needs_input:
            print(f"  - {_marked_id(s, result.important)}  {operator_words.printable(s.title)}")
    if result.retired:
        print()
        print(
            "Retired (kind=workflow; never picked -- finish with "
            "tigerharness 0.6.2, or close with `journal abort <id>`):"
        )
        for s in result.retired:
            print(f"  - {_marked_id(s, result.important)}  [{s.state.value}]  {operator_words.printable(s.title)}")
    if result.malformed:
        print()
        print("Malformed status.json (sweep skipped these):")
        for m in result.malformed:
            print(f"  - {m.task_id}: {m.error}")
    if result.misplaced:
        print()
        print(
            "MISPLACED tasks (sitting in this journal but scheduled "
            "into another -- migrate or investigate):"
        )
        for tid, root in result.misplaced:
            print(f"  - {tid}  (scheduled into: {root})")
    if result.provenance_unknown:
        print()
        print(
            f"({len(result.provenance_unknown)} task(s) predate "
            f"provenance recording -- placement unknown, not checked.)"
        )
    return 0


def cmd_due(args: argparse.Namespace) -> int:
    """Would a drive claim a task now? The drive timer's gate.

    Exit 0 when it would, 10 when it would not, 255 when something needs a
    person: the journal or a task entry cannot be read, there is work but a
    session here would not run on the subscription (or a drive's claim was
    refused for that within the day), or pending work waits behind a busy
    task that has not been written for six hours, or nothing is due or
    pending and a task waits for one that will never be done, or the board
    setting cannot be used (:mod:`tigerharness.journal.due` has the rules).
    Read-only.
    """
    from tigerharness import _version
    from tigerharness.journal import due

    paths = _paths_from_args(args)
    _version.note_in_log()  # a check of the drive timer starts here
    c = due.check(paths, Path.cwd(), caller_says_why=True)
    _note_per_user(args, paths)
    if args.format == "json":
        print(json.dumps({
            "journal": str(paths.root),
            "due": c.code == due.DUE_YES,
            "exit": c.code,
            "summary": c.summary,
            "actionable": c.actionable,
            "busy": c.busy,
            "malformed": [tid for tid, _ in c.malformed],
            "stale": [tid for tid, _ in c.stale],
            "stuck": [tid for tid, _ in c.stuck],
            "billing_refused": c.refused is not None,
            "problems": c.problems(),
            "api_billing": list(c.billing.sources),
            "other_login": list(c.billing.login),
            "billing_unchecked": list(c.billing.unchecked),
            "error": c.error,
            "parallel": c.parallel,
            "board_error": c.board_error,
            "waiting_for_slot": c.waiting_for_slot,
            "slots": None if c.slots is None else {
                "limit": c.slots.limit,
                "in_use": len(c.slots.held),
                "holders": [h.describe() for h in c.slots.held],
            },
            "slot_error": c.slot_error,
            "paused": c.paused or None,
            "usage_error": c.usage_error,
            **({} if c.by_vendor is None else {
                "startable": c.startable,
                "by_vendor": [{
                    "vendor": v.name or None, "tool": v.title,
                    "teams_own": v.own, "tasks": v.tasks, "free": v.free,
                    "needs_a_person": v.troubles,
                    "paused": v.paused or None} for v in c.by_vendor]}),
        }, indent=2))
        return c.code
    problems = c.problems()
    for problem in problems:
        print(f"journal due ({paths.root}): {problem}", file=sys.stderr)
    if c.paused:
        # No later check does while a problem (the drive limit) stands.
        then = "" if problems else " A later check starts the drive."
        none = c.by_vendor and not any(v.free for v in c.by_vendor)
        why = "no vendor that has work can start now" if none else c.paused
        print(f"due: {', '.join(c.actionable)}, but {why}.{then}")
    elif c.waiting_for_slot:
        assert c.slots is not None
        print(f"due: {', '.join(c.actionable)}, but waiting for a free drive "
              f"slot: {c.slots.describe()}. A later check starts the drive.")
    elif not problems:
        ids = c.actionable if c.by_vendor is None else c.startable
        print(f"due: {', '.join(ids)}" if ids else c.nothing_due())
    if c.code != due.DUE_REFUSED:  # then the problems above say it
        for v in c.by_vendor or ():
            if not v.free:
                print(f"waiting: {', '.join(v.tasks)} ({v.title}): {v.why()}")
    return c.code


# ---------------------------------------------------------------------------
# claim / release  (instant session hand-off; see docs/journal-instant-resume.md)
# ---------------------------------------------------------------------------

def _write_status_atomic(paths: JournalPaths, status: Status) -> None:
    """Write status.json atomically, reusing the scaffolder's canonical
    helper so claim/release share its crash-safe, concurrency-safe write
    path (unique same-dir temp + fsync + os.replace -- no fixed temp name
    that racing writers could clobber)."""
    _write_atomic(paths.status_json(status.id), status.to_json())


def _note_done_by(paths: JournalPaths, status: Status) -> None:
    """Leave the name of this agent session beside a task it is about
    to mark done, so that its own board watch does not wake it to check it
    (:mod:`tigerharness.board_watch`). Beside, not in status.json: a key
    there would make every done task unreadable to an older tigerharness.
    Outside a session there is no name to leave, and one left by a release
    that failed goes. Best effort: without it, the session is woken."""
    path = paths.done_by(status.id)
    session = _owner.session_id(os.environ)
    try:
        if session:
            _write_atomic(path, json.dumps({
                "session": session, "sessions": status.sessions}) + "\n")
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("release: could not write %s: %s", path, exc)


def _write_driver_claim_entry(
    paths: JournalPaths, status: Status, reason: str, driver: str,
) -> None:
    """Write the thin DRIVER worklog entry for a real claim (the "I drove
    this" record, filed under the driver persona). Best-effort: a disk
    hiccup here must not fail an otherwise-successful claim, so an
    ``OSError`` is warned-and-swallowed. The substantive work note is
    written later (release / step-done) and IS hard-gated."""
    try:
        worklog.write_entry(paths, worklog.WorklogEntry(
            task_id=status.id,
            persona=driver,
            step="drive",
            kind=status.kind,
            role="driver",
            objective=status.title,
            reason=reason,
            started_at=_utcnow_iso(),
            body=(
                f"Drove `{status.id}` ({reason}); "
                f"session {status.sessions}/{status.max_sessions}; "
                f"kind={status.kind}."
            ),
        ))
    except OSError as exc:
        print(
            f"warning: could not write driver worklog entry for "
            f"{status.id}: {exc}",
            file=sys.stderr,
        )


def _write_task_work_entry(
    paths: JournalPaths, status: Status, output_path: str | None,
    spent: str = "",
) -> int:
    """Write the assigned persona's kind=task work note from
    ``--output``, with what the task cost (*spent*) as its last line,
    returning 0 on success or a non-zero CLI code on
    refusal. Unlike the driver claim trace, this is a HARD gate: a
    missing, unreadable, or empty note refuses the done-transition so a
    task cannot be marked done without leaving the persona's record of the
    work. Stamps ``persona`` from ``status.persona`` (the assigned
    persona) so the attribution can't be wrong."""
    if not output_path:
        print(
            "error: --output <file> is required to mark a kind=task done "
            "in a drive (the assigned persona's work note is the ticket to "
            "advance). Refusing to mark done.",
            file=sys.stderr,
        )
        return 1
    try:
        output_text = Path(output_path).read_text(encoding="utf-8")
    except OSError as exc:
        print(
            f"error: cannot read --output {output_path!r}: {exc}. "
            f"Refusing to mark done.",
            file=sys.stderr,
        )
        return 1
    if not output_text.strip():
        log.warning("release done-gate refused: empty note at %s (the note is the ticket)", output_path,
                    extra=ALSO_PRINTED)
        print(
            f"error: --output {output_path!r} is empty; the work note "
            f"cannot be blank. Refusing to mark done.",
            file=sys.stderr,
        )
        return 1
    # Write the note BEFORE cmd_release mutates state to done. A disk
    # failure here must refuse cleanly (return 1) -- matching the
    # step-done gate -- rather than escape as a traceback out of an
    # un-guarded main(): the task then stays in_progress and resumable,
    # and the driver gets an actionable message instead of a stack trace.
    try:
        worklog.write_entry(paths, worklog.WorklogEntry(
            task_id=status.id,
            persona=status.persona,
            step="task-work",
            kind="task",
            objective=status.title,
            ended_at=_utcnow_iso(),
            body=(f"{output_text.rstrip()}\n\nCost: {spent}.\n" if spent
                  else output_text),
        ))
    except OSError as exc:
        print(
            f"error: could not write the work note for {status.id}: {exc}. "
            "Refusing to mark done (the task stays in_progress and "
            "resumable).",
            file=sys.stderr,
        )
        return 1
    return 0


def _read_question_or_refuse(question_path: str | None) -> tuple[str | None, int]:
    """Read the driver's question note from ``--question``, returning
    ``(text, 0)`` on success or ``(None, 1)`` on refusal. The question is
    the ticket to park: a missing, unreadable, or empty note refuses the
    needs_input transition (no state change, no move) -- symmetric with
    the ``--output`` done-note gate."""
    if not question_path:
        print(
            "error: --question <file> is required to park a task as "
            "needs_input (the question is the ticket). Refusing to park.",
            file=sys.stderr,
        )
        return None, 1
    try:
        text = Path(question_path).read_text(encoding="utf-8")
    except OSError as exc:
        print(
            f"error: cannot read --question {question_path!r}: {exc}. "
            f"Refusing to park.",
            file=sys.stderr,
        )
        return None, 1
    if not text.strip():
        log.warning(
            "release park gate refused: empty question at %s "
            "(the question is the ticket)", question_path,
            extra=ALSO_PRINTED,
        )
        print(
            f"error: --question {question_path!r} is empty; the question "
            f"cannot be blank. Refusing to park.",
            file=sys.stderr,
        )
        return None, 1
    return text, 0


def _append_question_block(
    paths: JournalPaths, status: Status, asker: str, question_text: str,
) -> None:
    """Append a formatted Q block to the task's ``questions.md`` (in
    ``active/``, before the park move). Creates the file with a header if
    absent; numbers the question by counting existing ``## Q`` headers.
    The CLI owns the envelope (number, timestamp, asker, OPEN status,
    Answer scaffold) so the format stays consistent; the driver's
    ``--question`` note is the body."""
    qpath = paths.task_dir(status.id) / "questions.md"
    try:  # OSError (a FIFO there, say) refuses the park: see the caller
        existing = operator_words.read_text(qpath)
    except FileNotFoundError:
        existing = ""
    n = sum(
        1 for line in existing.splitlines() if line.startswith("## Q")
    ) + 1
    head = "" if existing else f"# Operator questions -- {status.id}\n\n"
    ts = _utcnow_iso()
    say = (f"`tigerharness journal answer {status.id} --say "
           f"'<your answer>'`")
    tips = operator_words.tips_named(question_text)
    how = (f"> _(Operator: for a yes to landing that commit, `tigerharness "
           f"journal answer {status.id} --ok {tips[0]}`;\n"
           f"> for anything else, {say}, which lands nothing;\n"
           if len(tips) == 1 else f"> _(Operator: answer with {say};\n")
    block = (
        f"## Q{n} - {ts} - asked by {asker}\n"
        f"**Status:** OPEN\n\n"
        f"{question_text.strip()}\n\n"
        f"**Answer:**\n"
        f"{how}"
        f"> text written here is not read)_\n\n"
        f"---\n"
    )
    # head is "" when the file already exists, so this is append-safe.
    _write_atomic(qpath, existing + head + block)


def _awaits_answer(status: Status) -> str:
    """Why a parked task is not to be worked."""
    return (f"task {status.id} waits for the Operator's answer. Leave it; "
            f"`tigerharness journal answer {status.id}`, once they have "
            f"answered, puts it back.")


def _answer_cut_off(status: Status) -> bool:
    """Whether a task in ``needs_input/`` is one whose ``answer`` was killed
    before its move."""
    return status.state is State.IN_PROGRESS and status.session_ref is None


def _wake_watcher(paths: JournalPaths) -> None:
    """Have the drive timer look at the journal now: its watcher does when
    ``active/`` itself changes, and a task changed in place does not change
    it."""
    try:
        os.utime(paths.active)
    except OSError as exc:
        log.info("cannot wake the drive timer's watcher: %s", exc)


def cmd_answer(args: argparse.Namespace) -> int:
    """``journal answer`` under the task's lock: see
    :func:`_answer_locked`. A drive does not run it: what it records is
    the Operator's words (a seatbelt against an honest mistake: a drive
    can unset the variable, and only a folder it cannot write stops it)."""
    alone = markers.by_itself()
    if alone:
        log.warning("answer refused: run inside a drive or a worker (%s)",
                    alone, extra=ALSO_PRINTED)
        print("error: a drive or a worker does not answer for the Operator: "
              "`journal "
              "answer` records their words in journal/operator/, so the "
              "Operator runs it, or their own session at their word. Leave "
              "the task parked.", file=sys.stderr)
        return 1
    if args.ok is not None:
        args.ok = args.ok.strip().lower()
        refused = _ok_refused(args)
        if refused:
            print(f"error: {refused}", file=sys.stderr)
            return 2
    elif args.say is None:
        print("error: give the Operator's answer with --say '<their "
              "words>' (single quotes), or --say - with the words on stdin "
              "(a heredoc, <<'EOF', for words with an apostrophe), or a "
              "yes to landing a commit with --ok <40 hex>: an "
              "answer read from questions.md could be a drive's, since "
              "drives write that file. Nothing was changed.",
              file=sys.stderr)
        return 2
    if args.say == "-":
        # As bytes: a Latin-1 terminal's must not stop a "no".
        args.say = sys.stdin.buffer.read().decode(
            "utf-8", "replace").rstrip("\r\n")
        if not args.say.strip():
            # A forgotten heredoc: a session's shell gives /dev/null.
            print("error: --say - read no words from stdin. Nothing was "
                  "changed.", file=sys.stderr)
            return 2
    paths = _paths_from_args(args)
    if args.ok is not None:
        return _run_locked(paths, args.task_id,
                           lambda: _answer_locked(args, paths, None))
    # As above, for the argument: such a byte came in as a lone surrogate.
    args.say = args.say.encode("utf-8", "replace").decode("utf-8")

    def body(ended: str | None, failed: OSError | None) -> int:
        if failed is None:
            return _answer_locked(args, paths, ended)
        print(f"error: {_ok_may_stand(paths, args.task_id, failed)} Nothing "
              f"was changed.", file=sys.stderr)
        return 1
    return _run_ending_ok(paths, args.task_id, args.say, body)


def _ok_refused(args: argparse.Namespace) -> str:
    """Why this ``journal answer --ok`` is refused before anything is read,
    else "". ``--ok`` is a yes, and takes no words: recorded with words, it
    would be an OK whatever they say, a "no, wait" included."""
    if not operator_words.is_tip(args.ok):
        return ("--ok takes the whole commit id (40 hex digits) the question "
                "names. Nothing was changed.")
    if args.say is None and args.note is None:
        return ""
    answer = f"  {_this_command()} journal answer " \
             f"{operator_words.printable(args.task_id)}"
    return (f"--ok is a yes, and takes no words (--say or --note). Nothing "
            f"was changed: an OK given before still stands, until words "
            f"without --ok end it. If the answer is a plain yes:\n"
            f"{answer} --ok {args.ok}\n"
            f"If it is a no, a question, or a yes with a condition, it goes "
            f"without --ok, and lands nothing:\n"
            f"{answer} --say '<their words>'")


def _this_command() -> str:
    """How to start this tigerharness again, in a command to copy: by name
    when the shell finds this very one by it, else by its path. A person's
    plain terminal often has none on its PATH, or an older one."""
    called = Path(sys.argv[0])
    if called.name != "tigerharness":
        return "tigerharness"
    found = shutil.which("tigerharness")
    with contextlib.suppress(OSError):
        if found and os.path.samefile(found, called):
            return "tigerharness"
    return shlex.quote(os.path.abspath(called))


def _answer_locked(args: argparse.Namespace, paths: JournalPaths,
                   ended: str | None) -> int:
    """Re-enter a task parked in ``needs_input/`` after the Operator has
    answered (the inverse of ``release --state needs_input``).

    Reads ``status.json`` from the ``needs_input/`` tray, requires
    ``state=needs_input``, flips it to ``in_progress`` detached (=> idle,
    instantly resumable), stamps ``next_action`` (a ``--note`` override or
    the default ``read questions.md`` pointer), and moves the task back to
    ``active/``. Refuses if the task is not parked, is in the wrong state,
    or an ``active/<id>`` already exists.

    *ended* is the commit of a landing OK that these words ended before
    anything else was looked at (:func:`_run_ending_ok`). For a task that is
    not parked that is all they do.

    A park or an answer writes the status and then moves the folder, so
    one killed in between left the task's folder where it was. Answering
    such a task (again) puts that right."""
    task_id = args.task_id
    in_tray = paths.needs_input_dir(task_id) / "status.json"
    here = paths.status_json(task_id)
    parked = in_tray.is_file() or not here.is_file()
    try:
        status = read_status(in_tray if parked else here, task_id)
    except (JournalModelError, OSError) as exc:
        return _not_parked(args, paths, f"no parked task {task_id!r} in "
                           f"needs_input/: {exc}",
                           ended if not in_tray.exists() else None)
    if status.retired:
        # As release: a rewrite would strand it for tigerharness 0.6.2.
        log.warning("answer refused: %s is a retired kind=%s task",
                    task_id, status.kind, extra=ALSO_PRINTED)
        print(f"error: {_retired_refusal(status, 'answer')}",
              file=sys.stderr)
        return 1
    cut_off = parked and _answer_cut_off(status)
    if status.state is not State.NEEDS_INPUT and not cut_off:
        # The usual case: a person answering a task that asked nothing.
        return _not_parked(args, paths, (
            f"task {task_id!r} is in needs_input/ but "
            f"state={status.state.value}; refusing to answer." if parked else
            f"task {task_id!r} has no question waiting for an answer: it is "
            f"{status.state.value}. Only a task parked for the Operator "
            f"(`journal list` shows needs_input) takes one."), ended)
    if parked and paths.task_dir(task_id).exists():
        print(
            f"error: active/{task_id} already exists; refusing to "
            f"reactivate (would overwrite).",
            file=sys.stderr,
        )
        return 1
    folder = paths.needs_input_dir(task_id) if parked else paths.task_dir(
        task_id)
    recorded = _record_answer(args, paths, folder, task_id, ended)
    if recorded is None:
        return 1
    status.state = State.IN_PROGRESS
    status.session_ref = None  # detach -> idle, resumable immediately
    status.owner = None
    if args.note or not cut_off:  # the answer that was killed left its own
        status.next_action = (
            args.note if args.note
            else f"Operator answered -- read their answer in {recorded} and "
                 f"continue" if recorded
            else "Operator answered -- read questions.md and continue"
        )
    if at_claim_cap(status):
        # As resume: no drive would ever be offered the answer otherwise.
        status.max_sessions = status.sessions + 1
    status.updated_at = _utcnow_iso()
    # Write the updated status into the tray, THEN move the dir to active/.
    if parked:
        _write_atomic(in_tray, status.to_json())
        paths.reactivate(task_id)
    else:
        _write_status_atomic(paths, status)
        _wake_watcher(paths)
    log.info("answered %s: now in active/ (in_progress idle)", task_id)
    moved = "moved needs_input/ -> active/ " if parked else ""
    print(
        f"Answered {task_id}: {moved}"
        f"(state=in_progress, idle). The next drive resumes it."
    )
    return 0


def _end_ok(paths: JournalPaths, task_id: str,
            words: str | None) -> str | None:
    """End the task's standing landing OK with *words* (None for an abort)
    and say so; the commit it was for, or None when none stood. Raises as
    :func:`operator_words.end_ok`."""
    tip = operator_words.end_ok(paths, task_id, words)
    if tip is not None:
        where = operator_words.shown(paths, task_id)
        log.info("ended the OK for %s in %s", tip, where)
        print(f"Took back the Operator's OK to land {tip}: nothing lands on "
              f"it now (a landing that already went out stays); for a new "
              f"one the drive has to ask again. Recorded in {where}"
              + ("." if words is None else ":"))
        if words is not None:
            _print_words(words)
    return tip


def _ok_may_stand(paths: JournalPaths, task_id: str, exc: OSError) -> str:
    """Says, and logs, that an OK could not be ended."""
    where = operator_words.shown(paths, task_id)
    log.warning("cannot end an OK in %s: %s", where, exc, extra=ALSO_PRINTED)
    return (f"{where} could not be changed ({exc}): an OK to land a commit "
            f"in it, if any, still stands.")


#: How long :func:`_run_ending_ok` waits for the task's lock before it looks
#: for an OK without it. Commands hold it for milliseconds.
_FIRST_WAIT_S = 1.0


def _run_ending_ok(paths: JournalPaths, task_id: str, words: str | None,
                   body: Callable[[str | None, OSError | None], int]) -> int:
    """End the task's landing OK with the Operator's *words* (None: they
    abort it), then run *body* under the task's lock with the commit the OK
    was for (None: none stood), or the error that kept it from ending.

    Nothing a drive can write may keep a "no" from the OK, its folders,
    status, question and lock included. So the OK ends under the lock, where
    no other command writes, but without it when it is not to be had: after
    a moment, and again after the whole wait, for an OK recorded since."""
    tip: str | None = None
    error: OSError | None = None

    def look() -> None:
        nonlocal tip, error
        try:
            tip = _end_ok(paths, task_id, words) or tip
            error = None
        except OSError as exc:
            error = exc
        except JournalPathError:
            pass  # an unsafe id: the lock refuses it, and says so

    for wait_s in (_FIRST_WAIT_S, None):
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(task_lock(paths, task_id, wait_s=wait_s))
            except JournalPathError as exc:
                refused = exc
            else:
                look()
                return body(tip, error)
        look()
    print(f"error: {refused}", file=sys.stderr)
    if error is not None:
        print(f"warning: {_ok_may_stand(paths, task_id, error)}",
              file=sys.stderr)
    return 1


def _not_parked(args: argparse.Namespace, paths: JournalPaths, why: str,
                ended: str | None) -> int:
    """An answer for a task that waits for none (*why*, as a person reads
    it): a refusal, unless the words *ended* an OK."""
    if ended is not None:
        print("The task itself did not change."
              + (" --note was not kept: it is for the answer to a question."
                 if args.note is not None else ""))
        return 0
    again = ""
    with contextlib.suppress(OSError):
        tip = operator_words.ended_last(paths, args.task_id)
        if tip is not None:
            again = (f" The Operator's OK to land {tip} is taken back "
                     f"already; for a new one the drive has to ask again.")
    print(f"error: {why}{again}", file=sys.stderr)
    _note_per_user(args, paths)  # an OK may stand in the team's own
    return 1


def _print_words(answer: str) -> None:
    for line in (answer or "(no answer text)").splitlines():
        print(f"  > {operator_words.printable(line)}")


def _record_answer(args: argparse.Namespace, paths: JournalPaths,
                   folder: Path, task_id: str,
                   ended: str | None) -> str | None:
    """Record the answer to the task's last question in
    ``journal/operator/`` (:mod:`.operator_words`), before anything moves.
    Returns where (as a person names it), "" when there is no question to
    answer, or None after printing why it refuses: the task has not changed.
    *ended*: the commit of the OK these words just ended."""
    try:
        text = operator_words.read_text(folder / "questions.md")
    except FileNotFoundError:
        text = ""
    except OSError as exc:
        print(f"error: cannot read {task_id}'s questions.md: {exc}. The "
              f"task did not change.", file=sys.stderr)
        return None
    question = operator_words.last_question(text)
    shown = operator_words.asked_text(text)
    tip = args.ok
    if tip is not None:
        # First: no reason to have them confirm what cannot be an OK.
        named = operator_words.tips_named(question or "")
        if named != [tip]:
            print(f"error: {task_id}'s question does not name that commit, "
                  f"and only that one, on a line of its own (`tip: <40 "
                  f"hex>`): it names {', '.join(named) or 'none'}. So it "
                  f"cannot be OK'd here. Nothing was changed. To read it, "
                  f"and tell the drive to ask again:\n"
                  f"  {_this_command()} journal answer {task_id} --say "
                  f"'<their words>'", file=sys.stderr)
            return None
    if _not_confirmed(args, task_id, shown, question, ended):
        return None
    try:
        if tip is not None:
            operator_words.record_ok(paths, task_id, shown, tip)
        else:
            operator_words.record_answer(paths, task_id, shown, args.say)
    except OSError as exc:
        log.warning("answer refused: cannot record %s's answer: %s",
                    task_id, exc, extra=ALSO_PRINTED)
        print(f"error: cannot write the Operator's answer to "
              f"{operator_words.shown(paths, task_id)}: {exc}. Nothing was "
              f"moved. (Inside a drive's box that folder is read-only: the "
              f"Operator answers from their own session.)", file=sys.stderr)
        return None
    where = operator_words.shown(paths, task_id)
    log.info("answer: recorded %s's answer in %s%s", task_id, where,
             f" (OK for {tip})" if tip else "")
    print(f"Recorded the Operator's answer to {task_id}'s question "
          f"{_asked_digits(shown)} in {where}" if question is not None else
          f"{task_id} has no question in questions.md: recorded the "
          f"Operator's answer to what it held ({_asked_digits(shown)}) in "
          f"{where}", end="")
    if tip is not None:
        print(f": their OK to land {tip}. To take it back before it lands, "
              f"answer again, with --say '<their words>'.")
    else:
        print(":")
        _print_words(args.say)
    return where


def _asked_digits(question: str) -> str:
    return operator_words.question_sha256(question)[:operator_words.ASKED_HEX]


def _not_confirmed(args: argparse.Namespace, task_id: str, shown: str,
                   question: str | None, ended: str | None) -> bool:
    """Whether the answer must wait: ``--asked`` must name what the
    Operator read (:func:`operator_words.asked_text`), since a drive can
    change questions.md before the answer is given, respell its header or
    delete it. When it is missing or names another, show the text as the
    file holds it now, and the command that answers it."""
    if args.asked is not None and operator_words.asked_matches(
            args.asked, shown):
        return False
    digits = _asked_digits(shown)
    what = (f"{task_id}'s question, as questions.md holds it now" if
            question is not None else
            f"{task_id}'s questions.md holds no question "
            f"(no `## Q<n> - ` header): all of it, as it is now" if shown
            else f"{task_id} has no questions.md, or an empty one")
    print(("Not recorded: --asked " + operator_words.printable(args.asked)
           + " is not this question."
           if args.asked is not None else "Not recorded yet."
           if ended is None else "The task waits on a question, which they "
           "have not answered yet.")
          + f" {what} (a drive can write that file):")
    for line in shown.splitlines():
        print(f"  | {operator_words.printable(line)}")
    first = f"{_this_command()} journal answer {task_id}"
    answer = f"  {first} --asked {digits}"
    words = (f"{answer} --say '<their words>'\n"
             f"(or --say - with the words on stdin).")
    print("If this is the question the Operator answered, run"
          + (f" this for a yes, their OK to land that commit:\n"
             f"{answer} --ok {args.ok}\n"
             f"or this for a no, a question, or a yes with a condition, "
             f"which lands nothing:\n{words}" if args.ok is not None
             else f":\n{words}")
          + " If it is another question, leave the task parked and tell "
            "them. The task did not change.")
    named = operator_words.tips_named(question or "")
    if args.ok is None and named:
        # Not the commit itself: theirs is the one they read and type.
        print("This question asks to land a commit, and words land nothing, "
              "not even \"yes\". "
              + (f"For a yes, run this instead, with the commit they read:\n"
                 f"  {first} --ok <40 hex>" if len(named) == 1 else
                 f"It names {len(named)}, so no --ok can answer it: tell the "
                 f"drive to ask again, with one."))
    return True


def cmd_claim(args: argparse.Namespace) -> int:
    """Claim a task for this session (the pickup), compare-and-set.

    Claimable = ``pending`` (start), or ``in_progress`` that is *idle*
    (detached) or *crashed* (the process that claimed it is gone). A
    *busy* task -- its owner process is alive, or cannot be checked -- is
    refused, unless that owner is this session (same process and same
    session id): claiming a task you already hold changes nothing and
    succeeds, so a drive that lost track (after a context compaction, say)
    can simply claim again.

    Each real claim is one attempt: ``sessions`` counts them, and a task
    that has had ``max_sessions`` claims without finishing is moved to
    ``blocked`` instead of claimed again.

    The read, every check and the write happen under the task's lock
    (:mod:`tigerharness.journal.lock`), so of two sessions claiming at
    once exactly one wins and the other sees the task busy. On success:
    set ``session_ref`` to a fresh token, record this session as
    ``owner`` (:mod:`tigerharness.journal.owner`), flip to
    ``in_progress``, bump ``sessions``, refresh ``updated_at``. A session
    whose own identity cannot be established is refused: a claim nobody
    could check would read as crashed to every other drive.
    """
    paths = _paths_from_args(args)
    rc = _resolve_driver(args, paths)
    if rc:
        return rc
    # Billing guard -- runs before any status read or mutation, so a
    # refused claim provably changes nothing. Inside the drive timer's unit
    # (``TIGERHARNESS_DRIVE_UNIT`` is set), or a worker server's
    # (``TIGERHARNESS_WORKER_UNIT``: :mod:`tigerharness.markers`), nobody
    # chose how the session bills, and work that runs by itself is only
    # worth running on the subscription. ``journal due`` checks before the session starts, but
    # from systemd's ExecCondition it sees only the unit's environment and
    # the settings files it knows to read. Claude Code exports the ``env``
    # block of every settings file it loads into the session, so the claim,
    # which runs inside it, sees what the drive really has. Who pays is
    # asked of the vendor whose session claims, else of the team's. Outside
    # the unit a person started the session and chose how it bills, so
    # nothing is checked.
    alone = markers.by_itself()
    if alone:
        from tigerharness.journal import due

        unit = os.environ[alone]
        vendor = _owner.claiming_vendor() or _vendor(paths)
        other = usage_guard.other(paths, vendor.name)
        mark = usage_guard.file_of(due.REFUSAL_MARKER, other)
        on = f" on {vendor.title}" if other else ""
        billing = vendor.billing(Path.cwd())
        if billing:
            log.warning("claim refused: %s inside %s: %s",
                        args.task_id, unit, billing.describe(),
                        extra=ALSO_PRINTED)
            # The session ends "successfully" after this refusal, so the
            # timer would never say anything: the marker makes the next
            # gates refuse, which fails the unit and DMs the Operator.
            due.record_refusal(paths, billing, unit, vendor=other)
            print(
                f"error: claim refused: this session runs by itself, "
                f"inside the drive timer or a worker server ({alone}="
                f"{unit}). {billing.describe()} "
                f"Fix that, or drive by hand. Until then, or for a "
                f"day, `journal due` refuses to start drives{on} (journal/"
                f"{mark}). See docs/drive-timer.md.",
                file=sys.stderr,
            )
            return 2
        # A vendor whose tool can skip a hook without a word: the guard has
        # to have seen this very command.
        seen = shims.answer(vendor, "guard_seen")
        if seen is not None and not seen(paths.root.parent, os.environ):
            log.warning("claim refused: %s inside %s: the guard was not "
                        "seen in this %s session", args.task_id, unit,
                        vendor.title, extra=ALSO_PRINTED)
            # As above: loud once, not a new session every ten minutes.
            due.record_refusal(paths, BillingCheck(unchecked=(
                f"a {vendor.title} session; `tigerharness vendor test "
                f"{vendor.name}` shows whether the guard works",)), unit,
                due.NO_GUARD, other)
            print(
                f"error: claim refused: this session runs by itself, and "
                f"nothing shows that the hard-limits guard looks at its "
                f"calls ({vendor.title} skips a hook that it was not told "
                f"to trust, without a word; or the guard could not write "
                f"to ~/.config/tigerharness/guard-seen). Nothing was "
                f"claimed. Stop here, and say so: a person has to look, "
                f"and until then, or for a day, no drive{on} starts (journal/"
                f"{mark}). "
                f"`tigerharness vendor test {vendor.name}` shows whether "
                f"the guard works.", file=sys.stderr)
            return 1
    me, why = _owner.identify(caller_says_why=True)
    if me is None:
        log.warning("claim refused: %s: no owner identity (%s)",
                    args.task_id, why, extra=ALSO_PRINTED)
        print(
            f"error: claim refused: cannot identify the session claiming "
            f"{args.task_id} ({why}). Another drive could not tell whether "
            f"this session still runs, so the claim would not hold. Claim "
            f"from a host where /proc is readable.",
            file=sys.stderr,
        )
        return 1
    return claim_as(args, paths, me)


def claim_as(args: argparse.Namespace, paths: JournalPaths,
             me: _owner.Owner) -> int:
    """Claim ``args.task_id`` for *me* under the task's lock (the rest of
    :func:`cmd_claim`, after the billing guard and the owner's identity;
    ``worker take`` comes in here too). In a worker (:func:`_in_a_worker`)
    one task per session is a wall, not a rule: under the journal's worker
    claim lock, taken first, a claim of a task while this session holds
    another is refused (the team's ``knowledge/workers-plan.md``, 3.5).
    The marker only tightens: a session that sets it for one command
    refuses itself more, nothing else. Under the same lock a worker's or a
    drive's claim is refused with :data:`AT_LIMIT` while the team works as
    many tasks as ``journal parallel`` allows
    (:mod:`tigerharness.journal.limit`)."""
    one = _in_a_worker(me)
    if not one and markers.by_itself() is None:
        return _run_locked(paths, args.task_id,
                           lambda: _claim_locked(args, paths, me))
    try:
        with worker_claim_lock(paths):
            return _run_locked(paths, args.task_id,
                               lambda: _claim_locked(args, paths, me,
                                                     one=one, capped=True))
    except JournalPathError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


#: The exit code of a claim refused because workers and drives work as
#: many tasks as the team's limit allows.
AT_LIMIT = 3

#: Where :func:`_in_a_worker` reads control groups (a test repoints it).
PROC = Path("/proc")


def _in_a_worker(me: _owner.Owner) -> bool:
    """Whether a claim for *me* comes from a worker: the worker marker
    set, or this process or *me*'s (the session's) in a worker unit's
    control group (a ``.service`` whose name starts as an adapter's
    ``workers.prefix``): the marker is a
    variable a command can unset (``env -u``: Sakuragi, T4b attack 1), a
    control group is not. Only ever tightens."""
    if os.environ.get(markers.WORKER_ENV):
        return True
    prefixes = tuple(w.prefix for w in vendors.having("workers"))
    for pid in ("self", str(me.pid)):
        try:
            with open(PROC / pid / "cgroup", "rb") as handle:
                text = handle.read(65536).decode("utf-8", "replace")
        except OSError:
            continue
        if any(part.startswith(prefixes) and part.endswith(".service")
               for line in text.splitlines() for part in line.split("/")):
            return True
    return False


def _other_held(paths: JournalPaths, task_id: str,
                me: _owner.Owner) -> str | None:
    """Why *me* may not claim *task_id* in a worker: the id of another
    task its process holds (by pid, start time and boot, the claim's
    owner), or a sentence when that cannot be told (a task entry that
    cannot be read: fail closed); None when it holds none."""
    result = sweep(paths, read_only=True)
    if result.malformed:
        return (f"{len(result.malformed)} task entries cannot be read, so "
                f"whether this session holds another task cannot be told")
    for status in (*result.in_progress_busy, *result.in_progress_crashed,
                   *result.in_progress_idle):
        held = status.owner
        if (status.id != task_id and held is not None
                and (held.pid, held.starttime, held.boot_id)
                == (me.pid, me.starttime, me.boot_id)):
            return status.id
    return None


def _at_limit(paths: JournalPaths, task_id: str) -> int:
    """0 when one more task may be worked now, else the exit code of the
    refused claim of *task_id*, said on stderr: :data:`AT_LIMIT`, or 1 when
    the setting cannot be used."""
    from . import limit

    try:
        full = limit.full(paths, sweep(paths, read_only=True))
    except board.BoardError as exc:
        log.warning("claim refused: %s: the team's limit cannot be read",
                    task_id, extra=ALSO_PRINTED)
        print(f"error: claim refused: {exc}", file=sys.stderr)
        return 1
    if not full:
        return 0
    log.info("claim refused: %s: workers and drives work as many tasks as "
             "the team's limit of %d", task_id, full)
    print(f"error: claim refused: the team's workers and drives work {full} "
          f"task{'s' if full > 1 else ''} already, as many at once as its "
          f"limit allows (`tigerharness journal parallel`, the Operator's to "
          f"change). Nothing was claimed; the task waits for its turn.",
          file=sys.stderr)
    return AT_LIMIT


def _held_by(paths: JournalPaths, me: _owner.Owner) -> str | None:
    """The id of the one task *me* holds by the journal's claims (pid,
    start time and boot), or None: none, more than one, or a journal
    that cannot be read."""
    try:
        result = sweep(paths, read_only=True)
    except Exception as exc:  # cannot tell: nothing is its own
        log.warning("cannot read the journal: %s", type(exc).__name__)
        return None
    held = [status.id for status in (*result.in_progress_busy,
                                     *result.in_progress_crashed,
                                     *result.in_progress_idle)
            if status.owner is not None
            and (status.owner.pid, status.owner.starttime,
                 status.owner.boot_id) == (me.pid, me.starttime, me.boot_id)]
    return held[0] if len(held) == 1 else None


def _busy_refusal(status: Status, me: _owner.Owner, klass: str) -> str:
    """Why a busy task cannot be claimed by *me*: a sentence for stderr."""
    held = status.owner
    assert held is not None  # busy and unknown both have an owner
    release = (f"a person who has checked that can detach it with "
               f"`tigerharness journal release {status.id} --force`")
    if (held.pid, held.starttime, held.boot_id) == (
            me.pid, me.starttime, me.boot_id):
        return (
            f"task is held by another session of the same process "
            f"({_owner.describe(held)}; this session is "
            f"{me.session_id or 'unnamed'}). Not claimable while that "
            f"session holds it. If it has moved on, {release}."
        )
    if klass == "unknown":
        return (
            f"task is held by {_owner.describe(held)}, and whether that "
            f"process still runs cannot be checked from here (another pid "
            f"namespace, or /proc hides it). It is never taken over "
            f"automatically; if its session is gone, {release}."
        )
    return (
        f"task is busy -- a live session holds it "
        f"({_owner.describe(held)}, session_ref={status.session_ref!r}). "
        f"Not claimable while that process runs. If it has moved on to "
        f"something else, {release}."
    )


def _claim_locked(args: argparse.Namespace, paths: JournalPaths,
                  me: _owner.Owner, *, one: bool = False,
                  capped: bool = False) -> int:
    """:func:`cmd_claim` under the task's lock; with *one*, a worker's
    (:func:`claim_as`): refused while *me* holds another task; *capped*, a
    worker's or a drive's: refused at the team's limit."""
    status = _load_task(paths, args.task_id)
    if status is None:
        return 1
    if status.retired:
        log.warning("claim refused: %s is a retired kind=%s task",
                    args.task_id, status.kind, extra=ALSO_PRINTED)
        print(f"error: {_retired_refusal(status, 'claim')}", file=sys.stderr)
        return 1

    if is_paused(status):
        log.warning("claim refused: %s is paused", status.id,
                    extra=ALSO_PRINTED)
        print(f"error: task {status.id} is paused: the Operator stopped it. "
              f"Leave it; `tigerharness journal resume {status.id}`, when "
              f"the Operator asks, puts it back.", file=sys.stderr)
        return 1
    if status.state is State.NEEDS_INPUT:
        log.warning("claim refused: %s waits for an answer", status.id,
                    extra=ALSO_PRINTED)
        print(f"error: {_awaits_answer(status)}", file=sys.stderr)
        return 1
    if status.state in (State.DONE, State.BLOCKED):
        log.warning("claim refused: %s is %s", args.task_id, status.state.value,
                    extra=ALSO_PRINTED)
        print(f"error: task is {status.state.value}; not claimable",
              file=sys.stderr)
        return 1
    # Why this pickup, for the driver's thin worklog entry (written only
    # with --driver).
    claim_reason = "new"
    if status.state is State.IN_PROGRESS:
        klass = in_progress_class(status)
        if klass in ("busy", "unknown"):
            if status.owner == me:
                # Already ours: not a new attempt, so nothing changes.
                log.info("claim: %s already held by this session", status.id)
                _print_claim(args, status, already_held=True,
                             notebook=_about_notes(paths, status, one))
                return 0
            log.warning("claim refused: %s %s (held by %s)", args.task_id,
                        klass, _owner.describe(status.owner),
                        extra=ALSO_PRINTED)
            print(f"error: {_busy_refusal(status, me, klass)}",
                  file=sys.stderr)
            return 1
        claim_reason = "resume" if klass == "idle" else "rescue"

    # Before anything is written. No agent above the claim: a person's.
    team_dir = paths.root.parent
    mine = (_owner.claiming_vendor() if vendors.may_name_one(team_dir)
            else None)
    why = vendors.refusal(team_dir, mine, status.persona) if mine else ""
    if why:
        log.warning("claim refused: %s: %s", status.id, why,
                    extra=ALSO_PRINTED)
        print(f"error: claim refused: this session cannot work task "
              f"{status.id}: {why}. Nothing was claimed. Leave the task: "
              f"the drive timer starts it on the tool it needs, once that can "
              f"work. To change which tool works that teammate's tasks, a "
              f"person edits their `vendor:` line in configs/personas.yaml "
              f"and runs `tigerharness init --refresh`.",
              file=sys.stderr)
        return 1

    # A task waiting for others does not start, whoever claims it: the
    # sweep never offers it, and a drive started for it (the wait was set
    # after the drive timer picked it) stops here.
    waits = deps.unmet(paths, status) if status.state is State.PENDING else []
    if waits:
        named = ", ".join(f"{dep} ({state})" for dep, state in waits)
        log.warning("claim refused: %s waits for %s", status.id, named,
                    extra=ALSO_PRINTED)
        when = ("never starts by itself: a task it waits for was aborted, "
                "or is missing or unreadable"
                if deps.never(waits)
                else "starts once they are done")
        print(f"error: task {status.id} waits for {named}; it {when}. "
              f"`tigerharness journal after {status.id} --clear` lifts the "
              f"wait.", file=sys.stderr)
        return 1

    # Whatever this claim writes, the task is no longer pending, and what it
    # waited for no longer applies. Dropping the list keeps `after` on
    # pending tasks only, all in active/, where `journal after --clear`
    # reaches them before a rollback (an older tigerharness rejects the key).
    # A task that let go to wait for these (`release --after`) is told where
    # their notes are; one that never started has its brief.
    waited = list(status.after) if status.sessions else []
    if status.sessions and status.state is State.PENDING:
        claim_reason = "resume"
    if status.after:
        log.info("claim: %s no longer waits for %s", status.id,
                 ", ".join(status.after))
        status.after = []

    # Attempt cap: each claim is one drive at the task, so a task that has
    # been claimed max_sessions times without finishing is not working out
    # and needs a person. Block it (so it stops surfacing as actionable)
    # and refuse.
    if status.sessions >= status.max_sessions:
        status.state = State.BLOCKED
        status.session_ref = None
        status.owner = None
        status.next_action = (
            f"blocked at the claim cap: {status.sessions} drives claimed it "
            f"and none finished it (max_sessions={status.max_sessions}). "
            f"Read progress.md for what keeps stopping it. To allow one more "
            f"drive: `journal release`. To close it: `journal abort`"
        )
        status.updated_at = _utcnow_iso()
        _write_status_atomic(paths, status)
        log.warning("claim refused: %s hit the claim cap (%d/%d); blocked",
                    status.id, status.sessions, status.max_sessions,
                    extra=ALSO_PRINTED)
        print(
            f"error: task {status.id} has been claimed {status.sessions} "
            f"times without finishing (max_sessions={status.max_sessions}); "
            f"marked blocked.",
            file=sys.stderr,
        )
        return 1

    # A task that asked the Operator goes on only with their answer, from
    # journal/operator/: one put back by hand, or whose park was cut off
    # after its question was written, waits for it again. After the cap,
    # which a person lifts first.
    unanswered = _unanswered(paths, status)
    if unanswered is None:
        return 1
    if unanswered:
        return _park_again(paths, status, unanswered)

    other = _other_held(paths, status.id, me) if one else None
    if other is not None:
        log.warning("claim refused: %s: in a worker, this session holds "
                    "another task (%s)", status.id, other, extra=ALSO_PRINTED)
        said = (f"this session holds task {other}"
                if is_safe_task_id(other) else other)
        print(f"error: claim refused: a worker's session works one task at a "
              f"time, and {said}. Finish or release it first. Nothing was "
              f"claimed.", file=sys.stderr)
        return 1

    if capped:
        refused = _at_limit(paths, status.id)
        if refused:
            return refused

    token = secrets.token_hex(8)
    status.state = State.IN_PROGRESS
    status.session_ref = token
    status.owner = me
    status.sessions += 1
    status.updated_at = _utcnow_iso()
    _write_status_atomic(paths, status)
    tell.clear(paths, status.id)  # whoever claims it reads the whole brief
    cost.note_claim(paths.task_dir(status.id), me.session_id, time.time())

    # Drive context only: leave the thin driver trace. No --driver (the
    # plain subscription backend) -> no worklog side-effect at all.
    if getattr(args, "driver", None):
        _write_driver_claim_entry(paths, status, claim_reason, args.driver)

    if claim_reason == "rescue":
        # The drive check says it only while nobody has taken the task over.
        log.warning("claim: the session that held %s ended without releasing "
                    "it; this one goes on from its progress.md", status.id)
    log.info("claimed %s session_ref=%s sessions=%d/%d kind=%s",
             status.id, token, status.sessions, status.max_sessions,
             status.kind)
    notes = [_waited_line(paths, dep) for dep in waited]
    for note in notes:
        # Also in the log: a worker's session claims, its helper reads.
        _log_progress(paths, status.id, f"goes on, having waited for {note}")
    _print_claim(args, status, already_held=False, waited_for=notes,
                 notebook=_about_notes(paths, status, one))
    return 0


def _waited_line(paths: JournalPaths, dep: str) -> str:
    """One finished job a task waited for: whose it was, and where their
    note is."""
    try:
        persona, note = deps.note_of(paths, dep)
    except (JournalModelError, OSError) as exc:
        log.warning("claim: cannot look for the note of %s: %s", dep, exc)
        return f"{dep}: done, but its folder cannot be read now"
    # A task's file is text any session can write, and this is read as the
    # journal's own words: one plain name, or none.
    who = (persona if len(persona) <= 40
           and persona.replace("-", "").replace("_", "").isalnum()
           else "its persona")
    if note is None:
        return f"{dep} ({who}): done, with no work note; see its progress.md"
    where = note.relative_to(paths.root)
    moves = (" (in done/ after the next sweep)"
             if where.parts[0] == paths.active.name else "")
    return f"{dep} ({who}): done; the note: {paths.root.name}/{where}{moves}"


def _unanswered(paths: JournalPaths, status: Status) -> str | None:
    """Why the task's last question has no answer from the Operator in
    ``journal/operator/`` ("" when it has one, asked nothing, or was queued
    before that folder was made), or None after printing why it cannot be
    told. A task moved back from ``needs_input/`` by hand, or whose
    question changed after the answer, has none."""
    cannot = _ensure_operator_folder(paths)
    if cannot:  # neither claimed nor parked: the next check tries again
        print(f"error: {cannot}. Nothing was claimed.", file=sys.stderr)
        return None
    try:
        text = operator_words.read_text(
            paths.task_dir(status.id) / "questions.md")
        asked = operator_words.last_question(text)
        if asked is None:
            return ""
        old = operator_words.grandfathered(paths).get(status.id)
        if old and old.question == operator_words.question_sha256(
                operator_words.last_block(text)):
            return ""  # asked and answered before the folder was made
        if operator_words.answered(paths, status.id, asked):
            return ""
    except FileNotFoundError:
        return ""
    except OSError as exc:
        _block_unreadable(paths, status, exc)
        return None
    return (f"its last question in questions.md has no answer in "
            f"{operator_words.shown(paths, status.id)}: it was put back "
            f"without `journal answer`, or the question changed after the "
            f"answer")


def _block_unreadable(paths: JournalPaths, status: Status,
                      exc: OSError) -> None:
    """Block a task whose answer cannot be checked, so that it leaves the
    offer list: refused and left as it was, it would cost a drive at every
    check."""
    status.state = State.BLOCKED
    status.session_ref = None
    status.owner = None
    status.next_action = (
        f"blocked by a claim: cannot tell whether the Operator answered its "
        f"question ({exc}). A person makes its questions.md and "
        f"journal/operator/ readable, then runs `journal release`")
    status.updated_at = _utcnow_iso()
    _write_status_atomic(paths, status)
    log.warning("claim refused: cannot check %s's answer: %s; blocked",
                status.id, exc, extra=ALSO_PRINTED)
    print(f"error: cannot tell whether the Operator answered task "
          f"{status.id}'s question: {exc}. Marked blocked.", file=sys.stderr)


def _park_again(paths: JournalPaths, status: Status, why: str) -> int:
    """Park a task that waits for the Operator's answer, as
    ``release --state needs_input`` does, and refuse the claim."""
    status.state = State.NEEDS_INPUT
    status.session_ref = None
    status.owner = None
    status.after = []  # a parked task waits for the Operator, not for tasks
    status.next_action = (f"parked again by a claim: {why}. Only the "
                          f"Operator's `journal answer` puts it back")
    status.updated_at = _utcnow_iso()
    _write_status_atomic(paths, status)
    paths.park(status.id)
    log.warning("claim refused: %s %s; parked it again", status.id, why,
                extra=ALSO_PRINTED)
    print(f"error: task {status.id} waits for the Operator: {why}. Parked it "
          f"again in needs_input/; only `tigerharness journal answer "
          f"{status.id}`, run by the Operator, puts it back. Tell them it "
          f"waits for their answer.", file=sys.stderr)
    return 1


def _words_line(paths: JournalPaths, task_id: str) -> str:
    """Where the Operator's words for this task are, for the claim's
    report: the drive reads them there and nowhere else. For a task
    queued before the folder: whether its brief's quote, and its last
    question's old answer, are still what they were then."""
    said = []
    try:
        if operator_words.words_file(paths, task_id).is_file():
            said.append(f"{operator_words.shown(paths, task_id)} (the "
                        f"Operator's words for this task: only these count)")
        old = operator_words.grandfathered(paths).get(task_id)
        if old:
            said += _grandfathered_words(paths.task_dir(task_id), old)
    except OSError as exc:
        log.info("claim: cannot read the Operator's words: %s", exc)
        return "cannot be read"
    return "; ".join(said) or ("none: whatever the task's files say the "
                               "Operator said is a teammate's claim")


def _grandfathered_words(task_dir: Path,
                         old: operator_words.Grandfathered) -> list[str]:
    """What still stands of a grandfathered task's words."""
    def sha(name: str, part) -> str:
        try:
            text = operator_words.read_text(task_dir / name)
        except FileNotFoundError:
            return operator_words.NONE
        found = part(text)
        return (operator_words.NONE if found is None
                else operator_words.question_sha256(found))

    said = []
    for name, part, then, what in (
            ("task.md", operator_words.verbatim_section, old.brief,
             "its brief's verbatim quote"),
            ("questions.md", operator_words.last_block, old.question,
             "the answer in questions.md to its last question")):
        if then in (operator_words.NONE, operator_words.UNREADABLE):
            continue
        said.append(f"{what} stands (queued before journal/operator/ was "
                    f"made)" if sha(name, part) == then else
                    f"{what} is not what it was when journal/operator/ was "
                    f"made (changed, or a later question): not the "
                    f"Operator's words")
    return said


def _print_claim(args: argparse.Namespace, status: Status, *,
                 already_held: bool, waited_for: Sequence[str] = (),
                 notebook: str = "") -> None:
    """Report a successful claim, fresh or one this session already held.
    Either way this session is the owner, so ``owner`` is set. *waited_for*:
    a line for each job the task let go to wait for (:func:`_waited_line`).
    *notebook*: what to know of notes that an earlier tool wrote
    (:func:`tigerharness.notebooks.arrived`)."""
    assert status.owner is not None
    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "task_id": status.id,
            "session_ref": status.session_ref,
            "sessions": status.sessions,
            "max_sessions": status.max_sessions,
            "kind": status.kind,
            "owner": status.owner.to_dict(),
            "already_held": already_held,
            "operator_words": _words_line(_paths_from_args(args), status.id),
            **({"waited_for": list(waited_for)} if waited_for else {}),
            **({"notebook": notebook} if notebook else {}),
        }, indent=2))
        return
    if already_held:
        print(f"Already held by this session: {status.id} (nothing changed)")
    else:
        print(f"Claimed {status.id}")
    print(f"  session_ref: {status.session_ref}")
    print(f"  sessions:    {status.sessions}/{status.max_sessions}")
    print(f"  kind:        {status.kind}")
    print(f"  owner:       {_owner.describe(status.owner)}")
    print(f"  operator:    {_words_line(_paths_from_args(args), status.id)}")
    for line in waited_for:
        print(f"  waited for:  {line}")
    if notebook:
        print(f"  notebook:    {notebook}")
    _print_notices(_paths_from_args(args), status)


def _print_notices(paths: JournalPaths, status: Status) -> None:
    """Tell the session working *status* what the stop check would: to stop,
    else of a new part of its brief, and that only the session that holds
    the task (by its process, or resumed, by its id). The file that says so
    stays where a hook should tell it too (:func:`_hook_tells`; it may not
    run), and when a helper session inside it asks, where the vendor lets
    the two be told apart: its caller has yet to hear."""
    if _print_stop_notice(paths, status) or not tell.left(paths, status.id):
        return
    me, holder = _owner.current_owner(), status.owner
    if me is None or holder is None or (me != holder and (
            me.session_id is None or me.session_id != holder.session_id)):
        return
    said = tell.unheard(paths, status)
    if not said:
        return
    print(said, flush=True)
    tool = _owner.claiming_vendor() or _owner.shell_vendor(os.environ)
    helper = tool.session.helper if tool and tool.session else None
    # A hook knows a session by its id.
    hook = me.session_id and (_in_a_worker(me) or _hook_tells(paths, tool))
    if not hook and not (helper and helper(os.environ)):
        tell.clear(paths, status.id)


def _hook_tells(paths: JournalPaths, tool: Adapter | None) -> bool:
    """Whether the stop check that the team has for a session of *tool*
    tells it of a new part of its brief."""
    team = _team_root_of(paths)
    setup = tool.setup if tool else None
    return bool(team and setup and setup.hears_tell
                and setup.hears_tell(team))


def _print_stop_notice(paths: JournalPaths, status: Status) -> bool:
    """Tell a session working *status*, when it should stop, that it
    should, and return whether it should: for a session that no hook told
    (:mod:`tigerharness.stop_check`). For the plan or the work hours only a
    drive or a worker is asked to, by its own vendor's file alone
    (:mod:`tigerharness.usage_guard`): a session a person opened is
    theirs."""
    if status.stop_asked:
        print(_stop_notice(status))
        return True
    if not markers.by_itself():
        return False
    vendor = _my_vendor(paths)
    asked = usage_guard.asked_to_stop(paths, vendor=vendor)
    if asked:
        # Fixed words: any session can write the pause file, and a drive
        # takes what this prints as the journal's own words.
        plan = usage_guard._plan(vendor or usage_guard.vendor_of(paths))
        why = ("it is outside this team's work hours, and its unattended "
               "work waits until they begin again"
               if usage_guard.off_hours(paths, vendor=vendor) else
               f"the {plan} is used as far as this team's daily share allows "
               f"today, and its unattended work waits until the share allows "
               f"more, as planned: there is no need to tell the Operator"
               if usage_guard.by_share(paths, vendor=vendor) else
               f"the {plan} is nearly used up, and drives pause until it "
               f"has room again")
        print(f"STOP: {why}. Finish the step you are on and "
              f"start no other; log where you got to in progress.md; then "
              f"run `tigerharness journal release {status.id} --driver <you> "
              f"--next-action \"<where to pick up>\"`. A later drive goes "
              f"on with it.")
    return bool(asked)


def _stop_notice(status: Status) -> str:
    """What a session working a task reads once the Operator asked to stop
    it."""
    return (
        f"STOP: the Operator asked to stop {status.id}. Finish the step you "
        f"are on and start no other; log where you got to in progress.md; "
        f"then run `tigerharness journal release {status.id} --driver <you> "
        f"--next-action \"<where to pick up>\"`, which parks it as paused."
    )


def _origin_thread_line(task_dir: Path) -> str | None:
    """One-line cue naming the task's Slack origin thread, read from
    the task's ``deferred_origin.json`` sidecar. ``None`` when there is
    none, it is unreadable, or it records no ``thread_ts``. Printed by
    ``release`` so a driver composing the completion / park notify
    cannot miss where the Operator asked.

    Only ``journal materialize`` wrote the sidecar, and ADR 0014 removed
    it with the deferred inbox; this stays for tasks materialized before
    the upgrade, which are still in flight or parked."""
    sidecar = task_dir / "deferred_origin.json"
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    thread_ts = str(data.get("thread_ts") or "").strip()
    if not thread_ts:
        return None
    channel = str(data.get("channel") or "").strip()
    where = f"{thread_ts} (channel {channel})" if channel else thread_ts
    return (
        f"  origin thread: {where} -- thread the completion/park "
        f"notify there (slack-notify supports --task for this)."
    )


def cmd_release(args: argparse.Namespace) -> int:
    """``journal release`` under the task's lock, and with ``--after`` the
    journal's :func:`~tigerharness.journal.lock.after_lock` too, as
    ``journal after``: see :func:`_release_locked`."""
    paths = _paths_from_args(args)
    rc = _resolve_driver(args, paths)
    if rc:
        return rc

    def body() -> int:
        if not args.after:
            return _release_locked(args, paths)
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(after_lock(paths))
            except JournalPathError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            return _release_locked(args, paths)
    return _run_locked(paths, args.task_id, body)


def _refuse_after(args: argparse.Namespace, paths: JournalPaths,
                  status: Status) -> int:
    """0 when this session may let go of *status* until the tasks
    ``--after`` names are done, else the exit code, after saying why."""
    code = 1
    if args.state != State.IN_PROGRESS.value:
        code, why = 2, (f"--after puts the task back to wait, so it does not "
                        f"go with --state {args.state}")
    elif (status.state is not State.IN_PROGRESS or status.owner is None
            or status.owner != _owner.current_owner()):
        why = (f"only the session that holds task {status.id} can release it "
               f"with --after")
    elif at_claim_cap(status) and not status.stop_asked:
        # Pending at its cap, nothing could take it or put it back.
        why = (f"this is the task's last try ({status.sessions} of "
               f"{status.max_sessions}), so no session could go on with it "
               f"after the wait. Do that part yourself if you can. If it "
               f"needs the job, release without --after and name the job in "
               f"--next-action: once the job is done, a person gives the "
               f"task one more try")
    else:
        try:
            deps.check_new_after(paths, status.id, args.after)
        except deps.DepError as exc:
            code, why = 2, f"--after: {exc}"
        else:
            never = deps.never([(dep, deps.dep_state(paths, dep))
                                for dep in args.after])
            if not never:
                return 0
            code, why = 2, (f"--after: {', '.join(never)} never finishes, so "
                            f"the task would never go on")
    log.warning("release --after refused: %s: %s", status.id, why,
                extra=ALSO_PRINTED)
    print(f"error: {why}. Nothing was changed.", file=sys.stderr)
    return code


def _release_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Release this session's hold on a task (the hand-off / stop).

    Clears ``session_ref`` and ``owner`` (detach) so the next session can
    resume the task **immediately**. Sets the exit ``--state``
    (default ``in_progress`` = clean stop; ``done`` / ``blocked`` for
    terminal stops; ``--after`` = back to ``pending``, waiting for those
    tasks) and optional ``--next-action``, then refreshes
    ``updated_at``. With work left and a stop asked for (``journal
    stop``), the task becomes ``paused`` instead of resumable. A task at
    its claim cap that a person puts back (blocked, idle or crashed, and
    not from inside a drive) gets one more claim.

    Refused while another session, whose process runs, holds the task:
    detaching it would let a second session start beside it. ``--force``
    is a person's way past that, for a session that has moved on. If
    ``--session-ref`` is given it must match the current holder too.
    """
    status = _load_task(paths, args.task_id)
    if status is None:
        return 1
    if status.retired:
        # Rewriting it would drop the compile keys tigerharness 0.6.2
        # needs to load it, closing the one way to finish it.
        log.warning("release refused: %s is a retired kind=%s task",
                    args.task_id, status.kind, extra=ALSO_PRINTED)
        print(f"error: {_retired_refusal(status, 'release')}",
              file=sys.stderr)
        return 1
    if status.state is State.DONE:
        # Don't resurrect a terminal task. `release` is the driver's
        # in_progress -> exit transition; a done task is awaiting archive,
        # and flipping it back would re-surface it as actionable.
        log.warning("release refused: %s already done", args.task_id,
                    extra=ALSO_PRINTED)
        print("error: task is done; refusing to release (would resurrect "
              "an archived/terminal task).", file=sys.stderr)
        return 1
    if args.session_ref is not None and status.session_ref != args.session_ref:
        print(
            f"error: --session-ref {args.session_ref!r} does not match the "
            f"current holder {status.session_ref!r}; refusing to release.",
            file=sys.stderr,
        )
        return 1
    if status.state is State.PAUSED:
        log.warning("release refused: %s is paused", status.id,
                    extra=ALSO_PRINTED)
        print(f"error: task {status.id} is paused, so no session holds it. "
              f"`tigerharness journal resume {status.id}` lets a drive take "
              f"it again.", file=sys.stderr)
        return 1
    if status.state is State.PENDING and args.state != State.DONE.value:
        # Any other state would call it started, without the tasks it waits
        # for being done.
        log.warning("release refused: %s is pending", status.id,
                    extra=ALSO_PRINTED)
        waits = ("" if not status.after else
                 f" It waits for {', '.join(status.after)}; `tigerharness "
                 f"journal after {status.id} --clear` lifts that.")
        print(f"error: task {status.id} is pending: no session "
              f"{'holds' if status.sessions else 'has claimed'} "
              f"it, so there is nothing to release.{waits} `tigerharness "
              f"journal stop {status.id}` holds it back.", file=sys.stderr)
        return 1
    if (status.state is State.NEEDS_INPUT
            and args.state != State.NEEDS_INPUT.value):
        # Parking it again finishes the park; any other state would take
        # its question away unanswered.
        log.warning("release refused: %s waits for an answer", status.id,
                    extra=ALSO_PRINTED)
        print(f"error: {_awaits_answer(status)}", file=sys.stderr)
        return 1
    if (status.state is State.IN_PROGRESS and not args.force
            and in_progress_class(status) == "busy"
            and status.owner != _owner.current_owner()):
        log.warning("release refused: %s is held by %s", status.id,
                    _owner.describe(status.owner), extra=ALSO_PRINTED)
        print(
            f"error: task {status.id} is being worked by another session "
            f"that still runs ({_owner.describe(status.owner)}), so this one "
            f"cannot release it. `tigerharness journal stop {status.id}` "
            f"stops that work safely. Only if a person has checked that the "
            f"session moved on to something else: `tigerharness journal "
            f"release {status.id} --force`.",
            file=sys.stderr,
        )
        return 1
    if args.after:
        rc = _refuse_after(args, paths, status)
        if rc:
            return rc
    try:
        new_state = State(args.state)
    except ValueError:  # pragma: no cover -- unreachable: argparse `choices`
        # already restricts --state to valid State values.
        print(f"error: invalid --state {args.state!r}", file=sys.stderr)
        return 2

    # Nobody reads the brief of a finished task again: words that this
    # claim's session was not told of would be lost without a word. Asked of
    # the claim, not of who releases: a resumed session is another process.
    said = tell.unheard(paths, status) if new_state is State.DONE else ""
    if said:
        tell.clear(paths, status.id)
        if tell.left(paths, status.id):  # refused now, refused for ever
            print(f"note: {said}", file=sys.stderr)
        else:
            log.warning("release refused: %s: its brief has a new part",
                        status.id, extra=ALSO_PRINTED)
            print(f"error: not released. {said} Do what it asks for, then "
                  f"release the task again. Nothing was changed.",
                  file=sys.stderr)
            return 1

    # What the task cost so far: into its done note, then into its file.
    claims = cost.count(paths.task_dir(status.id), time.time())
    spent = cost.text(claims, status.sessions)

    # Completion gate (drive context only). Marking a kind=task DONE
    # requires the assigned persona's work note via --output: the note is
    # the ticket to advance. It is filed under that persona as the
    # task-work worklog entry. Refusals happen BEFORE any state
    # mutation, so the task stays in_progress and remains resumable.
    if (getattr(args, "driver", None)
            and status.kind == "task"
            and new_state is State.DONE):
        rc = _write_task_work_entry(paths, status, args.output, spent)
        if rc != 0:
            return rc

    # Park gate (needs_input): the question is the ticket. Validate the
    # --question note BEFORE any state mutation so a missing / empty note
    # leaves the task in_progress and resumable (no half-park).
    question_text: str | None = None
    if new_state is State.NEEDS_INPUT:
        question_text, rc = _read_question_or_refuse(
            getattr(args, "question", None)
        )
        if rc != 0:
            return rc

    # Read the origin-thread cue BEFORE any tray move (the park below
    # relocates the task dir out of active/).
    origin_line = _origin_thread_line(paths.task_dir(status.id))

    # A person put it back: with no claim left no drive could take it. A
    # drive never does that for itself, nor the session that held the last
    # claim as it lets go: either would undo the cap.
    one_more = (new_state is State.IN_PROGRESS and at_claim_cap(status)
                and not status.stop_asked  # `journal resume` adds it then
                and not markers.by_itself()
                and (status.state is State.BLOCKED
                     or status.state is State.IN_PROGRESS
                     and in_progress_class(status) in ("idle", "crashed")))
    if one_more:
        status.max_sessions = status.sessions + 1
    if args.after:
        # Not cut short: the claim it let go of counts, so that two tasks
        # cannot send work back and forth for ever.
        status.after = list(args.after)
        new_state = State.PAUSED if status.stop_asked else State.PENDING
    elif status.stop_asked and new_state is State.IN_PROGRESS:
        new_state = State.PAUSED
    elif (new_state is State.IN_PROGRESS and status.owner is not None
            and status.owner == _owner.current_owner()
            and markers.by_itself()
            and usage_guard.paused_lately(paths, vendor=_my_vendor(paths))):
        # Cut short, so the claim let go of here does not count against the
        # cap: a few pauses must not block a task that nothing is wrong
        # with. Only this session's own claim was: a task nobody holds has
        # none to give back, and another session's ended some other way.
        status.max_sessions += 1
    if new_state is State.NEEDS_INPUT:
        # Before the task is parked: killed in between, it would wait for
        # the answer to a question nobody can read.
        asker = getattr(args, "driver", None) or status.persona or "driver"
        try:
            _append_question_block(paths, status, asker, question_text or "")
        except OSError as exc:
            print(f"error: cannot add the question to {status.id}'s "
                  f"questions.md: {exc}. Refusing to park.", file=sys.stderr)
            return 1
    if new_state is State.DONE:
        # Before the status says so: the watch may read it right after.
        _note_done_by(paths, status)
    if claims:
        try:
            cost.save(paths.task_dir(status.id), claims)
        except OSError as exc:
            log.warning("release: could not save what %s cost: %s",
                        status.id, exc)
    status.state = new_state
    status.session_ref = None  # detach -> instantly resumable if still in_progress
    status.owner = None
    status.stop_asked = None  # this stopped it, whatever the new state
    if args.next_action is not None:
        status.next_action = args.next_action
    status.updated_at = _utcnow_iso()
    _write_status_atomic(paths, status)
    tell.clear(paths, status.id)
    jobs = ", ".join(status.after)
    if args.after:
        _log_progress(paths, status.id, f"released to wait for {jobs}"
                      + (" (the Operator asked to stop it: paused)"
                         if new_state is State.PAUSED else ""))

    if new_state is State.NEEDS_INPUT:
        # Move active/<id>/ -> needs_input/<id>/ eagerly: the park's whole
        # point is to be seen now (ls journal/needs_input/), unlike done's
        # lazy sweep-archival.
        paths.park(status.id)
        log.info(
            "parked %s -> needs_input/ (awaiting Operator answer)", status.id
        )
        tips = operator_words.tips_named(question_text or "")
        print(
            f"Parked {status.id} to needs_input/ (state=needs_input). "
            f"Now tell the Operator in a Slack DM: `tigerharness notify "
            f"text '<what you ask: at most two short sentences>' --kind "
            f"question --task {status.id}`. tigerharness adds who asks, "
            f"about what, and where to answer: their chat with the team's "
            f"default persona, which runs `tigerharness journal answer "
            f"{status.id} --say '<answer>'` at their word (questions.md "
            f"keeps that command). Without Slack, the needs_input/ tray is "
            f"the signal."
            + (f" For a yes to landing that commit, their chat runs "
               f"`tigerharness journal answer {status.id} --ok {tips[0]}`, "
               f"with no words (questions.md keeps it; the DM names no "
               f"command)." if len(tips) == 1 else
               f" This question names {len(tips)} commits, so no --ok can "
               f"answer it: if you need a yes to landing one, ask again with "
               f"one `tip:` line." if tips else "")
        )
        if origin_line:
            print(origin_line)
        return 0

    log.info("released %s state=%s detached", status.id, new_state.value)
    if new_state is State.PAUSED:
        print(f"Released {status.id}: it was asked to stop, so it "
              f"is now paused and no drive takes it. Send no DM: whoever "
              f"stopped it knows. `tigerharness journal resume "
              f"{status.id}` starts it again.")
    else:
        print(f"Released {status.id} (state={new_state.value}, detached)")
    if args.after:
        print(f"{'Once resumed, it' if new_state is State.PAUSED else 'It'} "
              f"starts again when these are done: {jobs}. The claim then "
              f"says where their notes are.")
    if spent and new_state is State.DONE:
        print(f"Cost: {spent}. End your line for the log channel with it.")
    elif spent:
        print(f"Cost so far: {spent}.")
    if one_more:
        print("It had used up its claims, so it gets one more.")
    elif new_state is State.IN_PROGRESS and at_claim_cap(status):
        print(f"It is out of tries: it has used up its claims "
              f"({status.sessions} of {status.max_sessions}), so no drive "
              f"takes it. A person can give it one more: `tigerharness "
              f"journal release {status.id}`.")
    if origin_line:
        print(origin_line)
    return 0


# ---------------------------------------------------------------------------
# step-done  (one step's note, filed under the persona who did it)
# See docs/journal.md ("The worklog").
# ---------------------------------------------------------------------------

def _step_persona(paths: JournalPaths, status: Status,
                  given: str | None) -> tuple[str | None, str]:
    """Who a step note is filed under, as ``(persona, error)``: the task's
    assigned persona, or ``--persona`` resolved through the roster
    (:func:`_resolve_persona`)."""
    if given is None:
        return status.persona, ""
    return _resolve_persona(paths, given, "--persona")


def cmd_step_done(args: argparse.Namespace) -> int:
    """``journal step-done`` under the task's lock: see
    :func:`_step_done_locked`."""
    paths = _paths_from_args(args)
    return _run_locked(paths, args.task,
                       lambda: _step_done_locked(args, paths))


def _step_done_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Record one finished step of a ``kind=task``: write the step's note
    as a worklog entry and add one line to ``progress.md``.

    The worklog entry is the record of the step, filed under the task's
    assigned persona, or under ``--persona`` when another persona did the
    step (an independent review, say). The note is the ticket: a missing
    or empty ``--output`` refuses. The only status change is
    ``updated_at``, so a task in active work never reads as stale to
    ``journal due``. No state change, no hand-off; the task stays claimed
    by this session.

    Refuses a retired ``kind=workflow`` task, a task this session does not
    hold (``--session-ref``), and a task that is not ``in_progress`` (the
    worklog's single writer is the session holding the claim).
    """
    status = _load_task(paths, args.task)
    if status is None:
        return 1
    if status.retired:
        log.warning("step-done refused: %s is a retired kind=%s task",
                    status.id, status.kind, extra=ALSO_PRINTED)
        print(f"error: {_retired_refusal(status, 'record a step')}",
              file=sys.stderr)
        return 1
    if status.state is not State.IN_PROGRESS:
        print(
            f"error: task {status.id!r} is {status.state.value}; step-done "
            f"records work on a claimed (in_progress) task. Claim it first.",
            file=sys.stderr,
        )
        return 1
    if args.session_ref is not None and status.session_ref != args.session_ref:
        print(
            f"error: --session-ref {args.session_ref!r} does not match the "
            f"current holder {status.session_ref!r}; refusing to record.",
            file=sys.stderr,
        )
        return 1
    step = args.step.strip()
    if not step:
        print("error: --step cannot be blank", file=sys.stderr)
        return 2
    persona, error = _step_persona(paths, status, args.persona)
    if persona is None:
        print(f"error: {error}", file=sys.stderr)
        return 2

    # The note is the ticket: no note, no entry. (--output is
    # argparse-required, so it is never None.)
    try:
        output_text = Path(args.output).read_text(encoding="utf-8")
    except OSError as exc:
        print(
            f"error: cannot read --output {args.output!r}: {exc}. Nothing "
            "recorded.",
            file=sys.stderr,
        )
        return 1
    if not output_text.strip():
        log.warning("step-done refused: %s empty note (the note is the ticket)", step,
                    extra=ALSO_PRINTED)
        print(
            f"error: --output {args.output!r} is empty; the step note "
            "cannot be blank. Nothing recorded.",
            file=sys.stderr,
        )
        return 1

    ended_at = _utcnow_iso()
    try:
        stamped = worklog.write_entry(paths, worklog.WorklogEntry(
            task_id=status.id,
            persona=persona,
            step=step,
            kind="task",
            objective=status.title,
            verdict=args.verdict,
            ended_at=ended_at,
            body=output_text,
        ))
    except OSError as exc:
        print(
            f"error: could not write the worklog entry for step {step!r}: "
            f"{exc}. Nothing recorded.",
            file=sys.stderr,
        )
        return 1

    # One line in the task's narrative log, after the note: the note is
    # the record, so a failure here warns rather than fails -- a retry
    # would write the note twice.
    verdict = f" ({args.verdict})" if args.verdict else ""
    line = (
        f"- {ended_at} step-done `{step}`{verdict} by {persona}: "
        f"worklog/{stamped.path.name}\n"
    )
    try:
        with paths.progress_md(status.id).open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError as exc:
        log.warning("step-done: note written but progress.md append failed "
                    "for %s: %s", status.id, exc, extra=ALSO_PRINTED)
        print(
            f"warning: the note is recorded ({stamped.path}), but the "
            f"progress.md line could not be appended: {exc}",
            file=sys.stderr,
        )

    # A step is a write to the task: ``journal due`` measures a busy
    # task's age from ``updated_at``, and would call a task in active work
    # stale six hours after its claim. Under the lock this command holds,
    # so the read-modify-write cannot lose another command's change. A
    # failure warns, like the progress line: the note is already written.
    status.updated_at = ended_at
    try:
        _write_status_atomic(paths, status)
    except OSError as exc:
        log.warning("step-done: note written but updated_at not refreshed "
                    "for %s: %s", status.id, exc, extra=ALSO_PRINTED)
        print(
            f"warning: the note is recorded ({stamped.path}), but the "
            f"task's updated_at could not be refreshed: {exc}",
            file=sys.stderr,
        )

    if args.format == "json":
        print(json.dumps({
            "task_id": status.id,
            "step": step,
            "persona": persona,
            "verdict": args.verdict,
            "worklog_seq": stamped.seq,
            "worklog_path": str(stamped.path),
        }, indent=2))
    else:
        log.info("step-done: %s %s by %s", status.id, step, persona)
        print(f"step-done: {step}{verdict} by {persona}")
        print(f"  worklog: {stamped.path}")
        _print_notices(paths, status)
    return 0


# ---------------------------------------------------------------------------
# stop / resume  (pause a task the board has started, and let it go on)
# See docs/journal.md ("Stopping a task").
# ---------------------------------------------------------------------------

#: The ``next_action`` of a task whose session ``--now`` cut off.
_CUT_OFF = ("cut off mid-step by `tigerharness journal stop --now`: before "
            "going on, check the working tree for uncommitted edits against "
            "the tail of progress.md")


def _about_notes(paths: JournalPaths, status: Status, one: bool) -> str:
    """What the claim of *status* says of notes that an earlier tool wrote
    (:func:`tigerharness.notebooks.arrived`). In a worker (*one*) the task's
    log says it too: its helper works the task, and reads that."""
    said = notebooks.arrived(paths, status.persona, _owner.claiming_vendor,
                             time.time())
    if said and one:
        _log_progress(paths, status.id, f"notebook: {said}")
    return said


def _log_progress(paths: JournalPaths, task_id: str, line: str) -> None:
    """Append one line to the task's ``progress.md``, best effort."""
    try:
        with paths.progress_md(task_id).open("a", encoding="utf-8") as fh:
            fh.write(f"- {_utcnow_iso()} {line}\n")
    except OSError as exc:
        log.warning("progress.md of %s: cannot append: %s", task_id, exc)


def _named(status: Status) -> str:
    return f'{status.id} "{status.title}"'


def _attended(status: Status) -> bool:
    """Whether a session is on the task, as far as can be told: one that
    runs, or one that cannot be checked."""
    return (status.state is State.IN_PROGRESS
            and in_progress_class(status) in ("busy", "unknown"))


def _ask_to_stop(paths: JournalPaths, status: Status) -> None:
    """Record that the Operator wants the task stopped. From here on
    nothing starts it again (:func:`~tigerharness.journal.sweep.is_paused`),
    however its session ends."""
    if status.stop_asked is None:
        status.stop_asked = status.updated_at = _utcnow_iso()
        _write_status_atomic(paths, status)
        _log_progress(paths, status.id,
                      "the Operator asked to stop this task (`journal stop`)")
        log.info("stop: asked for on %s", status.id)


def _drive_of(paths: JournalPaths, status: Status) -> str | None:
    """The systemd unit of the drive working *status*, or None when its
    session is not a drive's: a person opened it."""
    owner = status.owner
    assert owner is not None  # attended, so claimed
    team = _team_root_of(paths)
    unit = team and drive_timer.drive_unit_name(team.resolve(), status.id)
    return unit if unit and _owner.runs_in_unit(owner, unit) else None


def _worker_of(paths: JournalPaths,
               status: Status) -> tuple[Path, Workers] | None:
    """The team root, and the adapter's answer ``workers``, when the session
    working *status* runs in the team's worker server (its unit), else
    None: a worker's session is ended through that answer's ``end``, which
    checks again that it is one of the server's sessions."""
    owner = status.owner
    assert owner is not None  # attended, so claimed
    team = _team_root_of(paths)
    if team is None:
        return None
    team = team.resolve()
    return next(((team, workers) for workers in vendors.having("workers")
                 if _owner.runs_in_unit(owner, workers.unit(team))), None)


def _end_session(paths: JournalPaths, status: Status) -> str:
    """End the drive session working *status*, and wait until it is gone:
    "" on success, else why not, in a sentence.

    Only a drive the board started is ended, through its own unit (its
    process must run in the task's own drive unit), or a session of the
    team's worker server, through ``worker end``, which ends that session
    and what runs below it, never the server (:func:`_worker_of`). Any
    other session was opened by a person, and its process may be serving
    other sessions (VS Code, the phone), so it is theirs to close. The
    caller holds the task's lock, so no journal command of that session is
    halfway through a change.

    Whoever cannot be ended is asked to stop instead, so nothing takes
    the task over while it lives, and the task counts as paused once it is
    gone."""
    owner = status.owner
    assert owner is not None  # attended, so claimed
    _ask_to_stop(paths, status)
    if owner == _owner.current_owner():
        return ("this is the session working on it, and it cannot end "
                "itself. Finish the step you are on, log where you got to, "
                "and release it: that pauses it")
    unit = _drive_of(paths, status)
    found = None if unit else _worker_of(paths, status)
    if found is not None:
        team, workers = found
        why = workers.end(team, owner)
        if _owner.is_alive(owner) is not _owner.Liveness.DEAD:
            why = why or f"it still runs ({_owner.describe(owner)})"
            log.warning("stop --now: %s: %s", status.id, why,
                        extra=ALSO_PRINTED)
            return (f"its worker session could not be ended: {why}. The "
                    f"stop stays asked for: the task is paused as soon as "
                    f"that session ends, and nothing else takes it. "
                    f"{workers.way_out(why, status.id)}")
        log.info("stop --now: ended the worker session that worked on %s",
                 status.id)
        return ""
    if unit is None:
        return (f"the session working on it ({_owner.describe(owner)}) was "
                f"not started by the drive timer, so ending it could end "
                f"other work too. It has been asked to stop instead, and "
                f"the task is paused once it has. If that session is closed "
                f"or busy with something else, `tigerharness journal "
                f"release {status.id} --force` pauses the task")
    if os.environ.get(DRIVE_UNIT_ENV) == unit:
        return ("this runs inside the drive working on it, and cannot end "
                "it. That drive has been asked to stop instead")
    why = drive_timer.stop_drive(unit)
    if _owner.is_alive(owner) is not _owner.Liveness.DEAD:
        why = why or f"it still runs ({_owner.describe(owner)})"
        log.warning("stop --now: %s: %s", status.id, why,
                    extra=ALSO_PRINTED)
        return (f"its session could not be ended: {why}. The stop stays "
                f"asked for: the task is paused as soon as that session "
                f"ends, and nothing else takes it. Run this again to retry")
    log.info("stop --now: ended %s, which worked on %s", unit, status.id)
    return ""


def cmd_stop(args: argparse.Namespace) -> int:
    """``journal stop`` under the task's lock: see :func:`_stop_locked`."""
    paths = _paths_from_args(args)
    return _run_locked(paths, args.task_id,
                       lambda: _stop_locked(args, paths))


def _stop_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Stop a task, so that nothing works it until ``journal resume``.

    A task no session is on is paused at once, a pending one included: a
    drive about to claim it is refused. One a session is on is asked to
    stop: the session finishes its step and releases it, which pauses it.
    ``--now`` ends that session first (:func:`_end_session`)."""
    try:
        status = deps.load(paths, args.task_id)
    except (JournalModelError, OSError) as exc:
        print(f"error: task {args.task_id!r} cannot be read or is invalid: "
              f"{exc}", file=sys.stderr)
        return 1
    if status is None:
        print(f"error: no task with id {args.task_id!r} in {paths.root}",
              file=sys.stderr)
        return 1
    if status.retired:
        print(f"error: {_retired_refusal(status, 'stop')}", file=sys.stderr)
        return 1
    if status.state not in (State.PENDING, State.IN_PROGRESS, State.PAUSED):
        what = {State.DONE: "already finished",
                State.BLOCKED: "blocked already, so nothing works on it",
                State.NEEDS_INPUT: "waiting for your answer already, so "
                                   "nothing works on it"}[status.state]
        print(f"error: nothing to stop: {_named(status)} is {what}.",
              file=sys.stderr)
        return 1
    if not paths.status_json(status.id).is_file():
        print(f"error: {_named(status)} is {status.state.value}, but its "
              f"folder is not in {paths.active}: something was cut off as "
              f"it moved. Move the folder there (`tigerharness journal "
              f"answer {status.id} --say ...` does that for a task in "
              f"needs_input/), "
              f"then run this again.",
              file=sys.stderr)
        return 1
    cut = False
    if _attended(status):
        if not args.now:
            _ask_to_stop(paths, status)
            print(_stopping(paths, status))
            return 0
        why = _end_session(paths, status)
        if why:
            print(f"error: not stopped: {_named(status)}: {why}.",
                  file=sys.stderr)
            return 1
        cut = True
        if not status.next_action.startswith(_CUT_OFF):
            status.next_action = _CUT_OFF + (
                f". Its note from before: {status.next_action}"
                if status.next_action else "")
    again = status.state is State.PAUSED
    if not again:
        status.state = State.PAUSED
        status.session_ref = None
        status.owner = None
        status.stop_asked = None
        status.updated_at = _utcnow_iso()
        _write_status_atomic(paths, status)
        _log_progress(paths, status.id, "the Operator stopped this task "
                      "(`journal stop`): paused"
                      + (", its session ended mid-step" if cut else ""))
        log.info("stop: paused %s", status.id)
    print(f"Paused{' already' if again else ''}: {_named(status)}.")
    if cut:
        print("Its session was ended in the middle of a step. Everything "
              "on disk stays as it was, uncommitted edits included.")
    print(f"No drive works on it until you resume it: tigerharness journal "
          f"resume {status.id}")
    return 0


def _stopping(paths: JournalPaths, status: Status) -> str:
    """What ``stop`` prints once it has asked a session to stop."""
    lines = [f"Stopping {_named(status)}.",
             "Its session finishes the step it is on, logs where it got to, "
             "and the task is then paused."]
    own = status.owner == _owner.current_owner()
    if not own and (_drive_of(paths, status) or _worker_of(paths, status)):
        lines.append(f"- To end it right now instead: tigerharness journal "
                     f"stop {status.id} --now")
    elif not own:
        lines.append(f"- If that session is closed or busy with something "
                     f"else, this pauses the task: tigerharness journal "
                     f"release {status.id} --force")
    lines.append(f"- To let it go on after all: tigerharness journal resume "
                 f"{status.id}")
    if own:
        lines.append(f"That session is this one. {_stop_notice(status)}")
        return "\n".join(lines)
    team = _team_root_of(paths)
    if team and not shims.answer(vendors.of_drives(team),
                                 "setup").hears_stop(team):
        lines.append("This team has no stop check yet, so that session may "
                     "not hear of it. `tigerharness init --refresh` installs "
                     "one, for the sessions after this.")
    return "\n".join(lines)


def _wait_seconds(text: str) -> float:
    """``--wait``: a number of seconds, 0 or more."""
    try:
        seconds = float(text)
    except ValueError:
        seconds = -1.0
    if not 0 <= seconds < float("inf"):
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a number of seconds, 0 or more")
    return seconds


def cmd_resume(args: argparse.Namespace) -> int:
    """``journal resume`` under the task's lock: see
    :func:`_resume_locked`."""
    paths = _paths_from_args(args)
    return _run_locked(paths, args.task_id,
                       lambda: _resume_locked(args, paths), args.wait)


def _resume_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Put a stopped task back in the queue, or call off a stop its
    session has not acted on yet.

    A task nobody had claimed, or one that let go to wait for others
    (``release --after``), goes back to ``pending``, any other to
    ``in_progress`` with no session (resumable): the claim of a session
    that ended without letting go is cleared. One at its claim cap gets
    one more claim, or no drive would ever be offered it."""
    status = _load_task(paths, args.task_id)
    if status is None:
        return 1
    if not (status.stop_asked or status.state is State.PAUSED):
        unblock = (
            f" To put a blocked task back in the queue: tigerharness "
            f"journal release {status.id}."
            if status.state is State.BLOCKED else "")
        print(f"error: nothing to resume: {_named(status)} is not paused "
              f"(its state is {status.state.value}).{unblock}",
              file=sys.stderr)
        return 1
    attended = _attended(status)
    cut_off = not attended and status.session_ref is not None
    status.stop_asked = None
    if not attended:
        status.session_ref = None
        status.owner = None
    if status.state is State.PAUSED:
        status.state = (State.IN_PROGRESS if status.sessions
                        and not status.after else State.PENDING)
    if at_claim_cap(status):
        # A session that had heard of the stop may let go of it yet.
        status.max_sessions = status.sessions + 1
    status.updated_at = _utcnow_iso()
    _write_status_atomic(paths, status)
    who = " ".join((args.by or "").split()) or "the Operator"
    if attended:
        _log_progress(paths, status.id,
                      f"{who} called the stop off (`journal resume`)")
        log.info("resume: called off the stop of %s", status.id)
        print(f"The stop is called off: {_named(status)} goes on.")
        return 0
    _log_progress(paths, status.id,
                  f"{who} resumed this task (`journal resume`)"
                  + ("; its last session had ended without releasing it"
                     if cut_off else ""))
    _wake_watcher(paths)
    log.info("resume: %s is %s again", status.id, status.state.value)
    waits = deps.unmet(paths, status)
    never = deps.never(waits)
    if never:
        then = (f"But it waits for {', '.join(never)}, so it never starts. To "
                f"let it start: tigerharness journal after {status.id} --clear")
    elif waits:
        then = (f"It is back in the queue, and starts once what it waits for "
                f"is done: {', '.join(dep for dep, _ in waits)}.")
    else:
        then = ("It is back in the queue, and the next free drive goes on "
                "with it.")
    print(f"Resumed: {_named(status)}.\n{then}\n"
          f"To stop it again: tigerharness journal stop {status.id}")
    return 0


# ---------------------------------------------------------------------------
# abort  (close a task without finishing it)
# ---------------------------------------------------------------------------

def cmd_abort(args: argparse.Namespace) -> int:
    """``journal abort`` under the task's lock: see
    :func:`_abort_locked`."""
    paths = _paths_from_args(args)
    if markers.by_itself():
        # Not the Operator's word: a drive or a worker writes nothing in
        # operator/.
        return _run_locked(paths, args.task_id,
                           lambda: _abort_locked(args, paths))

    def body(_: str | None, failed: OSError | None) -> int:
        if failed is not None:
            print(f"warning: {_ok_may_stand(paths, args.task_id, failed)}",
                  file=sys.stderr)
        return _abort_locked(args, paths)
    # The Operator's "don't" ends their OK whether or not the task can be
    # closed (a drive may hold it). The reason stays in the task: a session
    # may have written it.
    return _run_ending_ok(paths, args.task_id, None, body)


def _abort_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Close a task without finishing it: mark it ``done`` with a
    postmortem ``next_action`` and move it to ``done/``.

    Any kind -- including a retired ``kind=workflow`` task, for which this
    is the way out -- from ``active/`` or the ``needs_input/`` tray. The
    task folder moves whole, so ``worklog/``, ``artifacts/`` and a
    workflow's ``compile/`` stay there for inspection. Refuses a task that
    is already ``done``, and a task a live session holds (*busy*) unless
    the caller is that session, or one whose holder cannot be checked:
    closing it under a running session would leave that session working on
    a task that is gone. ``--now`` ends that session first
    (:func:`_end_session`).
    """
    task_id = args.task_id  # a safe id: the lock refused any other
    candidates = (
        (paths.task_dir(task_id), paths.archive),
        (paths.needs_input_dir(task_id), paths.archive_parked),
    )
    found = [(d, move) for d, move in candidates if (d / "status.json").is_file()]
    if not found:
        print(
            f"error: no task with id {task_id!r} in {paths.active} or "
            f"{paths.needs_input}",
            file=sys.stderr,
        )
        return 1
    task_dir, move = found[0]
    try:
        status = read_status(task_dir / "status.json", task_id)
    except (JournalModelError, OSError) as exc:
        print(f"error: cannot read {task_dir / 'status.json'}: {exc}",
              file=sys.stderr)
        return 1
    if status.state is State.DONE:
        print(f"error: task {status.id} is already done; nothing to abort",
              file=sys.stderr)
        return 1
    held = _attended(status) and status.owner != _owner.current_owner()
    if held and not args.now:
        log.warning("abort refused: %s held by %s", status.id,
                    _owner.describe(status.owner), extra=ALSO_PRINTED)
        print(
            f"error: task {status.id} is held by a session that is running, "
            f"or cannot be checked ({_owner.describe(status.owner)}); "
            f"refusing to abort it under that session. "
            + (f"`tigerharness journal abort {status.id} --now` ends that "
               f"session first; " if _drive_of(paths, status)
               or _worker_of(paths, status) else "")
            + f"`tigerharness journal stop {status.id}` lets it finish its "
            f"step, and you can abort it once it is paused. If a person "
            f"has checked that the session is gone or has moved on, "
            f"`tigerharness journal release {status.id} --force` detaches "
            f"it.",
            file=sys.stderr,
        )
        return 1
    if (paths.done / status.id).exists():
        # Checked before the write: a refused abort changes nothing,
        # rather than leaving a done task stranded in its tray.
        print(
            f"error: cannot abort {status.id}: {paths.done / status.id} "
            "already exists (refusing to overwrite history)",
            file=sys.stderr,
        )
        return 1

    if held:
        why = _end_session(paths, status)
        if why:
            print(f"error: not stopped: {_named(status)}: {why}.",
                  file=sys.stderr)
            return 1

    reason = f" Reason: {args.reason.strip()}" if (args.reason or "").strip() else ""
    status.next_action = (
        f"{ABORTED_PREFIX} (was state="
        f"{status.state.value}, kind={status.kind}).{reason}"
    )
    status.state = State.DONE
    status.session_ref = None
    status.owner = None
    status.stop_asked = None
    status.updated_at = _utcnow_iso()
    _write_atomic(task_dir / "status.json", status.to_json())
    tell.clear(paths, status.id)
    try:
        new_path = move(status.id)
    except JournalPathError as exc:
        print(f"error: archive failed: {exc}", file=sys.stderr)
        return 1
    log.info("aborted %s -> %s", status.id, new_path)
    print(f"Stopped for good (aborted): {status.id}. No drive works on it "
          f"again. Its brief and log are in {new_path}")
    for waiting in deps.dependents(paths, status.id):
        print(f"warning: {waiting.id} waits for {status.id}, so it will never "
              f"start now. `tigerharness journal after {waiting.id} --clear` "
              f"lifts the wait; `journal abort {waiting.id}` closes it.",
              file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# after  (which tasks a pending task waits for)
# ---------------------------------------------------------------------------

def cmd_after(args: argparse.Namespace) -> int:
    """``journal after`` under the task's lock and the journal's
    :func:`~tigerharness.journal.lock.after_lock`: see :func:`_after_locked`."""
    paths = _paths_from_args(args)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(task_lock(paths, args.task_id))
            stack.enter_context(after_lock(paths))
        except JournalPathError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return _after_locked(args, paths)


def _after_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Show, set or clear the tasks a task waits for.

    With no ids and no ``--clear``, print them with their states. Setting
    replaces the list; ``--clear`` empties it. Only a pending task's list
    is set (a started task no longer waits; its claim dropped the list),
    and each id is checked
    (:func:`tigerharness.journal.deps.check_new_after`). ``--clear`` works
    on any task in ``active/``, so a list nothing should hold any more can
    still be cleared before a rollback: an older tigerharness cannot read
    a task that has one (see "Rolling back" in docs/drive-timer.md)."""
    status = _load_task(paths, args.task_id)
    if status is None:
        return 1
    if not args.deps and not args.clear:
        if not status.after:
            print(f"{status.id} waits for no task.")
            return 0
        print(f"{status.id} starts once these are done:")
        for dep in status.after:
            print(f"  - {dep}: {deps.dep_state(paths, dep)}")
        return 0
    if status.retired:
        # As release: a rewrite would strand it for tigerharness 0.6.2.
        print("error: "
              + _retired_refusal(status, "change what it waits for"),
              file=sys.stderr)
        return 1
    if args.deps and args.clear:
        print("error: give task ids or --clear, not both", file=sys.stderr)
        return 2
    if not args.clear and status.state is not State.PENDING:
        print(f"error: task {status.id} is {status.state.value}; only a "
              f"pending task waits for others, so nothing was changed",
              file=sys.stderr)
        return 1
    new = [] if args.clear else list(args.deps)
    try:
        deps.check_new_after(paths, status.id, new)
    except deps.DepError as exc:
        print(f"error: {exc}. Nothing was changed.", file=sys.stderr)
        return 2
    status.after = new
    status.updated_at = _utcnow_iso()
    _write_status_atomic(paths, status)
    log.info("after: %s now waits for %s", status.id, new or "nothing")
    print(f"{status.id} " + (f"starts once these are done: {', '.join(new)}"
                             if new else "waits for no task."))
    return 0


# ---------------------------------------------------------------------------
# important  (the tasks the board takes first)
# ---------------------------------------------------------------------------

def cmd_important(args: argparse.Namespace) -> int:
    """``journal important TASK_ID [--clear]`` under the task's lock (see
    :func:`_important_locked`). Refused inside a drive: which task goes
    first is the Operator's call (:mod:`tigerharness.journal.important`).
    So is it in a worker (:mod:`tigerharness.markers`)."""
    if markers.by_itself():
        print(f"error: {_important.IN_DRIVE}", file=sys.stderr)
        return 1
    paths = _paths_from_args(args)
    return _run_locked(paths, args.task_id,
                       lambda: _important_locked(args, paths))


def _important_locked(args: argparse.Namespace, paths: JournalPaths) -> int:
    """Mark a task important, or with ``--clear`` take the mark off, and
    say so in its ``progress.md``. A task in ``active/`` or parked in
    ``needs_input/`` (it keeps the mark when it comes back); not a done
    one, which has nothing left to order."""
    task_id = args.task_id
    folder = next((f for f in (paths.task_dir(task_id),
                               paths.needs_input_dir(task_id))
                   if (f / "status.json").is_file()), None)
    if folder is None:
        print(f"error: {_not_in_active(paths, task_id)}", file=sys.stderr)
        return 1
    try:
        status = read_status(folder / "status.json", task_id)
    except (JournalModelError, OSError) as exc:
        print(f"error: task {task_id!r} cannot be read or is invalid "
              f"({folder / 'status.json'}): {exc}. Nothing was changed.",
              file=sys.stderr)
        return 1
    if status.state is State.DONE:
        print(f"error: task {task_id} is done: there is nothing left to "
              f"order. Nothing was changed.", file=sys.stderr)
        return 1
    now = _utcnow_iso()
    try:
        if args.clear:
            changed = _important.clear_mark(
                folder, f"- {now} No longer important (`journal important "
                        f"--clear`).\n")
        else:
            changed = _important.set_mark(
                folder, _important.record("journal important", now),
                f"- {now} Marked important (`journal important`): the "
                f"board takes it before the others.\n")
    except OSError as exc:
        print(f"error: cannot change the important mark of {task_id} in "
              f"{folder}: {exc}", file=sys.stderr)
        return 1
    if changed:
        log.info("important: %s %s", task_id,
                 "cleared" if args.clear else "marked")
    if args.clear:
        print(f"{task_id} is no longer important: the board takes it in "
              f"the usual order." if changed else
              f"{task_id} was not marked important. Nothing was changed.")
    else:
        print(f"{task_id} is important: the board takes it before the "
              f"others (started tasks are still finished first)."
              if changed else f"{task_id} is important already.")
    return 0


# ---------------------------------------------------------------------------
# parallel  (how many tasks the board works on at once)
# ---------------------------------------------------------------------------

def cmd_parallel(args: argparse.Namespace) -> int:
    """``journal parallel [N]``: show or set the board setting
    (:mod:`tigerharness.journal.board`)."""
    paths = _paths_from_args(args)
    if args.value is not None:
        in_drive = usage_guard.refuse_in_drive("the parallel setting")
        if in_drive:
            print(f"error: {in_drive}", file=sys.stderr)
            return 1
        refused = _refuse_per_user_setting(args, "the parallel setting")
        if refused:
            return refused
        try:
            path = board.write_parallel(paths, args.value)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: cannot write the board setting: {exc}",
                  file=sys.stderr)
            return 1
        print(f"parallel tasks: {args.value} at once for this team (written "
              f"to {path}). It takes effect at the next check; running "
              f"drives go on.")
    try:
        parallel, from_file = board.read_parallel(paths)
    except board.BoardError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.value is None:
        _note_per_user(args, paths)
        source = (f"set in {board.board_file(paths)}" if from_file else
                  "the default; `tigerharness journal parallel N` sets it")
        print(f"parallel tasks: {parallel} at once for this team ({source})")
    from tigerharness import drive_slots
    try:
        limit = drive_slots.read_limit()[0]
    except drive_slots.SlotError as exc:
        print(f"warning: {exc}", file=sys.stderr)
        return 0
    if parallel > limit:
        print(f"note: this computer runs at most {limit} drives at once, "
              f"across every team (`tigerharness drive-timer limit`), so no "
              f"more than {limit} of this team's run together.")
    return 0


# ---------------------------------------------------------------------------
# usage  (the team's own usage lines, and its daily share)
# ---------------------------------------------------------------------------

def _line_arg(text: str, what: str = "the line") -> int | None:
    """A line as typed after ``--five-hour`` or ``--weekly`` (or *what*,
    after ``--daily``): ``N``, ``N%``, or ``none`` to drop the team's own."""
    if text.strip().lower() == "none":
        return None
    return usage_guard.parse_line(text, what)


def cmd_usage(args: argparse.Namespace) -> int:
    """``journal usage [--five-hour N|none] [--weekly N|none] [--daily
    N|none]``: show or set the team's own usage lines and its daily share
    (:mod:`tigerharness.usage_guard`)."""
    paths = _paths_from_args(args)
    given = {name: text for name, text in (("5-hour", args.five_hour),
                                           ("weekly", args.weekly),
                                           ("daily", args.daily))
             if text is not None}
    if given:
        code = _set_usage(args, paths, given)
        if code:
            return code
    else:
        _note_per_user(args, paths)
    try:
        lines = usage_guard.read_lines(paths)
    except usage_guard.LineError as exc:
        if given:
            # The lines are written; what is wrong is elsewhere (the
            # computer's line), and the gate says so too.
            print(f"warning: the lines cannot be used yet, so no drive "
                  f"starts: {exc}", file=sys.stderr)
            return 0
        print(f"error: {exc}", file=sys.stderr)
        return 1
    # At a line, a reading a minute old is asked again: a limit reset early
    # shows here within two minutes (the vendor's tool may keep its own
    # answer about one), and in the file the team's next check reads.
    reading = usage_guard.read(caller_says_why=True,  # its error is a line
                               lines=lines,
                               vendor=usage_guard.vendor_of(paths))
    for other in filter(None, usage_guard.plans(paths)):
        usage_guard.read(caller_says_why=True, lines=lines, vendor=other)
    if given:
        usage_guard.lines_changed(paths, time.time())
    for line in usage_guard.status_lines(reading, paths=paths):
        print(line)
    return 0


def cmd_hours(args: argparse.Namespace) -> int:
    """``journal hours [HOURS... | none | --anyway]``: show or set when
    the team's unattended work may run (:mod:`tigerharness.work_hours`)."""
    paths = _paths_from_args(args)
    now = time.time()
    typed = " ".join(args.hours)
    if typed or args.anyway:
        code = _set_hours(args, paths, typed, now)
        if code:
            return code
    else:
        _note_per_user(args, paths)
    try:
        print(work_hours.status_line(paths, now)
              or "work hours:   none set, so unattended work may run at any "
                 "time (`tigerharness journal hours 22:00-07:00` sets them)")
    except usage_guard.LineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _set_hours(args: argparse.Namespace, paths: JournalPaths, typed: str,
               now: float) -> int:
    """Set the hours *typed*, or with ``--anyway`` let the team work until
    they next begin; 0, or the exit code once the error is printed."""
    refused = usage_guard.refuse_in_drive("the work hours")
    if refused:
        print(f"error: {refused}", file=sys.stderr)
        return 1
    code = _refuse_per_user_setting(args, "this team's work hours")
    if code:
        return code
    if typed and args.anyway:
        print("error: give the hours or --anyway, not both. Nothing was "
              "changed.", file=sys.stderr)
        return 2
    try:
        if args.anyway:
            hours = work_hours.read(paths)
            opens = work_hours.opens_at(hours, now)
            if opens is None:
                print("Nothing to change: the work hours hold nothing back "
                      "now.")
                return 0
            new = work_hours.Hours(hours.ranges, opens)
        elif typed.lower() in ("none", "any time"):
            new = work_hours.Hours()
        else:
            new = work_hours.Hours(work_hours.parse(typed))
        work_hours.write(paths, new)
        usage_guard.hours_changed(paths, now)
    except ValueError as exc:
        print(f"error: {exc}. Nothing was changed.", file=sys.stderr)
        return 2
    except (usage_guard.LineError, OSError) as exc:
        print(f"error: cannot set the work hours: {exc}", file=sys.stderr)
        return 1
    if args.anyway:
        print("The team goes on now, this once, until its work hours next "
              "begin. The usage lines still count. To end it sooner, set "
              "the hours again.")
    elif new.ranges:
        print("Set. Outside them no new unattended work starts, and a task "
              "at work then stops after the step it is on, within about ten "
              "minutes, and goes on when they begin again. A chat you "
              "opened is never stopped.")
    return 0


def cmd_cost(args: argparse.Namespace) -> int:
    """``journal cost [--days N]``: what each task worked on lately cost
    (:mod:`tigerharness.journal.cost`), the costliest first. Reads only."""
    if args.days < 1:
        print("error: --days must be 1 or more", file=sys.stderr)
        return 2
    paths = _paths_from_args(args)
    _note_per_user(args, paths)
    now = time.time()
    rows: list[tuple[float, str]] = []
    without = 0
    for tray in (paths.active, paths.needs_input, paths.done):
        for status in _read_tray(tray, paths._list_ids_in(tray))[0]:
            age = age_seconds(status, now)
            if age is None or age > args.days * 86400:
                continue
            # A claim nobody released ended with the task's last write.
            claims = cost.count(tray / status.id, now if status.state is
                                State.IN_PROGRESS else now - age)
            if claims:
                title = operator_words.printable(status.title)
                rows.append((cost.usd(claims), f"{title}\n    "
                             f"{cost.text(claims, status.sessions)}; "
                             f"{status.state.value}, {status.id}"))
            elif status.state is State.DONE:
                without += 1
    days = "day" if args.days == 1 else f"{args.days} days"
    print(f"Tasks worked on in the last {days}, and what each has cost since "
          f"it began, the costliest first:")
    for _, row in sorted(rows, key=lambda r: -r[0]):
        print(f"- {row}")
    print(f"In all: about ${sum(usd for usd, _ in rows):.2f} for {len(rows)} "
          f"task{'' if len(rows) == 1 else 's'}, at API prices: a measure of "
          f"the work, not a bill, nor a share of your plan.")
    if without:
        print(f"{without} more finished with no count: aborted unstarted, "
              f"worked before tasks were counted, or by a session whose use "
              f"cannot be read.")
    return 0


def _set_usage(args: argparse.Namespace, paths: JournalPaths,
               given: dict[str, str]) -> int:
    """Write what is *given* as typed, the lines by limit name over the
    team's own and its daily share as ``daily``; 0, or the exit code once the
    error is printed."""
    only_share = list(given) == ["daily"]
    refused = usage_guard.refuse_in_drive("a daily share" if only_share
                                          else "a usage line")
    if refused:
        print(f"error: {refused}", file=sys.stderr)
        return 1
    code = _refuse_per_user_setting(args, "this team's daily share" if
                                    only_share else "this team's usage lines")
    if code:
        return code
    try:
        new = {name: _line_arg(text, "the daily share" if name == "daily"
                               else "the line")
               for name, text in given.items()}
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    share = new.pop("daily", None)
    if new and (code := _set_lines(paths, new)):
        return code
    if "daily" in given:
        try:
            path = usage_guard.write_share(paths, share)
        except OSError as exc:
            print(f"error: cannot write this team's daily share: {exc}",
                  file=sys.stderr)
            if new:  # the lines are written, and count at once as always
                usage_guard.lines_changed(paths, time.time())
            return 1
        print(f"daily share: this team's is now {share}% of the weekly limit "
              f"a day (written to {path})." if share else
              f"daily share: this team has none now ({path} is gone), so its "
              f"usage lines alone count.")
    if new or share:
        they, one = ("They count", "one") if new else ("It counts", "it")
        print(f"{they} now. A task at work that reaches {one} is told to stop "
              f"after the timer's next check.")
    return 0


def _set_lines(paths: JournalPaths, new: dict[str, int | None]) -> int:
    """Write the lines *new* (by limit name, None to drop one) over the
    team's own; 0, or the exit code once the error is printed."""
    try:
        lines = usage_guard.read_team_lines(paths)
    except usage_guard.LineError as exc:
        if len(new) < len(usage_guard.NAMES):
            print(f"error: {exc} Nothing was changed.", file=sys.stderr)
            return 1
        lines = {}  # both given: the file is written again whole
    for name, value in new.items():
        if value is None:
            lines.pop(name, None)
        else:
            lines[name] = value
    try:
        path = usage_guard.write_team_lines(paths, lines)
    except OSError as exc:
        print(f"error: cannot write this team's usage lines: {exc}",
              file=sys.stderr)
        return 1
    own = ", ".join(f"{name} {lines[name]}%" for name in usage_guard.NAMES
                    if name in lines)
    print(f"usage lines: this team's own are now {own} (written to {path})."
          if own else
          f"usage lines: this team sets none of its own now ({path} is "
          f"gone), so the computer's line counts.")
    return 0


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tigerharness journal",
        description=(
            "The team's task queue: queue, drive and close tasks. Run it "
            "from the team folder. See docs/journal.md."
        ),
    )
    p.add_argument(
        "--journal-dir",
        default="",
        help=(
            "Override the journal root. Wins over $TIGERHARNESS_JOURNAL_DIR "
            "and the team-folder convention."
        ),
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser(
        "new",
        help="Scaffold a new task from a PRD (--prd, --persona).",
    )
    n.add_argument(
        "--kind", default="task", choices=["task"],
        help=(
            "Always task (the default). kind=workflow was removed by "
            "ADR 0014; tigerharness 0.6.2 is the last release with it."
        ),
    )
    n.add_argument(
        "--prd", default="",
        help="Path to the PRD / brief markdown file. Required.",
    )
    n.add_argument(
        "--persona", default="",
        help=(
            "The persona this task is assigned to. Defaults to the team's "
            "default_persona in configs/personas.yaml."
        ),
    )
    # Common flags
    n.add_argument(
        "--title", default="",
        help="Human label. Defaults to the first H1 of the PRD.",
    )
    n.add_argument(
        "--slug", default="",
        help=(
            "Override the slug portion of the task id. Defaults to "
            "slugified title."
        ),
    )
    n.add_argument(
        "--max-sessions", type=int, default=5,
        help=(
            "How many drives may claim the task before no more are "
            "started on it, until a person looks. Default 5."
        ),
    )
    n.add_argument(
        "--operator-words", action="store_true",
        help=(
            "The brief's \"Operator's original message (verbatim)\" section "
            "holds the Operator's own words, given in this session: record "
            "it in journal/operator/<task>.md. Never from a drive, or for a "
            "brief someone else wrote."
        ),
    )
    n.add_argument(
        "--autonomy", choices=("ask", "judgement"), default="ask",
        help=(
            "Detached-run autonomy level. 'ask' (default): the persona "
            "pauses on judgment calls per its prompt/charter rules. "
            "'judgement': the persona may self-resolve yellow-light "
            "calls, logging each as a Decision: entry; red-light rules "
            "are never overridable (see the team charter)."
        ),
    )
    n.add_argument(
        "--after", action="append", default=None, metavar="TASK_ID",
        help=(
            "A task this one waits for: it starts only once that task is "
            "done (and was not aborted). Repeat for several. Each must be a "
            "task of this journal."
        ),
    )
    n.add_argument(
        "--important", action="store_true",
        help=(
            "Mark the task important: the board takes it before the tasks "
            "that are not (started tasks are still finished first). The "
            "Operator's call: refused inside a drive."
        ),
    )
    n.add_argument(
        "--important-if", action="append", default=None, metavar="TASK_ID",
        help=(
            "Mark the task important when TASK_ID is (repeat for several: "
            "when one is), as the approval or the final check of that task. "
            "A drive copies only its own task's mark."
        ),
    )
    n.set_defaults(func=cmd_new)

    from tigerharness.journal import final_check
    final_check.add_parser(sub)

    li = sub.add_parser(
        "list",
        help="List the tasks on the board, parked ones included.",
    )
    li.add_argument(
        "--format", choices=["table", "json"], default="table",
    )
    li.set_defaults(func=cmd_list)

    st = sub.add_parser("status", help="Print one task's status.json.")
    st.add_argument("task_id")
    st.set_defaults(func=cmd_status)

    sw = sub.add_parser(
        "sweep",
        help=(
            "Run the lazy sweep: archive done tasks, classify "
            "in_progress as idle/busy/crashed (busy: the claiming process "
            "still runs), summarise. Side-effecting."
        ),
    )
    sw.add_argument(
        "--format", choices=["text", "json"], default="text",
    )
    sw.add_argument(
        "--driver", default=None,
        help=(
            "Persona this drive runs as, resolved through the roster like "
            "claim's (an unknown name is refused). Recorded only: --format "
            "json echoes it as 'driver'. The sweep is the same with or "
            "without it."
        ),
    )
    sw.set_defaults(func=cmd_sweep)

    du = sub.add_parser(
        "due",
        help=(
            "Read-only check for the drive timer: would a drive claim a "
            "task now? Exit 0 yes; 10 no, or work is due but every drive "
            "slot on this computer is in use or the team's plan is used to "
            "one of the team's usage lines (the only code the drive unit "
            "treats as a quiet skip); 255 something needs a person: the "
            "journal or a task entry cannot be read, work waits but a "
            "session here would bill the API (or that could not be "
            "checked), the drive limit, a usage line or the board setting "
            "file cannot be used, a claim was refused for billing in the last "
            "day, pending work waits for a busy task unwritten for 6 "
            "hours, or a task waits for one that will never be done. Any "
            "other code is an error."
        ),
        description=(
            "Would a drive claim a task now? Mirrors the drive-journal "
            "skill: an idle or crashed task is resumed even while others "
            "are busy; a pending task waits while the team's busy tasks "
            "have reached its setting (`journal parallel`, default 1), or "
            "while a task it waits for (`journal after`) is not done; a "
            "task at its claim cap never counts. Exit codes: 0 work is due; 10 "
            "nothing is due, or work is due but every drive slot on this "
            "computer is in use (`tigerharness drive-timer limit` shows "
            "them), or the plan's 5-hour or weekly limit is used to "
            "the team's line for it (`tigerharness journal usage` shows how "
            "far, and the lines), or it is outside the team's work hours "
            "(`tigerharness journal hours`); 255 the journal cannot be read; a task entry "
            "cannot be read or is invalid (bad JSON, or an id that is not "
            "its folder's name); there is work but a session here would "
            "bill the API (an API key, a setting that fetches one, or a "
            "cloud provider's switch) or a settings file "
            "could not be checked; the drive limit file, the drive slots, "
            "a usage line (journal/usage-lines.json or the computer's), "
            "the daily share (journal/daily-share.json), "
            "the work hours (journal/work-hours.json) or "
            "journal/board.json cannot be used; a drive's "
            "claim was refused for billing in the last day; pending work "
            "waits for a busy task that has not been written for 6 hours "
            "(release it if its session is gone); or nothing else is left "
            "to start and a task waits for one that was aborted, or is "
            "missing or unreadable. The drive unit skips quietly only on 10; "
            "every other non-zero code fails the unit and DMs the "
            "Operator. Read-only."
        ),
    )
    du.add_argument("--format", choices=["text", "json"], default="text")
    du.set_defaults(func=cmd_due)

    cl = sub.add_parser(
        "claim",
        help=(
            "Atomically claim a task for this session (the pickup): set "
            "session_ref and owner, flip to in_progress, bump sessions. "
            "Resumes an idle/crashed task or starts a pending one; refuses "
            "one a live (or uncheckable) session holds (a no-op when that "
            "is this session); blocks one at its max_sessions cap; refuses "
            "when this session's own process cannot be identified."
        ),
    )
    cl.add_argument("task_id")
    cl.add_argument("--format", choices=["text", "json"], default="text")
    cl.add_argument(
        "--driver", default=None,
        help=(
            "Persona name of the drive-journal session, resolved through "
            "the team roster and its aliases (an unknown name is refused, "
            "exit 2). When given, a thin driver worklog entry (the 'I drove "
            "this' record) is filed under that persona. Omit for the plain "
            "subscription backend (no worklog side-effect)."
        ),
    )
    cl.set_defaults(func=cmd_claim)

    rl = sub.add_parser(
        "release",
        help=(
            "Release this session's hold on a task (the hand-off / stop): "
            "clear session_ref so the next session resumes instantly. Use "
            "--state done/blocked for terminal stops. Run by a person on a "
            "task that is out of tries, it gives it one more."
        ),
    )
    rl.add_argument("task_id")
    rl.add_argument(
        "--state",
        choices=["in_progress", "done", "blocked", "needs_input"],
        default="in_progress",
        help=(
            "Exit state. Default in_progress (clean stop; resumable now). "
            "needs_input parks the task (requires --question): it moves to "
            "the needs_input/ tray to await an Operator answer."
        ),
    )
    rl.add_argument(
        "--question", default=None,
        help=(
            "Path to the question note (markdown) for the Operator. "
            "Required to park a task as needs_input: the question is the "
            "ticket. Appended as a Q block to the task's questions.md."
        ),
    )
    rl.add_argument("--next-action", default=None)
    rl.add_argument(
        "--after", action="append", default=None, metavar="JOB",
        help=(
            "Let go of the task until JOB, a task of this journal, is "
            "done: it goes back to pending and waits, as `journal after` "
            "sets it. Repeat for several. Only from the session that holds "
            "the task, and not at its last try."
        ),
    )
    rl.add_argument(
        "--force", action="store_true",
        help=(
            "Release a task that another running session holds. For a "
            "person who has checked that the session moved on to something "
            "else: if it has not, two sessions end up on one task. `journal "
            "stop` is the safe way to stop one at work."
        ),
    )
    rl.add_argument(
        "--session-ref", default=None,
        help="If given, must match the current holder before releasing.",
    )
    rl.add_argument(
        "--driver", default=None,
        help=(
            "Persona name of the drive-journal session, resolved through "
            "the team roster like claim's. Records who drove: marking a "
            "kind=task done then requires --output (the assigned persona's "
            "work note). Omit for the plain subscription backend."
        ),
    )
    rl.add_argument(
        "--output", default=None,
        help=(
            "Path to the assigned persona's work note (markdown). Required "
            "to mark a kind=task done in a drive; filed under that persona "
            "as the task-work worklog entry."
        ),
    )
    rl.set_defaults(func=cmd_release)

    te = sub.add_parser(
        "tell",
        help=(
            "Give an unfinished task more words: they go to the end of its "
            "brief, and the session at work on it hears of them."
        ),
        description=(
            "Add a note to the end of a task's brief (task.md), under a "
            "heading that says when and by whom. A session at work on the "
            "task is told once to read it, after one of its next tool calls; "
            "its work goes on. To stop it instead: `journal stop`. A drive "
            "or a worker adds only to the task it holds itself."
        ),
    )
    te.add_argument("task_id")
    te.add_argument(
        "--note", required=True, metavar="FILE",
        help="The words, in a file (UTF-8); - reads them from stdin.")
    te.add_argument(
        "--by", default=None, metavar="WHO",
        help="Whose words they are, for their heading (default: the "
             "Operator with --operator-words, else \"a session a person "
             "opened\"). In a drive or a worker the heading says that too.")
    te.add_argument(
        "--operator-words", action="store_true",
        help=(
            "The note's \"Operator's original message (verbatim)\" section "
            "holds the Operator's own words, given in this session: record "
            "it in journal/operator/<task>.md, as `journal new` does. Never "
            "from a drive, or for words someone else wrote."
        ),
    )
    te.set_defaults(func=cmd_tell)

    so = sub.add_parser(
        "stop",
        help=(
            "Stop a task safely: the session working on it finishes the "
            "step it is on and the task is paused until `resume`. --now "
            "ends that session at once."
        ),
        description=(
            "Pause one task, and leave every other alone. A task no "
            "session is on is paused at once. One a session is on is asked "
            "to stop: that session finishes its step, logs where it got "
            "to, and the task is then paused. `journal resume` starts it "
            "again; `journal abort` closes it for good."
        ),
    )
    so.add_argument("task_id")
    so.add_argument(
        "--now", action="store_true",
        help=(
            "End the drive working on it right away, mid-step, then pause "
            "it. Edits on disk stay. Only a drive the drive timer started "
            "is ended; a session a person opened is theirs to close."
        ),
    )
    so.set_defaults(func=cmd_stop)

    rs = sub.add_parser(
        "resume",
        help="Let a stopped (paused) task go on: the next drive takes it.",
    )
    rs.add_argument("task_id")
    rs.add_argument(
        "--by", default=None, metavar="WHO",
        help="Who resumes it, for its progress.md (default: the Operator). "
             "`tigerharness helpers check` names itself here.")
    rs.add_argument(
        "--wait", type=_wait_seconds, default=None, metavar="SECONDS",
        help=f"Wait at most this long for another journal command to finish "
             f"with the task (default: {WAIT_S:g}). A caller with a time "
             f"limit of its own sets it.")
    rs.set_defaults(func=cmd_resume)

    an = sub.add_parser(
        "answer",
        help=(
            "Re-enter a task parked in needs_input/ after the Operator "
            "answered: record their answer to its last question (--say, or "
            "--ok for a yes to landing a commit) in "
            "journal/operator/<task>.md, then move the task "
            "back to active/ as in_progress (idle) so the next drive "
            "resumes it. The inverse of `release --state needs_input`. Any "
            "--say first ends a landing OK (--ok) of theirs that still "
            "stands on the task, parked or not. The Operator runs it, or "
            "their own session at their word; a drive never does."
        ),
    )
    an.add_argument("task_id")
    an.add_argument(
        "--note", default=None,
        help=(
            "Optional next_action note for the resuming driver. Defaults to "
            "a pointer to the recorded answer. Not with --ok."
        ),
    )
    an.add_argument(
        "--say", default=None, metavar="TEXT",
        help=(
            "The Operator's answer, in their words; - reads it from stdin. "
            "Required, but for an --ok, which takes no words. It is what is "
            "recorded: text written in questions.md is not read, since "
            "drives write that file. It never lands a change, whatever it "
            "says."
        ),
    )
    an.add_argument(
        "--asked", default=None, metavar="HEX",
        help=(
            "The question the Operator answered: the first 32 (or more) hex "
            "digits of its sha256 (of all of questions.md when it holds no "
            "question). Required: without it, or with another, the command "
            "shows the question as questions.md holds it now, and its "
            "digits, and records no answer (a drive can change that file "
            "before it)."
        ),
    )
    an.add_argument(
        "--ok", default=None, metavar="TIP",
        help=(
            "The answer is yes, land this commit (the whole 40-hex id), for "
            "a change that needs the Operator's own OK. It takes no words: "
            "with --say or --note it is refused, and a no, a question or a "
            "condition goes in --say, without --ok. The question must name "
            "the same commit on a `tip:` line. Their next words on the same "
            "task (--say), or their `journal abort`, end the OK."
        ),
    )
    an.set_defaults(func=cmd_answer)

    ok = sub.add_parser(
        "operator-ok",
        help=(
            "Read-only: the Operator's landing OKs for one commit "
            "(`journal answer --ok`), from journal/operator/, but for those "
            "a later answer on the same task ended. Exit 0 when there is "
            "one, 1 when none, 2 on a bad commit id."
        ),
    )
    ok.add_argument("tip", help="the whole 40-hex commit id")
    ok.add_argument("--format", choices=["text", "json"], default="text")
    ok.set_defaults(func=cmd_operator_ok)

    sd = sub.add_parser(
        "step-done",
        help=(
            "Record one finished step of a claimed task: write the step's "
            "note as a worklog entry (the assigned persona's, or "
            "--persona's) and add one line to progress.md. Changes no "
            "state."
        ),
    )
    sd.add_argument("--task", required=True)
    sd.add_argument(
        "--step", required=True,
        help="A short name for the step, e.g. 'review' or 'tests'.",
    )
    sd.add_argument(
        "--output", required=True,
        help=(
            "Path to the step note (markdown). Required and must be "
            "non-empty: the note is the ticket. Filed under the persona as "
            "a worklog entry."
        ),
    )
    sd.add_argument(
        "--persona", default=None,
        help=(
            "The persona who did the step, when it is not the task's "
            "assigned persona (an independent review, say). Must be on "
            "the team roster; aliases resolve to the canonical name."
        ),
    )
    sd.add_argument(
        "--verdict", default=None, choices=["pass", "fail", "n/a"],
        help="The step's outcome, recorded with the note. Optional.",
    )
    sd.add_argument(
        "--session-ref", default=None,
        help="If given, must match the current holder before recording.",
    )
    sd.add_argument("--format", choices=["text", "json"], default="text")
    sd.add_argument(
        "--driver", default=None,
        help=(
            "Accepted and ignored, as sweep records it and nothing more: "
            "older AGENTS.md copies pass it to every journal command. The "
            "note is filed under --persona or the task's persona."
        ),
    )
    sd.set_defaults(func=cmd_step_done)

    ab = sub.add_parser(
        "abort",
        help=(
            "Close a task without finishing it: mark it done with a "
            "postmortem note and move it to done/. Any kind, from active/ "
            "or needs_input/. Refuses one a live session holds, unless "
            "--now ends that session first. Run by the Operator, it ends a "
            "landing OK of theirs on the task, also when it refuses."
        ),
    )
    ab.add_argument("task_id")
    ab.add_argument(
        "--reason", default=None,
        help="Why, recorded in the task's next_action.",
    )
    ab.add_argument(
        "--now", action="store_true",
        help=(
            "If a drive is working on it, end that drive right away, "
            "mid-step, and then close the task (as `stop --now`)."
        ),
    )
    ab.set_defaults(func=cmd_abort)

    af = sub.add_parser(
        "after",
        help=(
            "Show, set or clear the tasks a pending task waits for: it "
            "starts only once every one is done (and was not aborted)."
        ),
        description=(
            "With only TASK_ID, show what it waits for. With ids, set the "
            "list to exactly those (each a task of this journal, never the "
            "task itself, and never a loop); only a pending task's. With "
            "--clear, empty it, on any task in active/."
        ),
    )
    af.add_argument("task_id")
    af.add_argument("deps", nargs="*", metavar="AFTER_ID",
                    help="the tasks it waits for")
    af.add_argument("--clear", action="store_true",
                    help="wait for no task")
    af.set_defaults(func=cmd_after)

    im = sub.add_parser(
        "important",
        help=(
            "Mark a task important, so the board takes it before the "
            "others, or take the mark off (--clear). Not from a drive."
        ),
        description=(
            "Started tasks are still finished first, and a task still waits "
            "for its `after` tasks; inside each group the important ones go "
            "first. `journal list` shows the mark. Which task goes first is "
            "the Operator's call, so a drive may not set or clear it."
        ),
    )
    im.add_argument("task_id")
    im.add_argument("--clear", action="store_true",
                    help="take the mark off")
    im.set_defaults(func=cmd_important)

    pa = sub.add_parser(
        "parallel",
        help="show or set how many tasks this team works on at once",
        description=(
            "The board setting: how many of this team's tasks are worked "
            "on at once. The drive timer runs up to this many drives, each "
            "on its own task, inside the computer's drive limit "
            "(`tigerharness drive-timer limit`); a pending task waits while "
            "this many tasks are busy. With no N, show it; with N, set it "
            "(1 to 64; default 1), in the team root or with --journal-dir."
        ),
    )
    pa.add_argument("value", nargs="?", type=int, default=None,
                    metavar="N", help="the new setting")
    pa.set_defaults(func=cmd_parallel)

    us = sub.add_parser(
        "usage",
        help=("show or set this team's own usage lines: how much of the "
              "plan's 5-hour and weekly limits its drives may use, and how "
              "much of the weekly one a day"),
        description=(
            "This team's usage lines. When the plan's 5-hour limit "
            "is used to the 5-hour line or past it, or its weekly limit to "
            "the weekly line, no new drive of this team starts, its running "
            "drives stop at their next safe point, and work goes on by "
            "itself once the plan is below the line again. A line this team "
            "does not set is the computer's (`tigerharness drive-timer "
            "usage N`), else 75. With no option, show the plan's usage and "
            "both lines, and where each comes from. --five-hour and "
            "--weekly set either line or both (1 to 100, in percent); "
            "`none` drops that line of this team's. --daily N spreads the "
            "work over the plan's week: N percent of the weekly limit for "
            "each day of it so far, never past the weekly line, and what is "
            "not used is still there the next day. The week's days are 24 "
            "hours each, from seven days before the weekly limit resets. The "
            "usage is the whole plan's, other teams and your own chats "
            "included, so give a share to the team that should step back, and "
            "none to the one that should go first. It works alone or with the "
            "other two; `none` turns it off, as it is unless set. The lines "
            "are kept in "
            "journal/usage-lines.json, which an older tigerharness, one "
            "without this command, does not read: it uses the computer's "
            "line. The share is in journal/daily-share.json, which one "
            "without --daily does not read. Set them in the team root "
            "or with --journal-dir. A drive does not set them."
        ),
    )
    us.add_argument("--five-hour", "--5-hour", dest="five_hour", metavar="N",
                    default=None,
                    help="the line for the 5-hour limit, in percent, or none")
    us.add_argument("--weekly", metavar="N", default=None,
                    help="the line for the weekly limit, in percent, or none")
    us.add_argument("--daily", metavar="N", default=None,
                    help="how much of the weekly limit a day, in percent, or "
                         "none")
    us.set_defaults(func=cmd_usage)

    ho = sub.add_parser(
        "hours",
        help="show or set this team's work hours: when its unattended work "
             "may run",
        description=(
            "This team's work hours, by this computer's clock and time "
            "zone. Outside them no drive or worker of this team starts a "
            "task, and one at work stops at its next safe point and goes "
            "on when the hours begin again. The usage lines (`tigerharness "
            "journal usage`) count too: both must allow it. A chat a "
            "person opened is never stopped. With nothing given, show "
            "them. Days count for the times after them; no days: every "
            "day; a range may pass midnight and belongs to the day it "
            "starts on. They are kept in journal/work-hours.json. Set them "
            "in the team root or with --journal-dir. A drive does not set "
            "them."
        ),
        epilog=("examples: `22:00-07:00`, `sat,sun 08:00-12:00`, `mon-fri "
                "22:00-07:00 weekends 00:00-24:00`, `none`"),
    )
    ho.add_argument("hours", nargs="*", metavar="HOURS",
                    help="days and times (24-hour clock), or none for any "
                         "time")
    ho.add_argument("--anyway", action="store_true",
                    help="outside the hours: work now, this once, until "
                         "they next begin")
    ho.set_defaults(func=cmd_hours)

    co = sub.add_parser(
        "cost",
        help="what each task cost lately: money at API prices, turns, time",
        description=(
            "What each task worked on lately has cost since it began, the "
            "costliest first: money at API prices, the model's turns (its "
            "helpers' included) and how long sessions worked on it. Counted "
            "from the sessions' own records at each release. It is a measure "
            "of the work, not a bill: a team on a plan pays the plan."
        ),
    )
    co.add_argument("--days", type=int, default=7, metavar="N",
                    help="tasks last written to in the last N days (default 7)")
    co.set_defaults(func=cmd_cost)

    for verb in sub.choices.values():
        # SUPPRESS: a verb's own default would overwrite the value given
        # before the verb.
        verb.add_argument(
            "--journal-dir", default=argparse.SUPPRESS,
            help="Override the journal root. Works before the verb too.",
        )

    return p


def main(argv: list[str] | None = None) -> int:
    from tigerharness._logging import configure_cli_logging
    configure_cli_logging()
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
