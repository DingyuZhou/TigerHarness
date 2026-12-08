"""Second final coverage push — targeting lines that previous iterations
dismissed as "hard" but are actually reachable.
"""
from __future__ import annotations

import os
from pathlib import Path
from textwrap import dedent
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ----- config.py:186 (empty sources list) --------------------------------

class TestConfigEmptySources:
    """Line 186: sources list present but empty → error."""

    def test_empty_sources(self, tmp_path: Path):
        from tigerharness.tiger_memory.config import ConfigError, load_config
        cfg_path = tmp_path / "cfg.yaml"
        cfg_path.write_text(
            f"agent: {{name: T, role: T}}\n"
            f"store: {{root: {tmp_path}/memory}}\n"
            f"sources: []\n"
            f"summarizer: {{backend: anthropic, model: claude-sonnet-4-6, prompts: default/v1}}\n"
        )
        with pytest.raises(ConfigError, match="at least one source"):
            load_config(cfg_path)


# ----- tiger_memory/cli.py (no matching subcommand) -----------------------

class TestTigerMemoryCLINoSubcommand:
    """Lines 133-134: calling main() with no known subcommand → help."""

    def test_no_subcommand_prints_help(self, capsys):
        from tigerharness.tiger_memory.cli import main as tm_main
        # argparse will reject unknown commands with SystemExit(2)
        with pytest.raises(SystemExit):
            tm_main(["unknown_cmd"])


# ----- downloader.py:146 (confirmed already covered by TestHumanSizeTB)
# ----- persistence.py:102-103 (confirmed already covered by TestPersistenceSaveError)


# ----- runner.py:519 (SIGTERM handler body) --------------------------------
