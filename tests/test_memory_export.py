"""Tests for ``tigerharness memory export`` (ADR 0014, phase 6, C6.1).

The fixture team under ``tests/fixtures/memory_export`` holds entries
copied from real persona stores and anonymized, with the exact store
shape kept (see its README). Every test copies it into ``tmp_path`` first,
so nothing here writes next to the fixture.
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
from pathlib import Path

import pytest
import yaml

from tigerharness import memory_export as mx
from tigerharness.cli import main as cli_main

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "memory_export"
TODAY = "2026-12-08"
SEP = "<!-- tiger-memory-entry -->"


@pytest.fixture
def team(tmp_path: Path) -> Path:
    dest = tmp_path / "team"
    shutil.copytree(FIXTURE, dest)
    return dest


def _args(team_dir: Path, **kw) -> argparse.Namespace:
    base = {"team_dir": team_dir, "persona": None, "out": None,
            "dry_run": False, "format": "text"}
    base.update(kw)
    return argparse.Namespace(**base)


def _run(team_dir: Path, **kw) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = mx.run_export(_args(team_dir, **kw), today=TODAY,
                         stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _frontmatter(text: str) -> dict:
    assert text.startswith("---\n")
    end = text.index("\n---\n", 4)
    return yaml.safe_load(text[4:end])


def _block(fm: dict, body: str) -> str:
    return "---\n" + yaml.safe_dump(fm, sort_keys=False) + "---\n" + body + "\n"


def _store(*blocks: str) -> str:
    return f"\n{SEP}\n".join(blocks)


def _mr(id_: str, text: str, kind: str = "operator_explicit",
        repeat: int = 1, last: str = "2026-06-01T00:00:00Z") -> str:
    return _block({"id": id_, "store": "must_remember",
                   "created_at": "2026-06-01T00:00:00Z", "last_used": last,
                   "source": "pin", "kind": kind, "repeat_count": repeat}, text)


def _topic(id_: str, name: str, slug: str, summary: str = "s",
           body: str = "## 2026-06-01\n- fact") -> str:
    return _block({"id": id_, "store": "topics",
                   "created_at": "2026-06-01T00:00:00Z",
                   "last_used": "2026-06-01T00:00:00Z", "source": "extract",
                   "name": name, "slug": slug, "summary": summary,
                   "touch_count": 1}, body)


def _persona(team_dir: Path, name: str, **stores: str) -> Path:
    journal = team_dir / "memories" / name / "journal"
    journal.mkdir(parents=True, exist_ok=True)
    for store, text in stores.items():
        (journal / f"{store}.md").write_text(text, encoding="utf-8")
    return journal


# ---------------------------------------------------------------------------
# The fixture team, end to end
# ---------------------------------------------------------------------------

CHIEF_MEMORY = """\
# Chief memory

Store data runs through 2026-08-17, the date of its newest entry.

Exported 2026-12-08 by `tigerharness memory export` from tiger-memory `memories/Chief/journal/`:
6 must-remember entries (3 Operator directives), 2 skills, 2 topics. Uncurated: review before
trusting. Merge, reword or delete these notes, and check a fact against the journal and
`git log` before relying on it. The directives are listed newest first: an older one may be
superseded by a newer one listed above it.

## Operator directives

Newest first, by the day each was first recorded. Every must-remember entry, these included, is
in [must-remember.md](must-remember.md).

- Operator consolidates work to one branch and pushes; Operator opens and merges the PR — Chief does not push to main. (seen 9 times, 2026-06-18 to 2026-08-17)
- Operator: "Please do as much as possible, I will only handle things you don't have permissions." (seen once, 2026-06-18)
- Every Operator-facing summary must be short and plain; scoped to Operator-facing messages, not deep technical files. (seen 8 times, 2026-06-11 to 2026-08-03)

## Notes

