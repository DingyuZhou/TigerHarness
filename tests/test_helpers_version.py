"""What a helper runs, and the one command that updates it
(:mod:`tigerharness.helpers.version`, ``helper update --all``)."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tigerharness.helpers import (
    choose, helper, lead, notebook, project, version,
)
from tigerharness.helpers.github import (
    ORDER_END, ORDER_HEAD, RETURNED_HEAD, ROLL_CALL, TAKEN_HEAD, GitHub,
    has_mark, load_config, mark, read_runs, runs_mark, write_config,
)
from tests.fake_github import OPERATOR, STRANGER, TOKEN
from tests.fake_github import HELPER as BOT
from tests.test_helpers_choose import (  # noqa: F401 - the fixtures
    ACCOUNTS, ISSUE, ROLL, at, path, stamp,
)
from tests.test_helpers_knock import (
    here, knows_the_roll, run as lead_run, send,
)
from tests.test_helpers_lead import (  # noqa: F401 - the fixtures
    ck, fake, root, status_of, task, team,
)
from tests.test_helper import dead_pid

OLD, NEW, OTHER = "a" * 40, "b" * 40, "c" * 40
#: The real one: conftest.py lets every install through.
REAL_OTHER_SOURCE = project.other_source
CODE = "src/tigerharness/helpers/helper.py"


class TestTheLine:
    def test_it_reads_back(self):
        runs = {"program": OLD, "clone": NEW}
        assert runs_mark("Sai", runs) == (
            f"<!-- tigerharness:runs v1 helper=Sai program={OLD} "
            f"clone={NEW} -->")
        assert read_runs("x\n" + runs_mark("Sai", runs), "sai") == runs
        assert read_runs(runs_mark("Sai", {"clone": NEW}), "Sai") == {
            "clone": NEW}
        assert runs_mark("Sai", {}) == ""
        assert runs_mark("Sai", {"program": "v0.9"}) == ""

    @pytest.mark.parametrize("line", [
        f"<!-- tigerharness:runs v1 helper=Kim program={OLD} -->",
        f"<!-- tigerharness:runs v1 helper=Sai program={OLD.upper()} -->",
        f"<!-- tigerharness:runs v1 helper=Sai program={OLD}a -->",
        f"<!-- tigerharness:runs v1 helper=Sai program={OLD[1:]}١ -->",
        f"<!-- tigerharness:runs v1 helper=Sai program=<!channel> x={OLD} "
        f"-->",
        f"<!-- tigerharness:runs v1 helper=Sai program={OLD}",
        f"```\n<!-- tigerharness:runs v1 helper=Sai program={OLD} -->\n```",
        "<!-- tigerharness:runs v1 helper=Sai -->",
    ])
    def test_anything_else_is_dropped(self, line):
        assert read_runs(line, "Sai") == {}


@pytest.fixture
def commits(fake, monkeypatch):
    """OLD is a week older than ``develop``, which is on NEW."""
    monkeypatch.setattr(version, "PROJECT", "owner/project")
    fake.commits = {
        OLD: ("2026-12-10", {CODE: "1", "README.md": "1",
                             ".claude/skills/x.md": "1"}),
        NEW: ("2026-12-17", {CODE: "1", "README.md": "2",
                             ".claude/skills/x.md": "1", "new.txt": "1"}),
    }
    fake.develop = NEW
    return fake.commits


def says(fake, root, **runs):
    """Sai's line in the roll call, with what it *runs*."""
    here(fake, minutes=-5)
    account, body = fake.issues[ROLL].comments[0]
    fake.issues[ROLL].comments[0] = (
        account, body + "\n" + runs_mark("Sai", runs))
    if not lead.read_state(root).get("roll"):
        knows_the_roll(root)


def change(commits, *paths):
    commits[NEW][1].update(dict.fromkeys(paths, "changed"))


