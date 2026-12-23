"""Scaffold a new tigerharness persona inside a team folder.

Every persona belongs to a team. A team is a self-contained directory
with this layout::

    <team>/
        AGENTS.md                            -- agent entry point, auto-loaded each session
        CLAUDE.md                            -- imports AGENTS.md for Claude Code
        configs/
            personas.yaml                    -- team's persona registry
            .env                             -- Slack notify token (optional, gitignored)
        skills/                              -- team-shared skills (.md)
        .claude/
            agents/<persona>.md              -- the persona: its agent file
            agent-memory/<persona>/          -- its notebook (Claude Code agent memory)
            settings.json                    -- the three hooks below
            hooks/hard-limits.py             -- PreToolUse guard for the team's hard limits
            hooks/board-watch.py             -- SessionStart watch: wakes a session when a task finishes
            hooks/stop-check.py              -- PostToolUse check: tells a session when to stop its task
            settings.local.json              -- autoMemoryDirectory (machine-local, gitignored)

`tigerharness init` walks the user through:
    1. Pick a persona name.
    2. Pick an existing team (auto-discovered from the cwd) or create one.
    3. Generate templates: agent file, notify .env, registry.

Non-interactive use::

    tigerharness init --persona chief --team tigers --yes
    tigerharness init --persona scout --team tigers --no-slack
"""
from __future__ import annotations

import logging

import os

import argparse
import hashlib
import json
import re
import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from ._create_once import create_once
from .vendors import (
    DEFAULT_VENDOR,
    VENDOR_BACKENDS,
    VENDOR_CLIS,
    normalize_vendor,
)

if TYPE_CHECKING:  # pragma: no cover
    from . import drive_timer

log = logging.getLogger("tigerharness.init")

# Hashes of *prior shipped* versions of a bundled skill, keyed by skill
# dir name. On ``tigerharness init --refresh-skills``, an on-disk skill
# whose content matches one of these (an unmodified earlier ship) is
# overwritten with the current bundled version; a hand-edited skill (no
# match) is left alone. **When you change a bundled SKILL.md, append the
# OLD content's sha256 here** (and roll its entry in
# ``_CURRENT_SKILL_HASHES`` below) so existing teams pick the update up on
# refresh without losing a customized copy. Both steps are CI-enforced by
# the hash guard (``tests/test_skill_hash_guard.py``): change a skill
# without doing them and the guard fails, naming the fix.
#
# The set is the full distinct git history of each bundled SKILL.md (every
# version whose hash differs from the current bundle), so a team holding
# ANY earlier ship -- not only the most recent -- auto-refreshes. Comments
# are ``<date> (<commit>): <subject>`` of the ship that produced the hash.
_PRIOR_SKILL_HASHES: dict[str, set[str]] = {
    "drive-journal": {
        # 2026-12-15 (9e0f1b2): before a yes to landing a commit was `--ok`, with no words
        "caec02c4c38b333ab1e39e1109b141e0b49e12e4fd38abfa1423f20c47171357",
        # 2026-12-12 (4187a53, unreleased A5 draft)
        "06c5144520a784c1b20b5ffd589582c7dc97a4b7b7f31d64be368cae8a1c5bb1",
        # 2026-12-12 (40180ca): before the Operator's words lived in journal/operator/ (A5)
        "2e06c23b99130637e760273d523db3d16f233a0261a4ebcf6b091e2f6dd6b736",
        # 2026-12-10 (fe98366): before the log channel (`notify --log`); every outcome was a DM
        "b9e35f40a15bc8259b093a04f318a68dd9a130b87011b9b1170cdcc0c547b8fe",
        # 2026-12-10 (d401fcc): before it said what a task out of tries is
        "dba8fac7da1f9c14ede42202562ca3790202bd5e91b694632350d2d8bcf3018d",
        # 2026-12-10 (d7bc810): before it said to run helpers in the foreground
        "1dc740bd0b617c85dda98b962f01e8ab68cda4ef71b4ce64542a9ffb329ece05",
        # 2026-12-10 (a8604eb): before the docs audit corrected its wording.
        "a98668b8e7d758d6f53016b1edd6ff658f763d8fc5dcafee838e08262d87b190",
        # 2026-12-10 (49e688d): before the advice on lean reviewer briefs and fewer steps
        "a568e3cdbe8c79300898e30e8b84569bed15d2a219c445f58988d923c50b3b9d",
        # 2026-12-10 (a4da655): before the usage line (`drive-timer usage`)
        "39521767a55684f4922504e6b2cb71fe33dc9329f4d02d39bf70d6c176ce09c2",
        # 2026-12-09 (d05690d): before `journal stop` and `resume`
        "f17d46090ba6524c287c2d73aeb55449d660aabd5ceb9922bb3a7bb6557a38fc",
        # 2026-12-08 (27fdb43, phase 6 C6.3): one task at a time -- any busy task stopped every pick, no drive named its task
        "80fc0deaff3b5894e6775e3c19d7f506801214d7ba11f8662eda328a43bdb060",
        # 2026-12-08 (34a1609, phase 5 C5.1): still read prompt.md and the tiger-memory briefing, and ran the sweep-memory idle tail
        "4fef2e91e5834f67ae57951e2a5858c1332a163960c2d00d982e3480f84b450a",
        # 2026-12-08 (0684ee8, phase 4 review fixes): the idle tail still ran `slack-bridge compact-idle`
        "147a2ce0fa91162440fb392c80f4cdf6206483e0d853bf12243b35848191998d",
        # 2026-12-08 (d0fba88, phase 4 C9): before the review fixes (python -m notify, unknown-owner busy, claim exits, timer-run memory tail)
        "b15794bfa53896f799d3d1b67ecc85323b4aafd37925cd36a750126ec6cb6015",
        # 2026-12-08 (bb2fec8, phase 4 C7): one task per drive, before the C9 diet (no review or notify rule yet)
        "fd168e9f0a73fa8904fc1df0e6f86fc2748c5a09193c44e5cb53233582b08476",
        # 2026-12-08 (4620122, phase 4 C6): still taught the heartbeat, early_exit and the session cascade
        "8091e224a0a141202104b2096eff2edfbb387c0458fe2d46b013328595061ea3",
        # 2026-12-08 (cb92c92, phase 4 C5): still taught kind=workflow (compile, graph walk)
        "b82fbffb6d0357ca96429cfe0aaae5fece11cd27b957919c9cf5a9438cbd9af7",
        # 2026-12-08 (36b1b5e, phase 4 C4): lanes gone; still taught defer / materialize / schedule
        "6ab413107a821b4f02398a0b5f7da2ac034798d71c49e5f2fdb177d43e622eb3",
        # 2026-12-08 (c043ace, phase 4 C2): drive lanes still taught (ADR 0012) -- pre C4 lane removal
        "9d42fa716c6978dd870f4eda9189f73bec7b406fe2116c18a6cf0778f9dc8b98",
        # 2026-09-13 (e81cb3c, shipped v0.6.0-v0.6.2): pre ADR 0014 -- still taught autodrive / the Slack rail
        "db48c8b7acbc486b0dae0f6bbf0d86ac51d96a0ce7503510f0a94bc855c0e8cd",
        # 2026-09-13 (e8c4aae): anzai: review pass -- pre ADR 0013 (Slack drives as a team setting)
        "2e7dcae6003d420141bb15622c5a26184454e6679853fe03627b3cd201a06d76",
        # 2026-09-13 (ccb4510): anzai: memory sweeps per lane -- pre review-pass wording
        "077f54e2df66e3971cc83deb28d33f146522852fdef9f889a7762e71103d6c42",
        # 2026-09-13 (ce7c31b): anzai: one skill folder for every vendor; runtime glossary; neutral wording
        "ae61ba4c6d95524d0920346d3420ad2e51faff2722f180e41ce279d1d54b6b3a",
        # 2026-08-13 (prior ship): drive-journal before the vendor-neutral wording
        "20d8521342086b2c6702097396da6b1beda5258f8aa5451580799e3cdc9ac627",
        # 2026-08-11 (wrong-thread notify fix): miyagi: pre origin-thread
        #   ship -- park notify text had no route-via---task pointer to the
        #   task's deferred_origin.json / release's origin-thread line.
        "e8d5e86e62eb47e5663619d7c9c1f141bfbb431c1ad2d611dcec31172b16be52",
        # 2026-08-03 (gate lockstep): anzai: pre active-slice-gate ship --
        #   idle tail said only completed transcripts open the own-persona
        #   bypass (no active-over-threshold path).
        "536432c99474b57a29597989c9b3908ee970921bbe1fae9b7ca0bcff72380764",
        # 2026-08-03 (slack-bootstrap sweep): miyagi: pre split-gate ship --
        #   idle tail described the sweep gate as staleness floor + watermark
        #   only (no own-persona/--driver split-gate pointer).
        "b2bcfff96c9e16996260c171349fddf116c23bc66de974d2fc77283e15abbaf3",
        # 2026-08-02 (practicality pass): ayako: pre memory-adoption ship --
        #   step 3 read-context had no persona-briefing load (drives worked
        #   with a persona's voice but none of its memory).
        "b2f4a99050eb144c6d9945418ba82c0d55ab7630ca30ec22b17faa0f622f4a64",
        # 2026-07-22 (critique round): ayako: first idle-maintenance-tail ship
        #   (ba03eef) -- called compact-idle "model-free"; superseded by the
        #   accurate one-bounded-/compact-turn wording.
        "ee417d20079fe3ce3e7616fdc8b79df71a1f91a3e5a3b50014c442e1e3a388a1",
        # 2026-07-22 (idle-maintenance): ayako: pre idle-maintenance-tail ship
        #   -- before the step-6 callout + tail section (compact-idle + memory
        #   sweep when the queue drains).
        "d88cb0860201785fc3aedc9daec7d01c935d3cbabf975968de88e35255d965bb",
        # 2026-06-26: anzai: pre-needs_input ship -- before the parking-on-an-
        #   Operator-question step-5 callout (park instead of stalling).
        "d0b1f3704b12a3642211408fd2d2f9ed9dc1b555c856ca1acd2ceb02b5201666",
        # 2026-06-13 (7543935): rukawa: deferred-task inbox -- the ship before
        #   the cascade-after-materialize clarification.
        "072b5d76b8c71c4119367b3881f5dbcb30ce9758f5f52e026e7bed946d27bab8",
        # 2026-06-11 (1c370b4): miyagi: Slack rail cost discipline -- lean scheduling...
        "a1217e8c9c09e532d6593e73d0b4f0d9bab09e4a3bc4b8b53cf44a79a8cad56b",
        # 2026-06-11 (5a27262): ayako: remove mid-task Layer A compaction entirely
        "fe5d54603c5f68a9f9d7eba929bbba1bb0678ba2bec204a9362fce1716417727",
        # 2026-06-08 (422835a): Critique R5: build the kind=task done-note from the d...
        "3ea99c3d99de7f6cecd7185d8b1769bf907b02f4967466a445998eeee19e1f17",
        # 2026-06-08 (1c76f62): Critique R4: scope step-done in the skill + guard the...
        "c1bc40e33de36b759483bbacfe7e3aa54621aa3fd93647ce7e36c1bcbde41f60",
        # 2026-06-08 (b5dc026): anzai: make drive-transcript suppression harness-enfo...
        "25d2c223c976e14ed4441660d6fb064fbaedb65a898f65250a4fc0bc1447cb6c",
        # 2026-06-08 (6a4350c): anzai: teach drive protocol the per-persona memory ga...
        "841a52a8d6bba5b8089de611bba98a7647b0479a9dabf53b3f6defade0476f63",
        # 2026-06-08 (ff62ced): Critique R2: restore the busy-blocks-pending guard in...
        "de412e0d1afc032e5612bb1967f7b96e82a0831ab8ddf349a22ed56f8b68e0d6",
        # 2026-06-08 (6a200eb): drive-journal: compact threshold 50% + hash-gated upd...
        "9480feffbaf01259fe000087e31cb6e9fcf5cc1abff12164b6b26a326a5bc6de",
        # 2026-06-08 (b556052): drive-journal: cascade-first redesign -- tight ToDo e...
        "5833f30db3608ac71e9e6b127a4d0f4a81bd9b392cef06d707971d969b318d6c",
        # 2026-06-06 (0183ffb): anzai: review-round fixes for the journal iteration work
        "e9fabddd6be40ceffe739a22c71480da25d073b8feb35da091f9e66aed2a82f1",
        # 2026-06-06 (249b0ec): anzai: add early_exit toggle (run-exactly-N vs stop-w...
        "b3f4f7ea67ee00c60ef1c8edad589e2813356b6ba573a4c860cf4e8dd0a1308d",
        # 2026-06-06 (9468c6a): anzai: task max_sessions default 3 + drive sessions b...
        "606db494a12958dcfa2d8060d2c3c7838d3e16b620f9b0691485e829d1773caa",
        # 2026-06-06 (bb0cfe7): anzai: instant session hand-off -- protocol + docs
        "8612c9f6e35897c0d22af58862e0b43fac1a13328becb0b9ec567c019b4268f6",
        # 2026-06-05 (7d9b48f): anzai: journal pick rule = finish-before-start (seria...
        "fa087aafa1a34ed6052fcf9253da2ffcc86366b80a154278e271034c0b950af2",
        # 2026-06-04 (106860d): anzai: bundle journal skills + `tigerharness init --r...
        "e882a7820610975b9bbd24d0594dc0f5fd89d3db5557ec0a1208869476f37e10",
    },
    "journal-new": {
        # 2026-12-12 (f87a242, unreleased A5 draft)
        "a8f7bd3a26a8224f2f61738e3060dc90686fa0842c8a1c7912275f3904004189",
        # 2026-12-12 (40180ca): before `journal new --operator-words` (A5)
        "27fe1226178a31fdc391fa10d83b6bfe984da102df80ab81dfff3ff477f4bd27",
        # 2026-12-10 (9cec6bd): said a task out of claims moves to blocked
        "4e6987e95d4fa9e266cbe445bbb65ed4d689da7c09a65cf90c493bbd66e5992c",
        # 2026-12-10 (a8604eb): before the docs audit corrected its wording.
        "108e439dc49bd0cbb308c315b6d1d65a4789c81473ff937732071910f45ee1cb",
        # 2026-12-09 (8f806a9, drive-timer watcher): no --after, and the timer started the next drive only after a running one ended
        "6b15ba51151ebaace3842bbc48973089c8d1708765cb633fb73bc1cdbcff21db",
        # 2026-12-08 (27fdb43, phase 6 C6.3): said the next timer check, within minutes, starts a drive (before the watcher)
        "4eef6c89f802f99fb85c64ae2956aae993be287edda841b7a437c59c9736ed2d",
        # 2026-12-08 (d0fba88, phase 4 C9): said step-done reaches another persona's (tiger-)memory
        "8a7c9e80bbb53ae6cdbe021a4391973e2db6f29785ec4eedb552c3b418b433fb",
        # 2026-12-08 (bb2fec8, phase 4 C7): kind=task only, before the C9 diet (MANDATORY / forbidden-list wording)
        "ac9b3fd891adeb986c502e63aeb37d77ccffcdb4a2e7beae0ae9fb167adc1b95",
        # 2026-12-08 (4620122, phase 4 C6): still taught --early-exit and max_sessions as a session budget
        "2da5e8df1251e5a162c761d913d6f0382113fa649f745be98e4c5f3c1e816a64",
        # 2026-12-08 (cb92c92, phase 4 C5): still taught --kind workflow and playbooks
        "f711f1ceb4050cb4c3ffe1bc50f6ca1b8d3f7fb3ee6baadfc6ceb79737959f7c",
        # 2026-12-08 (c043ace, phase 4 C2): still taught `journal defer` and the deferred inbox
        "e0e759aca96e3b9f8539ffa2bfce86763d3bf803b14cbe8d8b48619e6b2e99c6",
        # 2026-09-13 (e81cb3c, shipped v0.6.0-v0.6.2): pre ADR 0014 -- still taught autodrive / the Slack rail
        "426d575dbce6cfb1bce5c66946a2f20bc580123f8a46a2bbe2ed3562da5f72b2",
        # 2026-09-13 (e8c4aae): anzai: review pass -- pre ADR 0013 (Slack drives as a team setting)
        "0cc31c57a5fc20a3637c43c0d3b222b078c686f54b4ed4c2a7a74feb38705a27",
        # 2026-08 (prior ship): journal-new before the vendor-neutral wording
        "c0f2384f0d3313ba4821d15ca82714a48a1704268b4c546fd25e5986dc9d6466",
        # 2026-08-12 (self-driving journal, ADR 0010): anzai: pre defer-test
        #   ship -- the skill only triggered on explicit "scaffold this"
        #   phrasing, so an ask that was simply too big never reached it.
        "958276c5bd03a13b106b06790cd57186440c11df99898a71fbe600734f99832a",
        # 2026-08-11 (wrong-thread notify fix): miyagi: pre link-fix ship --
        #   intro still carried relative markdown links to ../../docs/*.md,
        #   dead in every scaffolded team copy.
        "f3a4d521209476b1b6255ee49ff212db611e01134055b13c0344fbc16b0f2fa4",
        # 2026-08-03 (slack-bootstrap sweep): miyagi: pre split-gate ship --
        #   Slack-lean section still framed by billing rails and forbade
        #   "journal sweeps" (now governed by sweep-memory's bootstrap flow).
        "533da85e99d19ea359c25e4b25deca358ebf2593e79f25baafbe7f881cda1943",
        # 2026-06-11 (1c370b4): miyagi: Slack rail cost discipline -- lean scheduling...
        "df0105db8bbfa6adfdf1ad27494712ae480e1c23fa1abc10b6d6e44404c52816",
        # 2026-06-10 (00443fb): miyagi: purge live runner references from docs, READM...
        "f31c4503e33616fe6d24f5495192dca912eb5ac3648af67dec923650ed5770e5",
        # 2026-06-06 (0183ffb): anzai: review-round fixes for the journal iteration work
        "fa8559f5e275ad1f1797586434eab173c3eb4addb613165b164e73b6c2fe6a11",
        # 2026-06-06 (249b0ec): anzai: add early_exit toggle (run-exactly-N vs stop-w...
        "53314324920e1746aec281478588f534af3be1cd88e6143cdccc868b2a44d607",
        # 2026-06-06 (9468c6a): anzai: task max_sessions default 3 + drive sessions b...
        "ac43e9d3e0caf1ea2d964c0a1c3338598ce372a92a63b6717f398b2eb03f6c0b",
        # 2026-06-04 (106860d): anzai: bundle journal skills + `tigerharness init --r...
        "f9667640cda40128909f86f25f2d4d78b51c5986545c38bf337b25e1cc443d1d",
    },
    "slack-notify": {
        # 2026-12-10 (fe98366): before the log channel (`notify --log`); every outcome was a DM
        "26e887d79c18f5c5a2dfc2bdae752e2435372a2656d080886a895b48dcb084f8",
        # 2026-12-10 (9cec6bd): before --task was said to be always safe to add
        "b7103d9602f63780d30c87fb90ea7646139a7ba2c0e9c186b766edd3c2f13387",
        # 2026-12-10 (a8604eb): before the docs audit corrected its wording.
        "01679d6416868483c872173ff4d9fd38850cd3d03ba171f4def6a2e809254088",
        # 2026-12-08 (0684ee8, phase 4 review fixes): still taught the bridge's [bridge-context] block
        "70ba231943899b9b1f69df833fb915c5ba0c5afaee3126bf5bed78ae700ca7fb",
        # 2026-12-08 (ce7c31b): still taught python -m tigerharness.slack_bridge.notify and the Slack-inbox deferred_origin.json sidecar
        "1d6e910cf773bc5d6506cd0ac2ced8429ab5b9a8c49ca79fc5b437eae4210173",
        # 2026-06 (prior ship): slack-notify before the vendor-neutral wording
        "bc182b0f0dc5e07f3e7fa3506b3b1658d63fbedfb4e5d69c2cb7e6ad97767a99",
        # 2026-08-11 (wrong-thread notify fix): miyagi: pre --task ship --
        #   no journal-task routing section (notify text/file could not
        #   resolve a task's origin thread from deferred_origin.json).
        "72bc9c96b520b2b02a8853a0dca6525aa9816f989206ec409814bef4cd5a084c",
        # 2026-05-27 (ba4fa65): anzai: scaffold .claude/settings.json + skills on tig...
        "0bc91d13201769b6327e762bc9763db3c8b97c7923d3830171effedad9e56691",
        # 2026-08-10 (00443fb was last touch): pre canonical-env-name doc
        # (SLACK_ALLOWED_USER_IDS accepted by notify alongside legacy).
        "cca9e089f6f7609654a4bc63cba75763b8ee49c03021c7edfd84f96ddb834795",
    },
    "tigerharness-basics": {
        # 2026-12-14 (132c4a2): before `ask` said claude gets file tools only, inside --cwd,
        # and to name the folder under review
        "8b1e1d00ffa5817e267a61c3c1d4eb755a97cfdd031cf687894702737bd8a732",
        # 2026-12-12 (75c2661): before a team's own usage lines (`journal usage`)
        "b139a510cb4e61f841253a658781971a6a7ed8cb642cc0e1ada7ee377362b5a9",
        # 2026-12-12 (40180ca): before the board watch queued the final check as a task
        "35eb3f5108b16f85a3ea838750662d27b0942a9ebe77480fabfd0c60b6b86120",
        # 2026-12-11 (9dd1113): before the board watch told of Slack notices that keep failing
        "147a095c85e83292fe2cfaae001bf683af80a91db9ac87251d10771aa9ce3306",
        # 2026-12-11 (806a162): before refresh added the guard's entry and `python3 -I`
        "8dfbfd7c1393646d9dbdc06a46e8acfcf043803eadeac1b35bb06318fb2807d4",
        # 2026-12-10 (fe98366): before the log channel (`notify --log`); every outcome was a DM
        "9a513676a63e1b61f243be4ea9a339a0e453eb5857a8313697c1a17468b6d71d",
        # 2026-12-10 (cb1f460): the usage line's default was 85
        "bde90a7d2d3d4c4b5254681d419dc491793b1b7eb0ada1f9e991307236418ded",
        # 2026-12-10 (2c10354): before `tigerharness units`
        "b0a67c6af439cfb2e2ddd84f6e498fbb8d021a14e337de4a7c9f8739118f60d9",
        # 2026-12-10 (a8604eb): before the docs audit corrected its wording.
        "72682a887fc688450ebd089111b146746e1fe5046cfa53fd37bf04d46d109c33",
        # 2026-12-10 (a4da655): before the usage line (`drive-timer usage`)
        "303fb509fb9d4634907797526004a68e809f98ddc71dca7add7309d6af7c6eed",
        # 2026-12-09 (d05690d): before `journal stop` and `resume`
        "8a9792f08cf16d733de76023641ff1a5a5b27a93c8b70c9a7fcf217d6442160f",
        # 2026-12-09 (3f7d879): one drive per check, before parallel drives (`journal parallel`, `after`)
        "660939fd1589f99ad46277882401dfc7e69b39a8711931afdf7db9f09a685ce8",
        # 2026-12-09 (8f806a9): the drive timer with its watcher, before the machine-wide drive limit and the board watch
        "657753891b15e75b1bc243d5a21b7208b2af428577dbfd0e0bccc4a3dc5d8fd1",
        # 2026-12-09 (7414e92): the drive timer as a service and timer only, before the watcher
        "38652e3f709a71cc8183de4469a00f9ebdb3f5aa44e24786191dd8f47689fabe",
        # 2026-12-08 (aeffc80, phase 6 review fixes 3/3): still taught `init --model` and a model on the roster row
        "61c93c7808d54bc0e149131a416ca92a03767af9f07b7e1f60b1c41eea4b5bdf",
        # 2026-12-08 (27fdb43, phase 6 C6.3): recruiting said to edit the roster's description, which no agent file reads after init
        "bcc41de5c0d0b04be3e9f0c806e084704d2846dfba2a874eb5eea75ac40f304d",
        # 2026-12-08 (34a1609, phase 5 C5.1): still taught prompt.md personas and the tiger-memory CLI
        "b52d75cda169c480c076060c4f8457ba68231fc3baef901a7390903955c815c4",
        # 2026-12-08 (0684ee8, phase 4 review fixes): still taught the `sb` alias, --multi-team and `prompt_file`
        "56afbf521c572ae119eceede52147ad5ce524165e734e1181c02cd064f16f2f8",
        # 2026-12-08 (d0fba88, phase 4 C9): OPERATING.md "never created here", sb text, the old billing list
        "f1796028510d8995fc1476801956b3a0212544726aa332ded5f9b7e9811fc588",
        # 2026-12-08 (4620122, phase 4 C6): before the C9 rewrite (no ask; --refresh did not cover OPERATING.md or AGENTS.md)
        "73807e9e0f88d59dce2ef48482abfe0562abc784310100f897d978ff991468f9",
        # 2026-12-08 (cb92c92, phase 4 C5): still taught --kind workflow and the compile verbs
        "487c1ac5eb35ff51d227b75cde6505e322b3a5b9392a76f101e434328b515cab",
        # 2026-12-08 (36b1b5e, phase 4 C4): lanes gone; still taught defer / materialize / schedule
        "e3ebd0e8b0d0b45925399a44040b99cb94f62836baf9d7309e3c28e809b1daec",
        # 2026-12-08 (c043ace, phase 4 C2): drive lanes still taught (ADR 0012) -- pre C4 lane removal
        "6d6bdc56048b0a09eaedde96c4894fd47d31023f3e798cfbfcbf41d396864ed7",
        # 2026-09-14 (20fb73f, shipped v0.6.1-v0.6.2): pre ADR 0014 -- still taught autodrive / the Slack rail
        "0de43d39363f534913196a124bb7c676936ba526be8194ea387706137c12c65c",
        # 2026-09-14 (99f6eda): docs-currency wording, before the review pass
        # (lane-view sentence, autodrive in the frontmatter).
        "28be0a53999ee47a4e04ae04df850d3944d195505221502a18a1295824a7e8c8",
        # 2026-09-13 (91240ae): the v0.6.0 wording, before the 2026-09-14
        # docs-currency pass (vendor/goal/traits flags, defer, drive lanes,
        # codex memory source, team knobs in configs/.env).
        "17da8cf5b2f38ea12e3f996e7811f71df2a5b7157133929fc7249d5a3df0b423",
        # 2026-09-13 (ccb4510): anzai: memory sweeps per lane -- pre review-pass wording
        "9fa94549edb6894b2f2582b14d0ac92624233c3df721bb79fb2a4d161e0df59f",
        # 2026-09-13 (29eb227): anzai: add the codex_exec backend and per-persona model vendors
        "98dac516cb00454b164a0ee5f7593eb0433354cc3126f8fd920347b6aca700d3",
        # 2026-08-14 (74cb243): anzai: sync .gitignore on init --refresh, not just skills
        "40d8265fe325e07362713a8ffe09b64b3fc8e4641cdc2a6aa0f138f7f0b56ce8",
        # 2026-08-14 (gitignore refresh): anzai: pre --refresh ship -- the
        #   flag was `--refresh-skills`, covered skills only, and still
        #   claimed it tidied a retired settings.json key (removed in
        #   5a27262).
        "2899bdc6e43f2d371d66730d7ce140a5addde65ad8bcf17e1c574d84d1e62747",
        # 2026-08-01 (team event log, ADR 0008): ayako: pre team-events
        #   ship -- tiger-memory verb list without the
        #   team-events-compact-plan/apply pair.
        "18edd37b7e38be4a75a1a55d057fd9e92d18b5be08ab09e81c356ad541d29560",
        # 2026-07-25 (critique round): pre autodrive-mention ship -- said
        #   "Five sub-commands" (autodrive/ad missing) and omitted
        #   journal-autodrive from the bundled-skills list.
        "6ff9e36ae47785865c6b39fc7528fd5dd8209370b3871b781f987d508118bbd5",
        # 2026-07-23 (topic-store revamp, ADR 0007): anzai: pre topic-store
        #   ship -- store roster still said emotional/meditation.
        "d32ae9739696c3f199088396143922b663edbd0a75fc07a6163b85e378d6f604",
        # 2026-06-17 (b5-doc-draft): anzai: tiger-memory CLI verb list -> live set
        #   (init/rebuild/pin/state/plan/ingest-extraction/ingest-staged/sweep-*);
        #   dropped search/drill/tree/raw/bootstrap/resummarize/ingest-summary.
        "13e4192d65d15c6ba9bc475a01cb5a96870e53141a2baf0b1d30a395f5501b87",
        # 2026-06-12 (083f83f): anzai: add the scaffolded .gitignore to the basics sk...
        "203ba77acfbc23ba3608b856a65a6c06d2731b8cd01da5f3169b4fcc90252ea9",
        # 2026-06-12 (ceceef1): miyagi: fix walkthrough breakages in tigerharness-bas...
        "173d88d68a4b7dd92a1bf9c451d80f5faa0602b37393ee1d3475390b46a96450",
        # 2026-06-12 (b453ad5): miyagi: fix playbook semantics in tigerharness-basics...
        "887d2ce987e0fd41aa7928624c48e42a5d42d9ca2bae7cf9a8e20b1acdf77c16",
        # 2026-06-12 (4033e04): miyagi: add tigerharness-basics bundled skill + init ...
        "0e4a149557ccb0453f47e9cc4e4020d2a834e0a72084aab12faed82ee77ef63d",
    },
}

