"""A helper's notebook (ADR 0017, part 1).

The notebook is a folder of TigerHarness's, named after the project
(:func:`default_folder`), that Claude Code uses as the clone's auto
memory: ``helper setup`` writes it into the trust file and, as
``autoMemoryDirectory``, into the clone's ``.claude/settings.local.json``,
which wins over a checked-in ``.claude/settings.json``. ``helper wait``
refuses while that line is missing or names another folder
(:func:`setting_problem`): without it Claude Code would quietly keep the
notes in its own place, named after the clone's path.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any, Callable

from .github import SetupError
from .helper import pid_alive

log = logging.getLogger(__name__)

#: The clone's own settings, which git does not track.
SETTINGS = Path(".claude") / "settings.local.json"
#: The setting that moves Claude Code's auto memory.
SETTING = "autoMemoryDirectory"
GIT_S = 300


def data_home() -> Path:
    """Where this user's programs keep data they keep: ``~/.local/share``."""
    return Path.home() / ".local" / "share"


def default_folder(repo: str) -> Path:
    """The notebook of project *repo* (``owner/name``): in lower case, as
    GitHub names ignore case, and one folder per owner, so that ``a-b/c``
    and ``a/b-c`` never meet."""
    owner, name = repo.lower().split("/", 1)
    return data_home() / "tigerharness" / "notebooks" / owner / name


def clone_root(run: Callable[..., subprocess.CompletedProcess]
               = subprocess.run) -> Path:
    """The top folder of the clone this command runs in."""
    try:
        done = run(["git", "rev-parse", "--show-toplevel"],
                   capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=GIT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"`git rev-parse` did not finish "
                         f"({type(exc).__name__})") from None
    if done.returncode != 0 or not done.stdout.strip():
        raise SetupError("this folder is in no git clone: run it in the "
                         "project's clone")
    return Path(done.stdout.strip())


def _same(one: Path, other: Path) -> bool:
    """Whether the two name one folder: by the disk, so that a name in
    another case on a disk that ignores case counts too."""
    try:
        return os.path.samefile(one, other)
    except OSError:  # one of them does not exist (yet)
        return one == other


def _within(inner: Path, outer: Path) -> bool:
    return any(_same(p, outer) for p in (inner, *inner.parents))


def chosen_folder(raw: str, clone: Path, config_dir: Path,
                  claude: Path) -> Path:
    """*raw* as the notebook: a full path, or one that starts with ``~/``,
    its links resolved. :class:`SetupError` for one inside, or holding,
    the clone (git treats an ignored file as disposable), the trust file's
    folder (the notes stay apart from who may give orders) or Claude
    Code's own folder *claude* (``after`` would put its files back)."""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise SetupError(f"the notebook {raw}: give a full path, or one "
                         f"that starts with ~/. Nothing was written.")
    real = path.resolve()
    for other, what in ((clone.resolve(), "the clone"),
                        (config_dir.resolve(), "the trust file's folder"),
                        (claude.resolve(), "Claude Code's own folder")):
        if _within(real, other) or _within(other, real):
            raise SetupError(f"the notebook {real} is inside, or holds, "
                             f"{what}, {other}: choose another with "
                             f"--notebook. Nothing was written.")
    return real


def claude_place(claude: Path, clone: Path) -> Path:
    """Claude Code's own place for the auto memory of *clone*, named after
    its path."""
    return claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-",
                                        str(clone)) / "memory"


