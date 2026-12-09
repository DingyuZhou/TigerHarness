# AGENTS.md fixtures

`shohoku-trial.md` is team Shohoku's `AGENTS.md` as the native-persona
trial (ADR 0014, phase 3) left it, byte for byte: the 0.6.2 bootstrap
with the trial's two-kinds loading rule, its `--driver` sentence and the
team's own Slack-drives line. `init --refresh` must turn it into the
native-only text (`tests/test_init.py`, `TestRefreshAgentsMd`).