# Bundled skills that no longer ship, keyed by skill dir name, with every
# version of their SKILL.md that did ship (current and prior). On
# ``tigerharness init --refresh`` a team's copy is deleted only when it
# hashes to one of these, i.e. the team never edited it; an edited copy
# stays where it is, and the refresh names it ("retired, left in place").
# When you retire a skill, move its ``_CURRENT_SKILL_HASHES`` value and its
# whole ``_PRIOR_SKILL_HASHES`` set here, then delete its folder.
_RETIRED_SKILLS: dict[str, set[str]] = {
    "journal-autodrive": {
        # 2026-09-13 (e8c4aae): the last ship, retired with the autodrive
        #   daemon in ADR 0014 (the drive timer replaces it).
        "7d0a00959dd208f66a685fd7515f114b181a5000ba7b5f1f8fc9b4e5be35a7c6",
        # 2026-09-13 (ccb4510): anzai: memory sweeps per lane -- pre review-pass wording
        "7289adb0b91b38706c1f9a1ce637c5be9dda2eb136709f33a025b71c859aab17",
        # 2026-09-13 (6627029): anzai: drive lanes -- journal work runs on its owner persona's vendor
        "e1858cd442c9c871326765603f82361578f909f0039bc75f0394011c47600711",
        # 2026-09-13 (ce7c31b): anzai: one skill folder for every vendor; runtime glossary; neutral wording
        "03de44b374f59f2d827a20dd8e7bfa2678199aeb79d2b93c7fab0b954f93d7bb",
        # 2026-09-13 (29eb227): anzai: add the codex_exec backend and per-persona model vendors
        "8f5bc76583b076615b517ffccffdd4a53e766e98256a80f1247c68a92d977a74",
        # 2026-08-12 (a9fef88): anzai: inherit SLACK_NOTIFY_CHANNEL for autodrive notifications
        "94d59329ee4456cc7f8bfb1fe6c63be23fb1a5a88f2664d4c2fa19c1bedb13f2",
        # 2026-08-12 (notify-channel inheritance, ADR 0010 amendment): anzai:
        #   pre SLACK_NOTIFY_CHANNEL fallback -- documented a channel chain
        #   that stopped at the autodrive-only key, so a reader following it
        #   would still conclude a team-wide ops channel is not inherited.
        "02e3b943e6257fabd148d184864e4b174e4394b8b709a9aca9a19009f001f7fc",
        # 2026-08-12 (self-driving journal, ADR 0010): anzai: pre auto-stop
        #   ship -- described a daemon that fires forever and told the reader
        #   to prefer `stop`, which is now wrong advice for a self-stopping
        #   daemon (a drained-queue exit would read as a crash).
        "de0b080bf182a5dd74a7cd59d45edfe692c4e385daa57bc98ba3156c8a7c9034",
        # 2026-06-25 (initial ship): anzai: autodrive daemon skill, pre the
        #   notifications + one-per-team rewrite.
        "5271f7d54ad66c2c9c1d4449305d01dff682531def965b3260ddaa4221fac0c3",
        # 2026-06-25 (a05c154): anzai: add `tigerharness autodrive` -- the
        #   first commit of the skill, before v0.4.0.
        "554299f3638407803f291ae892f840c77b51a9cd1099df2a6d274a0e4fd0de8f",
    },
    "workflow-append-steps": {
        # 2026-09-13 (ce7c31b, shipped v0.6.0-v0.6.2): the last ship,
        #   retired with the workflow compiler in ADR 0014.
        "231e5ad5fb3f75be6590455824887fc2a58e1340a14255b0e7a3c29b39228e14",
        # 2026-08-14 (bce4d22): mitsui: let a step body carry a literal
        #   '## step:' line -- before the vendor-neutral wording.
        "cd95580475094b10cf5cd8fcd3d080a2e97221c83d22384d9049d29b6e9a8ea5",
        # 2026-06-04 (106860d): anzai: bundle journal skills -- the first
        #   bundled ship, before the '## step:' escape.
        "865e597d2624b68c1440e101bf7fe77ad0e11e07f7f45561cab9f199be4c596e",
    },
    "sweep-memory": {
        # 2026-12-08 (34a1609, phase 5 C5.1): the last ship, retired with
        #   tiger-memory in ADR 0014 (agent files and notebooks replace it).
        "4476204178cc5946e670b4bf6262b986af2d8ee67cd187fd80f402bf225fe91e",
        # 2026-12-08 (0684ee8, phase 4 review fixes): still had the Slack-bootstrap trigger and `slack-bridge compact-idle`
        "e9e763d84eb2981848158bca02c7d85df7d3faece5dafe290fbb43c6931b97d6",
        # 2026-12-08 (c043ace, phase 4 C2): still said a drive-timer run reaches the idle-maintenance tail
        "3e2c65cacce527906abad7526137c41face09c809274b56789fe7f5c42792c81",
        # 2026-09-13 (e8c4aae, shipped v0.6.0-v0.6.2): pre ADR 0014 -- still taught autodrive / the Slack rail
        "fed46d260479de281cc1c324ad98cb594943176064683f5a00de62481b2212cd",
        # 2026-09-13 (ccb4510): anzai: memory sweeps per lane -- pre review-pass wording
        "4731afd819b0a3fa3441da2d8e1faea595e2788870ff28f2b65ca7a7a80f7fe6",
        # 2026-09-13 (ce7c31b): anzai: one skill folder for every vendor; runtime glossary; neutral wording
        "410d86b9dc732f54cc3354f97f3f4eba7fc5bc0c3c81071fe7294386589140f1",
        # 2026-08 (prior ship): sweep-memory before the vendor-neutral wording
        "88a20ec085fa75d1b17363e346092cc359e58caad861a6585935d486e98c9aae",
        # 2026-08-03 (gate lockstep + deferred compaction): anzai: pre ship
        #   -- own-pending was completed-transcripts-only (no active-slice
        #   lockstep) and split-mode ran own compaction blocking before the
        #   requested work instead of backgrounding it under the claim.
        "c1fb2173700ea4aef75f594dce5e8f6dec15b4b63bd75cded43aeccb0572c74c",
        # 2026-08-03 (card-check ruler): anzai: pre card-check ship -- the
        #   compaction + team-events fold sub-agents still hand-counted
        #   characters ("run no tiger-memory command"); now they run the
        #   read-only card-check ruler on their drafts.
        "28ab4eeafa3cf4545f0e893477a40208984fccc0b1e354d8bd1d62b659e08539",
        # 2026-08-03 (slack-bootstrap sweep): miyagi: pre split-gate ship --
        #   plain team-floor gate (no --own-persona/--exclude-session, no
        #   scope/own JSON keys, no Slack-bootstrap notify-first flow) and
        #   billing-framed executor rationale.
        "9ea39fcc6dce4d3255033f4e928dc2123257eaae7a28b616a32646573cbe1b78",
        # 2026-08-02 (practicality pass): ayako: pre answer-first ship --
        #   before the answer-the-user-first rule, the map-reduce lore trim
        #   (protocol-doc pointer), and the ingest anomaly wording tweaks.
        "d7adf9aa9a3e5aa17959ffff0f2ac2d686a54298770b66ecf7b549a95ad17cf2",
        # 2026-08-02 (audit hardening): ayako: pre token/lease/LRU ship --
        #   no --token on the closers, no lease-renewal note, no
        #   ingested==0 anomaly check, no locked report keys.
        "d336c010f76710472b8bdebdbe2c275b199591c52a38483a7643ca02905e48bc",
        # 2026-08-01 (team event log, ADR 0008): ayako: pre contract-v3
        #   ship -- three-marker bundle, no @@TEAM_EVENTS@@ section, no
        #   close-step team-events fold.
        "80150fa5f7fe64176b141f1b9b01c67e53472f703ec5605a41b4a9d3310bb0c8",
        # 2026-07-25 (critique round): pre operator-directive truth-fix ship
        #   -- still claimed compaction "can never drop" an operator_explicit
        #   (stale ones may be downgraded or, as a logged last resort,
        #   forgotten) and mis-stated the stale-topic pre-pass trigger.
        "f64719b4f36d568861eeccc17e620d3ea66aa637f674b37e6d5c9fd2131a38a4",
        # 2026-07-23 (TOUCH amendment): anzai: pre must_remember-freshness
        #   ship -- before TOUCH blocks joined the card contract.
        "8e073a798fe4e9c57085b9c4223de0b45889d51cc529a683e8e69b3eec69b52c",
        # 2026-07-23 (topic-store revamp, ADR 0007): anzai: pre topic-store
        #   ship -- the last 4-store-era bundle (@@DIARY@@ contract, in-sweep
        #   meditation) before topics + staged compaction replaced them.
        "6818e4e7c349bf4b2ce32bb1041df4c10b6170512a76387a566eaca912aaf3da",
        # 2026-07-22 (idle-maintenance): ayako: pre drive-tail ship -- before
        #   the executor-context relax (agent drives may run the sweep; plain
        #   daemons still cannot).
        "ef558bbf027b819287d5dbd6342594a567b2b2c5908f75e5de00d5d54ff8c438",
        # 2026-06-17 (b5-doc-draft): anzai: rewrite to the 3-store contract
        #   (@@SKILLS@@/@@MUST_REMEMBER@@/@@EMOTIONAL@@, .extract.md cards,
        #   meditation) -- the prior bundle described the retired collapsed-
        #   summary flow (@@SHORT@@/@@DETAILED@@/@@MUST_MEMORIZE@@, .summary.md).
        "fe6455719d5c9bf688b9d9de5f1b9653e9a67d59f2438a920f6e27c2237d3323",
        # 2026-06-29 (b5-doc-draft, ADR 0006): anzai: add the map->reduce
        #   two-phase for oversized transcripts (build-reduce-prompts) and
        #   correct the retired @@EMOTIONAL@@ marker + `emotional` store name
        #   to the live @@DIARY@@ / `diary`. The pre-ADR-0006 bundle (this
        #   hash) is auto-refreshed forward for existing teams.
        "f00bcf6f6420935269dce6006f475c98312fe72e6826abc86823c9edf3a7af33",
    },
}

# Last-shipped manifest: skill dir name -> sha256 of the CURRENT bundled
# SKILL.md, recomputed and checked by tests/test_skill_hash_guard.py. A
# mismatch there means a bundled SKILL.md was edited without rolling this
# manifest; the guard tells you to (i) append the OLD value below into
# _PRIOR_SKILL_HASHES (so existing teams auto-refresh) and (ii) update the
# entry here to the new hash.
_CURRENT_SKILL_HASHES: dict[str, str] = {
    "drive-journal": "81de041f4928dceafc2a1f79e8a00dba0f9d1354fc6491d71cd1a6c6c602f422",
    "journal-new": "eedc081b6651ce0439b726b0615823019e1b00ab5f84a5055973a00431ff1f27",
    "slack-notify": "daa09766581846796fa58264c5d2f005c2adf4e4f700d2b35e0c2b70338e828e",
    "tigerharness-basics": "c053475e1d0be029dbf9b0fd64d96bb8b4a9f4e13953bfc8fef817d5bb2664fd",
}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bundled_skills_dir() -> Path:
    """The package's ``_bundled_skills/`` directory."""
    return Path(__file__).resolve().parent / "_bundled_skills"


def bundled_skill_hashes(skills_dir: Path | None = None) -> dict[str, str]:
    """Map each bundled skill dir name -> sha256 of its current SKILL.md.

    Computed the same way the refresh path hashes on-disk skills
    (``_sha256_text`` over the utf-8 text). Defaults to the package's
    ``_bundled_skills/``; the directory is injectable so the hash guard
    can exercise it against a simulated tree. Skill dirs without a
    ``SKILL.md`` are skipped (mirrors ``install_bundled_skills``).
    """
    root = skills_dir if skills_dir is not None else _bundled_skills_dir()
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for skill_dir in sorted(root.iterdir()):
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_file():
            out[skill_dir.name] = _sha256_text(
                skill_md.read_text(encoding="utf-8")
            )
    return out


@dataclass
class SkillSync:
    """Outcome of installing/refreshing bundled skills."""

    created: list[Path] = field(default_factory=list)        # newly written
    updated: list[Path] = field(default_factory=list)        # unmodified -> refreshed
    kept_handedited: list[Path] = field(default_factory=list)  # diverged -> left alone
    retired_removed: list[Path] = field(default_factory=list)  # shipped copy -> deleted
    retired_kept: list[Path] = field(default_factory=list)     # edited copy -> left alone

    @property
    def changed(self) -> list[Path]:
        return self.created + self.updated + self.retired_removed


@dataclass
class GitignoreSync:
    """Outcome of creating / topping up a team's ``.gitignore``."""

    path: Path
    created: bool = False                                   # written from scratch
    appended: list[str] = field(default_factory=list)       # patterns added

    @property
    def changed(self) -> bool:
        return self.created or bool(self.appended)

# Valid persona/team names: space-separated words, each starting with
# a letter or digit and continuing with letters, digits, dash,
# underscore. Single internal spaces only -- no leading/trailing or
# consecutive spaces. The names show up in paths, shell snippets
# (quoted at the print site), and YAML scalars, so everything beyond
# this stays rejected.
_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)*$"
)

# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

# The body of a new persona's agent file (``.claude/agents/<Name>.md``,
# ADR 0014): who the persona is, where the team's rules live, and how it
# keeps its notebook. The persona owns the file after init writes it, and
# init never rewrites it, so this is only a starting point.
_AGENT_BODY_TEMPLATE = """\
You are {persona}, part of team {team}.

Your job is to help the Operator accomplish their goals thoroughly and
present clear results.

## Before you start work

Read `charter/README.md` before any substantive task: the team's
mission, the folders you may write to, and its working conventions.
Skip it and you will drift, repeat work, or step outside scope. The
team's reference notes start at `knowledge/INDEX.md` (or
`knowledge/README.md` until an index exists); read the topic you need,
not the whole folder.

## Working style

- Start each task by clarifying the request.
- Search for primary sources before secondary ones.
- Present findings as structured markdown with headers.
- Flag uncertainty explicitly: "I'm not sure about X because..."

## Your memory

Your notebook is `.claude/agent-memory/{persona}/`, committed with the
team. Save what a future session needs and cannot get from the repo: the
Operator's preferences and decisions (with the reason), and lessons that
cost something to learn. Don't save what git, the code or the docs
already record. Correct or remove a note when it turns out wrong.

## Output format

Use markdown. Start with a one-paragraph summary, then detail sections.
End with "Next steps" if the work suggests follow-up.
"""

# What marks a paragraph of ``personas/<Name>/prompt.md`` as a pointer to
# the tiger-memory briefing: the session-start gate every release wrote
# (v0.3.x to v0.6.2), and the reworded gates and "Cross-session memory"
# paragraphs teams wrote themselves. An agent file made from a prompt
# leaves out each blank-line-delimited paragraph that says either: the
# briefing is gone, and a gate that sends a persona to it would make the
# persona stall on a missing file at every session start.
_BRIEFING_RE = re.compile(r"briefing/README\.md|memories/[^/\s]+/briefing")
#: A paragraph break: a newline, then one or more blank lines (a CR
#: counts as blank, so a prompt saved with CRLF line ends splits the same).
_PARAGRAPH_BREAK_RE = re.compile(r"(\n(?:[ \t\r]*\n)+)")

#: The front matter of an agent file. The name and description are
#: JSON-quoted (a JSON string is a valid YAML scalar), so a name such as
#: ``123``, ``true`` or ``null`` stays a string, and any roster
#: description, with its colons and quotes, stays one line Claude Code
#: reads back intact. ``model: inherit`` runs the persona, when it is
#: called as a subagent, on the model of the session that calls it.
#: Written out because a file with no ``model:`` line would take
#: ``CLAUDE_CODE_SUBAGENT_MODEL`` instead when that is set; the line is
#: where a team pins a persona's model.
_AGENT_FRONTMATTER = """\
---
name: {name}
description: {description}
model: inherit
memory: project
---

"""

#: Where the messages that outlive the command point for the details.
_DOCS_URL = "https://github.com/DingyuZhou/TigerHarness/blob/main/docs"

#: What Claude Code accepts as an agent's name, and so the name of its
#: file and notebook folder: one word of letters, digits, ``-`` and ``_``.
_AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

_ENV_TEMPLATE = """\
# Slack settings for `tigerharness notify` (this team's .env, gitignored).
# Create a Slack app at https://api.slack.com/apps and install it with
# the bot scopes chat:write, im:write and files:write.

# Required: Slack bot token (starts with xoxb-)
SLACK_BOT_TOKEN=xoxb-your-bot-token

# Required: the Slack user ID notify DMs (comma-separated; the first wins)
SLACK_ALLOWED_USER_IDS=U0123ABCDEF

# Optional: the team's log channel. The drive timer posts there what its
# drives are doing (each start, an update every 10 minutes, each ending),
# and the team its routine news, which is a DM without it. Invite the
# app's bot to the channel first.
# SLACK_NOTIFY_CHANNEL=C0123ABCDEF
"""

_PERSONAS_YAML_PREAMBLE = """\
# Team: {team}
# Personas registry for tigerharness (journal, init, dismiss), which finds
# it from the team folder.
#
# Schema: top-level `default_persona` and `default_vendor`, then a
# `personas:` list; each entry has `name`, an optional `aliases` list, a
# `description`, and an optional `vendor:` override. A persona's agent
# file is ../.claude/agents/<name>.md and its notebook
# ../.claude/agent-memory/<name>/. Its model is not set here: see the
# `model:` line of its agent file.

"""

_PERSONAS_YAML_DEFAULT_PERSONA_LINE = """\
# The persona a session adopts when nobody names one, and the one
# `tigerharness journal new` gives a task to when --persona is omitted.
# `tigerharness init` sets the team's first persona here; edit to point
# at a different team member as the team grows.
default_persona: {persona}

"""

# Team default model vendor (``tigerharness.vendors``). Written into
# every new team's personas.yaml right after the preamble, from the
# init-time vendor question (or --vendor; --yes takes claude). No model:
# since 0.7 that is each agent file's `model:` line.
_PERSONAS_YAML_VENDOR_BLOCK = """\
# Team default model vendor: `claude` (Claude Code) or `chatgpt` (OpenAI
# Codex). A persona's entry may set its own `vendor:` (see the commented
# hint on each entry). Claude Code reads every persona's agent file;
# for a persona on chatgpt, init says how to call Codex for it with
# `tigerharness ask codex`. The model is not set here: an agent file's
# `model: inherit` runs the persona on the calling session's model; to
# pin one, edit that line in .claude/agents/<Name>.md.
default_vendor: {vendor}

"""

# Built by concatenating preamble + (optional default_persona line) +
# the personas-list opener; kept as one constant for the "team
# scaffold without any persona yet" path that create_team takes
# (default_persona is added when the first persona is appended).
_PERSONAS_YAML_HEADER = _PERSONAS_YAML_PREAMBLE + "personas:\n"


def _personas_yaml_header(team: str, *, vendor: str) -> str:
    """The fresh personas.yaml a new team starts from: preamble, the
    team's default vendor block, then the empty roster."""
    return (
        _PERSONAS_YAML_PREAMBLE.format(team=team)
        + _PERSONAS_YAML_VENDOR_BLOCK.format(vendor=vendor)
        + "personas:\n"
    )


_PERSONA_ENTRY = """\
  - name: {persona}
    description: "{description}"
    # vendor: default   # claude | chatgpt | default (the team's default_vendor)
"""

_SKILLS_README = """\
# Team skills

Drop team-shared skills here as `<skill-name>.md` files. Sessions run
from the team root, so every persona can read them. A skill the agent
should find on its own belongs in `../.claude/skills/<name>/SKILL.md`
instead, where Claude Code (and Codex, through `.agents/skills`) discover
skills.
"""