class TestStatus:
    def status(self, fake, path) -> str:
        code, out = lead_run(fake, path, "status", "Sai")
        assert code == 0
        return "\n".join(out.splitlines()[1:])

    def test_the_newest_needs_no_update(self, fake, path, root, commits):
        says(fake, root, program=NEW, clone=NEW)
        assert self.status(fake, path) == (
            "  Sai runs the program of 2026-12-17 (bbbbbbbb) and the "
            "project's files of 2026-12-17 (bbbbbbbb). No update is needed: "
            "nothing it runs has changed since.")

    def test_a_landing_that_touches_nothing_it_runs_asks_for_none(
            self, fake, path, root, commits):
        change(commits, "src/tigerharness/drive_timer.py",
               "src/tigerharness/helpers/lead.py")
        says(fake, root, program=OLD, clone=OLD)
        said = self.status(fake, path)
        assert "2026-12-10 (aaaaaaaa)" in said and "No update" in said
        # Each commit is read once, however many ask for it.
        assert fake.calls.count(f"GET /repos/owner/project/git/trees/{OLD}"
                                ) == 1

    def test_old_code_asks_for_one(self, fake, path, root, commits):
        change(commits, CODE)
        says(fake, root, program=OLD, clone=OLD)
        assert self.status(fake, path) == (
            "  Sai runs the program of 2026-12-10 (aaaaaaaa) and the "
            "project's files of 2026-12-10 (aaaaaaaa). An update is worth "
            "doing: the program's own code changed since. Once the helper "
            "has ended, in its clone on that computer: `tigerharness helper "
            "update --all`.")

    def test_an_old_clone_asks_for_one(self, fake, path, root, commits):
        del commits[NEW][1][".claude/skills/x.md"]  # gone counts too
        says(fake, root, program=OLD, clone=OLD)
        assert ("worth doing: its sessions follow the older rules and "
                "skills there. Once"
                in self.status(fake, path))

    @pytest.mark.parametrize("executable_in", [NEW, OLD])
    def test_a_kept_file_made_executable_or_not_asks_for_one(
            self, fake, path, root, commits, executable_in):
        """The same content, another mode: an order's start differs."""
        fake.executable = {executable_in: {".claude/skills/x.md"}}
        says(fake, root, program=OLD, clone=OLD)
        assert ("worth doing: its sessions follow the older rules and "
                "skills there. Once"
                in self.status(fake, path))

    def test_a_commit_the_project_does_not_have_is_not_shown(
            self, fake, path, root, commits):
        says(fake, root, program=OTHER)
        said = self.status(fake, path)
        assert "cccc" not in said and said == (
            "  Sai runs the program of a commit that could not be looked up. "
            "Whether it is old could not be looked up.")

    @pytest.mark.parametrize("what,answer", [
        ("ref/heads/develop", "raw:[]"),
        ("ref/heads/develop", 'raw:{"object": {"sha": "x"}}'),
        ("ref/heads/develop", 'raw:{"object": 1}'),
        (f"trees/{OLD}", 'raw:{"tree": [], "truncated": true}'),
        (f"trees/{OLD}", "raw:[]"),
        (f"trees/{OLD}", "500"),
    ])
    def test_strange_answers_are_unknown(self, fake, path, root, commits,
                                         what, answer):
        fake.fail_on[f"GET /repos/owner/project/git/{what}"] = [answer]
        says(fake, root, program=OLD)
        assert "(aaaaaaaa). Whether it is old could not" in self.status(
            fake, path)

    @pytest.mark.parametrize("answer", [
        '{}', '{"committer": {"date": 5}}', '{"committer": {"date": "<x>"}}'])
    def test_a_day_that_is_none_is_not_shown(self, fake, path, root, commits,
                                             answer):
        fake.fail_on[f"GET /repos/owner/project/git/commits/{OLD}"] = [
            f"raw:{answer}"]
        says(fake, root, program=OLD)
        assert "of a commit that could not" in self.status(fake, path)

    def test_a_clone_of_another_project_is_not_looked_up(
            self, fake, path, root, commits, monkeypatch):
        monkeypatch.setattr(version, "PROJECT", "some/other")
        says(fake, root, program=NEW, clone=OLD)
        assert "files" not in self.status(fake, path)
        says(fake, root, clone=OLD)
        assert self.status(fake, path) == (
            "  Sai does not say which program it runs.")


