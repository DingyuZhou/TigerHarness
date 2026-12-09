# Briefing-gate prompt fixture

`prompt.md` is a persona prompt with the shapes real teams' `prompt.md`
files used to send a persona to its tiger-memory briefing, copied from
live prompts and anonymized (the persona is "Kaito", the team "Harbor"):

- the session-start gate every 0.6.x prompt opened with, with a trailing
  pointer line in the same paragraph;
- the same gate as a team wrote it in Chinese, with a first-session
  reading list in the same paragraph;
- the "Cross-session memory" paragraph near the end, with the briefing
  path as a Markdown link.

The other paragraphs mention memory or `memories/` without the briefing
and must survive. `tests/test_init.py` (`TestBriefingParagraphs`) makes
an agent file from it.