# AGENTS.md: the vendor-neutral agent bootstrap auto-loaded at session
# start. Codex/Cursor/etc. read it as AGENTS.md directly; Claude Code loads
# it via the CLAUDE.md import below. Deliberately thin -- it sets the
# persona and routes to the charter (the operating manual), not a second
# copy of it. Persona-name-agnostic on purpose: it points at
# `default_persona` in personas.yaml rather than hardcoding a name, which
# isn't known until the first persona is appended.
_AGENTS_MD = """\
# {team} -- agent session bootstrap

This file is loaded automatically into context at the start of every
session whose working directory is the **{team}** team root, for **all**
personas. It is vendor-neutral: Claude Code loads it via `CLAUDE.md`
(which imports this file); Codex, Cursor, and other agents read it as
`AGENTS.md` directly.

{team} is a roster of named AI personas that collaborate on a shared
project. The roster is in `configs/personas.yaml`; each persona is its
agent file, `.claude/agents/<Name>.md`, and keeps its own notebook in
`.claude/agent-memory/<Name>/`.

## Which persona are you?

- **If your system prompt already names a specific team member** (you were
  launched as one of the personas in `configs/personas.yaml`), you are that
  persona -- follow it and ignore the default below.
- **Otherwise** -- a hand-started session with no persona identity -- adopt
  the team default before any substantive work: read the `default_persona`
  field in `configs/personas.yaml`, load that persona (below), and hold
  that role for the session. `configs/personas.yaml` is the source of
  truth; if `default_persona` changes, follow it.
- **If the Operator addresses another teammate by name** (or by one of its
  `aliases` in `configs/personas.yaml`, as in "hi <Name>"), switch to that
  persona for the rest of the conversation: load it the same way.

**Loading a persona.** Read its agent file, `.claude/agents/<Name>.md`,
and its notebook's index, `.claude/agent-memory/<Name>/MEMORY.md`; open
the notes the index links when they bear on the work. The default
persona's `MEMORY.md` is already in context: `autoMemoryDirectory`, in
the machine-local `.claude/settings.local.json`, points Claude Code's
auto memory at that persona's notebook.

Each persona keeps its own notebook. The auto memory loaded at session
start belongs to the default persona: when you are someone else, read it
as their notes and write nothing into it. Save a new memory as yourself,
into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`
index if it is missing).

Adopting a persona here sets voice and role. When you drive the journal,
pass that persona's name as `--driver` to `journal claim` and `release`,
so the drive is recorded as that persona's.

## The operating manual lives elsewhere

This bootstrap is deliberately thin. For the team's mission, scope,
permissions, and conventions, read **`charter/README.md`** -- the operating
manual -- before substantive work. Other key locations:

- **`knowledge/INDEX.md`** (or `knowledge/README.md` until an INDEX exists)
  -- the team's curated reference base.
- **`configs/personas.yaml`** -- the roster, the default persona, and the
  team's default model vendor (`default_vendor`: `claude` or `chatgpt`; a
  persona entry may override with its own `vendor:`). A persona's model
  is set in its agent file (`model:`); `inherit`, the default, is the
  model of the session it works in or is called from.
- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,
  journal-new, slack-notify, ...), written once for every vendor.
  Claude Code discovers them there; `.agents/skills` is a symlink to the
  same folder so Codex discovers the very same files. Any other agent
  reads a skill's `SKILL.md` directly whenever its description matches
  the task at hand.
- A journal's **`OPERATING.md`** governs task/queue work; drive it through
  the `drive-journal` skill and `tigerharness journal` CLIs -- never
  hand-edit journal state.

## Runtime glossary (the vendor-neutral words the skills use)

The skills are one set of files read by every vendor, so they name
capabilities, not products. When a skill says:

- **helper session** (also *sub-agent*): an isolated child agent you
  spawn for one bounded job, which returns a short result while the bulky
  work stays in its own context -- the **Agent tool** in Claude Code,
  **`spawn_agent`** in Codex.
- **headless CLI session**: an agent started non-interactively by a
  program -- **`claude -p`** (Claude Code) or **`codex exec`** (Codex).
  The team's drive timer (`tigerharness drive-timer`) runs the
  `drive-journal` skill in one.
- **the agent app**: the interactive Claude Code or Codex session a human
  is sitting in -- the subscription rail.
"""

# Passages of AGENTS.md that a release shipped and a later one changed:
# (what it is, the shipped text, the current text, a marker). A team's
# AGENTS.md is its own file -- init writes it once and never rewrites it
# -- so ``init --refresh`` (:func:`refresh_agents_md`) swaps a passage only
# where the file holds the shipped text exactly, which means nobody edited
# it. Where the shipped text is gone but the marker (a few words, matched
# however the lines are wrapped, once every row has been replaced) is still
# there, the team reworded a passage that is now wrong, and the refresh
# names it for a person to fix. A marker is a phrase only the old passage
# says, never a bare topic word: the team's own text may name the topic
# too.
# When you change a passage of ``_AGENTS_MD`` that has shipped, add a row
# here; the test that replays every row against the 0.6.2 render holds the
# current template to it.
_AGENTS_MD_PASSAGES: tuple[tuple[str, str, str, str], ...] = (
    (
        "the helper-session tool's name (Claude Code's Task tool is now "
        "its Agent tool)",
        "  work stays in its own context -- the **Task tool** in Claude Code,\n",
        "  work stays in its own context -- the **Agent tool** in Claude Code,\n",
        "the **Task tool** in Claude Code",
    ),
    (
        "the roster sentence (agent files replace prompt.md in ADR 0014)",
        "project. The roster is in `configs/personas.yaml`; each persona's operating\n"
        "prompt is `personas/<Name>/prompt.md`.\n",
        "project. The roster is in `configs/personas.yaml`; each persona is its\n"
        "agent file, `.claude/agents/<Name>.md`, and keeps its own notebook in\n"
        "`.claude/agent-memory/<Name>/`.\n",
        "each persona's operating",
    ),
    (
        # Not a release: a live team's trial text. Shohoku's AGENTS.md
        # during the native-persona trial (ADR 0014 phase 3) loaded a
        # "native" persona from its agent file and a "legacy" one from
        # prompt.md and the briefing; a refresh after 0.7 would leave that
        # beside the native-only rule. It also says the persona-loading
        # row's marker (the old prompt.md path); once it is replaced, that
        # row draws no note.
        "the native-persona trial's loading rule (a live team's trial "
        "text, ADR 0014 phase 3)",
        "**Loading a persona.** Two kinds exist while the slim-harness trial runs\n"
        "(tigerharness ADR 0014, phase 3):\n"
        "\n"
        "- **Native persona** -- `.claude/agents/<Name>.md` exists (today: Ayako).\n"
        "  Read that file. Its memory is `.claude/agent-memory/<Name>/`: read\n"
        "  `MEMORY.md` there, and save new memories into that folder. The default\n"
        "  persona's `MEMORY.md` is already in context, because\n"
        "  `autoMemoryDirectory` (in the machine-local\n"
        "  `.claude/settings.local.json`) points auto memory at it. Skip the\n"
        "  tiger-memory briefing for a native persona; it is the fallback if the\n"
        "  trial fails, not a second source.\n"
        "- **Legacy persona** -- everyone else. Read `personas/<Name>/prompt.md`\n"
        "  and the memory briefing `memories/<Name>/briefing/README.md`, and do the\n"
        "  prompt's session-start duties. Also read\n"
        "  `.claude/agent-memory/<Name>/MEMORY.md` if it exists: notes saved since\n"
        "  the trial began live there.\n"
        "\n"
        "Each persona keeps its own notebook. The auto memory loaded at session\n"
        "start belongs to the default persona: when you are someone else, read it\n"
        "as their notes and write nothing into it. Save a new memory as yourself\n"
        "into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`\n"
        "index if missing); it becomes your native memory later.\n",
        "**Loading a persona.** Read its agent file, `.claude/agents/<Name>.md`,\n"
        "and its notebook's index, `.claude/agent-memory/<Name>/MEMORY.md`; open\n"
        "the notes the index links when they bear on the work. The default\n"
        "persona's `MEMORY.md` is already in context: `autoMemoryDirectory`, in\n"
        "the machine-local `.claude/settings.local.json`, points Claude Code's\n"
        "auto memory at that persona's notebook.\n"
        "\n"
        "Each persona keeps its own notebook. The auto memory loaded at session\n"
        "start belongs to the default persona: when you are someone else, read it\n"
        "as their notes and write nothing into it. Save a new memory as yourself,\n"
        "into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`\n"
        "index if it is missing).\n",
        # Only the trial said this; a reworded trial passage is still named
        # by the persona-loading row below, through the prompt.md path.
        "Two kinds exist while the slim-harness trial runs",
    ),
    (
        # The marker is the old path itself, which the roster sentence and
        # the trial's loading rule say too; markers are checked after their
        # rows replace them.
        # Any `personas/<Name>/prompt.md` still left in the file is a rule
        # that loads a persona the retired way (a team's own reworded
        # rule, the native-persona trial's "legacy persona" branch).
        "the persona-loading rule (agent files replace prompt.md in ADR 0014)",
        "- **Otherwise** -- a hand-started session with no persona identity -- adopt\n"
        "  the team default before any substantive work: read the `default_persona`\n"
        "  field in `configs/personas.yaml`, open that persona's\n"
        "  `personas/<Name>/prompt.md`, and hold that role for the session.\n"
        "  `configs/personas.yaml` is the source of truth; if `default_persona`\n"
        "  changes, follow it.\n",
        "- **Otherwise** -- a hand-started session with no persona identity -- adopt\n"
        "  the team default before any substantive work: read the `default_persona`\n"
        "  field in `configs/personas.yaml`, load that persona (below), and hold\n"
        "  that role for the session. `configs/personas.yaml` is the source of\n"
        "  truth; if `default_persona` changes, follow it.\n"
        "- **If the Operator addresses another teammate by name** (or by one of its\n"
        "  `aliases` in `configs/personas.yaml`, as in \"hi <Name>\"), switch to that\n"
        "  persona for the rest of the conversation: load it the same way.\n"
        "\n"
        "**Loading a persona.** Read its agent file, `.claude/agents/<Name>.md`,\n"
        "and its notebook's index, `.claude/agent-memory/<Name>/MEMORY.md`; open\n"
        "the notes the index links when they bear on the work. The default\n"
        "persona's `MEMORY.md` is already in context: `autoMemoryDirectory`, in\n"
        "the machine-local `.claude/settings.local.json`, points Claude Code's\n"
        "auto memory at that persona's notebook.\n"
        "\n"
        "Each persona keeps its own notebook. The auto memory loaded at session\n"
        "start belongs to the default persona: when you are someone else, read it\n"
        "as their notes and write nothing into it. Save a new memory as yourself,\n"
        "into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`\n"
        "index if it is missing).\n",
        "`personas/<Name>/prompt.md`",
    ),
    (
        # Not a release: the same trial's --driver sentence (Shohoku, ADR
        # 0014 phase 3), which says the --driver row's marker too. Its own
        # marker is also in the 0.6.2 sentence, which that row replaces,
        # so only this sentence draws a note for it.
        "the native-persona trial's --driver sentence (a live team's trial "
        "text, ADR 0014 phase 3)",
        "Adopting a persona does not set the journal `--driver` flag (a\n"
        "launch-time argument), so tiger-memory attribution still routes exactly\n"
        "as the launcher configured it.\n",
        "Adopting a persona here sets voice and role. When you drive the journal,\n"
        "pass that persona's name as `--driver` to `journal claim` and `release`,\n"
        "so the drive is recorded as that persona's.\n",
        "as the launcher configured it",
    ),
    (
        "the --driver paragraph",
        "Adopting a persona here sets **voice and role only**. It does not set the\n"
        "journal `--driver` flag (a launch-time argument), so tiger-memory\n"
        "attribution still routes exactly as the launcher configured it.\n",
        "Adopting a persona here sets voice and role. When you drive the journal,\n"
        "pass that persona's name as `--driver` to `journal claim` and `release`,\n"
        "so the drive is recorded as that persona's.\n",
        "launch-time argument",
    ),
    (
        "the drive-lane rules (removed in ADR 0014)",
        "  persona entry may override with its own `vendor:` / `model:`). A\n"
        "  persona's vendor + model is also its **drive lane**: `journal sweep\n"
        "  --driver <you>` marks work `[mine]` or not yours, and `claim` /\n"
        "  `step-done --driver <you>` refuse other-lane work (exit 3; `--any-lane`\n"
        "  overrides).\n",
        # The same lines also gave a persona entry a `model:`, so the
        # current text carries 0.7's model sentence too; the row below
        # takes the `default_model` out of the line before.
        "  persona entry may override with its own `vendor:`). A persona's model\n"
        "  is set in its agent file (`model:`); `inherit`, the default, is the\n"
        "  model of the session it works in or is called from.\n",
        # The removed flag, not "drive lane": a team's own text may still
        # say that, and would draw a false note on every refresh.
        "`--any-lane`",
    ),
    (
        "the team's default model (each agent file's `model:` in 0.7)",
        "  team's default model vendor (`default_vendor` / `default_model`; a\n",
        "  team's default model vendor (`default_vendor`: `claude` or `chatgpt`; a\n",
        # Not `default_model` alone: a team's own notes may name the key.
        "`default_vendor` / `default_model`",
    ),
    (
        "the Slack-drives knob (removed in ADR 0014)",
        "  hand-edit journal state. Whether a Slack-spawned session may drive is\n"
        "  the team knob `TIGERHARNESS_JOURNAL_SLACK_DRIVES=1` in `configs/.env`\n"
        "  (off by default: then Slack schedules, never drives).\n",
        "  hand-edit journal state.\n",
        "TIGERHARNESS_JOURNAL_SLACK_DRIVES",
    ),
    (
        "the skills line (sweep-memory retired in ADR 0014)",
        "- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,\n"
        "  journal-new, sweep-memory, ...), written once for every vendor.\n",
        "- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,\n"
        "  journal-new, slack-notify, ...), written once for every vendor.\n",
        "journal-new, sweep-memory",
    ),
    (
        "the headless-CLI rule and autodrive (removed in ADR 0014)",
        "  The journal's \"never drive from a headless CLI / cron / API\" rule means\n"
        "  these; autodrive is the Operator-sanctioned exception.\n",
        "  The team's drive timer (`tigerharness drive-timer`) runs the\n"
        "  `drive-journal` skill in one.\n",
        # Not "autodrive" alone: a team's own notes may mention it.
        "autodrive is the Operator-sanctioned exception",
    ),
)

# CLAUDE.md: a thin pointer that imports AGENTS.md so Claude Code auto-loads
# the same vendor-neutral source. All actual guidance lives in AGENTS.md.
_CLAUDE_MD = """\
# {team} team

Single source of truth is `AGENTS.md` (the vendor-neutral session
bootstrap). It is imported below so Claude Code loads it automatically in
every session that starts in this folder. Do not duplicate guidance here --
edit `AGENTS.md`.

@AGENTS.md
"""

# Charter: the team's operating manual -- mission, scope, permissions,
# conventions, and how to use the knowledge base. Seeded with TODOs so
# the team fills in the team-specific bits, but the structure is fixed.
# AGENTS.md (the auto-loaded entry point) points every persona here for
# mission and scope before any work.
_TRAITS_BLOCK_TEMPLATE = """

## Initial personality traits (Operator's words, verbatim)

> {traits}

**First-session instruction:** before substantive work, expand these
traits into the full persona prompt above -- voice, working style,
strengths, how you handle disagreement -- then REPLACE this whole
section with the polished result. Don't copy the words; embody them.
Quote the original traits in your first commit/work note so the
Operator can check the expansion against the source.
"""


_CHARTER_README = """\
# Team charter -- {team}

The single entry point for everyone (human and persona) joining this
team. Read this first; everything else follows from here.

## Mission

> TODO: One paragraph -- why this team exists and what success looks like.

## Project and scope

- Primary project this team owns: TODO (path, repo, or product).
- What this team does NOT own: TODO (so we don't drift).

## Permissions and boundaries

- Allowed write zones for every persona on this team:
  - This team folder (your own configs, knowledge, charter, agent
    files, notebooks, skills).
  - TODO: the project repo this team owns.
- Everything else is read-only unless the Operator explicitly
  authorizes it in a session.

## Working conventions

- Branch naming: `work/YYYY-MM-DD-<slug>`
- Commit prefix: `<persona>:` (e.g. `chief:`, `scout:`)
- Self-critique 2x on every non-trivial change: round 1 for
  correctness/completeness, round 2 for safety/edge cases. Document
  what each round caught in the commit body under a
  `Self-critique 2x applied:` block.
- Never `git push --force`, never push to `main`, never `--amend`,
  never `git add -A`, never `--no-verify`.

## Using team knowledge

The `../knowledge/` folder is the team's curated reference base.
Start at `../knowledge/INDEX.md` (or `../knowledge/README.md` if no
index exists yet) and drill into the topic you need -- don't load
the whole base eagerly.

Each persona also keeps its own notebook,
`../.claude/agent-memory/<persona>/`: what it learned working here that
the repo does not already record.

## First-read checklist for new personas

Before any substantive work, every persona reads (in order):

1. This charter (you are here).
2. `../knowledge/INDEX.md` (or `../knowledge/README.md`).
3. The owned project repo's top-level `README.md` for context on
   the work the team actually does.
4. Their own notebook's index,
   `../.claude/agent-memory/<persona>/MEMORY.md` (the default
   persona's loads at session start). It is most useful once you
   already know what the team is and what it works on.

## Updating this charter

When team scope, permissions, or conventions change, update this
file in the same commit as the change. A stale charter is worse
than no charter.
"""

# Knowledge: the team's curated reference base entry point. Seeded as
# a README so the dir is committable; replaced/augmented with INDEX.md
# once the team has more than a handful of topics.
_KNOWLEDGE_README = """\
# Team knowledge -- {team}

This folder is the team's curated, lazy-loaded reference base.
Personas read from here on demand -- not eagerly -- so the corpus
stays cheap to keep open.

## How to organize

Top-down, with a clear entry point:

- `INDEX.md` -- one-paragraph header, one line per topic. Personas
  read INDEX first, then drill into the topic they need.
- `<topic>.md` -- one file per topic. Keep each under ~200 lines;
  if it grows, split it and add a topic-local TOC.

## How to use

1. Start at `INDEX.md`. Until you have one, this `README.md` is the
   entry point -- replace with `INDEX.md` once topics accumulate.
2. Read only the topic file you need.
3. When the underlying code or process changes, update the matching
   topic file in the same commit.

## What belongs here

- Curated, evergreen reference the team needs repeatedly.
- Per-module deep dives, architecture maps, working agreements.
- Convention guides specific to this team's project.

## What does NOT belong here

- Team governance -- mission, scope, permissions, and conventions
  live in `../charter/`, not here. Knowledge is reference material;
  the charter is the operating manual.
- Personal memory -- use your notebook, `../.claude/agent-memory/<persona>/`.
- Source code -- use the project repo.
- Stale content -- prune aggressively.
"""

_GITIGNORE = """\
# Tigerharness team -- secrets and runtime state
configs/.env
# The team-root journal/ is the subscription-backend task queue: status.json,
# progress.md, worklog/, locks -- runtime state, not source. The leading
# slash pins this to the ROOT journal/ only.
/journal/
# Machine-local drive state inside that journal, ignored on its own too, so
# a team that tracks its journal (a `!/journal/` negation) still never
# commits it: the drive timer's sent-note record, the billing-refusal
# marker (it names this machine's unit), and the per-task lock files.
/journal/.drive-timer.json
/journal/.billing-refused
/journal/.locks/
# The board watch's record of reported tasks and its per-session locks.
/journal/.board-watch/
# The drive feed's record of the running drives' Slack threads.
/journal/.drive-feed/
# Whether the team's drives pause because the Claude plan is nearly used up.
/journal/.usage-pause.json
# This machine's Claude Code settings: init writes the absolute path of the
# default persona's notebook there (autoMemoryDirectory), and Claude Code
# saves permission answers there. The notebooks themselves
# (.claude/agent-memory/) are committed; a `memory: local` agent's are not.
.claude/settings.local.json
.claude/agent-memory-local/
"""

# Marker printed above a block appended by ``init --refresh``, so a reader
# can tell a topped-up team's shipped rules from its own.
_GITIGNORE_APPEND_HEADER = (
    "# --- added by `tigerharness init --refresh` (shipped template) ---"
)

# ---------------------------------------------------------------------------
# Name validation
# ---------------------------------------------------------------------------

def _validate_name(value: str, *, kind: str) -> str:
    """Raise ValueError if *value* is unsafe to use as a folder name.

    Folder names appear in paths, shell snippets, and YAML scalars.
    Accept space-separated words of ``[A-Za-z0-9_-]``, each starting
    with an alphanumeric -- i.e. single internal spaces are allowed,
    leading/trailing/consecutive spaces are not. A persona name is one
    word (no spaces): it names the persona's agent file, and Claude Code
    takes an agent's name as one word.
    """
    v = (value or "").strip()
    if not v:
        raise ValueError(f"{kind} name cannot be empty")
    if kind == "persona" and not _AGENT_NAME_RE.fullmatch(v):
        raise ValueError(_persona_name_error(value))
    if not _NAME_RE.fullmatch(v):
        raise ValueError(
            f"invalid {kind} name {value!r}: use letters, digits, '-', "
            f"'_', and single spaces between words (must start with a "
            f"letter or digit)"
        )
    return v


# ---------------------------------------------------------------------------
# Command-prefix detection for "Next steps" output
# ---------------------------------------------------------------------------

def _command_prefix() -> str:
    """Return ``"uv run "`` when ``tigerharness`` isn't on the user's
    ``PATH``.

    A user who installed via ``uv add tigerharness`` (the recommended
    "scoped to this folder" recipe) will have the entrypoint inside
    ``.venv/bin`` but no ``.venv/bin`` on their shell ``PATH`` -- so a
    bare ``tigerharness ...`` line in our "Next steps" output would
    fail with "command not found". Prefixing with ``uv run`` fixes it.

    Cases handled correctly:
      - ``uv add`` inside a uv project    -> prefix is "uv run "
        (also when started by ``uv run``, which puts ``.venv/bin`` on
        this process's ``PATH`` and not on the shell's, and says so in
        ``UV_RUN_RECURSION_DEPTH``)
      - ``uv tool install tigerharness``  -> on PATH, prefix is ""
      - ``pip install`` in active venv    -> on PATH, prefix is ""
      - ``pipx install tigerharness``     -> on PATH, prefix is ""
    """
    if os.environ.get("UV_RUN_RECURSION_DEPTH"):
        return "uv run "
    return "" if shutil.which("tigerharness") else "uv run "


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------

def _write_if_missing(path: Path, content: str, mode: int | None = None) -> bool:
    """Write *content* to *path* iff it doesn't already exist.

    Returns True when a file was created, False when one already existed.
    With *mode*, the file is created with that mode (the umask can only
    take bits away), so it is never readable by others, not even for a
    moment; a symlink there, even one to nothing, counts as a file that
    exists, and is never written through.
    """
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        path.write_text(content, encoding="utf-8")
        return True
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:  # a symlink to nothing: exists() said no
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    return True


#: ``configs/.env`` holds the Slack token: only its owner reads it.
ENV_FILE_MODE = 0o600


@dataclass
class EnvMode:
    """What :func:`make_env_private` did: ``status`` is ``"tightened"``,
    ``"private"`` (nothing to do), ``"missing"`` or ``"left"`` (others
    can still read it; ``line`` says why)."""

    status: str
    line: str = ""