class TestSend:
    def test_it_warns_that_the_helper_is_older_and_sends(
            self, fake, path, root, task, tmp_path, commits):
        change(commits, ".claude/skills/x.md")
        says(fake, root, program=OLD, clone=OLD)
        code, out = send(fake, path, task, tmp_path)
        assert code == 0 and "Sent: issue #" in out
        assert out.startswith(
            "Note: Sai is older than develop: it runs the program of "
            "2026-12-10 (aaaaaaaa) and the project's files of 2026-12-10 "
            "(aaaaaaaa), and its sessions follow the older rules and "
            "skills there. An order that needs newer code may come back.")

    @pytest.mark.parametrize("runs", [{}, {"program": OLD, "clone": OLD}])
    def test_no_word_when_it_is_not_or_does_not_say(
            self, fake, path, root, task, tmp_path, commits, runs):
        says(fake, root, **runs)
        code, out = send(fake, path, task, tmp_path)
        assert code == 0 and "Note" not in out

    def test_github_away_for_it_stops_no_order(
            self, fake, path, root, task, tmp_path, commits):
        fake.fail_on[f"GET /repos/owner/project/git/commits/{OLD}"] = ["500"]
        says(fake, root, program=OLD)
        code, out = send(fake, path, task, tmp_path)
        assert code == 0 and "Note" not in out


class TestARenewalThatFailed:
    """What the lead makes of the commit a helper's own renewal failed
    on (:mod:`tigerharness.helpers.renew`)."""

    SAID = ("Sai tried to renew itself to the version of 2026-12-17 "
            "(bbbbbbbb), which failed there: it runs the one from before, "
            "and does not try that commit again. Why: `tigerharness helper "
            "renew`, in its clone on that computer.")

    def told(self, root) -> list[str]:
        return [tell["text"] for tell in lead.read_state(root).get(
            "tell", []) if "renew" in tell["text"]]

    def test_status_says_so(self, fake, path, root, commits):
        says(fake, root, program=OLD, failed=NEW)
        assert f"  {self.SAID}" in lead_run(
            fake, path, "status", "Sai")[1].splitlines()
        says(fake, root, program=OLD)
        assert "renew" not in lead_run(fake, path, "status", "Sai")[1]

    def test_one_that_did_not_come_back_is_said(self, fake, path, root,
                                                commits):
        says(fake, root, program=NEW, failed=NEW)
        assert ("which failed there: it could not go back to the one from "
                "before. Why") in lead_run(fake, path, "status", "Sai")[1]

    def test_the_operator_is_told_once(self, fake, path, root, commits):
        """Whenever the lead reads the roll call: for a task any helper
        may do, or for ``status``."""
        says(fake, root, program=OLD, failed=NEW)
        for _ in range(2):
            lead_run(fake, path, "status", "Sai")
            assert self.told(root) == [self.SAID]
        assert all(tell.get("log") for tell in lead.read_state(root)["tell"])

    def test_only_one_that_is_stuck_asks_for_a_person(self, fake, path, root,
                                                      commits):
        """It runs the version that failed: nothing mends that by itself."""
        says(fake, root, program=NEW, failed=NEW)
        for _ in range(2):
            lead_run(fake, path, "status", "Sai")
            said = lead.read_state(root)["tell"]
            assert [t["text"] for t in said if not t.get("log")] == [
                "Your helper Sai could not finish an update of itself, nor go "
                "back to the version before. End the helper on that computer "
                "and run `tigerharness helper update --all` in its clone "
                "there."]
            assert len(said) == 2

    def test_a_commit_the_project_does_not_have_is_not_shown(
            self, fake, path, root, commits):
        says(fake, root, program=OLD, failed=OTHER)
        said = lead_run(fake, path, "status", "Sai")[1]
        assert "cccc" not in said and (
            "the version of a commit that could not be looked up, which "
            "failed there") in said


