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

import base64
import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from . import github
from .github import SetupError
from .helper import (
    LEASE_S, PID_ENV, SESSION_ENV, issues, lease_path, pid_alive, read_note,
    watched)
from .tool import HELPER, TITLE, settings_path

log = logging.getLogger(__name__)

#: The setting that moves the tool's own memory.
SETTING = HELPER.memory


def data_home() -> Path:
    """Where this user's programs keep data they keep: ``.local/share``
    in the home folder its password entry names, not ``$HOME``, which a
    command can set."""
    return github.real_home() / ".local" / "share"


def default_folder(repo: str) -> Path:
    """The notebook of project *repo* (``owner/name``): in lower case, as
    GitHub names ignore case, and one folder per owner, so that ``a-b/c``
    and ``a/b-c`` never meet."""
    owner, name = repo.lower().split("/", 1)
    return data_home() / "tigerharness" / "notebooks" / owner / name


def clone_root(run: Callable[..., subprocess.CompletedProcess]
               = subprocess.run) -> Path:
    """The clone this command runs in: its main folder, also from one of
    its worktrees (:func:`.helper.clone_root`). Setup writes the settings
    there, and Claude Code reads them there, a worktree's session too."""
    from .helper import clone_root as main_folder
    return main_folder(run)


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
                  tool_dir: Path, kept: tuple[Path, ...] = ()) -> Path:
    """*raw* as the notebook: a full path, or one that starts with ``~/``,
    its links resolved. :class:`SetupError` for one inside, or holding,
    the clone (git treats an ignored file as disposable), the trust file's
    folder (the notes stay apart from who may give orders), the tool's
    own folder *tool_dir* (``after`` would put its files back) or one of
    *kept*, the folders the sandbox keeps from a session's writes (it may
    write the notebook)."""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise SetupError(f"the notebook {raw}: give a full path, or one "
                         f"that starts with ~/. Nothing was written.")
    if path.is_symlink():  # a session may have made it one: never taken
        raise SetupError(f"the notebook {path} is a link: make it a folder "
                         f"again by hand, or choose another with "
                         f"--notebook. Nothing was written.")
    real = path.resolve()
    for other, what in ((clone.resolve(), "the clone"),
                        (config_dir.resolve(), "the trust file's folder"),
                        (tool_dir.resolve(), f"{TITLE}'s own folder"),
                        *((k.resolve(), "a folder the sandbox keeps from "
                           "a session's writes") for k in kept)):
        if _within(real, other) or _within(other, real):
            raise SetupError(f"the notebook {real} is inside, or holds, "
                             f"{what}, {other}: choose another with "
                             f"--notebook. Nothing was written.")
    try:
        found = entries(real)
    except (OSError, _TooBig):
        found = {"": ("other", None)}
    if any(kind != "dir" and not (kind == "file" and (
            rel.endswith(".md") or rel.rsplit("/", 1)[-1] == ".DS_Store"))
           for rel, (kind, _) in found.items()):
        # The sandbox may write the notebook: never a folder of programs,
        # settings or anything else that runs or is read as orders.
        raise SetupError(f"the notebook {real} holds more than notes (files "
                         f"named .md, and folders of them; a Mac's .DS_Store "
                         f"too): move out by hand what is not a note, or "
                         f"choose a new or empty folder with --notebook. "
                         f"Nothing was written.")
    return real


def note_files(old: Path) -> list[Path]:
    """The note files in *old*, the tool's own place: its files, not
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


def read_settings(path: Path) -> dict[str, Any]:
    """The clone's local settings; none when the file is missing. Read
    as the notebook's files are, never through a link, a pipe or a
    device, and at most :data:`MAX_FILE` bytes: ``wait`` and ``before``
    read it, and must never hang."""
    try:
        data = json.loads(_read_file(str(path), None, MAX_FILE))
    except FileNotFoundError:
        return {}
    except (_NotAFile, _TooBig):
        raise SetupError(f"{path} is not a plain file with one name, of at "
                         f"most {MAX_FILE >> 20} MiB: fix it, or move it "
                         f"aside") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__}): "
                         f"fix it, or move it aside") from None
    if not isinstance(data, dict):
        raise SetupError(f"{path} is not a JSON object: fix it, or move it "
                         f"aside")
    return data


def write_setting(path: Path, folder: Path) -> Any:
    """Name *folder* as the tool's memory in the local settings at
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
    try:
        same = _same(Path(raw).expanduser().resolve(),
                     Path(notebook).resolve())
    except (OSError, ValueError, RuntimeError):  # a NUL, an unknown ~user
        same = False
    if not same:
        # Not the value itself: the session reads what is printed.
        return (f"{path} names another folder than the notebook {notebook} "
                f"as {TITLE}'s memory")
    return ""


def setup_hint(problem: str) -> str:
    """What ``wait`` and ``notebook before`` print when the notebook is
    not set up in this clone."""
    return (f"The notebook is not set up in this clone: {problem}. Without "
            f"it, {TITLE} keeps this clone's notes elsewhere. Run "
            f"`tigerharness helper setup` again here, with the same --repo, "
            f"--name and --trust: it keeps the trust file's notebook "
            f"(ADR 0017). Nothing else was done.")