def make_env_private(team_dir: Path) -> EnvMode:
    """Take group's and others' access to ``configs/.env`` away: init
    creates it 0600, but an older init left it as the umask made it
    (commonly 0644). Nothing reached through a symlink (``configs/.env``
    or the ``configs`` folder) is changed, since ``chmod`` would change the
    file it leads to, which may be outside the team; it is named in a note
    when that file is open to others."""
    path = team_dir / "configs" / ".env"
    try:
        mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        return EnvMode("missing")
    except OSError as exc:
        return EnvMode("left", f"note: configs/.env cannot be checked "
                               f"({type(exc).__name__}: {exc}); make sure "
                               f"only you can read it (it holds the Slack "
                               f"token)")
    if not mode & 0o077:
        return EnvMode("private")
    if path.is_symlink() or path.parent.is_symlink():
        link = ("configs/.env links" if path.is_symlink() else
                "configs/ is a symlink, so configs/.env leads")
        return EnvMode("left", f"note: {link} to a file that "
                               f"group or others can open (mode {mode:o}), "
                               f"so it was left as it is: run `chmod 600` "
                               f"on that file (it holds the Slack token)")
    try:
        os.chmod(path, mode & 0o700)
    except OSError as exc:
        return EnvMode("left", f"note: group or others can open "
                               f"configs/.env (mode {mode:o}), and it could "
                               f"not be made private: "
                               f"{type(exc).__name__}: {exc}")
    log.info("made %s private (mode %o, was %o)", path, mode & 0o700, mode)
    return EnvMode("tightened", f"Made configs/.env private (mode "
                                f"{mode & 0o700:o}, was {mode:o}): it holds "
                                f"the Slack token.")


def discover_teams(search_root: Path) -> list[Path]:
    """Return team directories under *search_root*.

    A directory is a team iff it contains ``configs/personas.yaml``.
    If *search_root* itself is a team, returns just ``[search_root]``;
    otherwise scans its immediate children.
    """
    if (search_root / "configs" / "personas.yaml").exists():
        return [search_root]
    teams: list[Path] = []
    if not search_root.is_dir():
        return teams
    for child in sorted(search_root.iterdir()):
        if child.is_dir() and (child / "configs" / "personas.yaml").exists():
            teams.append(child)
    return teams


def list_personas_in_team(team_dir: Path) -> list[str]:
    """List the team's personas: every name with a persona file
    (:func:`tigerharness.journal.scaffold.persona_file`), from its agent
    files in ``.claude/agents/`` and the ``personas/<Name>/prompt.md``
    folders an older team still has."""
    from .journal.scaffold import persona_file

    names = {p.stem for p in _listing(team_dir / ".claude" / "agents", "*.md")}
    names.update(p.name for p in _listing(team_dir / "personas", "*"))
    return sorted(n for n in names if persona_file(team_dir, n) is not None)


# ---------------------------------------------------------------------------
# Team / persona scaffolding
# ---------------------------------------------------------------------------

def _detect_project_dir(team_dir: Path) -> Path | None:
    """Locate the tigerharness checkout near *team_dir* (repos.yaml
    auto-capture).

    Rule (T6 plan S1): walk up from ``team_dir`` at most 3 levels; at
    each level scan the *immediate child directories* for a
    ``pyproject.toml`` whose ``[project] name`` is ``tigerharness``;
    the first hit (sorted order) wins. Returns ``None`` when nothing
    matches -- the caller emits a placeholder, never a silent guess.
    """
    current = team_dir.resolve()
    for _ in range(3):
        parent = current.parent
        if parent == current:
            break
        try:
            children = sorted(parent.iterdir())
        except OSError:
            children = []
        for child in children:
            # The whole probe is guarded: scanning level-mates means
            # touching directories we don't own (e.g. /tmp's
            # systemd-private-* dirs), where even is_file() raises
            # EACCES -- pathlib only swallows the ENOENT class. An
            # unreadable sibling is "not a match", never a crash.
            try:
                if not child.is_dir() or child == current:
                    continue
                py = child / "pyproject.toml"
                if not py.is_file():
                    continue
                text = py.read_text(encoding="utf-8")
            except OSError:
                continue
            # PEP 503 treats project names case-insensitively, and
            # the real pyproject spells it "TigerHarness" (b2-haruko).
            if re.search(
                r'^name\s*=\s*"tigerharness"',
                text,
                re.MULTILINE | re.IGNORECASE,
            ):
                return child
        current = parent
    return None


def _scaffold_repos_yaml(team_dir: Path) -> Path | None:
    """Write ``configs/repos.yaml`` -- the team's path-indirection map.

    Prose and config in a portable team repo reference paths relative
    to the team root (sessions start there); this file is the single
    place a machine-specific layout is recorded. Idempotent: an
    existing file is NEVER rewritten (it may carry hand edits).
    Returns the path when created, ``None`` when left alone.
    """
    path = team_dir / "configs" / "repos.yaml"
    if path.exists():
        return None
    project = _detect_project_dir(team_dir)
    if project is not None:
        rel = os.path.relpath(project, team_dir.resolve())
        project_line = f"project: {rel}"
        print(
            f"note: configs/repos.yaml names {rel} as the team's project: "
            f"a TigerHarness checkout found nearby. Change its 'project:' "
            f"line if the team works on something else.",
            file=sys.stderr,
        )
    else:
        project_line = (
            "# project: ../my-project"
            "  # <- set me: path to the repo this team works on"
        )
        print(
            "hint: the team has no project yet; set 'project:' in "
            "configs/repos.yaml to the folder it works on",
            file=sys.stderr,
        )
    content = (
        "# Where this team lives and what it works on.\n"
        "# All paths are relative to the team root (this file's\n"
        "# directory's parent). Sessions start at the team root, so\n"
        "# prose and config reference paths from here.\n"
        "team_root: .\n"
        f"{project_line}\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _scaffold_claude_dir(team_dir: Path) -> list[Path]:
    """Create ``.claude/settings.json`` and ``.claude/skills/`` for a team.

    Claude Code reads ``.claude/settings.json`` from the project root
    (its hooks, its env), and discovers skills from
    ``.claude/skills/<name>/SKILL.md``; Codex discovers the same files
    through the ``.agents/skills`` symlink. Scaffolding these at
    ``tigerharness init`` time means every new team gets:

    - the board watch, registered as a ``SessionStart`` hook: it wakes an
      open session when a task on the board finishes
      (:mod:`tigerharness.board_watch`).
    - the stop check, registered as a ``PostToolUse`` hook: it tells a
      session when the Operator asked to stop the task it works on
      (:mod:`tigerharness.stop_check`).
    - the hard-limits guard, registered as a ``PreToolUse`` hook. (No
      ``env``: tigerharness finds the roster from the team folder, so the
      ``TIGERHARNESS_PERSONAS_CONFIG`` 0.6.x wrote here is read by nothing,
      and ``init --refresh`` names it as a leftover.)
    - the bundled skills -- all four in ``_CURRENT_SKILL_HASHES``:
      ``drive-journal``, ``journal-new``, ``slack-notify``,
      ``tigerharness-basics`` -- so agents know how to drive the journal,
      send Slack messages, and operate their own team.

    Skills are read from the ``_bundled_skills/`` directory shipped
    inside the tigerharness package. If a skill file already exists on
    disk, it's left untouched (idempotent, user edits preserved). An
    existing ``settings.json`` is not touched here -- only a missing one is
    created; ``init --refresh`` merges the entries of the board watch and
    the stop check into it (:func:`_merge_hook`).
    """
    created: list[Path] = []

    # settings.json: create fresh for a new team; an existing file is
    # left as it is here (only `init --refresh` merges entries into it:
    # _merge_hook). It
    # holds nothing machine-specific, so the checked-in file works on
    # every machine (T6 portability convention).
    settings_path = team_dir / ".claude" / "settings.json"
    if not settings_path.exists():
        settings: dict = {
            "hooks": {
                "PreToolUse": [HARD_LIMITS_HOOK_ENTRY],
                "PostToolUse": [STOP_CHECK_HOOK_ENTRY],
                "SessionStart": [BOARD_WATCH_HOOK_ENTRY],
            },
        }
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(settings, indent=2) + "\n", encoding="utf-8"
        )
        created.append(settings_path)

    guard = install_hard_limits_hook(team_dir)
    if guard in ("created", "updated"):
        created.append(team_dir / HARD_LIMITS_HOOK)
    elif guard == "hand-edited":
        log.warning(
            "%s differs from every shipped version; leaving it alone "
            "(delete it to adopt the current one)", team_dir / HARD_LIMITS_HOOK,
        )
    for hook, status in ((BOARD_WATCH_HOOK, install_board_watch_hook(team_dir)),
                         (STOP_CHECK_HOOK, install_stop_check_hook(team_dir))):
        if status in ("created", "updated"):
            created.append(team_dir / hook)
        elif status == "hand-edited":
            log.warning(
                "%s differs from every shipped version; leaving it alone "
                "(delete it to adopt the current one)", team_dir / hook,
            )

    # Skills: copy from tigerharness package's _bundled_skills/ directory.
    # Each skill lives at _bundled_skills/<name>/SKILL.md, shipped as
    # package data so they're available in installed wheels too.
    created.extend(install_bundled_skills(team_dir).created)
    # ... and the second door to the same folder, for Codex.
    link = ensure_agents_skills_link(team_dir)
    if link is not None:
        created.append(link)

    return created


#: The team's hard-limits guard (ADR 0014): ``tigerharness.hard_limits``
#: copied into the team and run by Claude Code before every Bash and
#: file-edit call. Standard library only, so the system ``python3`` runs it.
#: ``-I`` (isolated, as for every hook here): the hook's own folder is not
#: on ``sys.path`` and ``PYTHON*`` variables are ignored, so a ``json.py``
#: planted next to it cannot run in place of the module it imports.
#: ``|| true``: a missing or broken guard file must not block every tool
#: call (``python3 missing.py`` exits 2, and exit 2 blocks).
HARD_LIMITS_HOOK = Path(".claude") / "hooks" / "hard-limits.py"
HARD_LIMITS_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py" || true'
#: The tools the guard must run before; ``drive-timer run`` refuses a drive
#: when the guard's matcher leaves one out (:mod:`tigerharness.guard_check`).
GUARDED_TOOLS = ("Bash", "Edit", "Write", "MultiEdit", "NotebookEdit")
#: The tools the guard also runs before, where it refuses only the lead's
#: token (``hard_limits.READ_TOOLS``). A drive needs no matcher to name
#: them: a team's entry from before them does not.
READ_TOOLS = ("Read", "Grep", "Glob")
#: The tools besides Bash whose ``command`` runs in a shell, which the
#: guard reads as a Bash line (``hard_limits.SHELL_TOOLS``). A drive needs
#: no matcher to name them either.
MORE_SHELL_TOOLS = ("Monitor",)
HARD_LIMITS_HOOK_ENTRY: dict = {
    "matcher": "|".join(GUARDED_TOOLS + MORE_SHELL_TOOLS + READ_TOOLS),
    "hooks": [{
        "type": "command",
        "command": HARD_LIMITS_COMMAND,
    }],
}

# Every previously-shipped hard_limits.py, by sha256 (the same scheme as
# _PRIOR_SKILL_HASHES): a team guard matching one of these was never
# edited, so install and --refresh replace it with the current source; a
# guard matching nothing is hand-edited and left alone. **When you change
# hard_limits.py, append the OLD hash here and roll
# _CURRENT_HARD_LIMITS_HASH** -- tests/test_hard_limits.py fails until you
# do. Comments are ``<date> (<commit>): <subject>``.
_PRIOR_HARD_LIMITS_HASHES: set[str] = {
    # 2026-12-08 (caf2505): anzai: enforce team hard limits with a PreToolUse guard (phase 2)
    "6aba5f2f5497ef3a0960acabeeeadc845d1e68de682e9dccc643de56dfb0a925",
    # 2026-12-08 (a5f610e): anzai: parse shell like the shell in the hard-limits guard (phase 2)
    "fe22dac7f78cd0345ded7764380a2b5e7e5bbf2f29f55b932c402ed9dbb30344",
    # 2026-12-08 (3afcbd7): anzai: close the gaps an independent review found in the hard-limits guard (phase 2)
    "4ebd5c1808f99059754d9b9647f92d3750de86d0adeca63f661e77c556c67f73",
    # 2026-12-11 (982b33a): mitsui: guard reads a branch named on a tag line as a branch, refuses -c mirror
    "6ab89079d113af958d23453555e9b4127e4ec540d1ba45edb2318293334874d9",
    # 2026-12-12 (69866be): mitsui: guard keeps passwords out of its messages; printf names a variable only by -v (review)
    "24da1926dfe7c84eba5f77c45726a5dccff95eccffaff221c34254011804306e",
    # 2026-12-13 (991c308): mitsui: guard reads a case inside "$(...)", computed branch names and scripts fed to a shell
    "3685d694830cc91f938cbd5219beadef23fda3401e8115b2e67772ae5ca03d0c",
    # 2026-12-13 (10afd67): mitsui: guard: a branch query may end in `2> /dev/null` (Codex review)
    "c6ca5ae7c9f201502eb67804ee676dc50e6d56db47c9f0bc37fcfa4420ec9e17",
    # 2026-12-13 (2c535b6): mitsui: guard reads crafted lines as bash does: worked-out names, names set, quotes in arithmetic
    "e720133e4633d5941e5d6a897b6e6b2a500bd52a43b878ee5ae9e49c09c912ae",
    # 2026-12-14 (cf45bd4): mitsui: guard fix round 1: bounded look-aheads, git words worked out, values from the whole line
    "935afd739d43434866c748419332b8fd4067c788eb64bf1f475e29049af5aa7b",
    # 2026-12-14 (afafd38): mitsui: guard fix round 2: bounded stores, capped names refused
    "a1c6a15715006108c50a34b210c652d9f062c0374368784ab5b93e5dc3681457",
    # 2026-12-14 (faf2ecf): mitsui: guard fix round 3: odd bytes fail closed, braces end as in bash
    "7171e98842ba5434d64ef8e6597c7a7abced17bca9166978acf1a27a57e55e37",
    # 2026-12-14 (e5420ab): mitsui: guard fix round 4: IFS-split values, eval --, quoted braces as text
    "9ba0585758eaa32d433cfb64f5f6a518205fea2794375d783d53ea6fb6f6f48a",
    # 2026-12-14 (0f48d99): mitsui: guard fix round 5: one quoting normaliser, spelled pieces in values, unread names
    "32a5d545c4a5f11482b45e068bb1071b8d95fac2c438da17166f4ebef5b6b6f9",
    # 2026-12-15 (17c4547): mitsui: guard fix round 6: what a helper is given to run, split `$` openers
    "10930a487506b5805d939db200cb53a31eaebaa62945787cba81e4ace1536e39",
    # 2026-12-15 (aef2cf4): mitsui: guard fix round 6b: the last round's untested rules, and an argument that is no name
    "713d6de814f0c3a377d09d94f4c1a145fddbbcf649e42fbf5b238a578578781c",
    # 2026-12-15 (ad00303): mitsui: guard fix round 7: a wrapper in a variable, arrays with words after them
    "902697c0b8bfaf94e5e48f4314707414e397cd683d4bf78db1ef34b08a134910",
    # 2026-12-15 (7b2a620): mitsui: guard fix round 8: waiting readings count, an array is no part of itself
    "9f1240ddbfbfd9b16746af9050c3cc22b838653cfad1e58b58e982e3a7a65758",
    # 2026-12-21 (7c22438): before planted files: a FIFO, /dev/zero, a link loop or a regex line in
    # configs/repos.yaml hung or silenced it.
    "22dcde6d938a9ab21ee9520e81e17ca4c6cdee74788ea4a395da18fc0978b669",
    # 2026-12-21 (ff00d46): fix: the guard keeps sessions away from the lead's token folder
    "25b5935be52c0e91438e8f56cee5da893f62b03d4cf1b56c2a93ab8b20d8b41c",
    # 2026-12-21 (ddb1732): fix: the guard reads Monitor and quoted names; told files written over
    "d56fa143e409c61fa623ebe3368b16b17d717fe70a8bf064cbdaf4d6c8a776d5",
    # 2026-12-21 (7365ff0): fix: the guard reads split and any-case names; refresh notes a hand entry
    "0739b6e2c792326683c7bb8481b50d00aeb9eaf4dacfd5981592786943089a06",
    # 2026-12-21 (edf0362): fix: refresh reads the guard's matchers as Claude Code does
    "ace1d805733ca9a02f03118ff1ee79ab20e19b81264208bf79da392a2a081cd1",
    # 2026-12-21 (1e69c21): fix: refresh gives a guard-only entry to add; only blocking ones count
    "302f4c2ffea07fe911512e361b7faa9578234ac30bdc117a758671f191b9bb8b",
    # 2026-12-21 (a15b4ba): fix: the guard reads a line both ways; widening needs no extra keys
    "29734cf7e51e73e9c2fa62f1eccbd34f64c6435611891b01eaf8af5725569253",
    # 2026-12-21 (72e6cf2): fix: the guard takes a line end after a backslash out once
    "7131634312b6d288bddc6d658a62511fc5f5c9546276dcb6259e2137764d5447",
    # 2026-12-21 (9b6241b): fix: the guard reads a doubled backslash in backticks as one
    "60536ba728684c829473d77d264366a07821dc066d72b654527a49043be09b0d",
    # 2026-12-21 (7b519bb): fix: the guard keeps every reading an earlier version had
    "29426b0b59c43ff6eb50911ee5984963f542d7ced56776414fa95854ec39a654",
    # 2026-12-21 (4eef840): fix: the guard reads escaped backticks as a shell reading twice does
    "94e122b9f6071e5b30da3ae204c38a561ee5afe8706d3aa6d1c70bbb55962b62",
    # 2026-12-21 (cbb71b0): fix: the guard reads any shell-removable run in the name as nothing
    "132ce26774766afa7519afb2147d47c2903c73095c35f287289f0c484194fa68",
    # 2026-12-21 (cfd793f): fix: the guard reads $'' quoting in the name as nothing too
    "4b20e0d5c0c74e15bf91ca598cf9035c310ac4248cb525543647b60acd4c63d2",
    # 2026-12-21 (823b055): Merge upstream/develop into helper/step-3
    "3d68c738d1a302fe4fc004d11f569b98e1864dc9246acd006b20297708f4f61f",
    # 2026-12-21 (ad7bcde): fix: the token check reads a path no file can have, as the tools do
    "03a22d0ab167ab0d46766b141c91f2e7ba70ccf44c89489a499055f06ba98807",
    # 2026-12-21 (d0b841d): fix: the token check takes .. out before links too, and folds as APFS
    "c380f87ae27141ad8aaa673180639be681698193b91f81f9e87619f0da7470e1",
    # 2026-12-21 (54f086b): fix: the token check judges a path trimmed, and ~user as the tools do
    "694f980c1520a43533f6a8b1e7ee4069790257ee8a537445b63d1205228fa0ed",
    # 2026-12-21 (69ea7cb): fix: the token check reads a Mac's data volume path as the top one
    "123b33d6b984771bcd0a580b50d9840f0206665c631f18bd2bb0f86d60793488",
    # 2026-12-21 (a90cd43): fix: the token check looks for the folder in the data volume too
    "0659577c40675614c2c828165a8b79adce05d9a79c325c13d574e5c8d8eadbc3",
    # 2026-12-21 (061788b): mitsui: a path past the system's bounds is not half-resolved, and a
    # journal that cannot be listed is an alarm
    "214086b19a15a7cb2a62c0150d5e67a9944a0261c22e27b91e0546190500be5e",
    # 2026-12-22 (9d7887f): fix: the token check reads /.vol behind a front and before links
    "1975f45cb2514a4e5aabd585f2b389bf3eafcbbc75e75d5403ccf3d5957b6f35",
    # 2026-12-22 (47d4974): Merge helper/step-2 into helper/step-3
    "e1fbeed55c0cce9937f58f5207fc513206e2bf02be6c6ac48d2c5f1db4b52027",
    # 2026-12-22 (91f59cf): fix: the token check follows links within the guard's bounds
    "bf479dd90c1dce7dd3b68022a3089f56997c2fe44dcded585895f05f8661a582",
    # 2026-12-22 (92cfa59): fix: the token check follows a Mac's /.resolve front, and says why
    "9aee720d7dcc047d1b76f45725cb92c33f48f0bc88baca3adabbe5392f13ce56",
    # 2026-12-22 (cd318bf): before the cloud-claude rule: a session's shell could
    # start Claude Code's cloud review (claude ultrareview --post) or a cloud session.
    "a80e60395fdcdc6c319325725d9b0b1bb60b1e7868d993901209fae0eed693c1",
}
#: sha256 of the current ``hard_limits.py``.
_CURRENT_HARD_LIMITS_HASH = "29b694db3e7ded81460de7856a436423163c46c7646a2052277a6a32f0472d87"


def install_hard_limits_hook(team_dir: Path) -> str:
    """Bring the team's guard file current. Returns what happened:
    ``"created"`` (it was missing), ``"updated"`` (it matched an earlier
    ship, so it was replaced), ``"current"`` (already the shipped source)
    or ``"hand-edited"`` (it matches no ship: left alone)."""
    from . import hard_limits

    return _install_hook_copy(Path(hard_limits.__file__),
                              team_dir / HARD_LIMITS_HOOK,
                              _PRIOR_HARD_LIMITS_HASHES)


def _install_hook_copy(source_file: Path, target: Path,
                       prior: set[str]) -> str:
    """Copy a standard-library hook module into a team, the way
    :func:`install_hard_limits_hook` describes: replace a copy that
    matches an earlier ship (*prior*), leave a hand-edited one alone."""
    source = source_file.read_text(encoding="utf-8")
    if target.exists():
        on_disk = target.read_text(encoding="utf-8")
        if on_disk == source:
            return "current"
        if _sha256_text(on_disk) not in prior:
            return "hand-edited"
        status = "updated"
    else:
        status = "created"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    target.chmod(0o755)
    return status


#: The board watch (:mod:`tigerharness.board_watch`), copied into the team
#: and started by Claude Code when a session opens. ``asyncRewake``: it runs
#: in the background, and its exit code 2 wakes the session with the board
#: update it printed. ``timeout`` must stay equal to
#: ``board_watch.HOOK_TIMEOUT_S``: Claude Code kills the hook at its timeout,
#: so the watch ends just before it. No ``|| true`` here, unlike the guard:
#: that would turn the waking exit code 2 into 0.
BOARD_WATCH_HOOK = Path(".claude") / "hooks" / "board-watch.py"
BOARD_WATCH_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/board-watch.py" --hook'
BOARD_WATCH_HOOK_ENTRY: dict = {
    "hooks": [{
        "type": "command",
        "command": BOARD_WATCH_COMMAND,
        "asyncRewake": True,
        "timeout": 86400,
    }],
}

# Every previously-shipped board_watch.py, by sha256, as for the guard.
# **When you change board_watch.py, append the OLD hash here and roll
# _CURRENT_BOARD_WATCH_HASH** -- tests/test_board_watch.py fails until you
# do. Comments are ``<date> (<commit>): <subject>``.
_PRIOR_BOARD_WATCH_HASHES: set[str] = {
    # 2026-12-12 (32e5c49): before the watch bounded what it reads in the
    # journal and refused a FIFO or a link there (drive-box A1, L6).
    "57eb6503992f08e6e07812c2f337b83020f68abb89f7486ddc185bc9a6ead80b",
    # 2026-12-12 (40180ca): before the update quoted what drives wrote and
    # queued the final check as a task (drive-box A3).
    "efb17968277c9f13879f4d030bbb461a51f926a048a883353c86aec965819627",
    # 2026-12-11 (2ef8ac9): before the watch told a session that the team's
    # Slack notices keep failing, and when they get through again.
    "26463852d7623b3a93d8cfb0574a7c81441d5f6e45939b5df585f496cd9bb47c",
    # 2026-12-11 (f964e32): before the watch recorded its session's own
    # finishes as the session closes.
    "bc4786d109fe536da6a2036b1b8601e2df1bb1e0c93ab7979483431b0159e9fd",
    # 2026-12-11 (f6c592c): before a session was left alone about a task it
    # released as done itself.
    "06806550636463ec7b6d281a51e71f48f3008ab9f97fdbaeaed14fedd8a17ce1",
    # 2026-12-10 (e4db66b): before a phone session was asked for the longest
    # time limit, and a restart when it ends the watch.
    "0d51fea8693b926923190dba0ef7280a22c538a13889ed1c7db6c8812d3193f0",
    # 2026-12-10 (10f26ea): before a second watch of one session said what to do.
    "ee6d69392b47dd3d2a1e00bdd4b90f3bfc0e4db5aa84da712b200687905cb415",
}
#: sha256 of the current ``board_watch.py``.
_CURRENT_BOARD_WATCH_HASH = "f8cecce2ddd559c5fc3394d0836a4f3758f276ea9c4184b9ccbeedb151da6812"


def install_board_watch_hook(team_dir: Path) -> str:
    """Bring the team's board-watch file current; the same answers as
    :func:`install_hard_limits_hook`."""
    from . import board_watch

    return _install_hook_copy(Path(board_watch.__file__),
                              team_dir / BOARD_WATCH_HOOK,
                              _PRIOR_BOARD_WATCH_HASHES)