- [Must-remember](must-remember.md) — 6 entries: 3 Operator directives, 1 preference, 1 decision, 1 incident
- [Skills](skills.md) — 2 learned procedures, each with the situation it is for
- [Logging and self-diagnosis](topic-logging-and-self-diagnosis.md) — A/B logger audit test, caplog families, cold-session self-diagnosis.
- [Review playbook](topic-review-playbook.md) — Design and evolution of the review playbook — header contract, seat structure, failure handling, compile behavior.
"""


class TestFixtureTeam:
    def test_writes_every_persona_with_a_store(self, team: Path, tmp_path):
        out = tmp_path / "out"
        code, stdout, _ = _run(team, out=out)
        assert code == mx.EXIT_OK
        assert sorted(p.name for p in out.iterdir()) == ["Chief", "Scout"]
        assert sorted(p.name for p in (out / "Chief").iterdir()) == [
            "MEMORY.md", "must-remember.md", "skills.md",
            "topic-logging-and-self-diagnosis.md", "topic-review-playbook.md"]
        assert sorted(p.name for p in (out / "Scout").iterdir()) == [
            "MEMORY.md", "must-remember.md"]
        assert (f"Chief: wrote 5 files to {out / 'Chief'}; MEMORY.md 25 lines"
                in stdout)
        assert "6 must-remember (3 directives), 2 skills, 2 topics" in stdout
        assert "1 must-remember (0 directives), 0 skills, 0 topics" in stdout
        assert "uncurated: review each one" in stdout

    def test_memory_md_is_the_index_with_directives_inline(self, team, tmp_path):
        out = tmp_path / "out"
        _run(team, out=out)
        assert (out / "Chief" / "MEMORY.md").read_text() == CHIEF_MEMORY

    def test_ignored_files_never_reach_the_notebook(self, team, tmp_path):
        """``*.forgotten.md``, ``briefing/``, staging, ``.state.json`` and
        the ``team/`` event log are not stores."""
        out = tmp_path / "out"
        _run(team, out=out)
        exported = "".join(p.read_text() for p in out.rglob("*.md"))
        for marker in ("FORGOTTEN-MARKER", "BRIEFING-MARKER",
                       "STAGING-MARKER", "EVENTS-MARKER", "last_op"):
            assert marker not in exported
        assert not (out / "team").exists()

    def test_note_files_carry_the_trial_frontmatter(self, team, tmp_path):
        out = tmp_path / "out"
        _run(team, out=out)
        chief = out / "Chief"
        assert _frontmatter((chief / "must-remember.md").read_text()) == {
            "name": "must-remember",
            "description": "Every must-remember entry exported from "
                           "tiger-memory, by kind: 3 Operator directives, 1 "
                           "preference, 1 decision, 1 incident",
            "metadata": {"type": "feedback"}}
        assert _frontmatter((chief / "skills.md").read_text())["metadata"] == {
            "type": "feedback"}
        topic = (chief / "topic-review-playbook.md").read_text()
        # The folded summary is one line again.
        assert _frontmatter(topic) == {
            "name": "topic-review-playbook",
            "description": "Design and evolution of the review playbook — "
                           "header contract, seat structure, failure "
                           "handling, compile behavior.",
            "metadata": {"type": "project"}}
        assert topic.startswith("---\nname: topic-review-playbook\n")

    def test_must_remember_groups_by_kind(self, team, tmp_path):
        out = tmp_path / "out"
        _run(team, out=out)
        text = (out / "Chief" / "must-remember.md").read_text()
        headings = [line for line in text.splitlines()
                    if line.startswith("## ")]
        assert headings == ["## Operator directives", "## Preferences",
                            "## Decisions", "## Incidents"]
        assert ("- A stale lockfile once blocked every drive for a day; check "
                "the holder's pid before assuming a crash. (seen 3 times, "
                "2026-07-02 to 2026-07-30, from extract)") in text
        # The legacy owner_explicit kind is an Operator directive.
        directives = text.split("## Operator directives")[1].split("## ")[0]
        assert "Chief does not push to main" in directives

    def test_skills_keep_the_folded_procedure_whole(self, team, tmp_path):
        out = tmp_path / "out"
        _run(team, out=out)
        text = (out / "Chief" / "skills.md").read_text()
        assert text.index("## Prove a new guard can fail") < text.index(
            "## Scope-honest operator reporting")
        assert ("**When:** Summarizing a finished change for Operator "
                "sign-off\n\nTag every change with its in-scope rationale; "
                "ship an explicit NOT-changed list plus a diff-hunk audit "
                "accounting for every hunk.") in text
        assert "what changed, why it's safe, then the one decision" in text
        assert "_Learned 2026-07-23, last used 2026-07-23._" in text
        # Body equals procedure: written once.
        assert text.count("Run it against a deliberately broken state") == 1

    def test_topic_keeps_its_dated_body(self, team, tmp_path):
        out = tmp_path / "out"
        _run(team, out=out)
        text = (out / "Chief" / "topic-logging-and-self-diagnosis.md").read_text()
        assert text.endswith(
            "## 2026-08-02\n- The logging audit makes the allowlist "
            "self-enforcing; editing an allowlisted module fails the suite "
            "with fix instructions.\n\n## 2026-08-13\n- Creating a new module "
            "forces a classification that the audit enforces.\n")
        assert ("Topic `logging-and-self-diagnosis`: touched 3 times, "
                "2026-08-02 to 2026-08-13.") in " ".join(text.split())

    def test_a_persona_without_directives_says_so(self, team, tmp_path):
        out = tmp_path / "out"
        _run(team, out=out)
        text = (out / "Scout" / "MEMORY.md").read_text()
        assert "## Operator directives\n\nNone in the store.\n" in text
        assert ("- [Must-remember](must-remember.md) — 1 entry: 1 decision"
                in text)

    def test_output_is_deterministic(self, team, tmp_path):
        """Same store and date, same bytes; the store's own order does not
        matter."""
        _run(team, out=tmp_path / "a")
        mr = team / "memories" / "Chief" / "journal" / "must_remember.md"
        blocks = mr.read_text().split(f"\n{SEP}\n")
        mr.write_text(f"\n{SEP}\n".join(reversed(blocks)))
        _run(team, out=tmp_path / "b")
        a = {p.relative_to(tmp_path / "a"): p.read_bytes()
             for p in (tmp_path / "a").rglob("*") if p.is_file()}
        b = {p.relative_to(tmp_path / "b"): p.read_bytes()
             for p in (tmp_path / "b").rglob("*") if p.is_file()}
        assert len(a) == 7 and a == b


# ---------------------------------------------------------------------------
# Reading the store format
# ---------------------------------------------------------------------------

class TestReadStore:
    def test_missing_file_is_an_empty_store(self, tmp_path):
        read = mx.read_store(tmp_path / "none.md", "skills", yaml)
        assert read.entries == [] and read.skipped == 0

    def test_whitespace_only_file_is_empty(self, tmp_path):
        path = tmp_path / "skills.md"
        path.write_text("\n\n")
        assert mx.read_store(path, "skills", yaml).entries == []

    def test_unreadable_blocks_are_counted_not_fatal(self, tmp_path):
        path = tmp_path / "must_remember.md"
        path.write_text(_store(
            "no frontmatter here",
            "---\nid: x\nkind: [unclosed\n---\nbody",
            "---\n- a list\n---\nbody",
            "---\nid: never-closed\n",
            "---\nid: empty\nkind: decision\n---\n   ",
            _mr("good", "kept", kind="decision"),
        ))
        read = mx.read_store(path, "must_remember", yaml)
        assert [e.id for e in read.entries] == ["good"]
        assert read.skipped == 5

    def test_non_utf8_bytes_are_replaced_and_flagged(self, tmp_path):
        path = tmp_path / "must_remember.md"
        path.write_bytes(_mr("a", "caf\xe9").encode("latin-1"))
        read = mx.read_store(path, "must_remember", yaml)
        assert read.replaced_bytes is True
        assert read.entries[0].text == "caf�"

    def test_escaped_separator_in_a_body_is_restored(self, tmp_path):
        path = tmp_path / "must_remember.md"
        path.write_text(_mr("a", f"before\n\\{SEP}\nafter\n\\not-a-sep"))
        (entry,) = mx.read_store(path, "must_remember", yaml).entries
        assert entry.text == f"before\n{SEP}\nafter\n\\not-a-sep"

    def test_field_values_are_read_leniently(self, tmp_path):
        """Unquoted YAML dates become ISO strings; a bad or boolean number
        falls back to the default; a missing kind is a preference."""
        path = tmp_path / "must_remember.md"
        path.write_text(_store(
            "---\nid: d\ncreated_at: 2026-06-11\nlast_used: "
            "2026-06-12 10:00:00\nkind: decision\nrepeat_count: lots\n---\nx",
            "---\nid: e\nrepeat_count: true\n---\ny",
        ))
        read = mx.read_store(path, "must_remember", yaml)
        d, e = read.entries
        assert (d.created_at, d.last_used, d.repeat_count) == (
            "2026-06-11", "2026-06-12T10:00:00", 1)
        assert (e.kind, e.repeat_count, e.created_at) == ("preference", 1, "")
        assert read.warnings == [
            "entry d: repeat_count 'lots' is not a count; treated as missing",
            "entry e: repeat_count True is not a count; treated as missing"]

    def test_skill_and_topic_need_something_to_show(self, tmp_path):
        skills = tmp_path / "skills.md"
        skills.write_text(_store("---\nid: s\nusage_count: 2\n---\n",
                                 "---\nid: t\nname: Named\n---\n"))
        read = mx.read_store(skills, "skills", yaml)
        assert [e.id for e in read.entries] == ["t"] and read.skipped == 1
        topics = tmp_path / "topics.md"
        topics.write_text(_store("---\nid: u\ntouch_count: 2\n---\n",
                                 "---\nid: v\nslug: only-slug\n---\n"))
        read = mx.read_store(topics, "topics", yaml)
        assert [e.id for e in read.entries] == ["v"] and read.skipped == 1


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _entry(**kw) -> mx.Entry:
    base = {"id": "x", "text": "t", "created_at": "2026-06-01T00:00:00Z",
            "last_used": "2026-06-02T00:00:00Z", "source": "pin"}
    base.update(kw)
    return mx.Entry(**base)


class TestRender:
    def test_directives_past_the_cap_stay_in_must_remember(self):
        directives = [_entry(id=f"d{i:03}", text=f"directive {i}",
                             kind="operator_explicit", repeat_count=200 - i)
                      for i in range(mx.DIRECTIVE_CAP + 5)]
        book = mx.render_notebook("Chief", {"must_remember": directives},
                                  today=TODAY, yaml=yaml)
        memory = book.memory_md
        assert "- directive 119 (seen 81 times" in memory
        assert "directive 120" not in memory
        assert ("- 5 more, older: see [must-remember.md]"
                "(must-remember.md).") in memory
        assert "directive 124" in book.files["must-remember.md"]
        assert book.warnings == [
            "Chief: 125 Operator directives; MEMORY.md lists the newest 120, "
            "the other 5 are only in must-remember.md"]

    def test_warns_when_memory_md_would_not_load_whole(self):
        topics = [_entry(id=f"t{i:03}", name=f"Topic {i}", slug=f"topic-{i}",
                         summary="s") for i in range(mx.MEMORY_MAX_LINES)]
        book = mx.render_notebook("Chief", {"topics": topics},
                                  today=TODAY, yaml=yaml)
        lines = book.memory_md.count("\n")
        assert lines > mx.MEMORY_MAX_LINES
        assert book.warnings == [
            f"Chief: MEMORY.md is {lines} lines, "
            f"{len(book.memory_md.encode())} bytes; Claude Code loads only "
            f"the first 200 lines or 25 KB. Trim it before relying on it"]
        big = [_entry(id=f"b{i}", kind="operator_explicit", text="x" * 2000)
               for i in range(13)]
        book = mx.render_notebook("Chief", {"must_remember": big},
                                  today=TODAY, yaml=yaml)
        assert book.memory_md.count("\n") < mx.MEMORY_MAX_LINES
        assert "25 KB" in book.warnings[0]

    def test_only_directives_still_has_an_index(self):
        book = mx.render_notebook(
            "Chief", {"must_remember": [_entry(kind="operator_explicit")]},
            today=TODAY, yaml=yaml)
        assert "- [Must-remember](must-remember.md) — 1 entry: 1 Operator " \
               "directive" in book.memory_md

    def test_topic_slugs_are_safe_unique_file_names(self):
        topics = [
            _entry(id="a", name="Escape", slug="../../etc/passwd"),
            _entry(id="b", name="Twin", slug="twin"),
            _entry(id="c", name="Twin", slug="twin"),
            _entry(id="d", name="", slug="", summary="", text="body only"),
            _entry(id="e", name="L" * 200, slug=""),
            _entry(id="f", name="!!!", slug=""),
        ]
        book = mx.render_notebook("Chief", {"topics": topics},
                                  today=TODAY, yaml=yaml)
        names = [n for n in book.files if n.startswith("topic-")]
        assert sorted(names) == sorted([
            "topic-etc-passwd.md", "topic-twin.md", "topic-twin-2.md",
            "topic-untitled.md", "topic-untitled-2.md",
            f"topic-{'l' * 80}.md"])
        assert all("/" not in n for n in names)
        untitled = book.files["topic-untitled.md"]
        # Ordered by slug-or-name: the nameless topic sorts before "!!!".
        assert _frontmatter(untitled)["description"] == (
            "Topic untitled, exported from tiger-memory")
        assert "body only" in untitled
        assert "no summary in the store" in book.memory_md

    def test_topic_without_summary_or_body(self):
        book = mx.render_notebook(
            "Chief", {"topics": [_entry(name="Bare", slug="bare", summary="",
                                        text="", created_at="", last_used="")]},
            today=TODAY, yaml=yaml)
        text = book.files["topic-bare.md"]
        assert _frontmatter(text)["description"] == (
            "Topic Bare, exported from tiger-memory")
        assert text.endswith("Topic `bare`: touched once, undated.\n")

    def test_skill_variants(self):
        skills = [
            _entry(id="a", name="Both", trigger="", procedure="Proc.",
                   text="Different body.", usage_count=2),
            _entry(id="b", name="", trigger="t", procedure="", text="Only body.",
                   created_at="", last_used=""),
        ]
        text = mx.render_notebook("Chief", {"skills": skills}, today=TODAY,
                                  yaml=yaml).files["skills.md"]
        assert "## Both\n\nProc.\n\nDifferent body.\n\n_Learned 2026-06-01, " \
               "last used 2026-06-02, used 2 times._" in text
        assert "## Unnamed skill\n\n**When:** t\n\nOnly body.\n\n_Learned " \
               "undated, last used undated._" in text

    def test_unknown_kind_gets_its_own_section(self):
        must = [_entry(id="a", kind="hunch"), _entry(id="b", kind="decision")]
        book = mx.render_notebook("Chief", {"must_remember": must},
                                  today=TODAY, yaml=yaml)
        text = book.files["must-remember.md"]
        assert text.index("## Decisions") < text.index("## Other: hunch")
        assert "1 hunch entry" in text
        assert "(seen once, 2026-06-01 to 2026-06-02, from pin)" in text
        undated = mx.render_notebook(
            "Chief", {"must_remember": [_entry(source="", created_at="",
                                               last_used="",
                                               kind="operator_explicit")]},
            today=TODAY, yaml=yaml)
        assert "- t (seen once, undated)" in undated.files["must-remember.md"]
        assert "- t (seen once, undated)" in undated.memory_md

    def test_paragraphs_never_break_a_code_span(self):
        text = "word " * 17 + "`a code span with spaces` and more words"
        lines = mx._paragraph(text)
        assert any("`a code span with spaces`" in line for line in lines)


# ---------------------------------------------------------------------------
# Never overwrite, failures, exit codes
# ---------------------------------------------------------------------------

class TestNeverOverwrite:
    def test_default_out_skips_a_seeded_notebook(self, team):
        seeded = team / ".claude" / "agent-memory" / "Chief"
        seeded.mkdir(parents=True)
        (seeded / "MEMORY.md").write_text("# hand-seeded\n")
        code, stdout, _ = _run(team)
        assert code == mx.EXIT_OK
        assert (seeded / "MEMORY.md").read_text() == "# hand-seeded\n"
        assert sorted(p.name for p in seeded.iterdir()) == ["MEMORY.md"]
        assert (f"Chief: skipped, {seeded} is not empty; export it elsewhere "
                f"with --out (MEMORY.md 25 lines") in stdout
        assert (team / ".claude" / "agent-memory" / "Scout" / "MEMORY.md"
                ).is_file()

    def test_an_empty_folder_is_written_into(self, team, tmp_path):
        (tmp_path / "out" / "Chief").mkdir(parents=True)
        code, _, _ = _run(team, out=tmp_path / "out")
        assert code == mx.EXIT_OK
        assert (tmp_path / "out" / "Chief" / "MEMORY.md").is_file()

    def test_a_file_or_dangling_link_in_the_way_is_skipped(self, team, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        (out / "Chief").write_text("not a folder")
        (out / "Scout").symlink_to(tmp_path / "nowhere")
        code, stdout, _ = _run(team, out=out)
        assert code == mx.EXIT_OK
        assert f"{out / 'Chief'} exists and is not a folder" in stdout
        assert f"{out / 'Scout'} is a symlink" in stdout
        assert not (tmp_path / "nowhere").exists()

    def test_a_file_appearing_mid_write_fails_without_memory_md(
        self, team, tmp_path, monkeypatch,
    ):
        """O_EXCL: a file that appears between the check and the write is
        never overwritten; the folder is left without MEMORY.md."""
        out = tmp_path / "out"
        (out / "Chief").mkdir(parents=True)
        (out / "Chief" / "skills.md").write_text("someone else's\n")
        monkeypatch.setattr(mx, "_folder_state", lambda folder, team: None)
        code, stdout, _ = _run(team, out=out, persona=["Chief"])
        assert code == mx.EXIT_FAILED
        assert (out / "Chief" / "skills.md").read_text() == "someone else's\n"
        assert not (out / "Chief" / "MEMORY.md").exists()
        assert sorted(p.name for p in (out / "Chief").iterdir()) == [
            "must-remember.md", "skills.md"]  # no temp file left behind
        assert "Chief: failed after 1 files" in stdout
        assert (f"error: Chief: cannot write {out / 'Chief' / 'skills.md'} "
                f"(File exists); {out / 'Chief'} is partial and has no "
                f"MEMORY.md: remove it and run again") in stdout

    def test_folder_that_cannot_be_checked(self, team, tmp_path, monkeypatch):
        def _denied(folder, team):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(mx, "_folder_state", _denied)
        code, stdout, _ = _run(team, out=tmp_path / "out", persona=["Scout"])
        assert code == mx.EXIT_FAILED
        assert (f"error: Scout: cannot check {tmp_path / 'out' / 'Scout'} "
                f"(Permission denied)") in stdout
        assert "could not be checked; export it elsewhere" in stdout
        assert not (tmp_path / "out").exists()


class TestFailuresAndExitCodes:
    def test_an_unreadable_store_is_named_and_the_rest_written(
        self, team, tmp_path, monkeypatch,
    ):
        real = Path.read_bytes

        def _read(self):
            if self.name == "skills.md":
                raise PermissionError(13, "Permission denied")
            return real(self)

        monkeypatch.setattr(Path, "read_bytes", _read)
        out = tmp_path / "out"
        code, stdout, _ = _run(team, out=out)
        assert code == mx.EXIT_FAILED
        skills = team / "memories" / "Chief" / "journal" / "skills.md"
        assert (f"error: Chief: cannot read {skills} (Permission denied); "
                f"exported without it") in stdout
        assert sorted(p.name for p in (out / "Chief").iterdir()) == [
            "MEMORY.md", "must-remember.md",
            "topic-logging-and-self-diagnosis.md", "topic-review-playbook.md"]

    def test_warnings_for_skipped_blocks_and_bad_bytes(self, team, tmp_path):
        journal = _persona(team, "Odd")
        (journal / "must_remember.md").write_bytes(
            (_store(_mr("a", "caf\xe9"), "junk")).encode("latin-1"))
        code, stdout, _ = _run(team, out=tmp_path / "out", persona=["Odd"])
        assert code == mx.EXIT_OK
        assert ("warning: Odd: must_remember.md: skipped 1 block with no "
                "readable entry") in stdout
        assert ("warning: Odd: must_remember.md has bytes that are not "
                "UTF-8") in stdout

    def test_a_persona_with_no_entries_writes_nothing(self, team, tmp_path):
        _persona(team, "Blank", skills="")
        code, stdout, _ = _run(team, out=tmp_path / "out", persona=["Blank"])
        assert code == mx.EXIT_OK
        assert "Blank: nothing to export: the stores hold no entries" in stdout
        assert not (tmp_path / "out").exists()
        assert "uncurated" not in stdout

    def test_dry_run_writes_nothing(self, team, tmp_path):
        code, stdout, _ = _run(team, out=tmp_path / "out", dry_run=True)
        assert code == mx.EXIT_OK
        assert not (tmp_path / "out").exists()
        assert "(dry run: nothing is written)" in stdout
        assert f"Chief: would write 5 files to {tmp_path / 'out' / 'Chief'}" \
            in stdout

    def test_json_report(self, team, tmp_path):
        code, stdout, _ = _run(team, out=tmp_path / "out", format="json",
                               persona=["Scout"])
        report = json.loads(stdout)
        assert code == report["exit_code"] == mx.EXIT_OK
        assert report["dry_run"] is False and report["notes"] == []
        (scout,) = report["personas"]
        assert scout["status"] == "written"
        assert scout["files"] == ["must-remember.md", "MEMORY.md"]
        assert scout["counts"] == {"must_remember": 1, "directives": 0,
                                   "skills": 0, "topics": 0}
        assert scout["memory_md"]["lines"] == (
            tmp_path / "out" / "Scout" / "MEMORY.md").read_text().count("\n")

    def test_pyyaml_missing_is_a_usage_error(self, team, monkeypatch):
        monkeypatch.setitem(__import__("sys").modules, "yaml", None)
        code, stdout, stderr = _run(team)
        assert code == mx.EXIT_USAGE and stdout == ""
        assert "PyYAML, which is not installed" in stderr

    def test_no_memories_folder(self, tmp_path):
        code, _, stderr = _run(tmp_path)
        assert code == mx.EXIT_USAGE
        assert f"{tmp_path} has no memories/ folder" in stderr

    def test_persona_flags_are_checked_sorted_and_deduplicated(
        self, team, tmp_path,
    ):
        code, _, stderr = _run(team, persona=["../Chief"])
        assert code == mx.EXIT_USAGE and "--persona '../Chief'" in stderr
        code, _, stderr = _run(team, persona=["team"])
        assert code == mx.EXIT_USAGE
        assert "--persona team: no store at" in stderr
        code, stdout, _ = _run(team, out=tmp_path / "out",
                               persona=["Scout", "Chief", "Scout"])
        assert code == mx.EXIT_OK
        assert stdout.index("Chief:") < stdout.index("Scout:")
        assert stdout.count("Scout:") == 1

    def test_discovery_notes_a_folder_with_a_bad_name(self, team, tmp_path):
        _persona(team, "has space", must_remember=_mr("a", "x"))
        code, stdout, _ = _run(team, out=tmp_path / "out")
        assert code == mx.EXIT_OK
        assert ("note: has space: skipped, a persona name uses only letters, "
                "digits, '-' and '_'. Rename this folder and the persona, "
                "then run again") in stdout
        assert not (tmp_path / "out" / "has space").exists()

    def test_the_team_event_log_is_named_not_lost_silently(
        self, team, tmp_path,
    ):
        """It sits in memories/, which a refresh says to delete."""
        note = "note: team/events.md, the team's event log, is not exported"
        _, stdout, _ = _run(team, out=tmp_path / "a")
        assert note in stdout
        (team / "memories" / "team" / "events.md").unlink()
        _, stdout, _ = _run(team, out=tmp_path / "b")
        assert note not in stdout

    def test_memories_that_cannot_be_listed(self, team, monkeypatch):
        def _denied(self):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(Path, "iterdir", _denied)
        code, _, stderr = _run(team)
        assert code == mx.EXIT_FAILED
        assert f"error: cannot list {team / 'memories'}" in stderr


class TestCli:
    def test_top_level_dispatch_and_help(self, team, tmp_path, capsys):
        out = tmp_path / "out"
        code = cli_main(["memory", "export", "--team-dir", str(team),
                         "--out", str(out), "--persona", "Scout"])
        assert code == mx.EXIT_OK
        assert (out / "Scout" / "MEMORY.md").is_file()
        assert "Scout: wrote 2 files" in capsys.readouterr().out
        cli_main(["--help"])
        assert "memory export" in capsys.readouterr().out

    def test_export_is_required(self, capsys):
        with pytest.raises(SystemExit) as exc:
            mx.main([])
        assert exc.value.code == mx.EXIT_USAGE

    def test_defaults_to_today_and_the_current_directory(
        self, team, monkeypatch, capsys,
    ):
        monkeypatch.chdir(team)
        assert mx.main(["export", "--dry-run", "--format", "json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["team_dir"] == str(team.resolve())
        assert report["out"] == str(team.resolve() / ".claude" / "agent-memory")


# ---------------------------------------------------------------------------
# Review fixes: line ends, metadata, counters, order, symlinks, whole files
# ---------------------------------------------------------------------------

class TestStoreHygiene:
    """X-5, X-8, X-9: a store saved oddly or holding odd metadata reads
    entry by entry, with a warning per field, and never aborts."""

    def test_crlf_and_lone_cr_stores_read_like_lf(self, tmp_path):
        lf = _store(_mr("a", "first\nline two"), _mr("b", "second"),
                    _topic("c", "Name", "slug"))
        reads = []
        for name, text in (("lf", lf), ("crlf", lf.replace("\n", "\r\n")),
                           ("cr", lf.replace("\n", "\r"))):
            path = tmp_path / f"{name}.md"
            path.write_bytes(text.encode("utf-8"))
            reads.append(mx.read_store(path, "must_remember", yaml))
        assert [e.id for e in reads[0].entries] == ["a", "b", "c"]
        assert reads[1].entries == reads[0].entries
        assert reads[2].entries == reads[0].entries
        assert reads[1].skipped == reads[2].skipped == 0
        assert reads[0].entries[0].text == "first\nline two"

    def test_bad_counters_are_missing_per_entry(self, tmp_path):
        path = tmp_path / "skills.md"
        path.write_text(_store(*(
            f"---\nid: s{i}\nname: n{i}\nusage_count: {value}\n---\nbody"
            for i, value in enumerate(
                [".inf", ".nan", '"7"', "10000001", "-1", "3.0", "[1, 2]"]))))
        read = mx.read_store(path, "skills", yaml)
        assert [e.usage_count for e in read.entries] == [0, 0, 0, 0, 0, 3, 0]
        assert read.warnings == [
            "entry s0: usage_count inf is not a count; treated as missing",
            "entry s1: usage_count nan is not a count; treated as missing",
            "entry s2: usage_count '7' is not a count; treated as missing",
            "entry s3: usage_count 10000001 is not a count; treated as "
            "missing",
            "entry s4: usage_count -1 is not a count; treated as missing",
            "entry s6: usage_count [1, 2] is not a count; treated as "
            "missing"]

    def test_non_scalar_metadata_is_flattened_in_a_fixed_order(
        self, tmp_path,
    ):
        path = tmp_path / "topics.md"
        path.write_text(_store(
            "---\nid: t\nname: [b, a]\nsummary: !!set {z: null, y: null}\n"
            "source: {k2: v2, k1: [x, y]}\nslug: s\n---\nbody",
            "---\nname: Unnamed\nslug: u\nkind: {a: 1}\n---\n",
        ))
        read = mx.read_store(path, "topics", yaml)
        t, u = read.entries
        assert (t.name, t.summary, t.source) == ("b, a", "y, z",
                                                 "k1: x, y, k2: v2")
        assert u.id == "" and u.name == "Unnamed"
        assert read.warnings == [
            "entry t: source is a map; flattened to one line of text",
            "entry t: name is a list; flattened to one line of text",
            "entry t: summary is a set; flattened to one line of text"]

    def test_bad_metadata_never_aborts_the_export(self, team, tmp_path):
        _persona(team, "Odd", must_remember=_store(
            "---\nid: o1\nkind: operator_explicit\nrepeat_count: .inf\n"
            "created_at: [2026]\n---\nkeep me",
            _mr("o2", "and me", repeat=2)))
        code, stdout, _ = _run(team, out=tmp_path / "out", persona=["Odd"])
        assert code == mx.EXIT_OK
        memory = (tmp_path / "out" / "Odd" / "MEMORY.md").read_text()
        assert "- keep me (seen once" in memory
        assert "- and me (seen 2 times" in memory
        assert ("warning: Odd: must_remember.md: entry o1: repeat_count inf "
                "is not a count; treated as missing") in stdout
        assert ("warning: Odd: must_remember.md: entry o1: created_at is a "
                "list; flattened to one line of text") in stdout


class TestInertMarkdown:
    """X-7: metadata lands in Markdown as one inert line."""

    def test_a_crafted_topic_name_and_kind_come_out_inert(self):
        topic = _entry(id="t", name="Guide](../../x/MEMORY.md) [real",
                       slug="", summary="# not a heading\n> nor a quote")
        must = [_entry(id="m", kind="hun\nch [x](y)", source="- not a list")]
        skill = _entry(id="s", name="> quoted", trigger="[t](u)",
                       procedure="p")
        book = mx.render_notebook(
            "Chief", {"topics": [topic], "must_remember": must,
                      "skills": [skill]}, today=TODAY, yaml=yaml)
        memory = book.memory_md
        filename = "topic-guide-x-memory-md-real.md"
        assert (f"- [Guide\\](../../x/MEMORY.md) \\[real]({filename}) — "
                f"\\# not a heading > nor a quote") in memory
        assert "](../../x/MEMORY.md)" not in memory.replace(
            "\\](../../x/MEMORY.md)", "")
        assert "1 hun ch \\[x\\](y) entry" in memory
        text = book.files["must-remember.md"]
        assert "\n## Other: hun ch \\[x\\](y)\n" in text
        assert ", from \\- not a list)" in text
        page = book.files[filename]
        assert page.split("\n---\n", 1)[1].lstrip("\n").startswith(
            "# Guide\\](../../x/MEMORY.md) \\[real\n")
        assert _frontmatter(page)["description"] == (
            "# not a heading > nor a quote")
        skills = book.files["skills.md"]
        assert "\n## \\> quoted\n" in skills
        assert "**When:** \\[t\\](u)" in skills

    def test_backslashes_are_escaped_first(self):
        assert mx._md("a\\[b") == "a\\\\\\[b"
        assert mx._md("  -x\n y ") == "\\-x y"


class TestNewestFirst:
    """P-2: newest directives first, so a newer rule sits above the rule
    it replaced; the header says how recent the store is."""

    def test_directives_by_first_recorded_then_repeats(self):
        must = [
            _entry(id="old", text="old rule", kind="operator_explicit",
                   created_at="2026-06-01", repeat_count=9),
            _entry(id="new", text="new rule", kind="operator_explicit",
                   created_at="2026-09-01", repeat_count=1),
            _entry(id="upd", text="updated only", kind="operator_explicit",
                   created_at="", updated_at="2026-08-01T00:00:00Z"),
            _entry(id="tie", text="tie, more repeats",
                   kind="operator_explicit", created_at="2026-09-01",
                   repeat_count=3),
            _entry(id="txt", text="free-text date", kind="operator_explicit",
                   created_at="June", last_used=""),
            _entry(id="none", text="undated", kind="operator_explicit",
                   created_at="", last_used=""),
        ]
        memory = mx.render_notebook("Chief", {"must_remember": must},
                                    today=TODAY, yaml=yaml).memory_md
        order = [line.split(" (seen")[0][2:] for line in memory.splitlines()
                 if line.startswith("- ") and "(seen" in line]
        # "June" is no date: it ties with the undated entry (then by id).
        assert order == ["tie, more repeats", "new rule", "updated only",
                         "old rule", "undated", "free-text date"]
        assert "- updated only (seen once, 2026-08-01 to 2026-06-02)" in memory
        assert ("an older one may be superseded by a newer one listed above "
                "it.") in memory.replace("\n", " ")

    @pytest.mark.parametrize("dates, mark, line", [
        ((), "", "Store data runs through an unknown date: no entry is "
                 "dated."),
        (("2026-06-01", "2026-07-04T10:00:00"), "",
         "Store data runs through 2026-07-04, the date of its newest entry."),
        (("2026-06-01",), "2026-12-08T00:25:19+00:00",
         "Store data runs through 2026-12-08, the last tiger-memory sweep."),
        (("2026-12-09",), "2026-12-08T00:25:19+00:00",
         "Store data runs through 2026-12-09, the date of its newest entry."),
        (("someday",), "not a time",
         "Store data runs through an unknown date: no entry is dated."),
    ])
    def test_the_data_through_line(self, dates, mark, line):
        must = [_entry(id=f"e{i}", created_at="", last_used=d)
                for i, d in enumerate(dates)] or [
            _entry(created_at="", last_used="")]
        memory = mx.render_notebook("Chief", {"must_remember": must},
                                    today=TODAY, yaml=yaml,
                                    watermark=mark).memory_md
        assert memory.startswith(f"# Chief memory\n\n{line}\n\nExported "
                                 f"{TODAY} by")

    def test_the_sweep_watermark_is_read_per_persona(self, team, tmp_path):
        state = team / "memories" / ".tiger-memory-sweep.json"
        state.write_text(json.dumps({
            "last_sweep_at": "2026-12-07T00:00:00+00:00",
            "done_at": {"Chief": "2026-12-08T00:25:15+00:00"}}))
        _run(team, out=tmp_path / "out")
        chief = (tmp_path / "out" / "Chief" / "MEMORY.md").read_text()
        scout = (tmp_path / "out" / "Scout" / "MEMORY.md").read_text()
        assert ("Store data runs through 2026-12-08, the last tiger-memory "
                "sweep.") in chief
        assert ("Store data runs through 2026-12-07, the last tiger-memory "
                "sweep.") in scout

    @pytest.mark.parametrize("text", [
        None, "{oops", "[]", '{"done_at": {"Chief": 5}, "last_sweep_at": 7}',
        '{"done_at": [], "last_sweep_at": ""}',
    ])
    def test_an_unusable_watermark_is_ignored(self, tmp_path, text):
        memories = tmp_path / "memories"
        memories.mkdir()
        if text is not None:
            (memories / ".tiger-memory-sweep.json").write_text(text)
        assert mx._sweep_watermark(memories, "Chief") == ""


class TestSymlinksAndWholeFiles:
    """X-6 and X-4: never write through a symlink on the way, and never
    leave a truncated file."""

    def test_a_symlinked_folder_under_the_team_is_refused(
        self, team, tmp_path,
    ):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (team / ".claude").mkdir()
        (team / ".claude" / "agent-memory").symlink_to(elsewhere)
        code, stdout, _ = _run(team, format="json")
        report = json.loads(stdout)
        assert code == mx.EXIT_OK
        link = team / ".claude" / "agent-memory"
        assert [(p["status"], p["reason"]) for p in report["personas"]] == [
            ("skipped", f"{link} is a symlink")] * 2
        assert list(elsewhere.iterdir()) == []
        code, stdout, _ = _run(team, persona=["Scout"])
        assert (f"Scout: skipped, {link} is a symlink; export it elsewhere "
                f"with --out") in stdout

    def test_a_symlink_in_a_relative_out_is_seen(self, team, tmp_path,
                                                 monkeypatch):
        (tmp_path / "real").mkdir()
        (team / "link").symlink_to(tmp_path / "real")
        monkeypatch.chdir(team)
        code, stdout, _ = _run(team, out=Path("link/notebooks"))
        assert code == mx.EXIT_OK
        assert f"{team / 'link'} is a symlink" in stdout
        assert list((tmp_path / "real").iterdir()) == []

    def test_an_out_folder_outside_the_team_is_used_as_given(
        self, team, tmp_path,
    ):
        (tmp_path / "real").mkdir()
        (tmp_path / "via").symlink_to(tmp_path / "real")
        code, _, _ = _run(team, out=tmp_path / "via", persona=["Scout"])
        assert code == mx.EXIT_OK
        assert (tmp_path / "real" / "Scout" / "MEMORY.md").is_file()

    def test_a_failed_write_leaves_no_file_and_no_temp(
        self, team, tmp_path, monkeypatch,
    ):
        import os as _os
        from tigerharness import _create_once

        real_fsync = _os.fsync
        calls = []

        def full(fd):
            calls.append(fd)
            if len(calls) == 2:  # the second file: the disk fills up
                raise OSError(28, "No space left on device")
            return real_fsync(fd)

        monkeypatch.setattr(_create_once.os, "fsync", full)
        out = tmp_path / "out"
        code, stdout, _ = _run(team, out=out, persona=["Chief"])
        assert code == mx.EXIT_FAILED
        assert sorted(p.name for p in (out / "Chief").iterdir()) == [
            "must-remember.md"]
        assert (f"error: Chief: cannot write {out / 'Chief' / 'skills.md'} "
                f"(No space left on device)") in stdout

    def test_create_once_never_replaces(self, tmp_path):
        from tigerharness._create_once import create_once
        path = tmp_path / "f.md"
        create_once(path, "first\n")
        with pytest.raises(FileExistsError):
            create_once(path, "second\n")
        assert path.read_text() == "first\n"
        assert [p.name for p in tmp_path.iterdir()] == ["f.md"]