# ------------------------------------------------------------ the saved copy
#
# ``before`` saves a copy of the notebook in ``working/notebook-copy.json``
# right before an order's sub-agent runs, and ``after`` puts it back once
# the sub-agent returned, keeping each change aside for the Operator. The
# copy names its holder, the session and the process that saved it, so
# that no other session puts it back under a sub-agent still at work.
#
# A command in Claude Code's sandbox may write the notebook and
# ``working/``, and the Operator may run these commands outside it. So
# nothing here follows a link or trusts a name found there: the folder put
# back is the trust file's, which the sandbox cannot write; each folder is
# opened from its parent's descriptor, never through a link; each file is
# read only when it is a plain file, and only so far; and what the copy
# says is checked before it is used.

#: The saved copy, one file in ``working/``.
COPY = "notebook-copy.json"
#: Copies that could not be read, set aside whole for the Operator.
UNREAD = "notebook-unread"
#: ``after``'s exit when the notebook had changed.
CHANGED = 2
#: The longest kept name, in bytes; disks take 255, and ``.n`` may follow.
LONG = 200
#: What the check reads of a notebook, at most: no notebook of notes grows
#: so, and past any of them it refuses rather than read on.
MAX_ENTRIES = 2000
MAX_DEPTH = 16
MAX_FILE = 1 << 20
MAX_TOTAL = 16 << 20
#: The saved copy's own length, at most: base64 makes a file a third
#: longer.
MAX_COPY = 2 * MAX_TOTAL + (1 << 20)
#: A session id as Claude Code makes one, a UUID: hex digits and ``-``
#: only, so that one printed to the session carries no words.
SESSION_CHARS = frozenset("0123456789abcdefABCDEF-")
#: The highest issue number a copy may name.
MAX_ISSUE = 10 ** 9
#: How long these wait for the take lock, in seconds: a process left
#: running may hold it for good. Under Claude Code's two minutes for a
#: command, so the session sees the refusal.
LOCK_S = 100.0

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_LOCK = (os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
         | os.O_NONBLOCK | os.O_CLOEXEC)

Entry = tuple[str, Any]


class Refusal(SetupError):
    """``before`` or ``after`` cannot go on; the message says why, and
    what to do."""


class _TooBig(Exception):
    """The notebook holds more than the check reads."""


class _NotAFile(Exception):
    """What was opened as a file is none (a folder, a pipe), or has a
    second name (a hard link)."""


class _Locked(Exception):
    """Another process held the take lock for :data:`LOCK_S`."""


def _too_big(top: Path) -> Refusal:
    return Refusal(
        f"the notebook {top} holds more than its check reads (at most "
        f"{MAX_ENTRIES} entries, {MAX_DEPTH} folders deep, "
        f"{MAX_FILE >> 20} MiB a file and {MAX_TOTAL >> 20} MiB in all): "
        f"the Operator moves out what is not notes, by hand")


def changed_folder(working: Path, issue: int) -> Path:
    """Where ``after`` keeps what an order's run changed: never emptied."""
    return working / _changed_name(issue)


def _changed_name(issue: int) -> str:
    return f"notebook-{issue}.changed"


def reading_folder(working: Path, issue: int) -> Path:
    """The notebook as one order's sub-agent reads it: a folder of its own,
    so that nothing another order's sub-agent writes reaches it."""
    return working / _reading_name(issue)


def _reading_name(issue: int) -> str:
    return f"notebook-{issue}.read"


def _read_file(name: str, at: int | None, limit: int) -> bytes:
    """The bytes of the plain file *name* (in the folder *at*), never
    through a link, a pipe or a device, nor of a file with a second name
    (:class:`_NotAFile`): a hard link may name a file the sandbox keeps
    from a session; :class:`_TooBig` past *limit* bytes."""
    fd = os.open(name, _FILE, dir_fd=at)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise _NotAFile
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, min(1 << 16, limit + 1 - size))
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            size += len(chunk)
            if size > limit:
                raise _TooBig
    finally:
        os.close(fd)


def _entry_at(at: int, name: str) -> Entry | None:
    """What is at *name* in the folder *at*, never following a link:
    ``("file", bytes)``, ``("link", target)``, ``("dir", None)`` or
    ``("other", None)`` (a pipe, say: never opened); None when nothing
    is."""
    try:
        st = os.stat(name, dir_fd=at, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode):
            return ("link", os.readlink(name, dir_fd=at))
        if stat.S_ISDIR(st.st_mode):
            return ("dir", None)
        if stat.S_ISREG(st.st_mode):
            return ("file", _read_file(name, at, MAX_FILE))
    except FileNotFoundError:
        return None  # gone meanwhile
    except _NotAFile:
        pass  # it became a pipe meanwhile, say
    return ("other", None)