#: The stop check (:mod:`tigerharness.stop_check`), copied into the team
#: and run by Claude Code after every tool call, where it adds a message
#: once the Operator asked to stop the task the session works on. ``|| true``
#: as for the guard: a missing file must not trouble every tool call.
STOP_CHECK_HOOK = Path(".claude") / "hooks" / "stop-check.py"
STOP_CHECK_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/stop-check.py" || true'

#: Every command an earlier tigerharness wrote into ``.claude/settings.json``
#: for one of the three hooks, and the command that replaces it.
#: ``init --refresh`` swaps a command that is exactly one of these for its
#: replacement (:func:`migrate_hook_commands`); any other command naming a
#: hook was made by hand and is left alone. ``drive-timer run`` accepts the
#: guard's old forms too (:mod:`tigerharness.guard_check`), so a team runs
#: between an upgrade and its refresh. **When a shipped command changes,
#: add the old one here.**
OLD_HOOK_COMMANDS: dict[str, str] = {
    # 2026-12-08 (caf2505): the guard, before `|| true`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py"':
        HARD_LIMITS_COMMAND,
    # 2026-12-08 (3afcbd7) to 2026-12-11: before `-I`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py" || true':
        HARD_LIMITS_COMMAND,
    # 2026-12-09 (f167b7f) to 2026-12-11: before `-I`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/board-watch.py" --hook':
        BOARD_WATCH_COMMAND,
    # 2026-12-09 (3ab8719) to 2026-12-11: before `-I`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/stop-check.py" || true':
        STOP_CHECK_COMMAND,
}
STOP_CHECK_HOOK_ENTRY: dict = {
    "hooks": [{
        "type": "command",
        "command": STOP_CHECK_COMMAND,
        "timeout": 10,
    }],
}

# Every previously-shipped stop_check.py, by sha256, as for the guard.
# **When you change stop_check.py, append the OLD hash here and roll
# _CURRENT_STOP_CHECK_HASH** -- tests/test_stop_check.py fails until you
# do. Comments are ``<date> (<commit>): <subject>``.
_PRIOR_STOP_CHECK_HASHES: set[str] = {
    # 2026-12-10 (fe98366): before the log channel (`notify --log`); said to
    # tell the Operator of a pause as of a task done.
    "f8eb87870c144e58237353899dfd3e04168de0f437863aeede243d8d65664f5e",
    # 2026-12-10 (a4da655): before the usage guard (a drive pauses when the
    # Claude plan is nearly used up).
    "02b47902801e0e5c3e01b396615c0a570becfb5ac20c395ec74fca7acd572ceb",
    # 2026-12-21 (7c22438): before planted files: a FIFO or /dev/zero in the journal hung it or
    # filled memory; a folder's name and the pause file's words reached the session.
    "4505762e99ed48fe43e24facc5f32723424c7d1cf7c52f61c829013de4cef313",
}
#: sha256 of the current ``stop_check.py``.
_CURRENT_STOP_CHECK_HASH = "1ef260bfbb35e45d7fc2d4d046b60177f83a0ddd3151170f0c2728dada3e9541"


def install_stop_check_hook(team_dir: Path) -> str:
    """Bring the team's stop-check file current; the same answers as
    :func:`install_hard_limits_hook`."""
    from . import stop_check

    return _install_hook_copy(Path(stop_check.__file__),
                              team_dir / STOP_CHECK_HOOK,
                              _PRIOR_STOP_CHECK_HASHES)


def _hard_limits_commands(team_dir: Path) -> list[str]:
    """The PreToolUse hook commands in ``.claude/settings.json`` that run
    the guard. Anything malformed on the way reads as none."""
    return _hook_commands(team_dir, "PreToolUse", HARD_LIMITS_HOOK.name)


