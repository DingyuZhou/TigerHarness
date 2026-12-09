# memory export fixtures

A tiger-memory team folder for `tests/test_memory_export.py`. The entries
were copied from real persona stores (2026-12-08) and anonymized; the shape
is kept byte for byte: the `<!-- tiger-memory-entry -->` separator lines,
quoted ISO dates, a folded single-quoted `procedure:` and `summary:`,
`repeat_count` / `touch_count`, dated `## YYYY-MM-DD` topic bodies, and one
legacy `owner_explicit` kind. The files the export must ignore are here too:
`*.forgotten.md`, `.state.json`, `briefing/`, `.sweep-staging/`, and the
`team/` folder (the event log, not a persona).