def _walk(at: int, rel: str, depth: int, found: dict[str, Entry],
          size: list[int]) -> None:
    """Add every entry in the folder *at* to *found*, by its path from
    the top; :class:`_TooBig` past the bounds."""
    with os.scandir(at) as listing:
        for item in listing:
            got = _entry_at(at, item.name)
            if got is None:
                continue
            found[rel + item.name] = got
            if got[0] == "file":
                size[0] += len(got[1])
            if len(found) > MAX_ENTRIES or size[0] > MAX_TOTAL:
                raise _TooBig
            if got[0] == "dir":
                if depth >= MAX_DEPTH:
                    raise _TooBig
                try:
                    sub = os.open(item.name, _DIR, dir_fd=at)
                except FileNotFoundError:
                    del found[rel + item.name]  # gone meanwhile
                    continue
                try:
                    _walk(sub, f"{rel}{item.name}/", depth + 1, found, size)
                finally:
                    os.close(sub)


def _entries_at(fd: int) -> dict[str, Entry]:
    found: dict[str, Entry] = {}
    _walk(fd, "", 1, found, [0])
    return found


def entries(top: Path) -> dict[str, Entry]:
    """Every entry under the folder *top*, by its path from there, never
    following a link. A missing *top* holds none. :class:`_TooBig` past
    the bounds; OSError for a *top* that is a link or no folder."""
    try:
        fd = os.open(top, _DIR)
    except FileNotFoundError:
        return {}
    try:
        return _entries_at(fd)
    finally:
        os.close(fd)


def _depth(rel: str) -> int:
    return rel.count("/")


def _parent(top: int, rel: str) -> tuple[int, str] | None:
    """A descriptor of the folder that holds *rel* under the folder
    *top*, opened part by part, never through a link, and *rel*'s own
    name; None when a part is gone or is no folder now. Close it when it
    is not *top*."""
    *parts, name = rel.split("/")
    fd = top
    for part in parts:
        try:
            nxt = os.open(part, _DIR, dir_fd=fd)
        except OSError:
            nxt = -1  # gone, or a link or a file now: its own turn comes
        if fd != top:
            os.close(fd)
        if nxt < 0:
            return None
        fd = nxt
    return fd, name


def _put(at: int, name: str, entry: Entry) -> None:
    """Put *entry* at *name* in the folder *at*: beside it first, then
    in place."""
    kind, data = entry
    if kind == "dir":
        try:
            os.mkdir(name, dir_fd=at)
        except FileExistsError:
            if not stat.S_ISDIR(os.stat(name, dir_fd=at,
                                        follow_symlinks=False).st_mode):
                raise
        return
    # Not named after *name*: a long name would grow past the disk's limit.
    tmp = f".tigerharness-{os.getpid()}.tmp"
    try:
        os.unlink(tmp, dir_fd=at)  # never written through, if a link
    except FileNotFoundError:
        pass
    try:
        if kind == "link":
            os.symlink(data, tmp, dir_fd=at)
        else:
            fd = os.open(tmp, _NEW, 0o600, dir_fd=at)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
            finally:
                os.close(fd)
        os.replace(tmp, name, src_dir_fd=at, dst_dir_fd=at)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=at)  # a link too: unlink never follows
        except OSError:
            pass
        raise


