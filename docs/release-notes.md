<!-- The text of the newest GitHub Release: everything below the title, pasted as it is (CONTRIBUTING.md, "Per-release recipe"). Pasted there, only full links work and every line end shows: one line per paragraph. -->

# tigerharness 0.9.0

TigerHarness turns a folder into a team of AI teammates that works through your to-do list, checks its own work, and tells you when it needs you.

**Updating? Follow [the upgrade guide](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md).** From 0.8 it is a few short steps. Do you use workers? Read "What changes" below first. New here? Start with the [README](https://github.com/DingyuZhou/TigerHarness#readme).

### The big things

- **Not only Claude any more.** A whole team can run on a ChatGPT plan with OpenAI's Codex, with no Claude account: [a team on ChatGPT](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/codex-team.md). Or keep your team on Claude and put one teammate on Codex, so that another AI checks the work: [one teammate on Codex](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/teammate-on-codex.md). When one plan runs low, only the teammates on it pause.
- **Room for other AI tools.** Everything that is special to one AI company now sits in its own folder, and there is [a guide for adding another](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-vendor.md). A first one, opencode, is there to try.
- **Workers that stay awake.** A worker is a chat in the Claude app that takes one task after another. One that stops waiting for work is woken, or named in Slack. Your main chat opens and closes workers by itself, never more than you allow, and `tigerharness worker restart` never cuts off a task it can see. [Workers](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/remote-control.md#the-worker-server)
- **An update that says what is new.** After an update, the next Claude chat you open in the team's folder goes through what you could switch on. `tigerharness whats-new` shows it at any time.

### Also new

- **A model for each teammate**: one line in their file, such as a smaller model for simple work.
- **A task can wait for a teammate's job**, then goes on by itself with the result.
- **Helper computers** (for work on TigerHarness itself only, for now): ask one whether it is on, and a job moves on when its computer stays away.
- **Problems reported between your own teams** on one computer, without GitHub: `tigerharness report`.
- **Many fixes**, among them: a safety check that crashes in unattended work now stops the action, and waiting for work no longer ends with a red "Failed" in the app.

### What changes when you update

- **`tigerharness journal parallel` now counts workers too**, and it is 1 unless you set it. Two workers open and no number set? They now take turns: `tigerharness journal parallel 2` lets both work.
- **A `vendor:` or `model:` line you already have for a teammate now counts for their tasks.** A teammate with `vendor: chatgpt` waits until Codex is set up, and so does a team set to `chatgpt`.
- The rest is in the guide: [from 0.8](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md#from-08), with the way back.

### Known limits

- It runs on Linux with systemd. A Mac needs [a virtual machine](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-computer.md#a-teams-computer); Windows is untested.
- It needs a paid Claude or ChatGPT plan, and the work uses that plan. On Claude, if you turned on extra usage, work past the plan's limit is billed. On ChatGPT, unattended work does not start with an API key or bought credits.
- **Unattended work on a ChatGPT plan:** OpenAI's pages list Codex's unattended mode among what the paid plans include, and still recommend an API key for automation. We found no sentence there that allows or forbids leaving it to work alone on a personal plan (looked in December 2026). It is your account: decide for yourself.
- On Codex there are no workers, no sessions on your phone and no web pages in unattended work.
- The guard is a seat belt, not a wall: a session works as you, and text that misleads it can make it do what you can do. [Security](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/security.md) says what is left to you.
- The pause at a plan's limit works only while the AI's tool can say how much is used. For Codex, a cap on jobs a day stands in when it cannot.
- Still 0.x: commands may change between minor versions.