def _hook_commands(team_dir: Path, event: str, script: str) -> list[str]:
    """The *event* hook commands in ``.claude/settings.json`` that name
    *script*. Anything malformed on the way reads as none."""
    try:
        settings = json.loads(
            (team_dir / ".claude" / "settings.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return []
    commands = [str(h.get("command", ""))
                for _, h in hook_objects(settings, event)]
    return [c for c in commands if script in c]


def hook_objects(settings: object,
                 event: str | None = None) -> Iterator[tuple[dict, dict]]:
    """``(entry, hook)`` for each hook object of a parsed settings file:
    the *event* ones, or every event's. A part that is not the shape
    Claude Code reads (``{"hooks": {EVENT: [{"hooks": [{...}]}]}}``) is
    passed over."""
    def pick(obj: object, key: str, kind: type) -> Any:
        value = obj.get(key) if isinstance(obj, dict) else None
        return value if isinstance(value, kind) else kind()

    hooks = pick(settings, "hooks", dict)
    for name, entries in hooks.items():
        if event is not None and name != event:
            continue
        for entry in entries if isinstance(entries, list) else []:
            for hook in pick(entry, "hooks", list):
                if isinstance(hook, dict):
                    yield entry, hook


def _board_watch_off(team_dir: Path) -> bool:
    """Did the team turn the board watch off: ``TIGERHARNESS_BOARD_WATCH``
    set to ``"0"`` in the ``env`` of ``.claude/settings.json`` or
    ``.claude/settings.local.json`` (Claude Code passes that ``env`` to
    hooks, so the watch itself sees it too)?"""
    from .board_watch import OFF_ENV

    for name in ("settings.json", "settings.local.json"):
        try:
            data = json.loads((team_dir / ".claude" / name)
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        env = data.get("env") if isinstance(data, dict) else None
        if isinstance(env, dict) and str(env.get(OFF_ENV, "")).strip() == "0":
            return True
    return False


def add_board_watch_to_settings(team_dir: Path) -> str:
    """Start the board watch in an existing team's sessions
    (:func:`_merge_hook`), or ``"off"`` when the team turned it off
    (:func:`_board_watch_off`)."""
    if _board_watch_off(team_dir):
        return "off"
    return _merge_hook(team_dir, "SessionStart", BOARD_WATCH_HOOK_ENTRY,
                       BOARD_WATCH_HOOK.name)


def add_stop_check_to_settings(team_dir: Path) -> str:
    """Run the stop check in an existing team's sessions
    (:func:`_merge_hook`)."""
    return _merge_hook(team_dir, "PostToolUse", STOP_CHECK_HOOK_ENTRY,
                       STOP_CHECK_HOOK.name)


def add_hard_limits_to_settings(team_dir: Path) -> str:
    """Run the hard-limits guard in an existing team's sessions
    (:func:`_merge_hook`). Without it no drive starts
    (:mod:`tigerharness.guard_check`), and an entry somebody removed looks
    the same on disk as one never added, so the refresh puts it in."""
    return _merge_hook(team_dir, "PreToolUse", HARD_LIMITS_HOOK_ENTRY,
                       HARD_LIMITS_HOOK.name)


@dataclass
class HookMigration:
    """What :func:`migrate_hook_commands` did: ``status`` is ``"migrated"``,
    ``"none"`` (nothing to switch), ``"unreadable"`` (left as it is;
    :func:`_merge_hook`'s note covers that file) or ``"failed"`` (it
    changed meanwhile, or could not be written). ``migrated`` names the
    hooks switched; ``hand_made`` the board watch or stop check when a
    command made by hand runs it (the guard's own note covers the guard)."""

    status: str
    migrated: list[str] = field(default_factory=list)
    hand_made: list[str] = field(default_factory=list)
    why: str = ""


def migrate_hook_commands(team_dir: Path) -> HookMigration:
    """Switch each hook command in ``.claude/settings.json`` that is exactly
    an old shipped form (:data:`OLD_HOOK_COMMANDS`) to its ``python3 -I``
    replacement, keeping the rest of the file and every other key of that
    hook. A command made by hand is never changed."""
    path = team_dir / ".claude" / "settings.json"
    if path.is_symlink():
        return HookMigration("unreadable")
    try:
        before = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return HookMigration("none")
    except (OSError, UnicodeDecodeError):
        return HookMigration("unreadable")
    try:
        data = json.loads(before)
    except ValueError:
        return HookMigration("unreadable")
    shipped = {HARD_LIMITS_COMMAND, BOARD_WATCH_COMMAND, STOP_CHECK_COMMAND}
    migrated, hand_made = [], []
    for _, hook in hook_objects(data):
        command = hook.get("command")
        if not isinstance(command, str):
            continue
        if command in OLD_HOOK_COMMANDS:
            hook["command"] = OLD_HOOK_COMMANDS[command]
            migrated.append(_hook_script(command))
        elif command not in shipped:
            hand_made.append(_hook_script(command))
    result = HookMigration(
        "none", list(dict.fromkeys(migrated)),
        [s for s in dict.fromkeys(hand_made)
         if s and s != HARD_LIMITS_HOOK.name])
    if not result.migrated:
        return result
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except _ChangedUnderUs:
        return HookMigration("failed", hand_made=result.hand_made,
                             why="it changed while being rewritten")
    except OSError as exc:
        return HookMigration("failed", hand_made=result.hand_made,
                             why=f"{type(exc).__name__}: {exc}")
    log.info("switched the hook commands of %s to python3 -I in %s",
             ", ".join(result.migrated), path)
    result.status = "migrated"
    return result


#: The guard's matchers as init wrote them before: without the tools
#: that read by path, then with them but without Monitor.
OLD_GUARD_MATCHERS = ("|".join(GUARDED_TOOLS),
                      "|".join(GUARDED_TOOLS + READ_TOOLS))
#: What :func:`widen_guard_matcher` answers, before the tools it names,
#: when the guard's entries were changed by hand and leave some out.
BY_HAND = "by hand: "


def widen_guard_matcher(team_dir: Path) -> str:
    """Widen the guard's ``PreToolUse`` entry in ``.claude/settings.json``
    whose matcher is one init wrote before (:data:`OLD_GUARD_MATCHERS`),
    whose command is the shipped one, of a ``command`` hook, and which
    holds no other hook and no key init does not write, to the current
    matcher, so that the team's own sessions, not only its
    drives, run the guard before Monitor, Read, Grep and Glob (the lead's
    token). A matcher or entry made by hand is left alone. Returns
    ``"widened"``, :data:`BY_HAND` and the tools (``|`` between them) that
    every entry of the shipped guard, all changed by hand, leaves out,
    read as Claude Code reads a matcher (an entry or hook with more keys
    than init writes, ``async`` say, may not block, and covers nothing),
    ``"none"`` (nothing to widen, or a file the other steps of a refresh
    already say they cannot read) or why the file could not be
    written."""
    from .guard_check import _ENTRY_KEYS, _HOOK_KEYS, _left_out

    path = team_dir / ".claude" / "settings.json"
    if path.is_symlink():
        return "none"
    try:
        before = path.read_text(encoding="utf-8")
        data = json.loads(before)
    except (OSError, UnicodeDecodeError, ValueError):
        return "none"
    found = guard = False
    extra = MORE_SHELL_TOOLS + READ_TOOLS
    left = list(extra)
    for entry, hook in hook_objects(data, "PreToolUse"):
        if hook.get("command") != HARD_LIMITS_COMMAND:
            continue
        guard = True
        if not (set(entry) <= _ENTRY_KEYS and set(hook) <= _HOOK_KEYS
                and hook.get("type") == "command"):
            continue
        # Only an entry of the guard alone: another hook in it would run
        # before Monitor, Read, Grep and Glob too.
        if (entry.get("matcher") in OLD_GUARD_MATCHERS
                and len(entry.get("hooks") or ()) == 1):
            entry["matcher"] = HARD_LIMITS_HOOK_ENTRY["matcher"]
            found = True
        # What no entry of the guard covers, together.
        left = [tool for tool in left
                if tool in _left_out(entry.get("matcher"), extra)]
    if not found:
        return BY_HAND + "|".join(left) if guard and left else "none"
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except _ChangedUnderUs:
        return "it changed while being rewritten"
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    log.info("widened the guard's matcher to %s in %s",
             HARD_LIMITS_HOOK_ENTRY["matcher"], path)
    return "widened"


def _widen_note(widened: str, entry_note: str = "") -> str:
    """The ``--refresh`` note when :func:`widen_guard_matcher` left the
    guard's entries as they were and they leave tools out (an entry to
    add beside them, for those tools: appending to a matcher made by
    hand, a pattern, say, could make one the drives cannot read), or
    could not write the file; "" otherwise. Not the first when the
    refresh's *entry_note* already gives the whole shipped entry."""
    if widened in ("widened", "none"):
        return ""
    if widened.startswith(BY_HAND):
        if entry_note:
            return ""
        tools = widened[len(BY_HAND):].split("|")
        return (f"note: the hard-limits guard's entries in "
                f".claude/settings.json were changed by hand, so they were "
                f"left as they are: sessions started here do not run the "
                f"guard before {_and_names(tools)}, which keeps them off the "
                f"lead's GitHub token. Add this entry to PreToolUse, beside "
                f"them:\n" + json.dumps(
                    {**HARD_LIMITS_HOOK_ENTRY, "matcher": "|".join(tools)},
                    indent=2))
    return (f"note: .claude/settings.json could not be rewritten "
            f"({widened}), so sessions started here do not yet run the "
            f"hard-limits guard before Monitor, Read, Grep and Glob, "
            f"which keeps "
            f"them off the lead's GitHub token. Run --refresh again.")


def _hook_script(command: str) -> str:
    """Which of the three shipped hooks *command* names ("" for none)."""
    for hook in (HARD_LIMITS_HOOK, BOARD_WATCH_HOOK, STOP_CHECK_HOOK):
        if hook.name in command:
            return hook.name
    return ""


def _migration_notes(migration: HookMigration) -> list[str]:
    """The ``--refresh`` notes :func:`migrate_hook_commands` leaves: a
    file it could not rewrite, and each hook a hand-made command runs."""
    notes = []
    if migration.status == "failed":
        notes.append(
            f"note: .claude/settings.json could not be rewritten "
            f"({migration.why}), so its hooks still run without "
            f"`python3 -I`, and a file planted next to a hook could run in "
            f"place of a module it imports. Run --refresh again.")
    shipped = {BOARD_WATCH_HOOK.name: BOARD_WATCH_COMMAND,
               STOP_CHECK_HOOK.name: STOP_CHECK_COMMAND}
    for script in migration.hand_made:
        notes.append(
            f"note: .claude/settings.json runs {script} through a command "
            f"edited by hand, so it was left as it is. The shipped command "
            f"is: {shipped[script]}")
    return notes


def _merge_hook(team_dir: Path, event: str, entry: dict, script: str) -> str:
    """Add *entry*, which runs *script*, to the *event* hooks in an
    existing team's ``.claude/settings.json``.

    The two entries added so are the only changes ``init --refresh`` makes
    to that file, merged the way :func:`sync_auto_memory_directory` merges
    its key: the entry is appended when no *event* hook runs *script*, and
    the rest of the file is kept; a team with no settings.json gets one
    holding only this entry. Returns ``"added"``, ``"present"`` or
    ``"unreadable"`` (a symlink, not a JSON object, an odd ``hooks``
    shape, or changed while being merged: left as it is, and a note asks
    for the entry by hand).
    """
    path = team_dir / ".claude" / "settings.json"
    if path.is_symlink():
        return "unreadable"
    try:
        before: str | None = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        before = None
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    try:
        data = json.loads(before if before is not None else "{}")
    except ValueError:
        return "unreadable"
    if not isinstance(data, dict):
        return "unreadable"
    if _hook_commands(team_dir, event, script):
        return "present"
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return "unreadable"
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        return "unreadable"
    entries.append(json.loads(json.dumps(entry)))
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except (_ChangedUnderUs, OSError):
        return "unreadable"
    log.info("added the %s hook %s to %s", event, script, path)
    return "added"


def _settings_note(status: str, missing: str, event: str, entry: dict) -> str:
    """The ``.claude/settings.json`` step left for a hook ("" when none),
    from :func:`_merge_hook`'s answer; *missing* says what sessions do
    not do without it."""
    if status != "unreadable":
        return ""
    return (
        f"note: .claude/settings.json could not be merged (a symlink, not a "
        f"JSON object, an odd \"hooks\" shape, or it changed meanwhile), so "
        f"sessions here do not {missing}. Add this to its \"hooks\" -> "
        f"\"{event}\" list by hand:\n"
        + json.dumps(entry, indent=2)
    )


def _hard_limits_settings_note(team_dir: Path, status: str) -> str:
    """What the operator still has to change in ``.claude/settings.json``
    for the guard ("" when nothing), once
    :func:`add_hard_limits_to_settings` answered *status*: the entry to add
    by hand when the file could not be merged, or the shipped entry when
    the one there was edited by hand (a refresh never rewrites that; drives
    refuse to start until it is the shipped one)."""
    from .guard_check import entry_problem

    if status == "unreadable":
        return _settings_note(status, "run the hard-limits guard, and no "
                              "drive starts", "PreToolUse",
                              HARD_LIMITS_HOOK_ENTRY)
    problem = entry_problem(team_dir)
    if problem is None or problem.key != "entry-changed":
        return ""
    return (
        f"note: .claude/settings.json runs the hard-limits guard through an "
        f"entry edited by hand ({problem.detail}), which a refresh does not "
        f"replace, and no drive starts until it is the shipped entry. "
        f"Replace it with:\n" + json.dumps(HARD_LIMITS_HOOK_ENTRY, indent=2)
    )


def _and_names(names: list[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1
            else names[0])


def _print_hook_note(status: str, what: str, path: str) -> None:
    """The ``--refresh`` line for a hand-edited hook."""
    if status == "hand-edited":
        print(f"Left the hand-edited {what} unchanged (delete it to "
              f"adopt the shipped version): {path}")


def _print_hook_changes(status: str, what: str, path: str) -> None:
    """The ``--refresh`` lines for a hook it installed, refreshed or left."""
    if status == "created":
        print(f"Installed the {what}: {path}")
    elif status == "updated":
        print(f"Refreshed the unmodified {what} to the current "
              f"shipped version: {path}")
    _print_hook_note(status, what, path)


def _print_guard_notes(guard: str, guard_path: str, settings_note: str) -> None:
    """The ``--refresh`` lines that ask the operator to act on the guard."""
    if guard == "hand-edited":
        print(f"Left the hand-edited hard-limits guard unchanged (delete "
              f"it to adopt the shipped version): {guard_path}")
    if settings_note:
        print(settings_note)


def _print_contract_notes(
    team_dir: Path, search_root: Path, operating: str, agents: "AgentsMdSync",
) -> None:
    """The ``--refresh`` lines for the two files it would not overwrite:
    an edited OPERATING.md and reworded AGENTS.md passages."""
    if operating == "hand-edited":
        where = _format_path(team_dir / "journal" / "OPERATING.md", search_root)
        print(f"note: {where} was edited, so it was left as it is (delete "
              f"it and run --refresh again to take the shipped version)")
    for label in agents.stale:
        print(f"note: {_format_path(agents.path, search_root)} still has "
              f"{label}, reworded, so it was not replaced; update it by hand")


def _print_persona_notes(
    agent_files: "AgentFileSync", auto_memory: "AutoMemorySync",
) -> None:
    """The ``--refresh`` lines about agent files it could not write and a
    settings.local.json it would not change."""
    for note in agent_files.notes:
        print(note)
    if auto_memory.note():
        print(auto_memory.note())


def hard_limits_registered(team_dir: Path) -> bool:
    """Whether ``.claude/settings.json`` runs the guard as a PreToolUse
    hook (the command before ``|| true`` was added counts too)."""
    return bool(_hard_limits_commands(team_dir))


#: Where Codex looks for a team's skills, relative to the team root, and
#: what it links to. Claude Code reads ``.claude/skills/``; Codex reads
#: ``.agents/skills/`` and follows a symlink there (verified against Codex
#: CLI 0.154). One folder, two doors -- never a second copy.
AGENTS_SKILLS_LINK = Path(".agents") / "skills"
AGENTS_SKILLS_LINK_TARGET = Path("..") / ".claude" / "skills"


def ensure_agents_skills_link(team_dir: Path) -> Path | None:
    """Create ``<team>/.agents/skills -> ../.claude/skills`` if absent.

    Returns the link path when this call created it, else ``None``: an
    existing symlink (any target) is left alone, a missing
    ``.claude/skills`` means there is nothing to link yet, a real directory or file
    at that path is left alone with a warning (an operator may keep
    Codex-only skills there on purpose), and an OS that refuses the
    symlink is logged rather than fatal -- Codex then simply does not see
    the team skills until the link is made by hand.
    """
    link = team_dir / AGENTS_SKILLS_LINK
    if link.is_symlink():
        return None
    if not (team_dir / ".claude" / "skills").is_dir():
        return None  # nothing to link to yet (no bundled skills installed)
    if link.exists():
        log.warning(
            "%s exists and is not a symlink; leaving it alone (Codex reads "
            "it as-is, but it is not the team's .claude/skills folder)",
            link,
        )
        return None
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(AGENTS_SKILLS_LINK_TARGET, target_is_directory=True)
    except OSError as exc:
        log.warning(
            "could not create %s -> %s (%s); Codex will not discover the "
            "team skills until that symlink exists",
            link, AGENTS_SKILLS_LINK_TARGET, exc,
        )
        return None
    return link


def install_bundled_skills(team_dir: Path, *, refresh: bool = False) -> SkillSync:
    """Copy the tigerharness package's ``_bundled_skills/`` into the
    team's ``.claude/skills/``.

    Always **installs missing** skills (so a team set up before a skill
    was added picks it up). With ``refresh=True``
    (``tigerharness init --refresh-skills``), it also **updates an
    on-disk skill that is byte-identical to a previously-shipped version**
    (``_PRIOR_SKILL_HASHES``) -- i.e. the team never customized it, so a
    protocol update propagates -- while a **hand-edited** skill (content
    matching neither the current nor any prior ship) is left untouched.
    Without ``refresh``, existing skills are never rewritten.

    With ``refresh=True`` it also **retires** each skill in
    ``_RETIRED_SKILLS``: a team copy that hashes to a shipped version is
    deleted (with its folder, once empty), and an edited copy is left in
    place and reported, since deleting it would lose the team's work.

    Called from :func:`create_team` (initial scaffold; ``refresh=False``)
    and the ``--refresh-skills`` CLI (``refresh=True``).
    """
    result = SkillSync()
    if refresh:
        _retire_skills(team_dir, result)
    pkg_skills_dir = Path(__file__).resolve().parent / "_bundled_skills"
    if not pkg_skills_dir.is_dir():
        return result
    for skill_dir in sorted(pkg_skills_dir.iterdir()):
        skill_src = skill_dir / "SKILL.md"
        if not skill_src.is_file():
            continue
        content = skill_src.read_text(encoding="utf-8")
        dest = team_dir / ".claude" / "skills" / skill_dir.name / "SKILL.md"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            result.created.append(dest)
        elif refresh:
            on_disk = dest.read_text(encoding="utf-8")
            if on_disk == content:
                continue  # already current
            if _sha256_text(on_disk) in _PRIOR_SKILL_HASHES.get(skill_dir.name, set()):
                dest.write_text(content, encoding="utf-8")  # unmodified -> refresh
                result.updated.append(dest)
            else:
                result.kept_handedited.append(dest)  # customized -> leave
    return result


def _retire_skills(team_dir: Path, result: SkillSync) -> None:
    """Delete the team's unedited copies of retired skills (see
    ``_RETIRED_SKILLS``); record edited ones in ``result.retired_kept``."""
    for name, shipped in sorted(_RETIRED_SKILLS.items()):
        dest = team_dir / ".claude" / "skills" / name / "SKILL.md"
        if not dest.is_file():
            continue
        if _sha256_text(dest.read_text(encoding="utf-8")) not in shipped:
            log.info("retired skill %s was edited; left in place", dest)
            result.retired_kept.append(dest)
            continue
        dest.unlink()
        try:
            dest.parent.rmdir()  # only when nothing else lives there
        except OSError:
            log.info("kept %s: it holds files besides SKILL.md", dest.parent)
        log.info("removed retired skill %s", dest)
        result.retired_removed.append(dest)


def _gitignore_groups(text: str) -> list[tuple[list[str], list[str]]]:
    """Split .gitignore *text* into ``(comment_lines, pattern_lines)`` groups.

    A group is one comment block plus the run of pattern lines it
    introduces, so appending a missing pattern can carry the comment that
    explains *why* it is ignored. A blank line or a fresh comment block
    closes the current group; a comment block with no patterns under it is
    dropped (it explains nothing appendable). Lines are stripped, so the
    result compares cleanly against an on-disk file.
    """
    groups: list[tuple[list[str], list[str]]] = []
    comments: list[str] = []
    patterns: list[str] = []

    def close() -> None:
        nonlocal comments, patterns
        if patterns:
            groups.append((comments, patterns))
        comments, patterns = [], []

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            close()
        elif line.startswith("#"):
            if patterns:
                close()
            comments.append(line)
        else:
            patterns.append(line)
    close()
    return groups


def _gitignore_rules(text: str) -> set[str]:
    """The rules in .gitignore *text*, each line read the way git reads
    it: lines end at a newline only (``splitlines`` also breaks at a form
    feed or a Unicode line separator), only trailing spaces are trimmed
    (``strip`` also drops leading spaces and tabs, which git keeps), and
    blank lines and comments are skipped. Reading a line more loosely
    than git would count a rule git does not have as present, and a
    shipped line would not be added back.
    """
    lines = (raw.rstrip(" ") for raw in text.split("\n"))
    return {line for line in lines if line and not line.startswith("#")}


def _folder_covered(pattern: str, have: set[str]) -> bool:
    """Whether the lines *have* already ignore everything in the folder a
    shipped *pattern* ``D/`` names, the way that lets a later ``!`` line
    keep one of its files tracked: ``D/*`` or ``D/**``, with the root
    anchor written or not.

    ``D/`` must not be appended after those: git never looks inside a
    folder ignored whole, so it would undo every such ``!`` line (a team
    tracking ``journal/OPERATING.md`` lost it on each refresh). Only an
    anchored ``D/`` counts (a ``/`` before its last one): ``build/``
    matches at any depth, ``build/*`` only at the top.
    """
    folder = pattern.removesuffix("/")
    if folder == pattern or "/" not in folder:
        return False
    stem = folder.removeprefix("/")
    return any(f"{root}{stem}/{tail}" in have
               for root in ("", "/") for tail in ("*", "**"))


def sync_gitignore(team_dir: Path, *, refresh: bool = False) -> GitignoreSync:
    """Create, or top up, the team's ``.gitignore`` from ``_GITIGNORE``.

    A team with no ``.gitignore`` gets the whole template. With
    ``refresh=True`` (``tigerharness init --refresh``) an existing file is
    topped up **append-only**: every template pattern the file doesn't
    already carry verbatim is appended at the end under
    :data:`_GITIGNORE_APPEND_HEADER`, along with the template comment that
    explains it. Nothing is removed, reordered, or rewritten -- the team's
    own rules and its edits to shipped rules both survive untouched. This
    is what lets a team scaffolded months ago pick up a newly-shipped
    safety rule (e.g. ``.claude/settings.local.json``) from the same
    command that refreshes its skills.

    Two consequences worth knowing:

    * A shipped pattern the team **deliberately deleted comes back**. Every
      shipped pattern is a "never commit this" rule (secrets, machine-local
      settings, live coordination state), so restoring it is the safe
      default; a team that genuinely wants one gone can follow it with a
      ``!`` negation, which append-only will never disturb.
    * Matching is verbatim on the line as git reads it
      (:func:`_gitignore_rules`), so a reworded equivalent (``foo`` vs
      ``foo/``) reads as missing and gets appended. Mostly that is a
      harmless duplicate, but a shipped folder ``D/`` appended after a
      ``!`` line under it undoes that line: so ``D/*`` and ``D/**``, the
      spelling the docs give for keeping one file of the folder tracked,
      count as present (:func:`_folder_covered`). Rarer spellings of the
      same (``D/**/*``) still get ``D/`` appended.

    Without ``refresh``, an existing file is left exactly as-is.
    """
    path = team_dir / ".gitignore"
    result = GitignoreSync(path=path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_GITIGNORE, encoding="utf-8")
        result.created = True
        return result
    if not refresh:
        return result
    existing = path.read_text(encoding="utf-8")
    have = _gitignore_rules(existing)
    chunks: list[str] = []
    for comments, patterns in _gitignore_groups(_GITIGNORE):
        missing = [p for p in patterns
                   if p not in have and not _folder_covered(p, have)]
        if not missing:
            continue
        chunks.extend(comments)
        chunks.extend(missing)
        result.appended.extend(missing)
    if not result.appended:
        return result
    body = "\n".join([_GITIGNORE_APPEND_HEADER, *chunks])
    path.write_text(
        existing.rstrip("\n") + "\n\n" + body + "\n", encoding="utf-8"
    )
    return result


@dataclass
class AgentsMdSync:
    """Outcome of :func:`refresh_agents_md`: the passages replaced, and
    the reworded ones left for a person (both by description)."""

    path: Path
    replaced: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)


def refresh_agents_md(team_dir: Path) -> AgentsMdSync:
    """Replace each changed passage of the team's ``AGENTS.md`` that still
    reads exactly as shipped (``_AGENTS_MD_PASSAGES``).

    The file is the team's, so nothing else in it is touched, and a
    passage the team reworded is never rewritten: it is reported in
    ``stale`` when its marker shows it is still there. A missing or
    unreadable file is left alone (``init`` writes it for a new team).
    """
    path = team_dir / "AGENTS.md"
    result = AgentsMdSync(path=path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        if path.exists():
            log.warning("refresh: cannot read %s: %s", path, exc)
        return result
    new = text
    for label, shipped, current, _ in _AGENTS_MD_PASSAGES:
        if shipped in new:
            new = new.replace(shipped, current, 1)
            result.replaced.append(label)
    # Markers are looked for once every passage that could be replaced
    # was, so a marker that only a replaced passage said draws no note.
    flat = " ".join(new.split())  # however the team wrapped it
    result.stale = [label for label, _, _, marker in _AGENTS_MD_PASSAGES
                    if label not in result.replaced and marker in flat]
    if new != text:
        path.write_text(new, encoding="utf-8")
    return result


def refresh_journal_operating_md(team_dir: Path) -> str:
    """``init --refresh`` for the journal's contract: refresh the team's
    ``journal/OPERATING.md`` only while it is an unedited shipped version
    (:func:`tigerharness.journal.scaffold.refresh_operating_md`), and
    write it when the journal has none (deleting an edited copy is how a
    team takes the shipped one back). It never creates a journal:
    ``"absent"`` when the team has no ``journal/`` yet."""
    from tigerharness.journal.scaffold import refresh_operating_md
    journal = team_dir / "journal"
    return refresh_operating_md(
        journal / "OPERATING.md", create=journal.is_dir())


def create_team(
    team_dir: Path, *, include_slack: bool,
    initial_goal: str = "",
    default_vendor: str = DEFAULT_VENDOR,
) -> list[Path]:
    """Create the empty scaffold for a team. Returns paths created.

    *include_slack* writes ``configs/.env`` for ``tigerharness notify``:
    the bot token and ``SLACK_ALLOWED_USER_IDS``, whose first id notify
    DMs.
    *initial_goal* (optional, the Operator's words) seeds the charter's
    Mission section instead of the TODO placeholder. *default_vendor*
    seeds personas.yaml's team-wide model vendor block
    (``tigerharness.vendors``); it must be a known name.
    """
    created: list[Path] = []
    vendor = normalize_vendor(default_vendor, where="create_team default_vendor")
    if vendor is None:
        vendor = DEFAULT_VENDOR

    gi_sync = sync_gitignore(team_dir)
    if gi_sync.created:
        created.append(gi_sync.path)

    pyaml = team_dir / "configs" / "personas.yaml"
    if _write_if_missing(
        pyaml,
        _personas_yaml_header(team_dir.name, vendor=vendor),
    ):
        created.append(pyaml)

    if include_slack:
        env = team_dir / "configs" / ".env"
        if _write_if_missing(env, _ENV_TEMPLATE, ENV_FILE_MODE):
            created.append(env)

    skills = team_dir / "skills" / "README.md"
    if _write_if_missing(skills, _SKILLS_README):
        created.append(skills)

    # Charter + knowledge: every team scaffolds these so personas have
    # a single entry point (charter) and a curated knowledge base
    # (knowledge) wired in from day one. Seeded with TODO markers; the
    # team fills in the specifics during onboarding.
    charter = team_dir / "charter" / "README.md"
    charter_text = _CHARTER_README.format(team=team_dir.name)
    if initial_goal.strip():
        charter_text = charter_text.replace(
            "> TODO: One paragraph -- why this team exists and what "
            "success looks like.",
            f"> {initial_goal.strip()}\n>\n"
            f"> (Operator's words at init time -- refine as the team "
            f"learns.)",
        )
    if _write_if_missing(charter, charter_text):
        created.append(charter)

    knowledge = team_dir / "knowledge" / "README.md"
    if _write_if_missing(knowledge, _KNOWLEDGE_README.format(team=team_dir.name)):
        created.append(knowledge)

    # AGENTS.md + CLAUDE.md: the always-loaded entry point. AGENTS.md is the
    # vendor-neutral source (Codex/Cursor/etc. read it directly); CLAUDE.md
    # imports it so Claude Code auto-loads the same content. Both apply to
    # every persona; the persona-default rule inside is conditional, so a
    # launcher-spawned persona session is never overwritten.
    agents_md = team_dir / "AGENTS.md"
    if _write_if_missing(agents_md, _AGENTS_MD.format(team=team_dir.name)):
        created.append(agents_md)

    claude_md = team_dir / "CLAUDE.md"
    if _write_if_missing(claude_md, _CLAUDE_MD.format(team=team_dir.name)):
        created.append(claude_md)

    # .claude/ directory: settings.json + skills from the package.
    created.extend(_scaffold_claude_dir(team_dir))
    repos_path = _scaffold_repos_yaml(team_dir)
    if repos_path is not None:
        created.append(repos_path)

    return created


def _append_persona_to_yaml(
    yaml_path: Path,
    persona: str,
    description: str,
    team_name: str,
) -> bool:
    """Append a persona entry to personas.yaml.

    Returns True when an entry was appended, False when the persona was
    already present (idempotent).
    """
    entry = _PERSONA_ENTRY.format(persona=persona, description=description)
    if yaml_path.exists():
        text = yaml_path.read_text()
        # Match the exact form `_PERSONA_ENTRY` produces, anchored to the
        # leading indent so a stray substring in a description can't be
        # mistaken for an existing entry.
        if f"  - name: {persona}\n" in text:
            return False
        # Append to an existing file as-is. We intentionally DO NOT
        # inject a `default_persona:` line into yamls that lack one --
        # an older tigerharness install may have had a deliberate
        # reason to omit it, and a silent mid-file edit could
        # surprise an operator who's been managing the yaml by hand.
        # `default_persona:` is seeded only when this function creates
        # a fresh personas.yaml below.
        if not text.endswith("\n"):
            text += "\n"
        # One exception: a team scaffold whose roster is still EMPTY
        # (create_team pre-writes the preamble + vendor block + a bare
        # `personas:` before the first recruit). Nobody has managed
        # that file by hand yet, so seed `default_persona` exactly as
        # the fresh-file branch below would -- the first recruit is the
        # team default, which AGENTS.md and `journal new` rely on.
        if "default_persona:" not in text and not re.search(
            r"^  - name: ", text, re.M,
        ):
            text = re.sub(
                r"^personas:[ \t]*\n",
                lambda m: _PERSONAS_YAML_DEFAULT_PERSONA_LINE.format(
                    persona=persona,
                ) + m.group(0),
                text, count=1, flags=re.M,
            )
        yaml_path.write_text(text + entry)
        return True
    # Fresh file: write preamble + default_persona line + entry. The
    # first persona added becomes the team's default; the operator
    # can edit later.
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    yaml_path.write_text(
        _PERSONAS_YAML_PREAMBLE.format(team=team_name)
        + _PERSONAS_YAML_DEFAULT_PERSONA_LINE.format(persona=persona)
        + _PERSONAS_YAML_VENDOR_BLOCK.format(vendor=DEFAULT_VENDOR)
        + "personas:\n"
        + entry
    )
    return True


def add_persona(
    team_dir: Path,
    persona: str,
    *,
    description: str = "",
    traits: str = "",
) -> list[Path]:
    """Add a persona to a team. Returns paths created or updated.

    The persona is its agent file, ``.claude/agents/<persona>.md``
    (ADR 0014), written once from :data:`_AGENT_BODY_TEMPLATE` and never
    rewritten; there is no ``prompt.md``. Its description tells Claude
    Code to use it only when it is named, unless it is the team's
    ``default_persona`` (the first persona of a new team).

    Raises ValueError if the persona already has a persona file (an agent
    file, or the ``prompt.md`` of an older team), or if its name cannot
    name an agent file.
    """
    from .journal.scaffold import persona_file

    if not _AGENT_NAME_RE.fullmatch(persona):
        raise ValueError(_persona_name_error(persona))
    agent_path = agent_file_path(team_dir, persona)
    existing = persona_file(team_dir, persona)
    if existing is None and (agent_path.exists() or agent_path.is_symlink()):
        existing = agent_path
    if existing is not None:
        hint = (" Run `tigerharness init --refresh` to make its agent file "
                "from it." if existing.name == "prompt.md" else "")
        raise ValueError(
            f"persona {persona!r} already exists in team {team_dir.name!r} "
            f"({existing}). Remove it to recreate.{hint}"
        )

    yaml_path = team_dir / "configs" / "personas.yaml"
    desc = description or f"{persona} on team {team_dir.name}"
    yaml_changed = _append_persona_to_yaml(
        yaml_path, persona, desc, team_dir.name)

    body = _AGENT_BODY_TEMPLATE.format(persona=persona, team=team_dir.name)
    if traits.strip():
        # The Operator's words land VERBATIM; the polishing happens in
        # the persona's own first interactive session (subscription
        # rail) -- the scaffolder stays LLM-free by design.
        body += _TRAITS_BLOCK_TEMPLATE.format(
            persona=persona, traits=traits.strip(),
        )
    _write_new_file(agent_path, render_agent_file(
        persona, desc, body,
        is_default=team_default_persona(team_dir) == persona,
    ))
    created: list[Path] = [agent_path]

    if yaml_changed:
        created.append(yaml_path)

    # Existing teams adopt repos.yaml on re-init (b2 finding 1):
    # add_persona is the door an aging team walks through, and the
    # scaffold is idempotent/never-clobber, so this is safe to call
    # unconditionally.
    repos_path = _scaffold_repos_yaml(team_dir)
    if repos_path is not None:
        created.append(repos_path)

    return created


# ---------------------------------------------------------------------------
# Native personas: agent files and the default persona's notebook (ADR 0014)
# ---------------------------------------------------------------------------

#: The machine-local Claude Code settings file, relative to the team root.
SETTINGS_LOCAL = Path(".claude") / "settings.local.json"
#: The setting that points Claude Code's auto memory at a folder.
AUTO_MEMORY_KEY = "autoMemoryDirectory"


def agent_file_path(team_dir: Path, persona: str) -> Path:
    """Where *persona*'s agent file lives in the team."""
    return team_dir / ".claude" / "agents" / f"{persona}.md"


def _persona_name_error(name: str) -> str:
    return (
        f"invalid persona name {name!r}: use one word of letters, digits, "
        f"'-' and '_', starting with a letter or digit (it names the "
        f"persona's agent file and notebook folder, so no spaces)"
    )


def _roster_aliases(persona: str, aliases: object) -> list[str]:
    """The roster's ``aliases`` for *persona* worth naming: strings only,
    each on one line, without the name itself or a repeat (both compared
    case-insensitively)."""
    seen = {persona.casefold()}
    out: list[str] = []
    for alias in aliases if isinstance(aliases, list) else []:
        alias = " ".join(alias.split()) if isinstance(alias, str) else ""
        if alias and alias.casefold() not in seen:
            seen.add(alias.casefold())
            out.append(alias)
    return out


def _agent_description(persona: str, description: str, *,
                       is_default: bool, aliases: object = None) -> str:
    """The agent file's description: the roster's, on one line. Claude
    Code picks a subagent by its description, so every persona but the
    default one says it is used only when named, by its name or any of
    its roster aliases."""
    desc = " ".join(description.split())
    if is_default:
        return desc
    others = _roster_aliases(persona, aliases)
    called = f"{persona} ({', '.join(others)})" if others else persona
    lead = f"Use only when the Operator or a task names {called}."
    return f"{lead} {desc}" if desc else lead


def render_agent_file(
    persona: str, description: str, body: str, *, is_default: bool,
    aliases: object = None,
) -> str:
    """An agent file: front matter (a JSON-quoted ``name`` and
    ``description``, ``model: inherit``, ``memory: project``), a blank
    line, then *body*."""
    description = json.dumps(
        _agent_description(persona, description, is_default=is_default,
                           aliases=aliases),
        ensure_ascii=False,
    )
    head = _AGENT_FRONTMATTER.format(
        name=json.dumps(persona, ensure_ascii=False), description=description)
    return head + body if body.endswith("\n") else head + body + "\n"


def _write_new_file(path: Path, text: str) -> None:
    """Create *path* with *text*, whole or not at all; never replaces
    anything already there (``FileExistsError``), so an agent file is
    written exactly once (:func:`tigerharness._create_once.create_once`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    create_once(path, text)


_DEFAULT_PERSONA_LINE_RE = re.compile(
    r"^default_persona[ \t]*:[ \t]*(.+?)[ \t]*(?:[ \t]#.*)?$", re.M)


def team_default_persona(team_dir: Path) -> str | None:
    """The team's ``default_persona``, resolved through the roster's
    aliases; without PyYAML, the literal value of that line (init writes
    it in that form), else None."""
    from .journal.scaffold import resolve_default_persona

    name = resolve_default_persona(team_dir)
    if name is not None:
        return name
    try:
        text = (team_dir / "configs" / "personas.yaml").read_text(
            encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    m = _DEFAULT_PERSONA_LINE_RE.search(text)
    if m is None:
        return None
    value = m.group(1)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.strip() or None


def _vendor_note(team_dir: Path, persona: str,
                 data: dict | None = None) -> str:
    """A note when *persona* runs on a vendor other than Claude: Claude
    Code loads its agent file, but that vendor is reached by calling it.
    Empty when it runs on Claude or its vendor cannot be read."""
    from .vendors import resolve_model_policy

    try:
        policy = resolve_model_policy(team_dir, persona, data=data)
    except ValueError as exc:
        return (f"note: {persona}'s vendor in configs/personas.yaml cannot "
                f"be read ({exc}); its agent file was written anyway.")
    if policy.vendor == DEFAULT_VENDOR:
        return ""
    return (f"note: {persona} runs on {policy.vendor} (configs/personas.yaml), "
            f"but its agent file is read by Claude Code. To have "
            f"{policy.vendor} do {persona}'s work, call it with "
            f"`tigerharness ask codex <prompt.md>` and point the prompt at "
            f".claude/agents/{persona}.md.")


def roster_model_note(team_dir: Path) -> str:
    """A note when the roster still sets a model (a 0.6.x
    ``default_model`` or a persona's ``model:``), which nothing reads
    since 0.7: a persona's model is its agent file's ``model:`` line.
    Empty when no model is set, or the roster cannot be read (the
    refresh and ``init`` say so elsewhere when that matters). Without
    PyYAML it stays quiet rather than repeat the reader's warning, which
    the vendor note and the agent-file pass already give."""
    from .vendors import read_personas_yaml, roster_model_settings

    try:
        import yaml  # noqa: F401  (only to know the reader can run)
        team, names = roster_model_settings(read_personas_yaml(team_dir))
    except (ImportError, ValueError):
        return ""
    who = (["the team (`default_model`)"] if team else []) + names
    if not who:
        return ""
    one = len(who) == 1
    return (f"note: configs/personas.yaml sets a model for {', '.join(who)}; "
            f"tigerharness 0.7 does not read {'it' if one else 'them'}. A "
            f"persona uses the calling session's model (`model: inherit` in "
            f"its agent file); to pin one, set `model:` in "
            f".claude/agents/<Name>.md. Delete "
            f"{'that line' if one else 'those lines'} from the roster.")


@dataclass
class AutoMemorySync:
    """Outcome of :func:`sync_auto_memory_directory`. ``status`` is
    ``added`` (the setting was written), ``current`` (already set to the
    notebook), ``different`` (set to another folder: left alone),
    ``unreadable`` (the file could not be read, parsed or replaced: left
    alone) or ``no-default`` (no usable ``default_persona``)."""

    path: Path
    status: str
    target: Path | None = None
    detail: str = ""

    def note(self) -> str:
        """The line to print, or "" when there is nothing to say."""
        where = SETTINGS_LOCAL.as_posix()
        if self.status == "different":
            return (f"note: {where} sets {AUTO_MEMORY_KEY} to {self.detail}, "
                    f"not the default persona's notebook {self.target}; it "
                    f"was left as it is. Change it by hand if the default "
                    f"persona's memory should load there.")
        if self.status == "unreadable":
            return (f"note: {where} was left as it is ({self.detail}), so "
                    f"{AUTO_MEMORY_KEY} is not set. Add "
                    f"\"{AUTO_MEMORY_KEY}\": \"{self.target}\" to it by hand.")
        if self.status == "no-default":
            return (f"note: configs/personas.yaml names no default_persona "
                    f"that can be read (or the name cannot name an agent), so "
                    f"{AUTO_MEMORY_KEY} was not set in {where}; the default "
                    f"persona's notebook will not load at session start.")
        return ""


class _ChangedUnderUs(Exception):
    """The file changed between our read and our replace."""


def _replace_file(path: Path, text: str, *, expected: str | None) -> None:
    """Atomically make *path* hold *text* (same-folder temp file, then a
    rename), keeping its permission bits. *expected* is what was read
    before (None: no file); if the file no longer holds it, nothing is
    replaced and :class:`_ChangedUnderUs` is raised, so a write Claude
    Code made meanwhile is not lost."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if expected is not None:
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        try:
            now: str | None = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            now = None
        if now != expected:
            raise _ChangedUnderUs
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _same_folder(value: str, target: Path) -> bool:
    """Whether a settings path value names *target* (``~`` expanded; a
    relative value names nothing)."""
    path = Path(os.path.expanduser(value))
    return path.is_absolute() and path.resolve() == target.resolve()


def sync_auto_memory_directory(team_dir: Path) -> AutoMemorySync:
    """Point Claude Code's auto memory at the default persona's notebook.

    The main session runs as the default persona without starting as an
    agent (an agent's body would replace Claude Code's system prompt), so
    its notebook loads through ``autoMemoryDirectory`` instead. The value
    is an absolute path, so it lives in the machine-local
    ``.claude/settings.local.json``. The file is merged, never clobbered:
    the key is added when absent, and the rest of the file is kept. A
    file that cannot be read or parsed, is a symlink, changes while being
    merged, or already names another folder is left exactly as it is.
    """
    # A Claude Code write landing after _replace_file's last re-read and
    # before its rename is lost; that window is microseconds wide, and the
    # re-read just before the rename is the accepted guard (review X-2).
    path = team_dir / SETTINGS_LOCAL
    default = team_default_persona(team_dir)
    if default is None or not _AGENT_NAME_RE.fullmatch(default):
        return AutoMemorySync(path, "no-default")
    target = team_dir.resolve() / ".claude" / "agent-memory" / default
    result = AutoMemorySync(path, "unreadable", target)
    if path.is_symlink():
        result.detail = "it is a symlink"
        return result
    try:
        before: str | None = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        before = None
    except (OSError, UnicodeDecodeError) as exc:
        result.detail = f"cannot read it: {exc}"
        return result
    try:
        data = json.loads(before) if before is not None else {}
    except ValueError as exc:
        result.detail = f"not valid JSON: {exc}"
        return result
    if not isinstance(data, dict):
        result.detail = "it is not a JSON object"
        return result
    value = data.get(AUTO_MEMORY_KEY)
    if value is not None:
        if isinstance(value, str) and _same_folder(value, target):
            result.status = "current"
        else:
            result.status = "different"
            result.detail = json.dumps(value, ensure_ascii=False)
        return result
    data[AUTO_MEMORY_KEY] = str(target)
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except _ChangedUnderUs:
        result.detail = "it changed while being merged; run init again"
        return result
    except OSError as exc:
        result.detail = f"cannot write it: {exc}"
        return result
    log.info("set %s in %s to %s", AUTO_MEMORY_KEY, path, target)
    result.status = "added"
    return result


@dataclass
class AgentFileSync:
    """Outcome of :func:`write_missing_agent_files`."""

    created: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _drop_briefing_paragraphs(text: str) -> tuple[str, int]:
    """*text* without its paragraphs that send a persona to the
    tiger-memory briefing (:data:`_BRIEFING_RE`), and how many went. A
    paragraph is a run of lines between blank lines; the rest of the text
    is kept byte for byte."""
    parts = _PARAGRAPH_BREAK_RE.split(text)
    kept: list[str] = []
    dropped = 0
    for i in range(0, len(parts), 2):
        if _BRIEFING_RE.search(parts[i]):
            dropped += 1
        else:
            kept.append(parts[i] + (parts[i + 1] if i + 1 < len(parts) else ""))
    out = "".join(kept)
    if _BRIEFING_RE.search(parts[-1]):
        # The last paragraph went: end on the paragraph before it, not on
        # the blank lines that separated the two.
        out = out.rstrip() + "\n" if out.strip() else ""
    return out, dropped


def _agent_front_name(path: Path) -> str:
    """The ``name`` in an agent file's front matter, "" when it has none
    that can be read."""
    try:
        text = path.read_text(encoding="utf-8")
        import yaml
    except (OSError, UnicodeDecodeError, ImportError):
        return ""
    if not text.startswith("---\n"):
        return ""
    end = text.find("\n---", 3)
    try:
        data = yaml.safe_load(text[4:end]) if end > 0 else None
    except (yaml.YAMLError, ValueError):
        return ""
    name = data.get("name") if isinstance(data, dict) else None
    return name if isinstance(name, str) else ""


def _same_persona(terms: list[str], keys: tuple[str, ...]) -> str:
    """The first of *terms* (a persona's name and aliases) that one of an
    agent file's *keys* (its file stem and front-matter name, casefolded)
    contains, compared case-insensitively; "" when none does."""
    for term in terms:
        if any(term.casefold() in key for key in keys):
            return term
    return ""


def write_missing_agent_files(team_dir: Path) -> AgentFileSync:
    """``init --refresh``: give every roster persona that still has only
    ``personas/<Name>/prompt.md`` an agent file made from it.

    The body is the prompt, less each paragraph that points at the
    tiger-memory briefing (:func:`_drop_briefing_paragraphs`; one note
    counts them, for review). ``prompt.md`` itself is never changed. An
    agent file that exists is never touched, and neither is a persona
    that already has one under another name: an agent file in
    ``.claude/agents/`` whose file name or front-matter ``name`` contains
    the persona's name or a roster alias (case-insensitively) is taken
    for that persona's, and a note suggests renaming or merging it
    instead of writing a second. Agent files that match no roster persona
    are listed in a note. A name that cannot name an agent file, a
    persona with no prompt to start from, and a persona on another vendor
    (the file is still written) each get a note. Needs PyYAML to read the
    roster; without it, or with a roster that does not parse, nothing is
    written and a note says why.
    """
    from .vendors import read_personas_yaml

    result = AgentFileSync()
    try:
        data = read_personas_yaml(team_dir)
    except ValueError as exc:
        result.notes.append(f"note: no agent files were written: {exc}")
        return result
    entries = data.get("personas") if data else None
    if not isinstance(entries, list):
        if data is None:
            result.notes.append(
                "note: no agent files were written: configs/personas.yaml "
                "could not be read as a roster (reading it needs PyYAML, "
                "from tigerharness[all]).")
        return result
    default = team_default_persona(team_dir)
    roster: list[tuple[str, dict]] = []
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else None
        if isinstance(name, str) and name.strip():
            roster.append((name.strip(), entry))
    # The agent files already there, before this run writes any: each
    # with the keys a persona's name is looked for in.
    existing = {
        path: tuple(k.casefold() for k in (path.stem, _agent_front_name(path))
                    if k)
        for path in _listing(team_dir / ".claude" / "agents", "*.md")
    }
    owners = {name.casefold() for name, _ in roster}
    matched: set[Path] = set()
    trimmed: list[str] = []
    for name, entry in roster:
        if not _AGENT_NAME_RE.fullmatch(name):
            result.notes.append(
                f"note: skipped persona {name!r}: an agent file's name may "
                f"use only letters, digits, '-' and '_'. Rename the persona "
                f"to give it one.")
            continue
        agent = agent_file_path(team_dir, name)
        terms = [name, *_roster_aliases(name, entry.get("aliases"))]
        # A file named for another roster persona is that persona's, not a
        # copy of this one (Lin.md is not Li's).
        found = [(path, term) for path, keys in existing.items()
                 if path.stem.casefold() not in owners - {name.casefold()}
                 and (term := _same_persona(terms, keys))]
        matched.update(path for path, _ in found)
        if agent.exists() or agent.is_symlink():
            continue
        if found:
            files = ", ".join(f".claude/agents/{p.name}" for p, _ in found)
            result.notes.append(
                f"note: skipped {name}: {files} already looks like {name}'s "
                f"agent file (its name contains {found[0][1]!r}), so no "
                f".claude/agents/{name}.md was written beside it. Rename it "
                f"to .claude/agents/{name}.md and add `memory: project` to "
                f"its front matter, or merge the two by hand.")
            continue
        prompt = team_dir / "personas" / name / "prompt.md"
        try:
            text = prompt.read_text(encoding="utf-8")
        except FileNotFoundError:
            result.notes.append(
                f"note: {name} has no agent file and no "
                f"personas/{name}/prompt.md to make one from; write "
                f".claude/agents/{name}.md by hand.")
            continue
        except (OSError, UnicodeDecodeError) as exc:
            result.notes.append(
                f"note: {name}'s agent file was not written: cannot read "
                f"personas/{name}/prompt.md ({exc}).")
            continue
        body, dropped = _drop_briefing_paragraphs(text)
        whole = bool(dropped) and not body.strip()
        if whole:
            # The briefing is named in the prompt's only paragraph: an agent
            # file with no body would be no persona at all, so copy it.
            body, dropped = text, 0
        description = entry.get("description")
        if not isinstance(description, str):
            description = f"{name} on team {team_dir.name}"
        try:
            _write_new_file(agent, render_agent_file(
                name, description, body, is_default=name == default,
                aliases=entry.get("aliases")))
        except FileExistsError:
            continue  # written meanwhile: never replace it
        except OSError as exc:
            result.notes.append(
                f"note: could not write .claude/agents/{name}.md ({exc}).")
            continue
        log.info("wrote %s from %s", agent, prompt)
        result.created.append(agent)
        if dropped:
            trimmed.append(f"{name}.md {dropped}")
        if whole:
            result.notes.append(
                f"note: personas/{name}/prompt.md is one paragraph that "
                f"names the tiger-memory briefing, so .claude/agents/"
                f"{name}.md copies it whole; edit the briefing out by hand.")
        vendor_note = _vendor_note(team_dir, name, data)
        if vendor_note:
            result.notes.append(vendor_note)
    if trimmed:
        result.notes.append(
            f"note: the new agent files leave out each prompt paragraph that "
            f"sent the persona to the retired tiger-memory briefing (removed: "
            f"{', '.join(trimmed)}); review those files. Each "
            f"personas/<Name>/prompt.md is unchanged.")
    strays = sorted(p.name for p in existing if p not in matched)
    if strays:
        one = len(strays) == 1
        result.notes.append(
            f"note: .claude/agents/ also holds {', '.join(strays)}, which "
            f"match{'es' if one else ''} no roster persona; a refresh leaves "
            f"{'it as it is' if one else 'them as they are'}.")
    return result


# ---------------------------------------------------------------------------
# Interactive prompts (stdlib only -- no extra deps)
# ---------------------------------------------------------------------------

def _vendor_choices() -> list[str]:
    """Vendor names for the init-time menu, the built-in default first
    (so an Enter keeps a team on it) and the rest alphabetical."""
    rest = sorted(v for v in VENDOR_BACKENDS if v != DEFAULT_VENDOR)
    return [DEFAULT_VENDOR, *rest]


def _prompt_text(question: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        line = input(f"{question}{suffix}: ").strip()
        if line:
            return line
        if default:
            return default


def _prompt_optional_text(question: str) -> str:
    """Prompt for free-form text; empty input returns ``""``. Unlike
    ``_prompt_text``, doesn't loop on empty input -- used for opt-in
    fields where ``[skip]`` is a valid answer."""
    return input(f"{question}: ").strip()


def _prompt_yes_no(question: str, default: bool = True) -> bool:
    suffix = "Y/n" if default else "y/N"
    while True:
        line = input(f"{question} [{suffix}]: ").strip().lower()
        if not line:
            return default
        if line in ("y", "yes"):
            return True
        if line in ("n", "no"):
            return False


def _prompt_choice(
    question: str, options: list[str], default_idx: int = 0
) -> int:
    print(question)
    for i, opt in enumerate(options, 1):
        marker = " (default)" if i - 1 == default_idx else ""
        print(f"  {i}. {opt}{marker}")
    while True:
        line = input(f"Selection [{default_idx + 1}]: ").strip()
        if not line:
            return default_idx
        if line.isdigit():
            n = int(line)
            if 1 <= n <= len(options):
                return n - 1
        print(f"  Please enter a number 1-{len(options)}.")


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

def init(
    *,
    persona: str | None = None,
    team: str | None = None,
    team_dir: Path | None = None,
    include_slack: bool | None = None,
    goal: str | None = None,
    traits: str | None = None,
    ask_extras: bool = False,
    search_root: Path | None = None,
    vendor: str | None = None,
) -> tuple[Path, str, list[Path]]:
    """Run the init flow.

    Any non-None argument suppresses the matching interactive prompt.
    *goal* seeds the new team's charter Mission; *traits* seeds the
    persona prompt's verbatim personality block. Both prompt
    interactively ONLY when *ask_extras* is True (main() sets it for
    interactive runs; direct callers/tests never see a prompt).
    *vendor* seeds a NEW team's default model vendor in personas.yaml
    (``claude`` or ``chatgpt``); it is asked interactively under the same
    *ask_extras* rule and defaults to ``claude`` otherwise. An existing
    team keeps its value untouched -- edit configs/personas.yaml to
    change it. No model is asked for: each agent file says ``model:
    inherit``, and an existing roster that still sets one gets a note
    (:func:`roster_model_note`).
    Returns ``(team_dir, persona, created_paths)``.

    Raises:
        ValueError: persona already exists in the team, or *vendor* is
            not a known vendor name.
    """
    root = (search_root or Path.cwd()).resolve()
    created: list[Path] = []

    # 1. persona name
    if persona is None:
        persona = _prompt_text("Persona name", "assistant")
    persona = _validate_name(persona, kind="persona")

    # 2. team selection / creation
    if team is None and team_dir is None:
        existing = discover_teams(root)
        if existing:
            options: list[str] = []
            for t in existing:
                names = list_personas_in_team(t)
                names_str = ", ".join(names) if names else "no personas yet"
                rel = "." if t == root else t.name
                options.append(f"{t.name} ({rel} -- {names_str})")
            options.append("<Create new team>")
            idx = _prompt_choice(
                "\nChoose a team:", options, default_idx=0
            )
            if idx < len(existing):
                final_team_dir = existing[idx]
                team = final_team_dir.name
            else:
                team = _validate_name(
                    _prompt_text("New team name", "tigers"), kind="team"
                )
                final_team_dir = root / team
        else:
            print("\nNo existing teams found in this directory.")
            team = _validate_name(
                _prompt_text("New team name", "tigers"), kind="team"
            )
            final_team_dir = root / team
    elif team_dir is not None:
        final_team_dir = team_dir.resolve()
        if team is None:
            team = final_team_dir.name
        team = _validate_name(team, kind="team")
    else:
        team = _validate_name(team, kind="team")
        final_team_dir = (root / team).resolve()

    # 3. options
    env_path = final_team_dir / "configs" / ".env"
    if include_slack is None:
        if env_path.exists():
            # Don't ask -- nothing for us to write.
            include_slack = False
        else:
            include_slack = _prompt_yes_no(
                "Generate the Slack .env template (for notify)?",
                default=True,
            )

    # 4. create
    is_new_team = not (final_team_dir / "configs" / "personas.yaml").exists()
    # Team default model vendor: asked once, for a NEW team only, and
    # written into personas.yaml (the per-persona vendor note reads it).
    # --vendor skips the prompt; --yes (ask_extras=False) takes claude.
    vendor_name = normalize_vendor(vendor, where="--vendor")
    if not is_new_team and vendor_name is not None:
        print(
            f"note: team {team} already exists, so --vendor is ignored; "
            "its default vendor lives in configs/personas.yaml (edit "
            "`default_vendor` there, or `vendor:` on a persona entry).",
            file=sys.stderr,
        )
    if vendor_name is None and is_new_team and ask_extras:
        choices = _vendor_choices()
        idx = _prompt_choice(
            "\nWhich model vendor should this team use by default?",
            [f"{v} (runs `{VENDOR_CLIS[v]}`)" for v in choices],
            default_idx=0,
        )
        vendor_name = choices[idx]
    if vendor_name is None:
        vendor_name = DEFAULT_VENDOR
    if goal is None and ask_extras and is_new_team:
        try:
            goal = _prompt_optional_text(
                f"Team {team}'s initial goal (one sentence; optional, "
                f"Enter to skip)"
            )
        except (EOFError, OSError):
            goal = ""
    if traits is None and ask_extras:
        try:
            traits = _prompt_optional_text(
                f"{persona}'s initial personality traits (a few words "
                f"or a sentence; optional, Enter to skip)"
            )
        except (EOFError, OSError):
            traits = ""
    if is_new_team:
        created.extend(create_team(
            final_team_dir,
            include_slack=include_slack,
            initial_goal=goal or "",
            default_vendor=vendor_name,
        ))
        if shutil.which(VENDOR_CLIS[vendor_name]) is None:
            print(
                f"warning: team {team} defaults to vendor {vendor_name!r} "
                f"but its CLI `{VENDOR_CLIS[vendor_name]}` is not on PATH; "
                "install it (and sign in) before a drive.",
                file=sys.stderr,
            )
    elif include_slack:
        if _write_if_missing(env_path, _ENV_TEMPLATE, ENV_FILE_MODE):
            created.append(env_path)

    for p in add_persona(
        final_team_dir, persona,
        traits=traits or "",
    ):
        if p not in created:
            created.append(p)
    vendor_note = _vendor_note(final_team_dir, persona)
    if vendor_note:
        print(vendor_note, file=sys.stderr)
    model_note = roster_model_note(final_team_dir)
    if model_note:
        print(model_note, file=sys.stderr)
    # The default persona's notebook loads in the main session through
    # autoMemoryDirectory (machine-local); a no-op once it is set.
    auto_memory = sync_auto_memory_directory(final_team_dir)
    if auto_memory.status == "added" and auto_memory.path not in created:
        created.append(auto_memory.path)
    if auto_memory.note():
        print(auto_memory.note(), file=sys.stderr)

    return final_team_dir, persona, created


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _maybe_install_remote_control(
    team_dir: Path, args: argparse.Namespace,
) -> None:
    """Install a new team's Remote Control unit unless declined.

    An explicit flag wins; ``--yes`` means install; otherwise ask, with
    yes as the default. A failure is reported and never fails ``init``:
    the team exists either way, and ``tigerharness remote-control
    install`` can be re-run.
    """
    from . import remote_control

    wanted = args.remote_control
    if wanted is None:
        if args.yes:
            wanted = True
        else:
            try:
                wanted = _prompt_yes_no(
                    "\nRun an always-on Remote Control server for this team "
                    "(open sessions here from the Claude app)?",
                    default=True,
                )
            except (EOFError, KeyboardInterrupt):
                wanted = False
    if not wanted:
        print(
            "\nRemote Control skipped -- add it later with "
            f"`{_command_prefix()}tigerharness remote-control install "
            f"--team-dir {shlex.quote(str(team_dir))}`."
        )
        return
    result = remote_control.install(team_dir)
    print()
    for line in result.messages:
        print(("  " if result.ok else "  warning: ") + line)
    if not result.ok:
        print(
            "  The team was created; re-run "
            f"`{_command_prefix()}tigerharness remote-control install "
            f"--team-dir {shlex.quote(str(team_dir))}` once that is fixed."
        )


def _maybe_install_drive_timer(
    team_dir: Path, args: argparse.Namespace,
) -> None:
    """Install a new team's drive timer only when asked (ADR 0014).

    Opt-in, unlike Remote Control: the timer spends subscription quota
    unattended and runs ``claude -p`` with bypassPermissions, so ``--yes``
    leaves it off and the interactive question defaults to no. A failure
    is reported and never fails ``init``.
    """
    from . import drive_timer

    hint = (
        f"`{_command_prefix()}tigerharness drive-timer install "
        f"--team-dir {shlex.quote(str(team_dir))}`"
    )
    wanted = args.drive_timer
    if wanted is None and not args.yes:
        try:
            wanted = _prompt_yes_no(
                "\nWork this team's journal on a timer (unattended `claude "
                "-p` drives with bypassPermissions, on your subscription)?",
                default=False,
            )
        except (EOFError, KeyboardInterrupt):
            wanted = False
    if not wanted:
        print(f"\nDrive timer off -- turn it on later with {hint}.")
        return
    result = drive_timer.install(team_dir)
    print()
    for line in result.messages:
        print(("  " if result.ok else "  warning: ") + line)
    if not result.ok:
        print(f"  The team was created; re-run {hint} once that is fixed.")


def _refresh_drive_timer(team_dir: Path) -> drive_timer.Result | None:
    """``--refresh``: re-render the drive units this team already owns,
    keeping their settings and the claude and tigerharness they run (not
    whichever this shell finds); never install new ones, never start a
    timer the Operator stopped, and never overwrite a unit edited by hand
    (a note says how to take the new render). None when the team has no
    drive timer."""
    from . import drive_timer

    if not drive_timer.owned_units(team_dir):
        return None
    return drive_timer.install(team_dir, start=False, refresh=True)


#: ``configs/.env`` keys nothing reads since ADR 0014: the autodrive
#: family (by prefix) and the Slack-drives switch.
_RETIRED_ENV_PREFIX = "TIGERHARNESS_AUTODRIVE_"
_RETIRED_ENV_KEYS = ("TIGERHARNESS_JOURNAL_SLACK_DRIVES",)
#: ``configs/.env`` keys only the retired inbound Slack bridge read (phase
#: 5): its Socket Mode token and the tiger-memory binary its lanes ran.
#: Named by a refresh, never shown. Its ops channel,
#: ``SLACK_NOTIFY_CHANNEL``, is in use again: the drive feed posts there.
_BRIDGE_ENV_KEYS = ("SLACK_APP_TOKEN", "TIGER_MEMORY_CLI")
#: Where a leftover note points for retiring the bridge, the tiger-memory
#: doctor and the rest by hand.
_MIGRATION_DOC = "docs/migrating-to-0.7.md in the tigerharness repo"
_ENV_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _autodrive_pid(path: Path) -> int | None:
    """The pid ``journal/.autodrive.json`` names when that process still
    runs (read from ``/proc``, never signalled), else None."""
    from .journal import owner

    try:
        pid = json.loads(path.read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    return pid if (owner.PROC_ROOT / str(pid)).is_dir() else None


def _listing(folder: Path, pattern: str) -> list[Path]:
    """*folder*'s entries matching *pattern*; none when it is missing or
    cannot be read (a note is not worth failing a refresh over)."""
    try:
        return sorted(folder.glob(pattern)) if folder.is_dir() else []
    except OSError:
        return []


def leftover_notes(team_dir: Path, *, home: Path | None = None) -> list[str]:
    """One line per leftover of the features ADR 0014 removed (and of the
    roster's model lines, :func:`roster_model_note`), for ``init
    --refresh`` to print. Nothing is read from a value or changed: ``.env``
    keys are named, never shown. *home* locates the systemd user
    unit directory scanned for the retired bridge's units (testing)."""
    notes: list[str] = []
    try:
        env_lines = (team_dir / "configs" / ".env").read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        env_lines = []
    keys = [m.group(1) for m in map(_ENV_KEY_RE.match, env_lines) if m]
    retired = list(dict.fromkeys(
        k for k in keys
        if k.startswith(_RETIRED_ENV_PREFIX) or k in _RETIRED_ENV_KEYS))
    if retired:
        notes.append(f"note: configs/.env still sets {', '.join(retired)}; "
                     f"nothing reads them since the drive timer replaced "
                     f"autodrive. Delete those lines.")
    if (team_dir / "configs" / "workflow.yaml").is_file():
        notes.append("note: configs/workflow.yaml is left over; workflow "
                     "tasks are retired and nothing reads it. Delete it "
                     "when you no longer need it.")
    playbooks = _listing(team_dir / "workflow", "*.md")
    if playbooks:
        notes.append(f"note: workflow/ holds {len(playbooks)} playbook(s) "
                     f"nothing reads any more (workflow tasks are retired). "
                     f"Turn any you still use into a task brief, then "
                     f"delete them.")
    entries = _listing(team_dir / "journal" / "deferred", "*")
    if entries:
        notes.append(f"note: journal/deferred/ holds {len(entries)} "
                     f"entr{'y' if len(entries) == 1 else 'ies'}; the inbox "
                     f"is retired and no drive reads it. Make each a task "
                     f"(`tigerharness journal new`), then delete it.")
    pid = _autodrive_pid(team_dir / "journal" / ".autodrive.json")
    if pid is not None:
        notes.append(f"note: journal/.autodrive.json names pid {pid}, and a "
                     f"process with that number is running: the old "
                     f"autodrive daemon may still drive this journal. Look "
                     f"with `ps -p {pid} -o args`; if it is autodrive, stop "
                     f"it (`kill {pid}`) before the drive timer runs.")
    notes.extend(_bridge_leftover_notes(team_dir, keys, home=home))
    notes.extend(_memory_leftover_notes(team_dir, home=home))
    model_note = roster_model_note(team_dir)
    if model_note:
        notes.append(model_note)
    return notes


def _bridge_leftover_notes(
    team_dir: Path, env_keys: list[str], *, home: Path | None = None,
) -> list[str]:
    """The retired inbound Slack bridge's leftovers (phase 5): its lane
    file in this team, the index and env file in the team's parent (the
    bridge served every team of one root), its ``.env`` keys, and any
    ``slack-bridge-*.service`` unit whose config resolves into that
    parent. Read-only, like every leftover note."""
    from . import remote_control
    from .dismiss import bridge_units_of_root

    notes: list[str] = []
    if (team_dir / "configs" / "slack-bridge.yaml").is_file():
        notes.append("note: configs/slack-bridge.yaml is the retired Slack "
                     "bridge's lane file. Only notify's deprecated allowlist "
                     "fallback still reads it: put the user id in "
                     "SLACK_ALLOWED_USER_IDS in configs/.env, then delete it.")
    root = team_dir.parent
    for name, what in (("slack-bridge.yaml", "lane index"),
                       ("multi-bridge.env", "environment file")):
        if (root / name).is_file():
            notes.append(f"note: {root / name} is the retired Slack bridge's "
                         f"{what}; nothing reads it. Delete it once the "
                         f"bridge is stopped ({_MIGRATION_DOC}).")
    bridge_keys = [k for k in dict.fromkeys(env_keys) if k in _BRIDGE_ENV_KEYS]
    if bridge_keys:
        revoke = (" Revoke the app-level token in Slack too."
                  if "SLACK_APP_TOKEN" in bridge_keys else "")
        notes.append(f"note: configs/.env still sets {', '.join(bridge_keys)}; "
                     f"only the retired Slack bridge read them. Delete those "
                     f"lines.{revoke}")
    for unit in bridge_units_of_root(root, remote_control.default_unit_dir(home)):
        notes.append(f"note: {unit} runs the retired Slack bridge for "
                     f"{root}, which this tigerharness no longer has. Stop, "
                     f"disable and remove it ({_MIGRATION_DOC}).")
    return notes


#: Text in a SessionStart hook that marks it as tiger-memory's: the package,
#: or a sweep that is not the journal's.
_MEMORY_SETTING_RE = re.compile(r"tiger[-_ ]?memory|sweep", re.IGNORECASE)
#: The journal's own ``sweep`` (``journal`` or its alias ``j`` as a command
#: word, any flags, then ``sweep``, within one command of a command line):
#: the task queue's command, not the memory sweep.
_JOURNAL_SWEEP_RE = re.compile(
    r"(?<![\w/-])(?:j|journal)(?=\s)[^;&|\n]*?\bsweep\b", re.IGNORECASE)
#: A settings ``env`` key tiger-memory read (``TIGER_MEMORY_CONFIG``,
#: ``TIGER_MEMORY_CLI``, ...). Keys, never values: a value is the team's.
_MEMORY_ENV_KEY_RE = re.compile(r"^TIGER_?MEMORY", re.IGNORECASE)
#: A settings ``env`` key 0.6.x ``init`` wrote that nothing reads in 0.7:
#: tigerharness finds the roster from the team folder.
_PERSONAS_CONFIG_KEY = "TIGERHARNESS_PERSONAS_CONFIG"


def _mentions_memory(hook: object) -> bool:
    """Whether one SessionStart *hook* (read as JSON text) names
    tiger-memory or its sweep. The journal's own ``sweep`` does not
    count (:data:`_JOURNAL_SWEEP_RE`)."""
    text = _JOURNAL_SWEEP_RE.sub("", json.dumps(hook, ensure_ascii=False))
    return bool(_MEMORY_SETTING_RE.search(text))


def _memory_hooks(starts: list) -> list[str]:
    """Where each SessionStart hook naming tiger-memory sits, as "group G
    hook H" (1-based), judged one hook at a time so a note never takes an
    unrelated hook of the same group with it. A group without a list of
    hooks runs nothing and is passed over."""
    found: list[str] = []
    for g, group in enumerate(starts, 1):
        hooks = group.get("hooks") if isinstance(group, dict) else None
        if isinstance(hooks, list):
            found += [f"group {g} hook {h}" for h, hook in enumerate(hooks, 1)
                      if _mentions_memory(hook)]
    return found


def _settings_files(team_dir: Path) -> list[tuple[str, dict]]:
    """The team's ``.claude/settings.json`` and ``settings.local.json``
    that read as JSON objects, by file name; the others are passed over (a
    note is not worth failing a refresh over)."""
    found: list[tuple[str, dict]] = []
    for name in ("settings.json", "settings.local.json"):
        try:
            data = json.loads((team_dir / ".claude" / name).read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            found.append((name, data))
    return found


def _memory_leftover_notes(team_dir: Path, *,
                           home: Path | None = None) -> list[str]:
    """Retired tiger-memory's leftovers (phase 6): the drive-thread
    registry, the stores under ``memories/``, the team defaults file, a
    SessionStart hook or settings ``env`` key that runs or configures it,
    the doctor's systemd user units for this team, and each
    ``personas/<Name>/prompt.md`` an agent file has replaced. Read-only,
    like every leftover note: names, never values."""
    from . import remote_control
    from .dismiss import memory_doctor_units_of

    notes: list[str] = []
    if (team_dir / "journal" / ".drive-sessions.json").is_file():
        notes.append("note: journal/.drive-sessions.json is the retired "
                     "drive-thread registry; nothing reads it since "
                     "tiger-memory retired. Delete it.")
    if (team_dir / "memories").is_dir():
        notes.append("note: memories/ holds tiger-memory stores, which "
                     "nothing reads any more. Copy each persona's into its "
                     "notebook with `tigerharness memory export` (it never "
                     "overwrites a notebook), curate the result, then delete "
                     "memories/.")
    if (team_dir / "configs" / "tiger-memory.defaults.yaml").is_file():
        notes.append("note: configs/tiger-memory.defaults.yaml is left "
                     "over; only tiger-memory read it. Delete it.")
    for name, data in _settings_files(team_dir):
        hooks = data.get("hooks")
        starts = hooks.get("SessionStart") if isinstance(hooks, dict) else None
        where = _memory_hooks(starts) if isinstance(starts, list) else []
        if where:
            one = len(where) == 1
            notes.append(
                f"note: .claude/{name} has {len(where)} SessionStart "
                f"hook{'' if one else 's'} naming tiger-memory or its sweep "
                f"({', '.join(where)}), both retired; "
                f"{'it' if one else 'each'} can only fail now. Remove "
                f"{'that hook' if one else 'those hooks'} and any script "
                f"{'it runs' if one else 'they run'}; any other hook in "
                f"the same group stays.")
        env = data.get("env")
        keys = ([k for k in env if isinstance(k, str)
                 and _MEMORY_ENV_KEY_RE.match(k)]
                if isinstance(env, dict) else [])
        if keys:
            one = len(keys) == 1
            notes.append(
                f"note: .claude/{name} sets {', '.join(keys)} in its "
                f"env for tiger-memory, which is retired; nothing reads "
                f"{'it' if one else 'them'}. Delete "
                f"{'that entry' if one else 'those entries'}.")
        if isinstance(env, dict) and _PERSONAS_CONFIG_KEY in env:
            notes.append(
                f"note: .claude/{name} sets {_PERSONAS_CONFIG_KEY} in its "
                f"env; nothing reads it (tigerharness finds the roster in "
                f"the team folder). Delete that entry.")
    unit_dir = remote_control.default_unit_dir(home)
    doctor = memory_doctor_units_of(team_dir, unit_dir)
    if doctor:
        notes.append(
            f"note: {unit_dir} holds the retired tiger-memory doctor's "
            f"units for this team: {', '.join(sorted(u.name for u in doctor))}"
            f". What they run is gone; disable the timer, then remove the "
            f"units and the script they run ({_MIGRATION_DOC}).")
    replaced = [p.parent.name
                for p in _listing(team_dir / "personas", "*/prompt.md")
                if agent_file_path(team_dir, p.parent.name).is_file()]
    if replaced:
        notes.append(
            f"note: personas/<Name>/prompt.md is left over for "
            f"{', '.join(replaced)}: each has its agent file "
            f"(.claude/agents/<Name>.md), which is what loads now. Trim the "
            f"agent file to what the persona needs, then delete its "
            f"personas/<Name>/ folder.")
    return notes


def _format_path(p: Path, base: Path) -> str:
    """Format *p* relative to *base* when possible, else as-is."""
    try:
        return str(p.relative_to(base))
    except ValueError:
        return str(p)


def _resolve_refresh_target(
    args: argparse.Namespace, search_root: Path,
) -> Path | None:
    """Pick the team to refresh-skills for. Honours --team-dir and
    --team explicitly; otherwise uses the unique-team-in-cwd
    convention. Returns the team dir, or ``None`` (after printing an
    error) if the team is ambiguous / missing.
    """
    if args.team_dir:
        team_dir = Path(args.team_dir).resolve()
        if not (team_dir / "configs" / "personas.yaml").is_file():
            print(
                f"error: --team-dir {team_dir} is not a team "
                "(no configs/personas.yaml).",
                file=sys.stderr,
            )
            return None
        return team_dir
    if args.team:
        team_dir = search_root / args.team
        if not (team_dir / "configs" / "personas.yaml").is_file():
            print(
                f"error: no team named {args.team!r} under {search_root}.",
                file=sys.stderr,
            )
            return None
        return team_dir
    existing = discover_teams(search_root)
    if not existing:
        print(
            f"error: no teams found under {search_root}. "
            "Pass --team-dir or run `tigerharness init --persona <name>` "
            "to scaffold one first.",
            file=sys.stderr,
        )
        return None
    if len(existing) > 1:
        names = ", ".join(t.name for t in existing)
        print(
            f"error: multiple teams found ({names}); pass --team <name> "
            "to disambiguate.",
            file=sys.stderr,
        )
        return None
    return existing[0]


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``tigerharness init``."""
    parser = argparse.ArgumentParser(
        prog="tigerharness init",
        description="Create a persona inside a tigerharness team folder.",
    )
    parser.add_argument("--persona", help="Persona name (skips the prompt).")
    parser.add_argument("--team", help="Team name (skips the team picker).")
    parser.add_argument(
        "--team-dir",
        help="Custom team directory (default: <search-root>/<team>).",
    )
    parser.add_argument(
        "--no-slack",
        action="store_true",
        help="Skip the Slack .env template (the bot token "
             "`tigerharness notify` sends with).",
    )
    parser.add_argument(
        "--yes", "-y",
        action="store_true",
        help="Accept defaults non-interactively: without --persona, the "
             "persona 'assistant'; without --team, the first team found "
             "here, or a new one named 'tigers'. A new team also gets a "
             "Remote Control server; see --no-remote-control.",
    )
    parser.add_argument(
        "--dir",
        default=".",
        help="Directory to search for existing teams "
             "(default: current directory).",
    )
    parser.add_argument(
        "--goal", default=None,
        help="The new team's initial goal (one sentence) -- seeds the "
             "charter's Mission section. Skips the interactive prompt.",
    )
    parser.add_argument(
        "--traits", default=None,
        help="The persona's initial personality traits -- recorded "
             "verbatim in its agent file (.claude/agents/<Name>.md) with "
             "a first-session instruction to expand them into a full "
             "prompt. Skips the prompt.",
    )
    parser.add_argument(
        "--vendor", default=None,
        help="A NEW team's default model vendor: claude (runs `claude -p`) "
             "or chatgpt (runs `codex exec`). Skips the prompt; --yes "
             "takes claude. Written to configs/personas.yaml as "
             "`default_vendor`. (No --model: a persona's model is the "
             "`model:` line of its agent file, `inherit` by default.)",
    )
    rc_group = parser.add_mutually_exclusive_group()
    rc_group.add_argument(
        "--remote-control", dest="remote_control", action="store_true",
        default=None,
        help="For a NEW team: install its always-on Remote Control server "
             "(a systemd user unit, Linux) without asking. This is the "
             "default with --yes.",
    )
    rc_group.add_argument(
        "--no-remote-control", dest="remote_control", action="store_false",
        help="For a NEW team: skip the Remote Control server.",
    )
    dt_group = parser.add_mutually_exclusive_group()
    dt_group.add_argument(
        "--drive-timer", dest="drive_timer", action="store_true",
        default=None,
        help="For a NEW team: install the drive timer, which works the "
             "journal with unattended `claude -p` drives (systemd user "
             "units, Linux). Off by default, and --yes does not turn it "
             "on: it spends subscription quota and runs with "
             "bypassPermissions.",
    )
    dt_group.add_argument(
        "--no-drive-timer", dest="drive_timer", action="store_false",
        help="For a NEW team: skip the drive timer without asking.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Don't create a persona; instead bring an existing team's "
             "shipped files current. Skills: install any missing one, "
             "refresh any that is byte-identical to a previously-shipped "
             "version, leave hand-edited ones untouched. .gitignore: "
             "append any missing line from the shipped template "
             "(append-only -- nothing is removed or rewritten). "
             ".agents/skills: the symlink Codex discovers skills through "
             "is recreated if missing. The hard-limits guard: installed if "
             "missing, refreshed if it is an unmodified earlier ship, left "
             "alone if hand-edited; the board watch and the stop check the "
             "same way. journal/OPERATING.md: refreshed if it "
             "is an unmodified earlier ship, written if the journal has "
             "none, left alone if edited. AGENTS.md: a passage a release "
             "changed is replaced only where it still reads exactly as "
             "shipped; a reworded one is named for you to update. Agent "
             "files: a roster persona with only personas/<Name>/prompt.md "
             "gets .claude/agents/<Name>.md made from it (never rewritten "
             "once it exists). .claude/settings.local.json: "
             "autoMemoryDirectory is set to the default persona's notebook "
             "if absent (the file is merged; a different value or an "
             "unparseable file is left alone, with a note). The "
             "drive timer: its units are "
             "re-rendered with their settings kept, only if the team "
             "already has one. Idempotent.",
    )
    parser.add_argument(
        "--refresh-skills",
        action="store_true",
        help="Alias for --refresh (kept for existing scripts). Note it "
             "now syncs .gitignore too.",
    )
    args = parser.parse_args(argv)

    # --refresh bypasses persona creation entirely. Resolve the target
    # team (the existing-team discovery flow), then bring its shipped
    # files current: bundled skills, the journal's OPERATING.md, changed
    # AGENTS.md passages, the .gitignore template, the guard and the drive
    # units. All are non-destructive -- an edited skill, OPERATING.md or
    # AGENTS.md passage is left alone, and the .gitignore is only ever
    # appended to.
    if args.refresh or args.refresh_skills:
        search_root = Path(args.dir).resolve()
        team_dir = _resolve_refresh_target(args, search_root)
        if team_dir is None:
            return 1
        if args.refresh_skills and not args.refresh:
            print(
                "note: --refresh-skills now syncs .gitignore too; "
                "--refresh is the current spelling (same behavior)."
            )
        sync = install_bundled_skills(team_dir, refresh=True)
        for p in sync.retired_kept:
            print(f"note: retired, left in place: "
                  f"{_format_path(p, search_root)} (this skill no longer "
                  f"ships; your copy was edited, so delete it yourself when "
                  f"you are done with it)")
        gi = sync_gitignore(team_dir, refresh=True)
        operating = refresh_journal_operating_md(team_dir)
        agents = refresh_agents_md(team_dir)
        agent_files = write_missing_agent_files(team_dir)
        auto_memory = sync_auto_memory_directory(team_dir)
        link = ensure_agents_skills_link(team_dir)
        # The old commands first, so the merges below see the new ones.
        migration = migrate_hook_commands(team_dir)
        widened = widen_guard_matcher(team_dir)
        guard = install_hard_limits_hook(team_dir)
        guard_path = _format_path(team_dir / HARD_LIMITS_HOOK, search_root)
        guard_settings = add_hard_limits_to_settings(team_dir)
        watch = install_board_watch_hook(team_dir)
        watch_path = _format_path(team_dir / BOARD_WATCH_HOOK, search_root)
        watch_settings = add_board_watch_to_settings(team_dir)
        check = install_stop_check_hook(team_dir)
        check_path = _format_path(team_dir / STOP_CHECK_HOOK, search_root)
        check_settings = add_stop_check_to_settings(team_dir)
        guard_note = _hard_limits_settings_note(team_dir, guard_settings)
        settings_note = "\n".join(note for note in (
            guard_note,
            *_migration_notes(migration),
            _widen_note(widened, guard_note),
            _settings_note(watch_settings, "start the board watch",
                           "SessionStart", BOARD_WATCH_HOOK_ENTRY),
            _settings_note(check_settings, "hear when the Operator asks to "
                           "stop their task", "PostToolUse",
                           STOP_CHECK_HOOK_ENTRY),
        ) if note)
        env_mode = make_env_private(team_dir)
        timer = _refresh_drive_timer(team_dir)
        timer_quiet = timer is None or (timer.ok and not timer.changed
                                        and not timer.messages)
        # R-11: a refresh that could not re-render the units is a failure.
        refresh_rc = 0 if timer is None or timer.ok else 1
        if not timer_quiet:
            print("Drive timer:" if timer.ok else "Drive timer (failed):")
            for line in timer.messages:
                print(f"  {line}")
        for note in leftover_notes(team_dir):
            print(note)
        if (not sync.changed and not gi.changed and link is None
                and operating not in ("created", "updated")
                and not agents.replaced and not agent_files.created
                and auto_memory.status != "added"
                and guard in ("current", "hand-edited")
                and watch in ("current", "hand-edited")
                and check in ("current", "hand-edited")
                and watch_settings != "added"
                and check_settings != "added" and timer_quiet
                and guard_settings != "added" and not migration.migrated
                and widened != "widened"
                and env_mode.status != "tightened"):
            where = _format_path(team_dir, search_root)
            if settings_note:
                # Files are current, but the operator still has a step.
                msg = (
                    f"Bundled skills and .gitignore are already up to date "
                    f"under {where}/; the settings.json step below is left."
                )
            else:
                msg = (
                    f"Nothing to do -- bundled skills and .gitignore are "
                    f"already up to date under {where}/."
                )
            if sync.kept_handedited:
                msg += (
                    f" ({len(sync.kept_handedited)} hand-edited skill(s) "
                    f"left unchanged.)"
                )
            print(msg)
            _print_contract_notes(team_dir, search_root, operating, agents)
            _print_persona_notes(agent_files, auto_memory)
            _print_hook_note(watch, "board watch", watch_path)
            _print_hook_note(check, "stop check", check_path)
            _print_guard_notes(guard, guard_path, settings_note)
            if env_mode.line:
                print(env_mode.line)
            return refresh_rc
        _print_hook_changes(watch, "board watch", watch_path)
        if watch_settings == "added":
            print("Added the board watch to .claude/settings.json "
                  "(SessionStart): sessions started here from now on wake "
                  "when a task finishes.")
        _print_hook_changes(check, "stop check", check_path)
        if check_settings == "added":
            print("Added the stop check to .claude/settings.json "
                  "(PostToolUse): sessions started here from now on hear "
                  "when the Operator asks to stop their task.")
        if guard == "created":
            print(f"Installed the hard-limits guard: {guard_path}")
        elif guard == "updated":
            print(f"Refreshed the unmodified hard-limits guard to the "
                  f"current shipped version: {guard_path}")
        if guard_settings == "added":
            print("Added the hard-limits guard to .claude/settings.json "
                  "(PreToolUse): sessions and drives started here from now "
                  "on run it before every Bash and file-edit call.")
        if migration.migrated:
            print(f"Switched the {_and_names(migration.migrated)} command"
                  f"{'s' if len(migration.migrated) > 1 else ''} in "
                  f".claude/settings.json to `python3 -I`: a file planted "
                  f"next to a hook can no longer run in place of a module "
                  f"it imports.")
        if widened == "widened":
            print("Widened the hard-limits guard's matcher in "
                  ".claude/settings.json to Monitor, Read, Grep and Glob: "
                  "sessions "
                  "started here from now on run it before those too, which "
                  "keeps them off the lead's GitHub token.")
        if sync.created:
            print(f"Installed {len(sync.created)} new skill(s):")
            for p in sync.created:
                print(f"  {_format_path(p, search_root)}")
        if sync.updated:
            print(
                f"Refreshed {len(sync.updated)} unmodified skill(s) to the "
                f"current shipped version:"
            )
            for p in sync.updated:
                print(f"  {_format_path(p, search_root)}")
        if sync.kept_handedited:
            print(
                f"Left {len(sync.kept_handedited)} hand-edited skill(s) "
                f"unchanged (delete to adopt the shipped version):"
            )
            for p in sync.kept_handedited:
                print(f"  {_format_path(p, search_root)}")
        if sync.retired_removed:
            print(f"Removed {len(sync.retired_removed)} retired skill(s) "
                  f"that no longer ship:")
            for p in sync.retired_removed:
                print(f"  {_format_path(p, search_root)}")
        if link is not None:
            print(
                f"Linked {_format_path(link, search_root)} -> "
                f"{AGENTS_SKILLS_LINK_TARGET} (Codex skill discovery)"
            )
        if gi.created:
            print(
                f"Created .gitignore from the shipped template: "
                f"{_format_path(gi.path, search_root)}"
            )
        elif gi.appended:
            print(
                f"Appended {len(gi.appended)} missing line(s) to "
                f"{_format_path(gi.path, search_root)} "
                f"(nothing removed or rewritten):"
            )
            for pattern in gi.appended:
                print(f"  {pattern}")
        op_where = _format_path(team_dir / "journal" / "OPERATING.md",
                                search_root)
        if operating == "updated":
            print(f"Refreshed the unmodified {op_where} to the current "
                  f"shipped version")
        elif operating == "created":
            print(f"Wrote the shipped journal contract: {op_where}")
        if agents.replaced:
            print(f"Updated {len(agents.replaced)} unedited passage(s) of "
                  f"{_format_path(agents.path, search_root)} to the current "
                  f"shipped text:")
            for label in agents.replaced:
                print(f"  {label}")
        if agent_files.created:
            print(f"Wrote {len(agent_files.created)} agent file(s) from "
                  f"personas/<Name>/prompt.md (written once: edit them; a "
                  f"refresh never rewrites them):")
            for p in agent_files.created:
                print(f"  {_format_path(p, search_root)}")
        if auto_memory.status == "added":
            print(f"Set {AUTO_MEMORY_KEY} in "
                  f"{_format_path(auto_memory.path, search_root)} to the "
                  f"default persona's notebook: {auto_memory.target}")
        _print_contract_notes(team_dir, search_root, operating, agents)
        _print_persona_notes(agent_files, auto_memory)
        _print_guard_notes(guard, guard_path, settings_note)
        if env_mode.line:
            print(env_mode.line)
        return refresh_rc

    search_root = Path(args.dir).resolve()

    persona_kw = args.persona
    team_kw = args.team
    team_dir_kw = Path(args.team_dir).resolve() if args.team_dir else None
    slack_kw: bool | None
    if args.no_slack:
        slack_kw = False
    elif args.yes:
        slack_kw = True
    else:
        slack_kw = None
    if args.yes:
        if not persona_kw:
            persona_kw = "assistant"
        if not team_kw and team_dir_kw is None:
            existing = discover_teams(search_root)
            # With --yes, fall back to deterministic defaults rather than
            # prompting: first existing team, or "tigers" if none exist.
            team_kw = existing[0].name if existing else "tigers"

    try:
        team_dir, persona, created = init(
            persona=persona_kw,
            team=team_kw,
            team_dir=team_dir_kw,
            include_slack=slack_kw,
            goal=args.goal,
            traits=args.traits,
            vendor=args.vendor,
            ask_extras=not args.yes,
            search_root=search_root,
        )
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\naborted.", file=sys.stderr)
        return 130

    if not created:
        print("Nothing to do -- everything already exists.")
        return 0

    print(f"\nCreated {len(created)} item(s) under {_format_path(team_dir, search_root)}/:")
    for p in created:
        print(f"  {_format_path(p, search_root)}")

    # A NEW team gets its always-on Remote Control server (ADR 0014), so
    # the Operator can open sessions in it from the phone right away.
    # (The charter is the "this run created the team" signal, as below;
    # personas.yaml is also rewritten when a persona joins a team.)
    if (team_dir / "charter" / "README.md") in created:
        _maybe_install_remote_control(team_dir, args)
        _maybe_install_drive_timer(team_dir, args)

    print()
    print("Next steps:")
    prefix = _command_prefix()
    steps: list[str] = [
        f"Edit {_format_path(agent_file_path(team_dir, persona), search_root)}"
        f" (the persona's agent file: init writes it once and never again)"
    ]
    # Charter customization. The seeded charter ships with TODOs for
    # mission + project repo; without a nudge users often don't realize
    # they need to fill these in and the team's entry-point doc stays
    # half-empty. Only mention the charter when this run actually
    # created it (`charter` in `created`) -- on subsequent re-runs the
    # team's charter is already there and presumably edited.
    charter_path = team_dir / "charter" / "README.md"
    if charter_path in created:
        # Name only what is left: --goal (or the goal prompt) fills the
        # Mission, and a step that names a TODO the file no longer has
        # sends a new user looking for it.
        left = "the project the team owns, what it does not own, and its write zone"
        if "> TODO:" in charter_path.read_text(encoding="utf-8"):
            left = "the Mission, " + left
        steps.append(
            f"Customize {_format_path(charter_path, search_root)} -- "
            f"fill in its TODOs: {left}"
        )
    env_path = team_dir / "configs" / ".env"
    if env_path in created:
        # The env template was JUST written: walk the user through the
        # Slack app setup token by token instead of a bare "fill it in".
        env_rel = _format_path(env_path, search_root)
        steps.append(
            f"Slack setup walkthrough for {env_rel} (`tigerharness "
            f"notify` sends with it):\n"
            f"       a. Create (or open) your Slack app at "
            f"https://api.slack.com/apps\n"
            f"       b. OAuth & Permissions: add bot scopes `chat:write`, "
            f"`im:write`, `files:write`, then install to your workspace "
            f"-- the Bot User OAuth token is SLACK_BOT_TOKEN (starts "
            f"`xoxb-`)\n"
            f"       c. Put it and your Slack member ID "
            f"(SLACK_ALLOWED_USER_IDS) into {env_rel} (gitignored; never "
            f"commit tokens)"
        )
    elif env_path.exists():
        steps.append(
            f"Fill in {_format_path(env_path, search_root)} (the Slack "
            f"token notify sends with)"
        )
    elif not args.no_slack:
        # Interactive decline gets the how-to-enable-later pointer;
        # an explicit --no-slack flag means the user already knows.
        steps.append(
            f"Slack skipped -- to enable it later, put SLACK_BOT_TOKEN and "
            f"SLACK_ALLOWED_USER_IDS in {_format_path(env_path, search_root)}: "
            f"{_DOCS_URL}/notify.md"
        )
    for i, step in enumerate(steps, 1):
        print(f"  {i}. {step}")

    print()
    print("  To run tasks (the journal), from the team folder:")
    # Names and paths may contain spaces; quote anything a user will
    # copy-paste into a shell. The journal is found from the working
    # directory, so the cd is what makes the command work; the path is
    # relative to where init ran, or absolute when the team is not below.
    print(f"    cd {shlex.quote(_format_path(team_dir, Path.cwd()))}")
    print(
        f"    {prefix}tigerharness journal new "
        f"--persona {shlex.quote(persona)} --prd <brief.md>"
    )
    return 0