def _exists(at: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=at, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _aside(at: int, entry: Entry, rel: str) -> None:
    """Keep *entry*, found at *rel* in the notebook, in the folder *at*,
    under its path with each ``/`` as ``__`` (one longer than
    :data:`LONG`: a hash of the path and the head of the entry's own
    name); a name taken there gets ``.1``, ``.2``. A flat name never goes
    through what an earlier run kept there, a link or a file. A folder,
    or an entry that is neither a file nor a link, keeps nothing but its
    name."""
    name = rel.replace("/", "__")
    if len(os.fsencode(name)) > LONG:
        head = os.fsencode(rel.rsplit("/", 1)[-1])[:LONG // 2]
        name = (hashlib.sha256(os.fsencode(rel)).hexdigest()[:16] + "-"
                + head.decode(errors="ignore"))
    dest, n = name, 1
    while _exists(at, dest):
        dest = f"{name}.{n}"
        n += 1
    if entry[0] in ("file", "link"):
        _put(at, dest, entry)
    else:
        os.mkdir(dest, dir_fd=at)


def _remove(at: int, name: str, entry: Entry) -> None:
    if entry[0] == "dir":
        os.rmdir(name, dir_fd=at)  # its entries went first
    else:
        os.unlink(name, dir_fd=at)


def _open_top(top: Path, aside: int) -> int:
    """A descriptor of the notebook *top*, the trust file's folder: what
    is there instead, a link or a file, is kept aside and removed, and a
    missing one is made, private, as setup makes it."""
    top.parent.mkdir(parents=True, exist_ok=True)
    up = os.open(top.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        now = _entry_at(up, top.name)
        if now is not None and now[0] != "dir":
            _aside(aside, now, top.name)
            os.unlink(top.name, dir_fd=up)
        try:
            os.mkdir(top.name, 0o700, dir_fd=up)
        except FileExistsError:
            pass
        return os.open(top.name, _DIR, dir_fd=up)
    finally:
        os.close(up)


def put_back(top: Path, saved: dict[str, Entry], aside: int) -> None:
    """Make the notebook *top* hold *saved* again; what differs is kept
    in the folder *aside* first. Each entry is read once more right
    before it is changed, so one that changed again meanwhile is kept
    too."""
    fd = _open_top(top, aside)
    try:
        for rel in sorted(_entries_at(fd), key=_depth, reverse=True):
            got = _parent(fd, rel)
            if got is None:
                continue
            at, name = got
            try:
                now, want = _entry_at(at, name), saved.get(rel)
                if now is None or (want is not None and want[0] == now[0]):
                    continue  # gone, or put back below
                _aside(aside, now, rel)
                _remove(at, name, now)
            finally:
                if at != fd:
                    os.close(at)
        for rel in sorted(saved, key=_depth):
            got = _parent(fd, rel)
            if got is None:  # a folder above changed meanwhile
                raise OSError(errno.ESTALE, "a folder of the notebook "
                              "changed while it was put back")
            at, name = got
            try:
                now, want = _entry_at(at, name), saved[rel]
                if now == want:
                    continue
                if now is not None and now[0] != "dir":
                    _aside(aside, now, rel)
                _put(at, name, want)
            finally:
                if at != fd:
                    os.close(at)
    finally:
        os.close(fd)


def _encode(found: dict[str, Entry]) -> dict[str, list[Any]]:
    return {rel: [kind, base64.b64encode(data).decode("ascii")
                  if kind == "file" else data]
            for rel, (kind, data) in found.items()}


def _long(part: str) -> bool:
    """Whether *part* is longer than a disk takes, or no name at all."""
    try:
        return len(os.fsencode(part)) > 255
    except UnicodeError:  # a lone surrogate: no name on a disk
        return True


def _decode(raw: Any) -> dict[str, Entry]:
    """The entries of a copy as ``before`` wrote them. ValueError for
    any that is not: a path with an empty, ``.``, ``..`` or too long a
    part, whose folder is not in the copy, a link (``before`` saves
    none), or past the bounds."""
    if not isinstance(raw, dict) or len(raw) > MAX_ENTRIES:
        raise ValueError("its entries are not as `before` writes them")
    found: dict[str, Entry] = {}
    size = 0
    for rel in sorted(raw, key=_depth):
        value = raw[rel]
        parts = rel.split("/")
        if (not isinstance(value, list) or len(value) != 2
                or any(p in ("", ".", "..") or "\0" in p or _long(p)
                       for p in parts)
                or len(parts) > MAX_DEPTH
                or (len(parts) == MAX_DEPTH and value[:1] == ["dir"])
                or (len(parts) > 1
                    and found.get(rel.rsplit("/", 1)[0]) != ("dir", None))):
            raise ValueError("its entries are not as `before` writes them")
        kind, data = value
        if kind == "dir" and data is None:
            found[rel] = ("dir", None)
        elif kind == "file" and isinstance(data, str):
            try:
                body = base64.b64decode(data, validate=True)
            except ValueError:
                raise ValueError("a file in it is not base64") from None
            size += len(body)
            if len(body) > MAX_FILE or size > MAX_TOTAL:
                raise ValueError("it is longer than a copy can be")
            found[rel] = ("file", body)
        else:
            raise ValueError("its entries are not as `before` writes them")
    return found


def _read_copy(working: int, folder: str) -> dict[str, Any] | None:
    """The copy in the folder *working*; None when there is none.
    ValueError for one that cannot be read, that is not as ``before``
    writes it, or that names another notebook than *folder*, the trust
    file's."""
    try:
        text = _read_file(COPY, working, MAX_COPY)
    except FileNotFoundError:
        return None
    except _NotAFile:
        raise ValueError("it is no file") from None
    except _TooBig:
        raise ValueError("it is longer than a copy can be") from None
    except OSError as exc:  # a link, say
        raise ValueError(type(exc).__name__) from None
    try:
        data = json.loads(text.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(type(exc).__name__) from None
    if not isinstance(data, dict):
        raise ValueError("it is not as `before` writes it")
    # One order's holder is written as ever; several, in a list, which an
    # older tigerharness refuses, as it would end them all with one.
    holders = data.pop("holders", None)
    if holders is None:
        holders = [{key: data.pop(key, None) for key in HOLDER}]
    ok = (isinstance(holders, list) and 0 < len(holders) <= HOLDERS_MAX
          and all(_is_holder(h) for h in holders)
          and len({h["issue"] for h in holders}) == len(holders)
          and isinstance(data.get("folder"), str)
          and type(data.get("changed")) is bool)
    if not ok:
        raise ValueError("it is not as `before` writes it")
    if data["folder"] != folder:
        raise ValueError("it names another folder than the trust file's "
                         "notebook")
    data["holders"] = holders
    data["entries"] = _decode(data.get("entries"))
    return data


#: What the copy says of each order it is saved for: its issue, the session
#: that works it, whether that could be seen, and when it was saved.
HOLDER = ("issue", "pid", "session", "seen", "at")
#: The most orders a copy names.
HOLDERS_MAX = 99


def _is_holder(h: Any) -> bool:
    return (isinstance(h, dict)
            and type(h.get("issue")) is int and 0 < h["issue"] <= MAX_ISSUE
            and type(h.get("pid")) is int and h["pid"] > 0
            and type(h.get("at")) is int and h["at"] >= 0
            and isinstance(h.get("session"), str)
            and 0 < len(h["session"]) <= 64
            and set(h["session"]) <= SESSION_CHARS
            and type(h.get("seen")) is bool)


def _write_copy(working: int, data: dict[str, Any],
                saved: dict[str, Entry]) -> None:
    """Write the copy into the folder *working*: beside it first, then
    in place."""
    holders = data["holders"]
    text = json.dumps({
        **(holders[0] if len(holders) == 1 else {"holders": holders}),
        "folder": data["folder"], "changed": data["changed"],
        "entries": _encode(saved)}) + "\n"
    _put(working, COPY, ("file", text.encode("utf-8")))


def changed_message(top: str, aside: Path) -> str:
    return (f"The notebook changed after its copy was saved, while an "
            f"order's sub-agent ran or after that session ended: {top}. "
            f"It is as it was before the order again: each entry the "
            f"sub-agent wrote, changed or made a link is kept in {aside}, "
            f"and each it deleted is back. Tell the Operator: they look "
            f"there, keep any note worth keeping, and delete that folder "
            f"(ADR 0017).")


def _wrote_in(aside: Path) -> str:
    return (f"The sub-agent wrote in the folder it was given to read the "
            f"notebook from. It is kept whole in {aside}; no session loads "
            f"it. Tell the Operator: they look there, and delete it.")


def _still_at_work(left: list[dict[str, Any]]) -> str:
    """What a session is told while the orders of *left* go on in others:
    a note it writes now cannot be told from one a sub-agent wrote."""
    many = len(left) > 1
    named = issues([h["issue"] for h in left])
    return (f"The order{'s' * many} in issue{'s' * many} {named} "
            f"{'are' if many else 'is'} still in progress here, in another "
            f"session. Write no note in the notebook until "
            f"{'they have' if many else 'it has'} ended: the end of an order "
            f"puts the notebook back, and a note written now is kept aside "
            f"with what a sub-agent wrote. `tigerharness helper notebook "
            f"after` says whether one is left. Go on with the loop "
            f"meanwhile.")


def _open_folder(at: int, name: str) -> int:
    """A descriptor of the folder *name* in *at*, made when missing,
    never through a link (OSError for a link or a file there)."""
    try:
        os.mkdir(name, 0o700, dir_fd=at)
    except FileExistsError:
        pass
    return os.open(name, _DIR, dir_fd=at)


def _drop(at: int, name: str) -> None:
    """Remove *name* from the folder *at*, whatever it is, never through a
    link."""
    try:
        mode = os.stat(name, dir_fd=at, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        shutil.rmtree(name, dir_fd=at)
    else:
        os.unlink(name, dir_fd=at)


def _end_reading(wfd: int, issue: int, saved: dict[str, Entry]) -> bool:
    """Remove the folder the sub-agent of *issue* read. One it wrote in is
    kept whole beside its other changes instead: True."""
    name = _reading_name(issue)
    try:
        fd = os.open(name, _DIR, dir_fd=wfd)
    except FileNotFoundError:
        return False
    except OSError:  # a link or a file in its place
        same = False
    else:
        try:
            same = _entries_at(fd) == saved
        except (OSError, _TooBig):  # one nobody may read, say
            same = False
        finally:
            os.close(fd)
    if same:
        _drop(wfd, name)
        return False
    aside = _open_folder(wfd, _changed_name(issue))
    try:
        dest, n = "read", 1
        while _exists(aside, dest):
            dest, n = f"read.{n}", n + 1
        os.rename(name, dest, src_dir_fd=wfd, dst_dir_fd=aside)
    finally:
        os.close(aside)
    return True


def _finish(working: Path, wfd: int, top: Path, data: dict[str, Any],
            gone: list[dict[str, Any]], quiet: bool = False
            ) -> tuple[str, bool]:
    """Put the copy *data* back into the notebook *top*, for the orders of
    its holders *gone*, which end; the copy goes with the last holder, and
    stays as it is for the others:
    (the result in a sentence, whether the notebook had changed). Stopped
    anywhere, it runs again and puts back the same; what is kept aside
    already is not said twice. With *quiet* nobody reads the result: a
    change found stays noted in the copy, for the next to tell."""
    saved = data["entries"]
    # With several at work, whose sub-agent wrote is not known.
    issue = (gone or data["holders"])[0]["issue"]
    if not data["changed"]:
        try:
            same = entries(top) == saved
        except (OSError, _TooBig):  # a link or a file where the folder
            same = False            # should be, or more than was saved
        if not same:
            data["changed"] = True
            _write_copy(wfd, data, saved)  # noted before anything is back
    if data["changed"]:
        aside = _open_folder(wfd, _changed_name(issue))
        try:
            put_back(top, saved, aside)
        finally:
            os.close(aside)
    where = ([changed_message(str(top), changed_folder(working, issue))]
             if data["changed"] else [])
    for h in gone:
        if _end_reading(wfd, h["issue"], saved):
            where.append(_wrote_in(changed_folder(working, h["issue"])))
    data["holders"] = [h for h in data["holders"] if h not in gone]
    if data["holders"]:
        data["changed"] = quiet and data["changed"]
        _write_copy(wfd, data, saved)
    else:
        os.unlink(COPY, dir_fd=wfd)
    log.info("helper notebook: the copy is put back at the end of %s (%s), "
             "%d order(s) go on", [h["issue"] for h in gone],
             "changed" if where else "unchanged", len(data["holders"]))
    if where:
        return " ".join(where), True
    return (f"The notebook is as it was before the order of issue "
            f"#{issue}."), False


def holder(data: dict[str, Any], mine: tuple[int, str],
           alive: Callable[[int], bool] = pid_alive,
           now: Callable[[], float] = time.time) -> str:
    """``alive`` while the session that saved the copy still runs, or
    ``ended``, judged as :func:`.helper.lease_state` judges a lease: by
    its process where the command that saved it could see that process
    and this one sees its own session too; else by its age, alive for
    :data:`.helper.LEASE_S` (Claude Code's sandbox runs each command in a
    process space of its own on Linux). The session running this command
    counts as ended, its sub-agent having returned: the same process, or
    the same session id started again (``--continue``) while its old
    process is not known to run, as :func:`.helper.lease_state` matches
    a lease's session."""
    if mine[0] > 0 and data["session"] == mine[1] and (
            data["pid"] == mine[0]
            or not (data["seen"] and alive(data["pid"]))):
        return "ended"
    if data["seen"] and alive(mine[0]):
        return "alive" if alive(data["pid"]) else "ended"
    return "alive" if data["at"] > now() - LEASE_S else "ended"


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


def _ended(working: Path, holders: list[dict[str, Any]],
           mine: tuple[int, str]) -> list[dict[str, Any]]:
    """Those of *holders* whose turn is over (:func:`holder`). One whose
    session was not seen is judged by its age, and an order may take longer
    than that: as its lease, which each ``check`` renews, counts too, and
    its order's watcher while it runs (:func:`.helper.watched`)."""
    def checked(h: dict[str, Any]) -> int:
        try:
            lease = read_note(lease_path(working, h["issue"]))
            if lease["session"] != h["session"]:
                return 0
            at = lease.get("at")
        except (OSError, ValueError, RecursionError, KeyError, TypeError):
            return 0
        if watched(working, h["issue"]):
            return int(time.time())
        return at if type(at) is int else 0
    return [h for h in holders if holder(
        {**h, "at": max(h["at"], checked(h))}, mine) == "ended"]


def _sweep(working: Path, wfd: int, top: Path, mine: tuple[int, str]
           ) -> tuple[str, bool, str, dict[str, Any] | None]:
    """End the turn at the copy of each order whose session is gone, or is
    this one. Returns (what to
    tell, whether a change was found, why the copy cannot be used or "",
    the copy that stays for other sessions' orders or None)."""
    try:
        data = _read_copy(wfd, str(top))
    except ValueError as exc:
        return "", False, _unread(str(exc)), None
    if data is None:
        return "", False, "", None
    gone = _ended(working, data["holders"], mine)
    said, changed = _finish(working, wfd, top, data, gone) if gone \
        else ("", False)
    return said, changed, "", data if data["holders"] else None


def root_problem(folder: str) -> str:
    """Why ``before`` cannot save a copy of the notebook *folder*, in a
    sentence; "" when it can. One that is not there yet holds no notes."""
    top = Path(folder)
    if top.is_symlink():
        return (f"the notebook {top} is a link: the Operator makes it a "
                f"folder again, by hand")
    if os.path.lexists(top) and not top.is_dir():
        return (f"the notebook {top} is not a folder: move it aside, and "
                f"run `tigerharness helper setup` again")
    return ""


def _top(folder: str) -> Path:
    """The trust file's notebook, which must be a full path: "" (no
    notebook) or a relative one would put back the current folder."""
    if not (folder and Path(folder).is_absolute()):
        raise Refusal("the trust file names no notebook: run `tigerharness "
                      "helper setup` again. Nothing was done.")
    return Path(folder)


def _lock(fd: int) -> None:
    """Take the take lock on *fd*, waiting at most :data:`LOCK_S`
    (:class:`_Locked`)."""
    end = time.monotonic() + LOCK_S
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= end:
                raise _Locked from None
            time.sleep(0.2)


class _Held:
    """The take lock, held, and a descriptor of ``working/``, never
    through a link; what goes wrong inside is a :class:`Refusal` that
    names no entry of the notebook (a sub-agent names those)."""

    def __init__(self, working: Path, lock: Path, top: Path) -> None:
        self.working, self.lock, self.top = working, lock, top

    def __enter__(self) -> int:
        try:
            self.working.mkdir(parents=True, exist_ok=True)
            # Never through a link, nor a pipe (which would hang it).
            self.held = os.open(self.lock, _LOCK, 0o600)
        except OSError as exc:
            raise self.refusal(exc) from None
        try:
            if not stat.S_ISREG(os.fstat(self.held).st_mode):
                raise OSError(errno.EINVAL, "the take lock is no plain file")
            _lock(self.held)
            self.fd = os.open(self.working, _DIR)
        except _Locked:
            os.close(self.held)
            raise Refusal(
                f"another process has held the take lock {self.lock} for "
                f"{LOCK_S:.0f} seconds. Nothing was done: the Operator finds "
                f"it (`fuser -v {self.lock}` on Linux, `lsof {self.lock}` on "
                f"a Mac) and runs this again once it has ended") from None
        except OSError as exc:
            os.close(self.held)
            raise self.refusal(exc) from None
        return self.fd

    def __exit__(self, kind: Any, exc: Any, tb: Any) -> None:
        os.close(self.fd)
        os.close(self.held)
        if isinstance(exc, _TooBig):
            raise _too_big(self.top) from None
        if isinstance(exc, OSError):
            raise self.refusal(exc) from None

    def refusal(self, exc: OSError) -> Refusal:
        why = type(exc).__name__ + (f": {exc.strerror}" if exc.strerror
                                    else "")
        return Refusal(f"the notebook's check could not finish ({why}). "
                       f"Nothing more was done: the Operator looks at the "
                       f"notebook {self.top} and at {self.working}")


def before(working: Path, lock: Path, folder: str, issue: int,
           mine: tuple[int, str], out: Any) -> int:
    """Save a copy of the notebook *folder*, the trust file's, for the
    order in *issue*, held by *mine* (its process and session id), and make
    the folder its sub-agent reads (:func:`reading_folder`). First
    it puts back a copy no other live session holds. While an order of
    another session is in progress, the copy saved before that one is this
    one's too: the notebook as no sub-agent has written in it. It refuses a
    copy that cannot be read, or that another session holds for *issue*."""
    pid, session = mine
    if pid <= 0 or not session:
        missing = f"process ({PID_ENV})" if pid <= 0 else \
            f"session id ({SESSION_ENV})"
        raise Refusal(f"{TITLE} gave no {missing}: a copy that names no "
                      f"holder could not be told from one another session "
                      f"holds. Nothing was saved.")
    if not set(session) <= SESSION_CHARS or len(session) > 64:
        raise Refusal(f"{TITLE} gave a session id of an unknown shape: "
                      "its copy could not be read back. Nothing was saved.")
    if not 0 < issue <= MAX_ISSUE:
        raise Refusal(f"#{issue} is no issue. Nothing was saved.")
    top = _top(folder)
    with _Held(working, lock, top) as wfd:
        told, _, stays, data = _sweep(working, wfd, top, mine)
        if told:
            print(told, file=out)
        if stays:
            raise Refusal(stays + ". Nothing was saved.")
        for h in data["holders"] if data else []:
            if h["issue"] == issue:
                raise Refusal(_held(h) + ". Nothing was saved.")
        problem = root_problem(folder)
        if problem:
            raise Refusal(problem + ". Nothing was saved.")
        with os.scandir(wfd) as listing:  # a killed before's: the lock
            left = [i.name for i in listing  # is held to write the copy
                    if i.name.startswith(".tigerharness-")]
        for name in left:
            try:
                os.unlink(name, dir_fd=wfd)
            except OSError:
                pass  # not a file: `_put` says so, if it is its own
        if data:
            told, changed = _finish(working, wfd, top, data, [])
            if changed:
                print(told, file=out)
        else:
            data = {"folder": folder, "changed": False, "holders": [],
                    "entries": _plain(top)}
        data["holders"].append({
            "issue": issue, "session": session, "pid": pid,
            "seen": pid_alive(pid), "at": int(time.time())})
        _drop(wfd, _reading_name(issue))
        reading = _open_folder(wfd, _reading_name(issue))
        try:
            for rel in sorted(data["entries"], key=_depth):
                _put_at(reading, rel, data["entries"][rel])
        finally:
            os.close(reading)
        _write_copy(wfd, data, data["entries"])
    print(f"Saved a copy of the notebook for issue #{issue}. The notebook's "
          f"folder for this order, which its sub-agent reads: "
          f"{reading_folder(working, issue)}. As soon as "
          f"the sub-agent returns: `tigerharness helper notebook after "
          f"{issue}`.", file=out)
    return 0


def _plain(top: Path) -> dict[str, Entry]:
    """The entries of the notebook *top*, which must be files and folders
    only."""
    saved = entries(top)
    if any(kind in ("link", "other") for kind, _ in saved.values()):
        # Claude Code reads the notes outside the sandbox: a link
        # could bring it what the sandbox keeps from a session.
        raise Refusal(f"the notebook {top} holds a link, a file with a "
                      f"second name (a hard link), or an entry that is "
                      f"neither a file nor a folder (a pipe, say): the "
                      f"Operator moves it out. Nothing was saved.")
    return saved


def _put_at(top: int, rel: str, entry: Entry) -> None:
    """:func:`_put` *entry* at *rel* under the folder *top*."""
    got = _parent(top, rel)
    if got is None:
        raise OSError(errno.ESTALE, "a folder changed while it was written")
    at, name = got
    try:
        _put(at, name, entry)
    finally:
        if at != top:
            os.close(at)


def after(working: Path, lock: Path, folder: str, issue: int | None,
          mine: tuple[int, str], out: Any, *, holder_gone: str = "",
          set_aside: bool = False) -> int:
    """Put the notebook *folder*, the trust file's, back as its copy
    holds it: 0 unchanged (or no copy, given no *issue*), :data:`CHANGED`
    when it had changed, each change kept aside. The copy stays for the
    orders other sessions still work on, which is said. It refuses
    (:class:`Refusal`) with no copy for *issue*, or one
    another live session holds for it, but the session *holder_gone*,
    which only the Operator names. *set_aside* moves a copy that cannot
    be read aside, whole."""
    top = _top(folder)
    with _Held(working, lock, top) as wfd:
        try:
            data = _read_copy(wfd, folder)
        except ValueError as exc:
            if not set_aside:
                raise Refusal(_unread(str(exc)) + ".") from None
            unread = _open_folder(wfd, UNREAD)
            try:
                n, dest = 0, COPY
                while _exists(unread, dest):
                    n += 1
                    dest = f"{COPY}.{n}"
                os.replace(COPY, dest, src_dir_fd=wfd, dst_dir_fd=unread)
            finally:
                os.close(unread)
            print(f"The copy that could not be read is set aside whole: "
                  f"{working / UNREAD / dest}. Compare it with the notebook "
                  f"by hand.", file=out)
            return 0
        if set_aside:
            raise Refusal("the saved copy can be read: put it back with "
                          "`tigerharness helper notebook after`."
                          if data else "no copy of the notebook is saved: "
                          "there is nothing to set aside.")
        if data is None:
            if issue is None:
                print("No copy of the notebook is saved.", file=out)
                return 0
            raise Refusal(f"no copy of the notebook is saved for issue "
                          f"#{issue}: nothing is put back.")
        holders = data["holders"]
        wanted = [h for h in holders if issue in (None, h["issue"])]
        if not wanted:
            raise Refusal(f"the saved copy is for issue "
                          f"{issues([h['issue'] for h in holders])}, "
                          f"not #{issue}: nothing is put back.")
        gone = _ended(working, wanted, mine)
        if holder_gone:
            gone = [h for h in wanted if h["session"] == holder_gone]
            if not gone:
                raise Refusal("the saved copy is held by " + " and ".join(
                    f"session {h['session']} (process {h['pid']})"
                    for h in wanted) + f", not {holder_gone}: nothing is put "
                    f"back.")
        elif issue is not None and not gone:
            raise Refusal(_held(wanted[0]) + ".")
        said, changed = (_finish(working, wfd, top, data, gone) if gone
                         else ("", False))
        left = data["holders"]
    print(*([said] if said else []),
          *([_still_at_work(left)] if left else []), sep="\n", file=out)
    return CHANGED if changed else 0


def at_work(working: Path, folder: str, mine: tuple[int, str]) -> set[int]:
    """The issues in which another live session's sub-agent works, as the
    saved copy says; none for a copy that cannot be read (``wait`` refuses
    for that itself). The caller holds the take lock."""
    try:
        wfd = os.open(working, _DIR)
    except OSError:
        return set()
    try:
        data = _read_copy(wfd, folder)
    except ValueError:
        return set()
    finally:
        os.close(wfd)
    holders = data["holders"] if data else []
    gone = _ended(working, holders, mine)
    return {h["issue"] for h in holders if h not in gone}


def put_back_now(working: Path, lock: Path, folder: str) -> None:
    """Before a session starts and loads the notebook *folder*: put it back
    as its copy holds it, with every order that holds the copy going on. A
    change found is told by the next ``after`` or ``wait``."""
    if not os.path.lexists(working / COPY):
        return
    top = _top(folder)
    with _Held(working, lock, top) as wfd:
        try:
            data = _read_copy(wfd, folder)
        except ValueError as exc:
            raise Refusal(_unread(str(exc))) from None
        if data:
            _finish(working, wfd, top, data, [], quiet=True)


def sweep(working: Path, lock: Path, folder: str, mine: tuple[int, str],
          alone: bool = False) -> tuple[str, str]:
    """``wait``'s check: put back a copy that no other live session
    holds, as ``after`` would. Returns (what changed, to tell the
    Operator; why no order can be taken), each "" when there is nothing to
    say. ``before`` would refuse any order taken while the copy cannot be
    read. A copy other sessions' orders hold keeps no wait from looking for
    work, but where the helper works one order at a time (*alone*): this
    wait would be in the way of that session's next."""
    if not working.is_dir():
        return "", ""
    top = _top(folder)
    with _Held(working, lock, top) as wfd:
        told, changed, stays, left = _sweep(working, wfd, top, mine)
    if alone and left:
        stays = _held(left["holders"][0])
    return (told if changed else ""), stays
