<!-- The text of the newest GitHub Release: everything below the title, pasted as it is (CONTRIBUTING.md, "Per-release recipe"). Pasted there, only full links work and every line end shows: one line per paragraph. -->

# tigerharness 0.9.1

Change the AI behind a teammate, and its notes stay. Every team gets a page of shared lessons, and there is a new front page that says what TigerHarness is for.

- **A teammate's notes stay in the team, whichever AI plays them.** They are plain files in the team's folder, so git keeps them, and each AI writes them in its own way. Move a teammate to another AI, and it finds the notes of the one before: it is told once that another AI wrote them, and whatever git does not have yet is copied first. Tried from Claude to Codex and back. A team on Claude alone sees no change. [More](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/vendors.md#a-personas-notebook)
- **Every team gets a page of shared lessons**, `knowledge/team-lessons.md`: what one teammate learned the hard way, every teammate reads, on any AI. `tigerharness init --refresh` adds it. A team that has such a page keeps its own as it is.
- **Helper computers say which version they run.** `tigerharness helpers status` shows it, and says when an update is worth doing. One line then updates the helper: `tigerharness helper update --all`. A helper from before 0.9.1 [runs one install line first](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-computer.md#to-bring-it-up-to-date). When a helper gives a job back, the lead is told, with a link to the reason.
- **The front page** starts with what you get: a team you name yourself, different AIs that check each other, one monthly subscription, and a computer of its own for the team. [Read it](https://github.com/DingyuZhou/TigerHarness#readme)
- **Fixed:** going back to an older TigerHarness no longer deletes journal rules that a team wrote itself.
- **Fixed:** when a file sat in the place of a team's journal folder, the watch over the task list saw an empty list. Now it says what is wrong.

**Updating from 0.9.0?** Put the new version in, run `tigerharness init --refresh` in each team's folder, done. **From an older one?** Follow [the upgrade guide](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md): most of what is new came with [0.9.0](https://github.com/DingyuZhou/TigerHarness/blob/v0.9.0/docs/release-notes.md), and its known limits still hold. One of them: on Claude, if you turned on extra usage, work past the plan's limit is billed.
