"""tigerharness.slack_bridge -- outbound Slack: ``notify``.

The inbound Socket Mode bridge that gave this package its name was
retired in ADR 0014 (phase 5). What is left sends: ``notify`` posts a DM,
a channel message or a file upload, and ``notify_health`` records whether
its transport worked. The package keeps its name because external
services call ``python -m tigerharness.slack_bridge.notify``.
"""
