<!-- The text of the newest GitHub Release: everything below the title, pasted as it is (CONTRIBUTING.md, "Per-release recipe"). Pasted there, only full links work and every line end shows: one line per paragraph. -->

# tigerharness 0.8.0

TigerHarness turns a folder into a team of Claude Code teammates that works through your to-do list, checks its own work, and tells you when it needs you. This is the first release on PyPI since 0.6.2, and a big one. (0.7 was only ever on GitHub.)

**Upgrading? Read [the upgrade guide](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md) first.** From 0.6 some things must be stopped and copied before you upgrade; from 0.7 it is five short steps. New here? Start with the [README](https://github.com/DingyuZhou/TigerHarness#readme).

### The big things

- **Work you can watch, from your phone.** Open sessions in your team's folder from the Claude app, or open a *worker*: a chat that takes one task after another, each with a fresh start, and uses almost none of your plan while it waits. With no worker open, a timer still works the list by itself. [Remote Control and workers](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/remote-control.md)
- **Several computers on one project, for work on TigerHarness itself today.** The main computer hands tasks to helper computers through GitHub, and each answers with a pull request. A helper needs no write access to the project. Helpers for your own projects come later. [Add a computer](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-computer.md)
- **A new computer set up by one command**, for a helper or a whole team: a virtual machine on a Mac, a cloud machine, or a computer with Ubuntu 24.04 or 26.04. Then you only sign in.
- **Tasks that repeat.** `tigerharness schedule add` puts the same task on the list every day, week or month.

### Also new

- **Work hours**: `tigerharness journal hours 22:00-07:00` keeps a team's unattended work to the night.
- **Your Claude plan, shared fairly**: unattended work pauses at 75% of the plan's 5-hour or weekly limit, or at your own numbers, and goes on after the reset.
- **What each task cost**: `tigerharness journal cost`.
- **More control**: several tasks at once, important ones first, one that waits for another, and a safe stop at any time.
- **Quieter Slack**: a direct message only when something waits for you, and one message in the team's channel that always shows the list.
- **Safety**: a guard refuses risky git commands and edits outside your folders, and unattended work has memory limits and does not start when Claude Code would bill an API key.
- **Second opinions**: `tigerharness ask codex` or `ask claude`, read-only.
- **Found a bug?** `tigerharness report` prepares a GitHub issue, with private details taken out, for you to read and send.

### What changes when you update

- **From 0.6:** the Slack bridge that read your messages, tiger-memory, autodrive and workflow tasks are gone. In their place: the Claude app, a notebook per teammate (your memories can be copied over), the timer, and plain tasks. [Every change](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md#cli-and-config-that-changed). Not ready? `tigerharness[all]==0.6.2` stays on PyPI.
- **From 0.7:** your install follows GitHub until you move it to PyPI, Slack is quieter, `ask claude` only reads files, and the guard refuses more. [What works differently](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md#from-07).

### Known limits

- It runs on Linux with systemd. A Mac needs the virtual machine above; Windows is untested.
- It needs a paid Claude plan and Claude Code. The work uses that plan; if you turned on extra usage in your Claude account, work past its limit is billed.
- The guard is a seat belt, not a wall: a session works as you, and text that misleads it can make it do what you can do. [Security](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/security.md) says what is left to you.
- The pause at a plan limit works only while Claude Code can say how much is used.
- Helper computers work only on TigerHarness itself for now, not yet on your own project: what a helper runs to wait for tasks is in TigerHarness's repository, not in the package.
- A helper on Linux takes only the tasks sent to it by name; a helper that runs directly on a Mac also takes those sent to "any".
- Still 0.x: commands may change between minor versions.
