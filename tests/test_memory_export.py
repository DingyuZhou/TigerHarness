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
from textwrap import dedent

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

Exported 2026-12-08 by `tigerharness memory export` from tiger-memory `memories/Chief/journal/`:
6 must-remember entries (3 Operator directives), 2 skills, 2 topics. Uncurated: review before
trusting. Merge, reword or delete these notes, and check a fact against the journal and
`git log` before relying on it.

## Operator directives

Most repeated first. Every must-remember entry, these included, is in
[must-remember.md](must-remember.md).

- Operator consolidates work to one branch and pushes; Operator opens and merges the PR — Chief does not push to main. (seen 9 times, last 2026-08-17)
- Every Operator-facing summary must be short and plain; scoped to Operator-facing messages, not deep technical files. (seen 8 times, last 2026-08-03)
- Operator: "Please do as much as possible, I will only handle things you don't have permissions." (seen once, last 2026-06-18)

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
        assert (f"Chief: wrote 5 files to {out / 'Chief'}; MEMORY.md 22 lines"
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


class TestRoundTripWithTigerMemory:
    """The export's own reader against tiger-memory's writer and loader.
    tiger_memory is deleted in C6.4: drop this class then."""

    @staticmethod
    def _bounded(tmp_path: Path, root: Path):
        from tigerharness.tiger_memory.bounded_store import BoundedStore
        from tigerharness.tiger_memory.config import load_config
        from tigerharness.tiger_memory.store import Store
        cfg_path = tmp_path / "cfg.yaml"
        cfg_path.write_text(dedent(f"""\
            agent:
              name: Chief
              role: r
            store:
              root: {root}
            sources:
              - kind: claude_code
                project_path: {tmp_path}/p/
            summarizer:
              backend: anthropic
              model: m
              prompts: default/v1
            """))
        cfg = load_config(cfg_path)
        # Store(root) directly: load_config appends the agent name.
        return BoundedStore(cfg, Store(root))

    def test_reads_what_bounded_store_writes(self, tmp_path):
        from tigerharness.tiger_memory.entries import (
            MustRememberEntry, SkillEntry, TopicEntry,
        )
        now = "2026-06-17T00:00:00Z"
        bounded = self._bounded(tmp_path, tmp_path / "store")
        mr = MustRememberEntry(
            text=f"Body with the separator\n{SEP}\non a line.",
            created_at=now, last_used=now, source="pin",
            kind="operator_explicit", repeat_count=4)
        skill = SkillEntry(
            text="Do it.", created_at=now, last_used=now, source="compact",
            name="A skill: with a colon", trigger="when 'quoted'",
            procedure="Step one,\nstep two.", usage_count=3)
        topic = TopicEntry(
            text="## 2026-06-17\n- fact", created_at=now, last_used=now,
            source="extract", name="Some topic", summary="A summary.",
            touch_count=2)
        bounded.save_atomic("must_remember", [mr])
        bounded.save_atomic("skills", [skill])
        bounded.save_atomic("topics", [topic])
        journal = tmp_path / "store" / "journal"
        got = {s: mx.read_store(journal / f"{s}.md", s, yaml).entries
               for s in mx.STORES}
        (m,), (k,), (t,) = got["must_remember"], got["skills"], got["topics"]
        assert (m.id, m.text, m.kind, m.repeat_count, m.source) == (
            mr.id, mr.text, "operator_explicit", 4, "pin")
        assert (k.name, k.trigger, k.procedure, k.usage_count, k.text) == (
            skill.name, skill.trigger, skill.procedure, 3, "Do it.")
        assert (t.slug, t.summary, t.touch_count, t.text) == (
            "some-topic", "A summary.", 2, "## 2026-06-17\n- fact")
        assert m.created_at == now and k.last_used == now

    def test_agrees_with_bounded_store_load_on_the_fixture(self, team, tmp_path):
        journal = team / "memories" / "Chief" / "journal"
        bounded = self._bounded(tmp_path, journal.parent)
        for store in mx.STORES:
            theirs = bounded.load(store)
            ours = mx.read_store(journal / f"{store}.md", store, yaml)
            assert ours.skipped == 0
            assert [(e.id, e.text) for e in ours.entries] == [
                (e.id, e.text) for e in theirs]
            if store == "must_remember":
                assert [e.kind for e in ours.entries] == [
                    e.kind for e in theirs]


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
        d, e = mx.read_store(path, "must_remember", yaml).entries
        assert (d.created_at, d.last_used, d.repeat_count) == (
            "2026-06-11", "2026-06-12T10:00:00", 1)
        assert (e.kind, e.repeat_count, e.created_at) == ("preference", 1, "")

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
        assert ("- 5 more, less repeated: see [must-remember.md]"
                "(must-remember.md).") in memory
        assert "directive 124" in book.files["must-remember.md"]
        assert book.warnings == [
            "Chief: 125 Operator directives; MEMORY.md lists the first 120, "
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
        assert "- t (seen once, last undated)" in undated.memory_md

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
                f"with --out (MEMORY.md 22 lines") in stdout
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
        assert f"{out / 'Scout'} exists and is not a folder" in stdout
        assert not (tmp_path / "nowhere").exists()

    def test_a_file_appearing_mid_write_fails_without_memory_md(
        self, team, tmp_path, monkeypatch,
    ):
        """O_EXCL: a file that appears between the check and the write is
        never overwritten; the folder is left without MEMORY.md."""
        out = tmp_path / "out"
        (out / "Chief").mkdir(parents=True)
        (out / "Chief" / "skills.md").write_text("someone else's\n")
        monkeypatch.setattr(mx, "_folder_state", lambda folder: None)
        code, stdout, _ = _run(team, out=out, persona=["Chief"])
        assert code == mx.EXIT_FAILED
        assert (out / "Chief" / "skills.md").read_text() == "someone else's\n"
        assert not (out / "Chief" / "MEMORY.md").exists()
        assert "Chief: failed after 1 files" in stdout
        assert (f"error: Chief: cannot write {out / 'Chief' / 'skills.md'} "
                f"(File exists); {out / 'Chief'} is partial and has no "
                f"MEMORY.md: remove it and run again") in stdout

    def test_folder_that_cannot_be_checked(self, team, tmp_path, monkeypatch):
        def _denied(folder):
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
                "digits, '-' and '_'") in stdout
        assert not (tmp_path / "out" / "has space").exists()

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