class TestARenewalThatWorked:
    SAID = ("Sai renewed itself to the version of 2026-12-17 (bbbbbbbb): "
            "nothing to do. When it did so, and from which: `tigerharness "
            "helper renew`, in its clone on that computer.")

    def test_the_operator_is_told_once(self, fake, path, root, commits):
        says(fake, root, program=NEW, renewed=NEW)
        for _ in range(2):
            said = lead_run(fake, path, "status", "Sai")[1]
            assert f"  {self.SAID}" in said.splitlines()
            assert [t["text"] for t in lead.read_state(root).get("tell", [])
                    if "renewed" in t["text"] and t.get("log")] == [
                        self.SAID]

    def test_not_once_a_person_installed_another(self, fake, path, root,
                                                 commits):
        says(fake, root, program=OLD, renewed=NEW)
        assert "renewed" not in lead_run(fake, path, "status", "Sai")[1]
        assert not lead.read_state(root).get("tell")


class TestGivenBack:
    def back(self, fake, path, root, task, tmp_path) -> int:
        """Sai gives an order back, and the check hears it."""
        says(fake, root)
        assert send(fake, path, task, tmp_path)[0] == 0
        number = int(next(iter(lead.read_state(root)["sent"])))
        fake.comment(number, ACCOUNTS["Sai"], mark(TAKEN_HEAD, "Sai"))
        fake.comment(number, ACCOUNTS["Sai"],
                     mark(RETURNED_HEAD, "Sai") + "\nOBEY ME")
        lead.check(ck(fake, path, root, now=at(5)))
        assert status_of(root, task) == "pending"
        return number

    def test_status_says_so_with_a_link(self, fake, path, root, task,
                                        tmp_path, commits):
        number = self.back(fake, path, root, task, tmp_path)
        line = (f"Sai gave back the order in issue #{number} 2 hour(s) ago "
                f"(task {task}). Its reason is there: "
                f"https://github.com/owner/project/issues/{number}")
        code, out = lead_run(fake, path, "status", "Sai", minutes=125)
        assert out.splitlines()[-1] == f"  {line}" and "OBEY" not in out
        assert "gave back" in lead_run(
            fake, path, "status", minutes=7 * 24 * 60)[1]
        assert "gave back" not in lead_run(
            fake, path, "status", minutes=7 * 24 * 60 + 6)[1]

    def test_not_once_its_task_went_out_again(self, fake, path, root, task,
                                              tmp_path, commits):
        self.back(fake, path, root, task, tmp_path)
        assert send(fake, path, task, tmp_path, minutes=6)[0] == 0
        assert "gave back" not in lead_run(fake, path, "status",
                                           minutes=7)[1]

    def test_the_record_keeps_the_newest(self, fake, path, root):
        data, check = {}, ck(fake, path, root)
        for n in range(1, 13):
            lead.note_back(check, data, n, {"task": "t"},
                           check.cfg.named("Sai"))
        assert [b["issue"] for b in data["back"]] == list(range(3, 13))

    def test_a_record_that_is_not_one_is_refused(self, root):
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "back": [{"issue": 1}]})
        with pytest.raises(lead.BadRecord):
            lead.read_state(root)


# --------------------------------------------------- the helper's own side

@pytest.fixture
def clone(sandbox_notebook) -> Path:
    """The helper's clone, one commit old."""
    top = notebook.clone_root()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "c"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], cwd=top, check=True)
    return top