def note_files(old: Path) -> list[Path]:
    """The note files in *old*, Claude Code's own place: its files, not
    its links or folders. A missing *old* holds none."""
    try:
        entries = sorted(old.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise SetupError(f"{old} cannot be read ({type(exc).__name__})") \
            from None
    return [e for e in entries if not e.is_symlink() and e.is_file()]


def copy_notes(old: Path, new: Path) -> list[str]:
    """Copy the note files in *old* into the notebook *new*, which setup
    has just made, so that none of their names is taken: the names."""
    copied = []
    for entry in note_files(old):
        shutil.copy2(entry, new / entry.name)
        copied.append(entry.name)
    return copied


def settings_path(clone: Path) -> Path:
    return clone / SETTINGS


def read_settings(path: Path) -> dict[str, Any]:
    """The clone's local settings; none when the file is missing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__}): "
                         f"fix it, or move it aside") from None
    if not isinstance(data, dict):
        raise SetupError(f"{path} is not a JSON object: fix it, or move it "
                         f"aside")
    return data


def write_setting(path: Path, folder: Path) -> Any:
    """Name *folder* as Claude Code's memory in the local settings at
    *path*, keeping all else there: aside first, then put in place, with
    the old file's mode. Returns the value it had."""
    data = read_settings(path)
    old = data.get(SETTING)
    data[SETTING] = str(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return old


def setting_problem(notebook: str, clone: Path) -> str:
    """"" when the trust file names a notebook and the clone's local
    settings name that same folder; else what is wrong, in a sentence."""
    if not notebook:
        return "the trust file names no notebook"
    path = settings_path(clone)
    try:
        raw = read_settings(path).get(SETTING)
    except SetupError as exc:
        return str(exc)
    if not isinstance(raw, str) or not raw.strip():
        return f"{path} does not name the notebook as {SETTING}"
    if not _same(Path(raw).expanduser().resolve(), Path(notebook).resolve()):
        return (f"{path} names {raw} as Claude Code's memory, not the "
                f"notebook {notebook}")
    return ""


def setup_hint(problem: str) -> str:
    """What ``wait`` and ``notebook before`` print when the notebook is
    not set up in this clone."""
    return (f"The notebook is not set up in this clone: {problem}. Without "
            f"it, Claude Code keeps this clone's notes elsewhere. Run "
            f"`tigerharness helper setup` again here, with the same --repo, "
            f"--name and --trust: it keeps the trust file's notebook "
            f"(ADR 0017). Nothing else was done.")


# ------------------------------------------------------------ the saved copy
#
# ``before`` saves a copy of the notebook in ``working/notebook/`` right
# before an order's sub-agent runs, and ``after`` puts it back once the
# sub-agent returned, keeping each change aside for the Operator. The
# copy names its holder, the session and the process that saved it, so
# that no other session puts it back under a sub-agent still at work.

COPY = "notebook"
#: A copy renamed aside once put back, while it is deleted.
DONE = "notebook.done"
#: Copies that could not be read, set aside whole for the Operator.
UNREAD = "notebook-unread"
META = "copy.json"
FILES = "files"
#: ``after``'s exit when the notebook had changed (as ``wait``'s WAKE).
CHANGED = 2
#: The longest kept name, in bytes; disks take 255, and ``.n`` may follow.
LONG = 200

Entry = tuple[str, Any]


class Refusal(SetupError):
    """``before`` or ``after`` cannot go on; the message says why, and
    what to do."""


def changed_folder(working: Path, issue: int) -> Path:
    """Where ``after`` keeps what an order's run changed: never emptied."""
    return working / f"notebook-{issue}.changed"


def _entry(path: Path) -> Entry | None:
    """What is at *path*, never following a link: ``("file", bytes)``,
    ``("link", target)``, ``("dir", None)`` or ``("other", None)`` (a
    FIFO, say: never opened); None when nothing is."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return ("link", os.readlink(path))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", None)
    if stat.S_ISREG(st.st_mode):
        return ("file", path.read_bytes())
    return ("other", None)


def entries(top: Path) -> dict[str, Entry]:
    """Every entry under the folder *top*, by its path from there, never
    following a link. A missing *top* holds none."""
    found: dict[str, Entry] = {}

    def walk(folder: Path, rel: str) -> None:
        try:
            names = sorted(os.listdir(folder))
        except FileNotFoundError:
            return  # missing, or gone meanwhile: it holds none
        for name in names:
            got = _entry(folder / name)
            if got is None:
                continue  # gone meanwhile
            found[rel + name] = got
            if got[0] == "dir":
                walk(folder / name, f"{rel}{name}/")

    walk(top, "")
    return found


def _depth(rel: str) -> int:
    return rel.count("/")


def _put(path: Path, entry: Entry) -> None:
    """Put *entry* at *path*, beside it first, then in place."""
    kind, data = entry
    if kind == "dir":
        path.mkdir(exist_ok=True)
        return
    # Not named after *path*: a long name would grow past the disk's limit.
    tmp = path.with_name(f".tigerharness-{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)  # never written through, if a link
    try:
        if kind == "link":
            os.symlink(data, tmp)
        else:
            tmp.write_bytes(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)  # a link too: unlink never follows
        raise


def _aside(entry: Entry, into: Path, rel: str) -> None:
    """Keep *entry*, found at *rel* in the notebook, in *into*, under its
    path with each ``/`` as ``__`` (one longer than :data:`LONG`: a hash
    of the path and the head of the entry's own name); a name taken there
    gets ``.1``, ``.2``. A flat name never goes through what an earlier
    run kept there, a link or a file. A folder, or an entry that is
    neither a file nor a link, keeps nothing but its name."""
    into.mkdir(parents=True, exist_ok=True)
    name = rel.replace("/", "__")
    if len(os.fsencode(name)) > LONG:
        head = os.fsencode(rel.rsplit("/", 1)[-1])[:LONG // 2]
        name = (hashlib.sha256(os.fsencode(rel)).hexdigest()[:16] + "-"
                + head.decode(errors="ignore"))
    dest, n = into / name, 1
    while os.path.lexists(dest):
        dest = into / f"{name}.{n}"
        n += 1
    if entry[0] in ("file", "link"):
        _put(dest, entry)
    else:
        dest.mkdir()


def _remove(path: Path, entry: Entry) -> None:
    if entry[0] == "dir":
        os.rmdir(path)  # its entries went first
    else:
        path.unlink()


def put_back(top: Path, saved: dict[str, Entry], aside: Path) -> bool:
    """Make the notebook *top* hold *saved* again; what differs is kept
    under *aside* first. Each entry is read once more right before it is
    changed, so one that changed again meanwhile is kept too. Returns
    whether anything differed."""
    differed = False
    now = _entry(top)  # a link, a file: what is there, not followed
    if now is not None and now[0] != "dir":
        _aside(now, aside, top.name)
        top.unlink()
        differed = True
    top.mkdir(mode=0o700, parents=True, exist_ok=True)  # as setup made it
    for rel in sorted(entries(top), key=_depth, reverse=True):
        now, want = _entry(top / rel), saved.get(rel)
        if now is None or (want is not None and want[0] == now[0]):
            continue  # gone, or put back below
        _aside(now, aside, rel)
        _remove(top / rel, now)
        differed = True
    for rel in sorted(saved, key=_depth):
        now, want = _entry(top / rel), saved[rel]
        if now == want:
            continue
        if now is not None and now[0] != "dir":
            _aside(now, aside, rel)
        _put(top / rel, want)
        differed = True
    return differed


def _save(top: Path, into: Path) -> None:
    """Copy the notebook *top* into the new folder *into*."""
    into.mkdir(parents=True)
    for rel, entry in entries(top).items():
        if entry[0] == "other":
            raise Refusal(f"the notebook {top} holds {rel}, neither a file, "
                          f"a folder nor a link: move it out. Nothing was "
                          f"saved.")
        _put(into / rel, entry)


def read_copy(path: Path) -> dict[str, Any] | None:
    """The note of the copy at *path*; None when there is none. Raises
    :class:`ValueError` for one that cannot be read, or that is not as
    ``before`` writes it."""
    try:
        data = json.loads((path / META).read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not os.path.lexists(path):
            return None
        raise ValueError("it has no note") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(type(exc).__name__) from None
    ok = (isinstance(data, dict)
          and all(type(data.get(k)) is int and data[k] > 0
                  for k in ("issue", "pid"))
          and type(data.get("take")) is int and data["take"] >= 0
          and isinstance(data.get("session"), str) and data["session"]
          and isinstance(data.get("folder"), str)
          and Path(data["folder"]).is_absolute()
          and type(data.get("changed")) is bool)
    if not ok:
        raise ValueError("it is not as `before` writes it")
    return data


def _write_meta(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def changed_message(top: str, aside: Path) -> str:
    return (f"The notebook changed after its copy was saved, while the "
            f"order's sub-agent ran or after that session ended: {top}. "
            f"It is as it was before the order again: each entry the "
            f"sub-agent wrote, changed or made a link is kept in {aside}, "
            f"and each it deleted is back. Tell the Operator: they look "
            f"there, keep any note worth keeping, and delete that folder "
            f"(ADR 0017).")


def _result(working: Path, data: dict[str, Any]) -> str:
    """What putting back the copy *data* came to, in a sentence."""
    if data["changed"]:
        return changed_message(data["folder"],
                               changed_folder(working, data["issue"]))
    return (f"The notebook is as it was before the order of issue "
            f"#{data['issue']}.")


def _finish(working: Path, path: Path, data: dict[str, Any]
            ) -> tuple[str, bool]:
    """Put the copy at *path* back, then delete it: (the result in a
    sentence, whether the notebook had changed). Stopped anywhere, it
    runs again with the same result."""
    top, aside = Path(data["folder"]), changed_folder(working, data["issue"])
    if not data["changed"] and (_entry(top) not in (None, ("dir", None))
                                or entries(top) != entries(path / FILES)):
        data["changed"] = True
        _write_meta(path / META, data)  # noted before anything is put back
    if data["changed"]:
        aside.mkdir(parents=True, exist_ok=True)  # named in the message
        put_back(top, entries(path / FILES), aside)
    os.replace(path, working / DONE)
    _drop(working / DONE)
    log.info("helper notebook: the copy of issue #%s is put back (%s)",
             data["issue"], "changed" if data["changed"] else "unchanged")
    return _result(working, data), data["changed"]


def _drop(done: Path) -> None:
    """Delete a copy renamed aside: its files first, its note last, so
    that one stopped meanwhile still says what it came to."""
    shutil.rmtree(done / FILES, ignore_errors=True)
    shutil.rmtree(done)


def _finish_done(working: Path) -> tuple[str, bool, int | None]:
    """Delete a copy renamed aside by an ``after`` that stopped there:
    (what that ``after`` came to, in a sentence; whether the notebook had
    changed; its issue). ("", False, None) when there is none, or it
    cannot be read."""
    done = working / DONE
    if not os.path.lexists(done):
        return "", False, None
    try:
        data = read_copy(done)
    except ValueError:
        data = None
    _drop(done)
    if data is None:
        return "", False, None
    return _result(working, data), data["changed"], data["issue"]


def holder(data: dict[str, Any], mine: tuple[int, str],
           alive: Callable[[int], bool] = pid_alive) -> str:
    """``alive`` while the session that saved the copy still runs, or
    ``ended``. The session running this command, its process and its id,
    counts as ended: its sub-agent has returned."""
    if (data["pid"], data["session"]) == mine:
        return "ended"
    return "alive" if alive(data["pid"]) else "ended"


def _held(data: dict[str, Any]) -> str:
    return (f"session {data['session']} (process {data['pid']}) still holds "
            f"the copy of the notebook saved for issue #{data['issue']}. "
            f"Wait for that order to end. Only once the Operator knows that "
            f"session is gone: `tigerharness helper notebook after "
            f"--holder-gone {data['session']}`")


def _unread(why: str) -> str:
    return (f"the saved copy of the notebook cannot be read ({why}), so it "
            f"cannot be put back. The Operator sets it aside with "
            f"`tigerharness helper notebook after --set-aside`, and compares "
            f"it by hand")


def _sweep(working: Path, mine: tuple[int, str]
           ) -> tuple[list[str], bool, str]:
    """Finish what an earlier run left: a copy renamed aside, and a copy
    no other live session holds. Returns (what to tell, whether a change
    was found, why a copy still stays or ""). A copy held by another live
    session, or one that cannot be read, stays."""
    told, changed, _ = _finish_done(working)
    lines = [told] if changed else []
    path = working / COPY
    try:
        data = read_copy(path)
    except ValueError as exc:
        return lines, changed, _unread(str(exc))
    if data is None:
        return lines, changed, ""
    if holder(data, mine) == "alive":
        return lines, changed, _held(data)
    said, more = _finish(working, path, data)
    return lines + [said], changed or more, ""


def root_problem(folder: str) -> str:
    """Why ``before`` cannot save a copy of the notebook *folder*, in a
    sentence; "" when it can. One that is not there yet holds no notes."""
    top = Path(folder)
    if top.is_symlink():
        return (f"the notebook {top} is a link: run `tigerharness helper "
                f"setup` again with the same options, which names the folder "
                f"it points to, or make it a folder again")
    if os.path.lexists(top) and not top.is_dir():
        return (f"the notebook {top} is not a folder: move it aside, and "
                f"run `tigerharness helper setup` again")
    return ""


def before(working: Path, lock: Path, folder: str, issue: int,
           mine: tuple[int, str], out: Any) -> int:
    """Save a copy of the notebook *folder* for the order in *issue*, held
    by *mine* (its process and session id). First it puts back a copy no
    other live session holds; it refuses while any copy stays."""
    pid, session = mine
    if pid <= 0 or not session:
        missing = "process (CLAUDE_PID)" if pid <= 0 else \
            "session id (CLAUDE_CODE_SESSION_ID)"
        raise Refusal(f"Claude Code gave no {missing}: a copy that names no "
                      f"holder could not be told from one another session "
                      f"holds. Nothing was saved.")
    working.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        told, _, stays = _sweep(working, mine)
        for line in told:
            print(line, file=out)
        if stays:
            raise Refusal(stays + ". Nothing was saved.")
        top = Path(folder)
        problem = root_problem(folder)
        if problem:
            raise Refusal(problem + ". Nothing was saved.")
        for left in working.glob(f".{COPY}.*"):  # a killed before's: the
            shutil.rmtree(left)                   # lock is held to build
        build = working / f".{COPY}.{os.getpid()}"
        try:
            _save(top, build / FILES)
            take = 0
            try:
                lease = json.loads((working / f"issue-{issue}.json")
                                   .read_text(encoding="utf-8"))
                if isinstance(lease, dict) and type(lease.get("take")) is int:
                    take = lease["take"]
            except (OSError, ValueError, RecursionError):
                pass
            _write_meta(build / META, {
                "issue": issue, "take": take, "session": session, "pid": pid,
                "folder": str(top), "changed": False})
            os.replace(build, working / COPY)
        except BaseException:
            shutil.rmtree(build, ignore_errors=True)
            raise
    print(f"Saved a copy of the notebook {top} for issue #{issue}. As soon as "
          f"the sub-agent returns: `tigerharness helper notebook after "
          f"{issue}`.", file=out)
    return 0


def after(working: Path, lock: Path, issue: int | None,
          mine: tuple[int, str], out: Any, *, holder_gone: str = "",
          set_aside: bool = False) -> int:
    """Put the notebook back as its copy holds it: 0 unchanged (or no
    copy, given no *issue*), :data:`CHANGED` when it had changed, each
    change kept aside. It refuses (:class:`Refusal`) with no copy for
    *issue*, a copy of another issue, or one another live session holds,
    but the session *holder_gone*, which only the Operator names.
    *set_aside* moves a copy that cannot be read aside, whole."""
    working.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done, told, done_issue = _finish_done(working)
        if told:
            print(done, file=out)
        path = working / COPY
        try:
            data = read_copy(path)
        except ValueError as exc:
            if not set_aside:
                raise Refusal(_unread(str(exc)) + ".") from None
            (working / UNREAD).mkdir(exist_ok=True)
            n, dest = 0, working / UNREAD / COPY
            while os.path.lexists(dest):
                n += 1
                dest = working / UNREAD / f"{COPY}.{n}"
            os.replace(path, dest)
            print(f"The copy that could not be read is set aside whole: "
                  f"{dest}. Compare it with the notebook by hand.", file=out)
            return CHANGED if told else 0
        if set_aside:
            raise Refusal("the saved copy can be read: put it back with "
                          "`tigerharness helper notebook after`."
                          if data else "no copy of the notebook is saved: "
                          "there is nothing to set aside.")
        if data is None:
            if issue is None or issue == done_issue:  # that one stopped
                if not told:
                    print(done or "No copy of the notebook is saved.",
                          file=out)
                return CHANGED if told else 0
            raise Refusal(f"no copy of the notebook is saved for issue "
                          f"#{issue}: nothing is put back.")
        if issue is not None and data["issue"] != issue:
            raise Refusal(f"the saved copy is for issue #{data['issue']}, "
                          f"not #{issue}: nothing is put back.")
        if holder_gone and holder_gone != data["session"]:
            raise Refusal(f"the saved copy is held by session "
                          f"{data['session']} (process {data['pid']}), not "
                          f"{holder_gone}: nothing is put back.")
        if not holder_gone and holder(data, mine) == "alive":
            raise Refusal(_held(data) + ".")
        said, changed = _finish(working, path, data)
    print(said, file=out)
    return CHANGED if changed or told else 0


def sweep(working: Path, lock: Path, mine: tuple[int, str]
          ) -> tuple[str, str]:
    """``wait``'s check: put back a copy that no other live session holds,
    as ``after`` would. Returns (what changed, to tell the Operator; why a
    copy stays), each "" when there is nothing to say. While a copy
    stays, ``before`` would refuse any order taken."""
    if not working.is_dir():
        return "", ""
    with open(lock, "a", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        told, changed, stays = _sweep(working, mine)
    return ("\n".join(told) if changed else ""), stays
