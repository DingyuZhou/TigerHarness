"""``tigerharness units``: every systemd user unit of a team in one view,
and ``dismiss`` taking them all along. Nothing here reaches systemd: the
units are files in a temp folder and ``systemctl`` and ``journalctl`` are
stand-ins.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tigerharness import cli, dismiss, drive_timer, units
from tigerharness import remote_control as rc

#: The real one; ``conftest`` hides it.
OWN_CGROUP = units._own_cgroup


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def team(home: Path) -> Path:
    team = home / "teams" / "Shohoku"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(
        'personas:\n  - name: Ayako\n    description: "x"\n')
    return team


@pytest.fixture
def unit_dir() -> Path:
    """The sandboxed ``~/.config/systemd/user``."""
    return rc.default_unit_dir()


def _unit(unit_dir: Path, name: str, *lines: str) -> Path:
    path = unit_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def _found(team: Path, unit_dir: Path) -> dict[str, bool]:
    return {u.path.name: u.here
            for u in units.find(team, units.files_in(unit_dir)).units}


class Systemd:
    """A stand-in ``systemctl``: *state* is what ``show`` says per unit,
    *loaded* the files of the loaded units (or file, folder and what each
    ``ExecStart=`` of it became)."""

    def __init__(self, state: dict[str, dict] | None = None, *,
                 loaded: tuple = (), instances: str = "",
                 timers: str = "", fail: tuple[str, ...] = ()) -> None:
        self.state, self.loaded = state or {}, loaded
        self.texts = {"list-units": instances, "list-timers": timers}
        self.fail, self.calls = fail, []

    def __call__(self, args: list[str]):
        self.calls.append(args)
        if args[:3] == ["show", "--all", "*"]:
            out = "\n\n".join("\n".join(
                [f"WorkingDirectory={cwd}", *(f"ExecStart={r}" for r in runs),
                 f"FragmentPath={p}"]) for p, cwd, *runs in (
                    ("", ""), *((x if isinstance(x, tuple) else (x, ""))
                                for x in self.loaded)))
        elif args[0] == "show":
            names = [a for a in args[1:] if not a.startswith("--")]
            out = "\n\n".join("\n".join(
                f"{k}={v}" for k, v in {"Id": n, **self.state.get(
                    n, {"LoadState": "not-found"})}.items()) for n in names)
        else:
            out = self.texts[args[0]]
        rc_ = 1 if args[0] in self.fail else 0
        return subprocess.CompletedProcess(args, rc_, out, "no bus\n")


def _journal(*entries: object):
    """A stand-in ``journalctl`` that answers *entries*, one per line."""
    def run(args: list[str]):
        return subprocess.CompletedProcess(args, 0, "\n".join(
            e if isinstance(e, str) else json.dumps(e) for e in entries), "")
    return run


#: How systemd tells of a service that ran and is well.
RAN = {"LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead",
       "Result": "success", "ExecMainStatus": "0",
       "InactiveEnterTimestamp": "Thu 2026-12-10 20:30:55 PST"}
ON = {"LoadState": "loaded", "ActiveState": "active"}


# ---------------------------------------------------------------- whose it is


def test_a_unit_works_where_its_file_says(team: Path, unit_dir: Path,
                                          home: Path, monkeypatch) -> None:
    here = {
        "wd": ["WorkingDirectory={team}", "ExecStart=/bin/x"],
        "wd-sub": ["WorkingDirectory={team}/scripts", "ExecStart=/bin/x"],
        "wd-home": ["WorkingDirectory=%h/teams/Shohoku", "ExecStart=/bin/x"],
        "wd-for-others": ["WorkingDirectory={team}",
                          "ExecStart=/bin/x {home}/other/y"],
        # Elsewhere, what it runs must be the team's.
        "exec": ["ExecStart={team}/run.sh"],
        "exec-home": ["ExecStart=%h/teams/Shohoku/run.sh 100%%"],
        "exec-prefix": ["ExecStart=-:{team}/run.sh"],
        "exec-space": ["ExecStart='{team}/a file' x"],
        "exec-link": ["ExecStart={team}/.venv/python -m x"],
        "exec-for-others": ["ExecStart={team}/run.sh {home}/other"],
        "script": ["ExecStart=/usr/bin/python3.13 -u {team}/scripts/x.py -c"],
        "script-sh": ["ExecStart=/bin/bash -eu {team}/x.sh {home}/other"],
        "script-path": ["ExecStart=sh %h/teams/Shohoku/x.sh"],
        "pre-too": ["ExecStartPre=-/bin/sh {team}/a", "ExecStart={team}/x"],
        "holder-wd": ["WorkingDirectory={home}/teams",
                      "ExecStart=/bin/sh {team}/run.sh"],
        "tilde-wd": ["WorkingDirectory=~", "ExecStart={team}/run.sh"],
        "maybe-wd": ["WorkingDirectory=-{team}", "ExecStart={team}/run.sh"],
        "maybe-wd-far": ["WorkingDirectory=-/mnt", "ExecStart={team}/x"],
        "long": ["ExecStart={team}/x \\", "# between", "  --dir /a \\",
                 "  --more", "Nice=10"],
    }
    # dismiss deletes what works here, so whatever may be another folder's,
    # the Operator's own above all, is not that.
    named = {
        "other-wd": ["WorkingDirectory={home}/other",
                     "ExecStart={team}/run.sh"],
        # It runs on elsewhere when its folder is gone.
        "maybe-wd-x": ["WorkingDirectory=-{team}", "ExecStart=/bin/x"],
        "maybe-wd-c": ["WorkingDirectory=-{team}",
                       "ExecStart=/bin/sh -c '%h/bin/backup.sh'"],
        "maybe-wd-o": ["WorkingDirectory=-{team}/x",
                       "ExecStart=/bin/bash -o pipefail -c %h/b.sh"],
        "maybe-wd-m": ["WorkingDirectory=-{team}",
                       "ExecStart=/bin/python3 -m http.server"],
        # A script that is looked for in more than one place.
        "script-rel": ["WorkingDirectory={home}/teams",
                       "ExecStart=/bin/sh Shohoku/run.sh"],
        "script-home": ["ExecStart=/bin/sh teams/Shohoku/x.sh"],
        "odd-wd": ["WorkingDirectory=%t/x", "ExecStart={team}/run.sh"],
        "link-wd": ["WorkingDirectory={team}/elsewhere", "ExecStart=/bin/x"],
        "word": ["ExecStart=/bin/x {team}/run.sh"],
        "word-open-quote": ["ExecStart={team}/x 'run {team}/x"],
        "word-opt": ["ExecStart=/bin/x --config={team}/a.yaml"],
        "word-env": ["ExecStart=/usr/bin/env HERE={team} x"],
        "word-rel": ["ExecStart=/bin/x --config=teams/Shohoku/a.yaml"],
        "word-link": ["WorkingDirectory=/mnt", "ExecStart=-{home}/link/x"],
        "both": ["ExecStart=/bin/rsync {team}/ {home}/teams/Sai/"],
        "theirs": ["ExecStart={home}/other/run --out {team}/data"],
        "theirs-far": ["ExecStart=/mnt/other/run.sh --also {team}/x"],
        "theirs-name": ["WorkingDirectory={home}/teams",
                        "ExecStart=Shohoku x"],
        "theirs-script": ["ExecStart=/bin/python3 {home}/other/x.py {team}"],
        "theirs-module": ["ExecStart=/bin/python3 -m x {team}/y"],
        "theirs-pre": ["ExecStartPre=/bin/x {home}/other",
                       "ExecStart={team}/x"],
        "theirs-too": ["ExecStart={team}/x ; {home}/other/x"],
        "theirs-first": ["ExecStart={home}/other/x", "ExecStart={team}/x"],
        "theirs-stop": ["ExecStart={team}/x", "ExecStop={home}/other/x"],
        "theirs-as": ["ExecStart=@/bin/sh {team}/x -c {home}/other/x"],
        "theirs-shell": ["ExecStart=|{team}/x; {home}/other/x"],
        # A shell's script may do anything, whatever it starts with.
        "sh-c": ["ExecStart=/bin/sh -c {team}/x"],
        "sh-lc": ["ExecStart=/bin/bash -lc '{team}/a && {home}/other/b'"],
        "sh-py": ["ExecStart=/bin/python3 -c {team}/x"],
        "sh-first": ["ExecStart=/bin/sh -c '{team}/a.sh && {home}/o/b.sh'"],
        "sh-system": ["ExecStart=/bin/sh -c '/usr/bin/tar czf - "
                      "{home}/Documents > {team}/bk/d.tgz'"],
        "sh-cd": ["ExecStart=/bin/sh -c 'cd {team};run >/dev/null'"],
        "sh-cd-rel": ["ExecStart=/bin/sh -c 'cd teams/Shohoku && ./x'"],
        "sh-cd-root": ["ExecStart=/bin/sh -c 'cd ~/teams && ./Shohoku/x'"],
        "sh-cd-name": ["ExecStart=/bin/sh -c 'cd {home}/teams; x Shohoku'"],
        "sh-quote": ["ExecStart=/bin/sh -c 'cd \"$HOME\"/teams/Shohoku; x'"],
        "sh-escape": ["ExecStart=/bin/sh -c \"cd \\\"%h\\\"/teams/Shohoku\""],
        "sh-newline": [r"ExecStart=/bin/sh -c 'set -e\n{team}/x'"],
        "sh-newline-2": [r"ExecStart=/bin/sh -c 'cd {team}\n./x'"],
        "sh-tilde": ["ExecStart=/bin/sh -c '~/other/x ~/teams/Shohoku'"],
        "sh-var": ["ExecStart=/bin/sh -c '$$HOME/teams/Shohoku/y'"],
        "sh-none": ["ExecStart=/bin/sh", "Environment=X={team}"],
        "home-backup": ["ExecStart=/bin/rsync -a --exclude={team}/journal "
                        "{home} /mnt/nas/"],
        "home-backup-2": ["ExecStart=/bin/restic backup %h --exclude "
                          "%h/teams/Shohoku/.venv"],
        "home-backup-3": ["WorkingDirectory=%h", "ExecStart=/usr/bin/tar "
                          "--exclude=%h/teams/Shohoku -czf backup.tgz ."],
        "home-backup-4": ["ExecStart=/usr/local/bin/backup-home "
                          "--exclude={team}"],
        "teams-backup": ["ExecStart=/bin/sh -c 'cd {home}/teams; x {team}'"],
        "colon": ["ExecStart=/bin/x -v /a:{team}:/b"],
        "pre-only": ["ExecStartPre=-{team}/x", "ExecStart=/mnt/y"],
        "env-only": ["Environment=\"X=a:$HOME/teams/Shohoku/b\"",
                     "ExecStart=/bin/x"],
        "env-link": ["EnvironmentFile=%h/link/.env", "ExecStart=/bin/x"],
        "env-file": ["EnvironmentFile=-{team}/.env", "ExecStart=/bin/x"],
    }
    neither = {
        "sibling": ["WorkingDirectory={team}x", "ExecStart=/bin/x {team}-old",
                    "Environment=X={team}.bak Y=/backup{team}"],
        "elsewhere": ["WorkingDirectory={home}/other", "ExecStart=/bin/x"],
        "odd": ["WorkingDirectory=%t", "ExecStart=/bin/x teams/Shohoku/x"],
        "moved": ["WorkingDirectory={team}", "WorkingDirectory=/elsewhere"],
        "commented": ["#WorkingDirectory={team}", "ExecStart=/bin/x"],
        "parent": ["ExecStart=/bin/sh -c 'cd {home}/teams && ./Sai/x'",
                   "SyslogIdentifier=Shohoku"],
        "told": ["Description=not in {team}", "ExecStart=/bin/x"],
        "reset": ["ExecStart={team}/old", "ExecStart=", "ExecStart=/bin/x"],
        "not-long": ["Description=x \\\\", "ExecStart=/bin/x"],
    }
    (team / ".venv").mkdir()
    (team / ".venv" / "python").symlink_to("/usr/bin/python3")
    (home / "other").mkdir()
    (team / "elsewhere").symlink_to(home / "other")
    (home / "link").symlink_to(team)
    # A unit that spells its folder in a way not read here must not be
    # taken for one in the folder this command runs in.
    monkeypatch.chdir(team)
    for name, lines in {**here, **named, **neither}.items():
        _unit(unit_dir, f"{name}.service", "[Service]",
              *(ln.format(team=team, home=home) for ln in lines))
    kept = _unit(team, "units/linked.service", "[Service]", "ExecStart=/x")
    (unit_dir / "linked.service").symlink_to(kept)
    assert _found(team, unit_dir) == {
        **{f"{n}.service": True for n in here}, "linked.service": True,
        **{f"{n}.service": False for n in named}}


def test_a_team_outside_the_home_folder(tmp_path: Path, home: Path,
                                        unit_dir: Path) -> None:
    team = tmp_path / "srv" / "Crew"
    team.mkdir(parents=True)
    _unit(unit_dir, "a.service", f"ExecStart={team}/x")
    _unit(unit_dir, "b.service", "WorkingDirectory=/x", "WorkingDirectory=",
          f"ExecStart={team}/x")
    _unit(unit_dir, "c.service", f"ExecStart=/bin/x {team}")
    assert _found(team, unit_dir) == {
        "a.service": True, "b.service": True, "c.service": False}


def test_a_long_command_is_read_fast(team: Path, unit_dir: Path) -> None:
    folder = units._Folder(team)
    seen: list[Path] = []
    folder.holds = lambda path: seen.append(path)  # type: ignore[assignment]
    assert not folder.named_by("cd ~/teams && echo x; " * 60, Path("/"))
    assert len(seen) < 20


def test_a_word_is_not_the_folder(home: Path, unit_dir: Path) -> None:
    team = home / "Crew"
    team.mkdir()
    _unit(unit_dir, "a.service", "SyslogIdentifier=Crew", "ExecStart=/bin/x")
    _unit(unit_dir, "a.timer", "Unit=a.service", "[X-Crew]", "X-By=Crew")
    _unit(unit_dir, "b.service", "ExecStart=/bin/x Crew")
    assert _found(team, unit_dir) == {"b.service": False}


def test_a_team_reached_through_a_link(team: Path, unit_dir: Path,
                                       tmp_path: Path) -> None:
    link = tmp_path / "link to it"
    link.symlink_to(team)
    _unit(unit_dir, "a.service", f"ExecStart='{link}/x y'")
    _unit(unit_dir, "b.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "c.service", f"Environment=X='{link}'")
    _unit(unit_dir, "d.service", f"ExecStart=/bin/x '{link}/x'")
    for name in (team, link):
        assert _found(name, unit_dir) == {
            "a.service": True, "b.service": True,
            **({"c.service": False, "d.service": False}
               if name == link else {})}


def test_systemds_word_for_what_a_file_does_not_spell_out(
        team: Path, unit_dir: Path, home: Path, monkeypatch) -> None:
    monkeypatch.chdir(team)  # "~" and "" are not a folder in here
    (home / "link").symlink_to(team)
    jobs = {n: _unit(unit_dir, f"{n}@.service", "WorkingDirectory=%h/%i")
            for n in ("job", "linked", "run", "env", "other")}
    systemd = units.Systemd(Systemd(loaded=(
        (jobs["job"], "/x"), (jobs["job"], f"!{team}"),
        (jobs["linked"], f"{home}/link"),
        (jobs["run"], "", f"{{ path={team}/a ; argv[]={team}/a ; }}",
         "{ path=/bin/x ; argv[]=/bin/x a\nb ; }"),
        (jobs["env"], f"/x\nEnvironmentFiles={team}/.env"),
        (jobs["other"], "/x", "{ path=/bin/x ; }"), (jobs["other"], "~"))))
    found = units.look(team, unit_dir, systemd)
    assert {u.path.name: u.here for u in found.units} == {
        "job@.service": False, "linked@.service": False,
        "run@.service": False, "env@.service": False}
    [asked] = [c for c in systemd.runner.calls if c[0] == "show"]
    assert "--property=EnvironmentFiles" in asked
    # What a drop-in adds to a unit kept elsewhere.
    ssh = _unit(unit_dir.parent / "etc", "ssh.service", "ExecStart=/x")
    found = units.look(team, unit_dir, units.Systemd(Systemd(loaded=(
        (ssh, f"/x\nExecStartPost={{ path={team}/hook ; }}"),))))
    assert [(u.path, u.here) for u in found.units] == [(ssh, False)]


def test_what_watches_the_folder_names_it(team: Path, unit_dir: Path) -> None:
    for name in ("ping", "job@", "own@1", "other"):
        _unit(unit_dir, f"{name}.service", "ExecStart=/bin/x")
    _unit(unit_dir, "ping.path", f"PathModified={team}/journal")
    _unit(unit_dir, "job.socket", f"ListenStream={team}/x.sock",
          "Service=job@1.service")
    _unit(unit_dir, "own.path", f"PathExists={team}/x", "Unit=own@1.service")
    _unit(unit_dir, "other.timer", f"Description=not of {team}")
    _unit(unit_dir, "gone.path", f"PathModified={team}/journal")
    _unit(unit_dir, "kept.service", "ExecStart=/bin/x")
    (unit_dir / "kept.timer").symlink_to(
        _unit(team, "units/kept.timer", "OnCalendar=daily"))
    assert _found(team, unit_dir) == {
        "ping.service": False, "ping.path": False,
        "job@.service": False, "job.socket": False,
        "own@1.service": False, "own.path": False,
        "kept.service": False, "kept.timer": False}


def test_a_backslash_goes_on_only_at_the_end(unit_dir: Path) -> None:
    path = _unit(unit_dir, "x.service", "A=1 \\", "", "B=2\\\\", "C=3\\")
    assert dismiss._unit_lines_with_dropins(path) == [
        "A=1", "B=2\\\\", "C=3"]


def test_what_starts_a_unit_goes_with_it(team: Path, unit_dir: Path) -> None:
    for name, wd in (("a", team), ("b", team), ("t@", team), ("other", "/x")):
        _unit(unit_dir, f"{name}.service", f"WorkingDirectory={wd}")
    _unit(unit_dir, "a.timer", "[Timer]", "OnCalendar=daily")
    _unit(unit_dir, "renamed.timer", "Unit=b.service")
    _unit(unit_dir, "listen.socket", "Service=b.service")
    _unit(unit_dir, "t.socket", "Accept=yes")
    _unit(unit_dir, "a.socket", "Accept=no")
    _unit(unit_dir, "one.path", "Unit=t@one.service")
    _unit(unit_dir, "other.timer", "[Timer]")
    _unit(unit_dir, "nothing.timer", "[Timer]")
    _unit(unit_dir, "a.target", "[Unit]")
    found = units.find(team, units.files_in(unit_dir))
    assert {u.path.name: u.service for u in found.units} == {
        "a.service": "a.service", "b.service": "b.service",
        "t@.service": "t@.service", "a.timer": "a.service",
        "renamed.timer": "b.service", "listen.socket": "b.service",
        "one.path": "t@.service", "t.socket": "t@.service",
        "a.socket": "a.service"}


def test_an_unreadable_unit_is_named_not_dropped(team: Path,
                                                 unit_dir: Path) -> None:
    (unit_dir / "folder.service").mkdir()
    (unit_dir / "folder.timer").mkdir()
    (unit_dir / "bytes.service").write_bytes(b"\xff\xfe")
    for kind in ("service", "timer"):
        _unit(unit_dir, f"nul.{kind}", "X=/a\0b")
    found = units.find(team, units.files_in(unit_dir))
    assert not found.units
    assert {p.name for p in found.unreadable} == {
        "folder.service", "folder.timer", "bytes.service", "nul.service",
        "nul.timer"}


def test_a_folder_that_cannot_be_listed_is_not_an_empty_one(
        tmp_path: Path) -> None:
    assert units.files_in(tmp_path / "none") == []
    (tmp_path / "file").write_text("")
    with pytest.raises(OSError):
        units.files_in(tmp_path / "file")


def test_odd_files_stop_nothing(team: Path, unit_dir: Path,
                                tmp_path: Path) -> None:
    for kind in ("service", "timer"):
        (unit_dir / f"loop.{kind}").symlink_to(unit_dir / f"loop.{kind}")
        (unit_dir / f"tigermemory-doctor.{kind}").write_bytes(b"\xff\xfe")
    for name in ("slack-bridge-x", "claude-rc-x", "claude-drive-x"):
        (unit_dir / f"{name}.service").write_bytes(b"\xff\xfe")
    (tmp_path / "odd.env").write_bytes(b"\xff\xfe")
    _unit(unit_dir, "slack-bridge-y.service",
          f"EnvironmentFile={tmp_path}/odd.env")
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    _unit(unit_dir, "a.service", f"WorkingDirectory={loop}/x")
    _unit(unit_dir, "b.service", f"WorkingDirectory={team}")
    assert [r["name"] for r in units.survey(
        team, runner=Systemd()).rows] == ["b"]
    assert "a.service" not in [p.name for p in units.find(
        team, units.files_in(unit_dir)).unreadable]
    assert _plan(team).service_actions


# ------------------------------------------------------------------- the view


def test_the_view(team: Path, unit_dir: Path, tmp_path: Path) -> None:
    (unit_dir / drive_timer.service_name(team)).write_text(
        f"WorkingDirectory={team}\n")
    _unit(unit_dir, "claude-drive-shohoku@.service",
          f"WorkingDirectory={team}")
    _unit(unit_dir, "claude-drive-shohoku.timer", "OnUnitInactiveSec=10min")
    _unit(unit_dir, "claude-drive-shohoku.path", "PathChanged=/j/active")
    _unit(unit_dir, "weekly.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "weekly.timer", "OnCalendar=Mon 06:00", "Persistent=true")
    _unit(unit_dir, "off.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "off.timer", "OnCalendar=daily", "Persistent=false")
    _unit(unit_dir, "tigermemory-doctor.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "theirs.service", "WorkingDirectory=/x",
          f"ExecStart=/bin/x {team}")
    # Started with systemd-run: its file is nowhere anybody looks.
    ghost = _unit(tmp_path / "run", "run-u1.service",
                  f"WorkingDirectory={team}")
    twin = _unit(tmp_path / "run", "weekly.service",
                 f"WorkingDirectory={team}")
    systemd = Systemd({
        "claude-drive-shohoku.service": {**RAN, "Result": "exec-condition"},
        "claude-drive-shohoku.timer": ON,
        "claude-drive-shohoku.path": ON,
        "weekly.service": {**RAN, "ActiveState": "failed",
                           "Result": "exit-code", "ExecMainStatus": "3"},
        "weekly.timer": ON,
        "off.service": {**RAN, "InactiveEnterTimestamp": ""},
        "off.timer": {**RAN, "ActiveState": "inactive"},
        "tigermemory-doctor.service": RAN,
        "theirs.service": RAN,
        "run-u1.service": {**ON, "Result": "success",
                           "ExecMainStartTimestamp": "Wed"},
    }, loaded=(ghost, twin, tmp_path / "x.scope"),
       instances="claude-drive-shohoku@a.service loaded active running D\n"
                 "claude-drive-shohoku@b.service loaded failed failed D\n"
                 "claude-drive-shohoku@c.service loaded activating start D\n"
                 "other@c.service loaded active running D\n\n",
       timers="Mon 2026-12-14 06:00:00 PST 3 days - - weekly.timer "
              "weekly.service\n")
    at = 1_796_887_660
    journal = _journal(
        {"USER_UNIT": "weekly.service", "__REALTIME_TIMESTAMP": f"{at}000000"},
        {"USER_UNIT": "weekly.service", "__REALTIME_TIMESTAMP": "1000000"},
        {"USER_UNIT": "claude-drive-shohoku@b.service",
         "__REALTIME_TIMESTAMP": f"{at}000000"},
        {"USER_UNIT": "nobody.service", "__REALTIME_TIMESTAMP": "1"},
        "not json", "[]", {"USER_UNIT": ["x"], "__REALTIME_TIMESTAMP": "1"})
    found = units.survey(team, runner=systemd, journal=journal)
    assert found.problems == []
    import time
    when = time.strftime("%a %Y-%m-%d %H:%M", time.localtime(at))
    assert units.render(found) == [
        f"7 services work in {team}:",
        "",
        "claude-drive-shohoku (made by tigerharness)",
        "  path:    PathChanged=/j/active; on",
        "  timer:   OnUnitInactiveSec=10min; next not scheduled",
        "  last:    nothing to do, Thu 2026-12-10 20:30:55 PST",
        "",
        "claude-drive-shohoku@ (made by tigerharness)",
        "  starts:  by name, one per job",
        "  now:     2 running, 1 FAILED",
        f"  failed:  1 time in the last 7 days, last {when}",
        "",
        "off (made by the team)",
        "  timer:   OnCalendar=daily; OFF (inactive): it starts nothing",
        "  last:    no run yet since the computer started",
        "",
        "run-u1 (made by the team)",
        "  starts:  nothing starts it by itself",
        "  last:    running since Wed",
        "",
        "theirs (names this folder, but may be another's)",
        "  starts:  nothing starts it by itself",
        "  last:    ok, Thu 2026-12-10 20:30:55 PST",
        "",
        "tigermemory-doctor (made by an older tigerharness)",
        "  starts:  nothing starts it by itself",
        "  last:    ok, Thu 2026-12-10 20:30:55 PST",
        "",
        "weekly (made by the team)",
        "  timer:   OnCalendar=Mon 06:00; catches up a missed run at boot; "
        "next Mon 2026-12-14 06:00:00 PST",
        "  last:    FAILED (exit-code, exit 3), Thu 2026-12-10 20:30:55 PST",
        f"  failed:  2 times in the last 7 days, last {when}",
    ]
    row = found.rows[-1]
    assert (row["name"], row["here"], row["ok"], row["failures"]) == (
        "weekly", True, False, 2)
    assert row["file"] == str(unit_dir / "weekly.service")
    assert [r["ok"] for r in found.rows] == [
        True, False, True, True, True, True, False]
    # A template is never asked about by its own name: systemd refuses it,
    # and the answers about all the others with it.
    assert not any("claude-drive-shohoku@.service" in c for c in systemd.calls)


@pytest.mark.parametrize("said, ok, last", [
    ({}, None, "unknown"),
    ({"LoadState": "not-found"}, False,
     "systemd has not read its file: `systemctl --user daemon-reload` makes "
     "it"),
    ({"LoadState": "bad-setting"}, False,
     "cannot start: systemd calls its file bad-setting"),
    ({**RAN, "ActiveState": "activating", "SubState": "auto-restart",
      "Result": "exit-code", "ExecMainStatus": "1",
      "InactiveEnterTimestamp": ""}, False,
     "FAILED (exit-code, exit 1), being tried again"),
    # A run that ended well, waiting for Restart=always to start it again.
    ({**RAN, "ActiveState": "activating", "SubState": "auto-restart-queued"},
     True, "ended Thu 2026-12-10 20:30:55 PST, being started again"),
    ({**RAN, "Result": "timeout"}, False,
     "FAILED (timeout, exit 0), Thu 2026-12-10 20:30:55 PST"),
    ({**RAN, "ActiveState": "activating", "SubState": "start",
      "ExecMainStartTimestamp": "Wed"}, True, "running since Wed"),
])
def test_how_a_last_run_reads(said: dict, ok: bool | None, last: str) -> None:
    assert units._last_run(said) == (ok, last)


@pytest.mark.parametrize("said, starts", [
    ({"WantedBy": "default.target"}, "with default.target"),
    ({"RequiredBy": "x.service"}, "with x.service"),
    ({"OnFailureOf": "x.service"}, "when x.service fails"),
    ({"OnSuccessOf": "x.service"}, "when x.service ends well"),
    ({"WantedBy": ""}, "nothing starts it by itself"),
])
def test_what_starts_a_service_without_a_timer(said: dict,
                                               starts: str) -> None:
    assert units._starts([], "a.service", said) == starts


def test_what_could_not_be_asked_is_said(team: Path, unit_dir: Path) -> None:
    for name in ("a", "t@"):
        _unit(unit_dir, f"{name}.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "a.timer", "OnCalendar=daily")
    (unit_dir / "odd.service").mkdir()

    def no_journal(args):
        raise FileNotFoundError("journalctl")

    systemd = Systemd({"a.timer": ON, "a.service": RAN},
                      fail=("show", "list-units", "list-timers"))
    found = units.survey(team, runner=systemd, journal=no_journal)
    assert [r["name"] for r in found.rows] == ["a", "t@"]
    assert found.problems == [
        "only the unit folder was looked in: systemctl failed (exit 1): "
        "no bus",
        f"cannot be read, so it may be the team's: {unit_dir}/odd.service",
        "how the units are cannot be said: systemctl failed (exit 1): no bus",
        "how the template units are cannot be said: systemctl failed "
        "(exit 1): no bus",
        "what failed this week cannot be said: journalctl could not run: "
        "journalctl",
        "systemctl --user list-timers failed (exit 1)",
    ]

    assert [t["on"] for t in found.rows[0]["triggers"]] == [True]

    def mute(args):
        return subprocess.CompletedProcess(args, 1, "", None)

    found = units.survey(team, runner=mute)
    assert found.problems[0] == (
        "only the unit folder was looked in: systemctl failed (exit 1)")
    assert "systemd said nothing about a.service, a.timer" in found.problems
    assert "  timer:   OnCalendar=daily; unknown" in units.render(found)


def test_systemds_answer_about_an_alias(team: Path, unit_dir: Path) -> None:
    _unit(unit_dir, "a.service", f"WorkingDirectory={team}")
    [row] = units.survey(team, runner=Systemd(
        {"a.service": {**RAN, "Id": "real.service"}})).rows
    assert row["last"].startswith("ok, ")


def test_templates(team: Path, unit_dir: Path) -> None:
    for name in ("job@.service", "job@one.service"):
        _unit(unit_dir, name, f"WorkingDirectory={team}")
    _unit(unit_dir, "job@.timer", "OnCalendar=daily")
    systemd = Systemd(
        {"job@one.service": RAN},
        instances="job@x.timer loaded active waiting T\n")
    at = {"__REALTIME_TIMESTAMP": "1000000"}
    found = units.survey(team, runner=systemd, journal=_journal(
        {**at, "USER_UNIT": "job@one.service"},
        {**at, "USER_UNIT": "job@two.service"}))
    template, one = found.rows
    assert (template["name"], template["failures"]) == ("job@", 2)
    assert (one["name"], one["failures"]) == ("job@one", 1)
    [timer] = template["triggers"]
    assert (timer["on"], timer["next"]) == (True, "")
    found = units.survey(team, runner=Systemd({"job@one.service": RAN}))
    assert "  timer:   OnCalendar=daily; OFF (none running): it starts " \
        "nothing" in units.render(found)
    # systemd answers nothing at all when a template is asked about.
    assert not any("@." in a for c in systemd.calls if c[0] == "show"
                   for a in c)
    assert [a.target for a in _plan(team).service_actions
            if a.kind == "stop_disable_unit"] == [
        "job@*.timer", "job@*.service", "job@one.service"]


def test_a_team_without_units_is_asked_nothing_more(team: Path) -> None:
    systemd = Systemd()
    found = units.survey(team, runner=systemd)
    assert units.render(found) == [f"No services work in {team}."]
    assert len(systemd.calls) == 1


# -------------------------------------------------------------- the commands


def test_the_command(team: Path, unit_dir: Path, capsys,
                     monkeypatch) -> None:
    _unit(unit_dir, "a.service", f"WorkingDirectory={team}")
    systemd = Systemd({"a.service": RAN})
    monkeypatch.setattr(rc, "_systemctl", systemd)
    assert cli.main(["units", "--team-dir", str(team)]) == 0
    out = capsys.readouterr()
    assert out.out.splitlines()[0] == f"1 service works in {team}:"
    assert out.err == ""
    monkeypatch.chdir(team)
    assert cli.main(["units", "--json"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["team_dir"] == str(team) and said["problems"] == []
    assert said["units"] == [{
        "name": "a", "file": str(unit_dir / "a.service"), "here": True,
        "made_by": "the team", "triggers": [],
        "starts": "nothing starts it by itself", "ok": True,
        "last": "ok, Thu 2026-12-10 20:30:55 PST", "failures": 0,
        "last_failure": ""}]


def test_the_command_outside_a_team(tmp_path: Path, capsys) -> None:
    """A wrong folder must not read as "no timers"."""
    assert units.main(["--team-dir", str(tmp_path)]) == 1
    assert capsys.readouterr().err == (
        f"warning: {tmp_path} is not a team's folder (it has no "
        f"configs/personas.yaml)\n")


def test_the_command_when_the_folder_cannot_be_listed(
        team: Path, tmp_path: Path, capsys, monkeypatch) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(rc, "default_unit_dir",
                        lambda home=None: tmp_path / "file")
    assert units.main(["--team-dir", str(team)]) == 1
    assert "the unit files cannot be listed" in capsys.readouterr().err


def test_drive_timer_status_points_to_it(team: Path, unit_dir: Path) -> None:
    (unit_dir / drive_timer.service_name(team)).write_text(
        f"WorkingDirectory={team}\n")
    assert ("all timers:   `tigerharness units` lists every timer and "
            "service of this team") in drive_timer.status(team).messages


# -------------------------------------------------------------------- dismiss


def _plan(team: Path) -> dismiss.DismissPlan:
    return dismiss.build_team_plan(team=team.name, teams_root=team.parent)


def test_dismiss_takes_the_units_the_team_made(team: Path,
                                               unit_dir: Path) -> None:
    for name in ("weekly.service", "claude-rc-shohoku.service",
                 "claude-drive-shohoku.service", "job@.service"):
        _unit(unit_dir, name, f"WorkingDirectory={team}")
    _unit(unit_dir, "weekly.timer", "OnCalendar=daily")
    _unit(unit_dir, "claude-drive-shohoku.timer", "OnCalendar=daily")
    for name in ("weekly.conf", "more.conf"):
        _unit(unit_dir, f"claude-drive-shohoku.service.d/{name}", "Nice=1")
    _unit(unit_dir, "other.service", "WorkingDirectory=/x")
    _unit(unit_dir, "other.timer", "OnCalendar=daily")
    _unit(unit_dir, "theirs.service", "WorkingDirectory=/x",
          f"ExecStart=/bin/x {team}")
    _unit(unit_dir, "theirs.timer", "OnCalendar=daily")
    (unit_dir / "odd.service").mkdir()
    plan = _plan(team)
    # Triggers first; the team's own services after the drives, whose stop
    # may start one.
    assert [(a.kind, Path(a.target).name) for a in plan.service_actions] == [
        ("stop_disable_unit", "weekly.timer"),
        ("remove_unit_file", "weekly.timer"),
        ("stop_disable_unit", "claude-rc-shohoku.service"),
        ("remove_unit_file", "claude-rc-shohoku.service"),
        ("stop_disable_unit", "claude-drive-shohoku.timer"),
        ("remove_unit_file", "claude-drive-shohoku.timer"),
        ("stop_disable_unit", "claude-drive-shohoku.service"),
        ("remove_unit_file", "claude-drive-shohoku.service"),
        ("remove_dropins", "claude-drive-shohoku.service.d"),
        ("stop_disable_unit", "job@*.service"),
        ("remove_unit_file", "job@.service"),
        ("stop_disable_unit", "weekly.service"),
        ("remove_unit_file", "weekly.service"),
        ("daemon_reload", "")]
    text = dismiss.render_preview(plan)
    assert "stop & disable weekly.timer (made by the team)" in text
    assert "stop & disable weekly.service (made by the team)" in text
    assert "remove its drop-ins (more.conf, weekly.conf) in " in text
    [theirs] = [r for r in plan.manual_reminders if "theirs" in r]
    assert "leaves them: theirs.service, theirs.timer. Look at" in theirs
    [odd] = [r for r in plan.manual_reminders if "odd.service" in r]
    assert "cannot be read" in odd
    calls: list[list[str]] = []

    def run(args, **_kw):
        calls.append(args[2:])
        # As systemd does: `disable` takes no glob.
        bad = args[2] == "disable" and "*" in args[-1]
        return subprocess.CompletedProcess(args, 1 if bad else 0)

    assert dismiss.execute_plan(plan, run_subprocess=run) == 0
    assert ["stop", "job@*.service"] in calls
    assert ["disable", "--quiet", "job@.service"] in calls
    assert sorted(p.name for p in unit_dir.iterdir()) == [
        "odd.service", "other.service", "other.timer", "theirs.service",
        "theirs.timer"]


def test_dismiss_leaves_a_drop_in_folder_that_holds_more(
        team: Path, unit_dir: Path) -> None:
    _unit(unit_dir, "a.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "a.service.d/x.conf", "Nice=1")
    note = _unit(unit_dir, "a.service.d/notes.txt", "mine")
    assert dismiss.execute_plan(
        _plan(team), run_subprocess=lambda args, **kw:
        subprocess.CompletedProcess(args, 0)) == 1
    assert note.exists() and not (unit_dir / "a.service").exists()


def test_dismiss_never_follows_a_linked_drop_in_folder(
        team: Path, unit_dir: Path, tmp_path: Path) -> None:
    _unit(unit_dir, "a.service", f"WorkingDirectory={team}")
    real = _unit(tmp_path / "shared", "x.conf", "Nice=1")
    (unit_dir / "a.service.d").symlink_to(real.parent)
    assert "remove_dropins" not in {
        a.kind for a in _plan(team).service_actions}


def test_dismiss_leaves_an_alias_to_systemd(
        team: Path, unit_dir: Path, tmp_path: Path, monkeypatch) -> None:
    """Disabling a unit removes its aliases; one disabled after that is an
    error. Nor is a unit that a drop-in moved away stopped by its alias. A
    link to a file elsewhere, or to one that is no unit, is no alias."""
    _unit(unit_dir, "real.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "claude-rc-x.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "odd.service.v2", f"WorkingDirectory={team}")
    _unit(unit_dir, "moved.service", f"WorkingDirectory={team}")
    _unit(unit_dir, "moved.service.d/x.conf", "WorkingDirectory=/mnt")
    kept = _unit(team, "units/kept.service", "ExecStart=/x")
    far = _unit(tmp_path / "far", "far.service", f"WorkingDirectory={team}")
    for name, target in (("a.service", "real.service"),
                         ("rc.service", "claude-rc-x.service"),
                         ("z.service", unit_dir / "real.service"),
                         ("kept.service", kept), ("k.service", "kept.service"),
                         ("odd.service", "odd.service.v2"),
                         ("m.service", "moved.service"),
                         ("near.service", far)):
        (unit_dir / name).symlink_to(target)
    linked = tmp_path / "linked"
    linked.symlink_to(unit_dir)
    monkeypatch.setattr(rc, "_systemctl", Systemd(loaded=(far,)))
    for where in (unit_dir, linked):
        monkeypatch.setattr(rc, "default_unit_dir", lambda home=None: where)
        assert [a.target for a in _plan(team).service_actions
                if a.kind == "stop_disable_unit"] == [
            "claude-rc-x.service", "kept.service", "near.service",
            "odd.service", "real.service"]


def test_dismiss_leaves_the_retired_bridge_to_its_reminder(
        team: Path, unit_dir: Path) -> None:
    """It may serve every team of the root, so it is named, never taken."""
    (team.parent / "multi-bridge.env").write_text("X=1\n")
    _unit(unit_dir, "slack-bridge-x.service", f"WorkingDirectory={team}",
          f"EnvironmentFile={team.parent}/multi-bridge.env")
    plan = _plan(team)
    assert plan.service_actions == ()
    assert any("unit slack-bridge-x.service" in r
               for r in plan.manual_reminders)


def test_dismiss_names_what_is_kept_elsewhere(
        team: Path, unit_dir: Path, tmp_path: Path, monkeypatch) -> None:
    """A timer made with systemd-run, say: no file of ours to remove."""
    ghost = _unit(tmp_path / "run", "run-u1.service",
                  f"WorkingDirectory={team}")
    timer = _unit(tmp_path / "run", "run-u1.timer", "OnCalendar=daily")
    monkeypatch.setattr(rc, "_systemctl", Systemd(loaded=(ghost, timer)))
    plan = _plan(team)
    assert plan.service_actions == ()
    [said] = plan.manual_reminders
    assert (f"leaves them: run-u1.service (in {tmp_path}/run), run-u1.timer "
            f"(in {tmp_path}/run). Stop each") in said


def test_dismiss_says_when_systemd_cannot_be_asked(
        team: Path, unit_dir: Path, monkeypatch) -> None:
    monkeypatch.setattr(rc, "_systemctl", Systemd(fail=("show",)))
    [said] = _plan(team).manual_reminders
    assert said == (
        f"systemd could not be asked for units of this team that are kept "
        f"outside {unit_dir}: only the unit folder was looked in: systemctl "
        f"failed (exit 1): no bus.")
    monkeypatch.setattr(rc, "_have_systemctl", lambda: False)
    assert _plan(team).manual_reminders == ()


def test_dismiss_refuses_when_the_units_cannot_be_listed(
        team: Path, monkeypatch) -> None:
    def denied(unit_dir):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(units, "files_in", denied)
    with pytest.raises(ValueError, match="cannot list the units in"):
        _plan(team)


@pytest.mark.parametrize("cgroup, inside", [
    ("0::/user.slice/user@1.service/app.slice/web.service\n", "web.service"),
    ("0::/user@1.service/app-job.slice/job@one.two.service/x.scope\n",
     "job@.service"),
    ("0::/user@1.service/job@one.service\n", "job@.service"),
    ("0::/user@1.service/app.slice/my-web.service\n", None),
    ("", None),
])
def test_dismiss_refuses_inside_a_unit_it_would_stop(
        team: Path, unit_dir: Path, monkeypatch, cgroup: str,
        inside: str | None) -> None:
    for name in ("web.service", "job@.service"):
        _unit(unit_dir, name, f"WorkingDirectory={team}")
    monkeypatch.setattr(units, "_own_cgroup", lambda: cgroup)
    if inside is None:
        assert _plan(team).service_actions
    else:
        with pytest.raises(ValueError, match=f"runs under {inside}"):
            _plan(team)


def test_inside_a_unit_file_of_one_instance(monkeypatch) -> None:
    monkeypatch.setattr(units, "_own_cgroup", lambda: "0::/a@b.service\n")
    assert units.unit_inside(["x.service", "a@b.service"]) == "a@b.service"


def test_own_cgroup(monkeypatch) -> None:
    monkeypatch.setattr(Path, "read_text", lambda self, **kw: f"of {self}")
    assert OWN_CGROUP() == "of /proc/self/cgroup"

    def gone(self, **kw):
        raise FileNotFoundError(self)

    monkeypatch.setattr(Path, "read_text", gone)
    assert OWN_CGROUP() == ""