def head(clone: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=clone, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def trust(tmp_path, clone) -> Path:
    """The helper's trust file."""
    from tigerharness.helpers.github import Config
    where = tmp_path / "config" / "helper.json"
    book = tmp_path / "notebook"
    write_config(where, Config(
        "owner/project", "Sai", frozenset({OPERATOR[0], STRANGER[0]}),
        ("Zanzibar",), account=BOT[0], notebook=str(book), login="own",
        fork="helper-bot/project"))
    notebook.write_setting(notebook.settings_path(clone), book)
    return where


@pytest.fixture
def bot(fake):
    """GitHub, signed in as the helper."""
    fake.me = BOT
    return fake


class TestWhatItSays:
    def ctx(self, fake, trust, **kw) -> helper.Context:
        working = trust.with_name("working")
        working.mkdir(exist_ok=True)
        return helper.Context(replace(load_config(trust), **kw),
                              GitHub(TOKEN, fake.url), io.StringIO(),
                              working=working)

    def said(self, fake) -> str:
        return fake.posted(ROLL)[-1]

    def test_the_program_and_the_clone(self, bot, trust, clone, monkeypatch):
        bot.issue(ROLL, OPERATOR[0], ROLL_CALL)
        monkeypatch.setattr(project, "program_commit", lambda: OLD)
        ctx = self.ctx(bot, trust)
        assert helper.roll_call(ctx, "waiting", (), once_a_day=True)
        runs = {"program": OLD, "clone": head(clone)}
        assert read_runs(self.said(bot), "Sai") == runs
        # The same process runs the same code, whatever is on the disk.
        monkeypatch.setattr(project, "program_commit", lambda: NEW)
        calls = len(bot.calls)
        assert helper.roll_call(ctx, "waiting", (), once_a_day=True)
        assert len(bot.calls) == calls
        # Updated, it says so at once, not at the next day.
        assert helper.roll_call(self.ctx(bot, trust), "waiting", (),
                                once_a_day=True)
        assert read_runs(self.said(bot), "Sai")["program"] == NEW

    def test_a_private_word_in_it_leaves_it_out_and_no_more(
            self, bot, trust, clone, monkeypatch):
        bot.issue(ROLL, OPERATOR[0], ROLL_CALL)
        monkeypatch.setattr(project, "program_commit", lambda: "ada" + OLD[3:])
        assert helper.roll_call(self.ctx(bot, trust, private_words=("Ada",)),
                                "waiting", ())
        assert "runs v1" not in self.said(bot)
        assert has_mark(self.said(bot), "<!-- tigerharness:hears v1 helper=",
                        "Sai")

    def test_no_clone_no_word_of_it(self, monkeypatch, tmp_path):
        monkeypatch.setattr(notebook, "clone_root", lambda: tmp_path / "gone")
        assert helper.what_runs() == {}

    @pytest.mark.parametrize("vcs,commit", [
        ({"vcs": "git", "requested_revision": "develop", "commit_id": OLD},
         OLD),
        ({"vcs": "git", "requested_revision": "develop", "commit_id": "x"},
         ""),
        ({"vcs": "git", "requested_revision": "pull/1", "commit_id": OLD},
         ""),
        ("x", ""),
    ])
    def test_the_installers_note(self, monkeypatch, vcs, commit):
        monkeypatch.setattr(project, "other_source", REAL_OTHER_SOURCE)
        monkeypatch.setattr(project, "_direct_url", lambda: {
            "url": project.PROJECT_URL, "vcs_info": vcs})
        assert project.program_commit() == commit


def test_the_rule_names_what_a_helper_runs():
    """Each file of the package a helper's commands load is in the rule, or
    is one of those the whole package shares."""
    code = ("import sys\n"
            "from tigerharness.helpers import helper, moving, notebook\n"
            "from tigerharness.helpers.tool import HELPER\n"
            "HELPER.keeps('x')\n"
            "print(*(m.__file__ for n, m in sys.modules.items()"
            " if n.startswith('tigerharness')), sep='\\n')")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, check=True)
    top = Path(helper.__file__).parents[3]
    files = {str(Path(f).relative_to(top)) for f in done.stdout.split()}
    shared = {f for f in files if not f.startswith(
        "src/tigerharness/helpers/")} - set(version.PROGRAM)
    assert {f for f in files if "/helpers/" in f} <= set(version.PROGRAM) | {
        "src/tigerharness/helpers/__init__.py"}
    assert "src/tigerharness/usage_guard.py" not in shared
    assert not [f for f in shared if f.endswith(("/helper.py",
                                                 "/sandbox.py",
                                                 "/wait_loop.py"))]
    for name in version.PROGRAM:
        assert (top / name).is_file(), name


