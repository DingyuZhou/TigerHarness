---
id: e49b2f8ff97e
store: topics
created_at: '2026-08-02T06:09:15Z'
last_used: '2026-08-13T06:00:07+00:00'
source: extract
name: Logging and self-diagnosis
slug: logging-and-self-diagnosis
summary: A/B logger audit test, caplog families, cold-session self-diagnosis.
touch_count: 3
---
## 2026-08-02
- The logging audit makes the allowlist self-enforcing; editing an allowlisted module fails the suite with fix instructions.

## 2026-08-13
- Creating a new module forces a classification that the audit enforces.

<!-- tiger-memory-entry -->
---
id: 6bb899dc8180
store: topics
created_at: '2026-06-10T13:56:19+00:00'
last_used: '2026-06-10T20:34:17+00:00'
source: extract
name: Review playbook
slug: review-playbook
summary: Design and evolution of the review playbook — header contract, seat structure,
  failure handling, compile behavior.
touch_count: 4
---
## 2026-06-10
- v2 kept the flow but tightened the text: every phase is one purpose sentence plus six fixed fields.
- v3 removed the dead gate keys; the header now reads exactly one key.