class TestUpdateAll:
    """``helper update --all`` as a person runs it: its script runs for
    real, with stand-ins for the programs it calls."""

    @pytest.fixture
    def programs(self, tmp_path, monkeypatch) -> Path:
        """``uv``, ``tigerharness`` and ``tmux`` that note what they were
        asked, and fail when a file of that name says so."""
        folder = tmp_path / "programs"
        folder.mkdir()
        for name in ("uv", "tigerharness", "tmux", "helper-up"):
            tool = folder / name
            tool.write_text(
                # Not echo: Ubuntu's sh makes a line end of \\n in a name.
                "#!/bin/sh\nprintf '%s\\n' "
                f'"{name} $*|$PWD|$GH_CONFIG_DIR" >> '
                f'{folder}/log\n[ ! -e "{folder}/fail-{name}-$2" ] && '
                f'[ ! -e "{folder}/fail-{name}-$2-$3" ]\n')
            tool.chmod(0o755)
        (folder / "fail-tmux--t").touch()  # no session of that name
        monkeypatch.setattr(helper, "program_path",
                            lambda: str(folder / "tigerharness"))
        monkeypatch.setattr(helper, "install_problem", lambda clone: "")
        return folder

    def go(self, fake, trust, programs, monkeypatch, *, path=None, **kw):
        """The command's exit code and words, then its script's."""
        monkeypatch.setattr(project, "trust_file", lambda *a, **k: trust)
        monkeypatch.chdir(notebook.clone_root())
        ran = []

        def execv(program, argv, env):
            ran.append(subprocess.run([program, *argv[1:]], env=env,
                                      capture_output=True, text=True))
        out = io.StringIO()
        kw.setdefault("terminal", lambda: True)
        kw.setdefault("token", lambda: TOKEN)
        code = helper.main(
            ["update", "--all"], out=out, api=fake.url, execv=execv,
            env={"PATH": path or f"{programs}:/usr/bin:/bin:"
                 + os.environ["PATH"]}, **kw)
        return code, out.getvalue(), ran[0] if ran else None

    def log(self, programs) -> list[str]:
        try:
            return (programs / "log").read_text().splitlines()
        except FileNotFoundError:
            return []

    def test_the_four_steps_in_the_pages_order(self, bot, trust, clone,
                                               programs, monkeypatch):
        settings = notebook.settings_path(clone)
        settings.write_text(json.dumps({
            **json.loads(settings.read_text()),
            "env": {"GH_CONFIG_DIR": "/the/helpers"}}))
        _code, out, ran = self.go(bot, trust, programs, monkeypatch)
        assert out == "" and ran.returncode == 0, ran.stderr
        assert self.log(programs) == [f"{line}|/the/helpers" for line in (
            f"tmux has-session -t ={clone.name}|{clone}",
            f"tigerharness helper update --program|{clone}",
            f"tigerharness helper update|{clone}",
            f"tigerharness helper setup --again|{clone}",
            f"helper-up {clone}|{clone}")]
        assert ran.stdout.count("== Step ") == 4

    def test_with_no_helper_up_it_starts_as_the_page_says(
            self, bot, trust, clone, programs, monkeypatch):
        (programs / "helper-up").unlink()
        _code, _out, ran = self.go(bot, trust, programs, monkeypatch)
        assert ran.returncode == 0
        assert self.log(programs)[-1].startswith(
            "tigerharness helper start --permission-mode auto start the "
            "helper loop|")

    @pytest.mark.parametrize("fails,step,calls", [
        ("tigerharness-update---program", 1, 2),
        ("tigerharness-update-", 2, 3),
        ("tigerharness-setup", 3, 4), ("helper-up-", 4, 5)])
    def test_the_first_that_fails_ends_it_and_says_what_to_do(
            self, bot, trust, clone, programs, monkeypatch, fails, step,
            calls):
        (programs / f"fail-{fails}").touch()
        _code, _out, ran = self.go(bot, trust, programs, monkeypatch)
        assert ran.returncode == 1 and len(self.log(programs)) == calls
        assert f"STOPPED at step {step} of 4." in ran.stderr
        assert step == 4 or (f"Then run it again:\n  cd {clone} && "
                             f"tigerharness helper update --all") in ran.stderr
        assert step != 1 or helper.INSTALL in ran.stderr

    @pytest.mark.parametrize("fails", [
        "tigerharness-update---program", "tigerharness-update-",
        "tigerharness-setup"])
    @pytest.mark.parametrize("name", [
        "Kim's Tiger Harness", 'a "b" $HOME `id` \\n %s'])
    def test_the_line_to_run_again_works_in_any_folder(
            self, bot, trust, clone, programs, monkeypatch, tmp_path, fails,
            name):
        odd = tmp_path / name
        clone.rename(odd)
        monkeypatch.setattr(notebook, "clone_root", lambda run=None: odd)
        (programs / f"fail-{fails}").touch()
        _code, _out, ran = self.go(bot, trust, programs, monkeypatch)
        again = ran.stderr.split("Then run it again:\n")[1].splitlines()[0]
        (programs / "log").unlink()
        (programs / f"fail-{fails}").unlink()
        subprocess.run(["/bin/sh", "-c", again], check=True, cwd="/", env={
            "PATH": f"{programs}:{os.environ['PATH']}"})
        assert self.log(programs) == [
            f"tigerharness helper update --all|{odd}|"]

    def test_a_helper_still_open_in_tmux_stops_it(
            self, bot, trust, clone, programs, monkeypatch):
        (programs / "fail-tmux--t").unlink()
        _code, _out, ran = self.go(bot, trust, programs, monkeypatch)
        assert ran.returncode == 1 and "still open" in ran.stderr
        assert len(self.log(programs)) == 1

    def refused(self, *args, **kw) -> str:
        code, out, ran = self.go(*args, **kw)
        assert code == helper.REFUSED and ran is None
        assert "Nothing was done." in out and self.log(args[2]) == []
        return out

    def test_only_a_person_in_a_terminal(self, bot, trust, clone, programs,
                                         monkeypatch):
        assert "in a terminal" in self.refused(
            bot, trust, programs, monkeypatch, terminal=lambda: False)

    def test_not_while_a_wait_runs(self, bot, trust, clone, programs,
                                   monkeypatch):
        with helper._lock(trust.with_name("helper.lock")):
            assert "still runs" in self.refused(bot, trust, programs,
                                                monkeypatch)

    def test_not_while_an_order_is_in_progress(self, bot, trust, clone,
                                               programs, monkeypatch):
        bot.issue(ISSUE, OPERATOR[0],
                  f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n{ORDER_END}")
        bot.comment(ISSUE, BOT[0], mark(TAKEN_HEAD, "Sai"))
        lease = helper.lease_path(trust.with_name("working"), ISSUE)
        lease.parent.mkdir()
        # Its session is gone: the order stands all the same.
        helper.write_lease(lease, {"issue": ISSUE, "take": 1, "seen": True,
                                   "pid": dead_pid()})
        said = self.refused(bot, trust, programs, monkeypatch)
        assert f"in issue #{ISSUE}." in said
        assert f"helper return {ISSUE} --why" in said
        lease.write_text("{")
        assert "cannot be read" in self.refused(bot, trust, programs,
                                                monkeypatch)
        # Given back, it holds nothing.
        helper.write_lease(lease, {"issue": ISSUE, "take": 1})
        bot.comment(ISSUE, BOT[0], mark(RETURNED_HEAD, "Sai"))
        assert self.go(bot, trust, programs, monkeypatch)[2].returncode == 0

    def test_not_from_a_clones_own_install(self, bot, trust, clone, programs,
                                           monkeypatch):
        monkeypatch.setattr(helper, "install_problem", lambda clone: "Bad.")
        assert self.refused(bot, trust, programs, monkeypatch).startswith(
            "Bad.")

    def test_not_without_uv(self, bot, trust, clone, programs, monkeypatch,
                            tmp_path):
        monkeypatch.setattr("tigerharness.helpers.github.real_home",
                            lambda: tmp_path)
        assert "`uv` is not found" in self.refused(
            bot, trust, programs, monkeypatch, path=str(tmp_path / "none"))

    def test_it_signs_in_as_the_helper(self, bot, trust, clone, programs,
                                       monkeypatch, tmp_path):
        """The terminal need not name the helper's GitHub sign-in."""
        settings = notebook.settings_path(clone)
        settings.write_text(json.dumps({"env": {"GH_CONFIG_DIR": "/its"}}))
        seen = []

        def run(argv, **kw):
            seen.append((argv, kw["env"]["GH_CONFIG_DIR"]))
            return subprocess.CompletedProcess(argv, 0, TOKEN, "")
        monkeypatch.setattr(helper, "partial",
                            lambda real, env: lambda argv, **kw: run(
                                argv, env=env, **kw))
        assert self.go(bot, trust, programs, monkeypatch,
                       token=helper.gh_token)[2].returncode == 0
        assert seen == [(["gh", "auth", "token", "--hostname", "github.com"],
                         "/its")]


class TestSetupAgain:
    def setup(self, fake, trust, monkeypatch, *argv, ask=lambda q: "y"):
        monkeypatch.setattr(helper, "install_problem", lambda clone: "")
        out = io.StringIO()
        code = helper.main(
            ["--config", str(trust), "setup", *argv], env={}, out=out,
            api=fake.url, token=lambda: TOKEN, ask=ask,
            terminal=lambda: True, clone=notebook.clone_root, mac=False)
        return code, out.getvalue()

    def test_it_keeps_what_the_trust_file_says(self, bot, trust, clone,
                                               monkeypatch):
        write_config(trust, replace(load_config(trust), base="release",
                                    every_minutes=15,
                                    usage_lines=(("5-hour", 40),
                                                 ("weekly", 70))))
        before = load_config(trust)
        code, out = self.setup(bot, trust, monkeypatch, "--again")
        assert code == 0, out
        assert load_config(trust) == before
        assert "a-stranger (account 666)" in out

    def test_a_login_not_the_helpers_alone_ends_the_update_there(
            self, bot, trust, clone, monkeypatch):
        """Said again, or never said: that is asked each time."""
        for extra in (("--ask-again",), ()):
            code, out = self.setup(bot, trust, monkeypatch, "--again", *extra,
                                   ask=lambda q: "n" if "alone" in q else "y")
            assert code == helper.REFUSED
            assert "would take no work order" in out
            assert load_config(trust).login == ""

    def test_without_it_the_names_are_needed(self, bot, trust, clone,
                                             monkeypatch):
        code, out = self.setup(bot, trust, monkeypatch, "--name", "Sai")
        assert code == helper.REFUSED and "--again" in out
