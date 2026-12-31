<!-- The text of the newest GitHub Release: everything below the title, pasted as it is (CONTRIBUTING.md, "Per-release recipe"). Pasted there, only full links work and every line end shows: one line per paragraph. -->

# tigerharness 0.10.0

Your AI team can now test your website in your Mac's own Chrome and Safari. Change the AI behind a teammate, and its notes stay. And a helper computer (for work on TigerHarness itself) can keep itself current.

## New: the test bridge

- **What it is.** Your team works in a small Linux machine on your Mac. The bridge opens your site in the Mac's real browser for it: open, click, type, take a picture, read the errors. Chrome needs no window, so you go on using your Mac meanwhile. It is a small program of its own, not part of the package. [How to install and try it](https://github.com/DingyuZhou/TigerHarness/blob/main/test-bridge/README.md)
- **Safe by its shape.** The Mac calls the machine, never the other way round, and only the one machine whose key you compared. New code runs only after you typed yes. Chrome reaches your site and the addresses you list, nothing else. (Safari has no such wall: a page there can reach the internet and your network.) What it cannot protect is on [the same page](https://github.com/DingyuZhou/TigerHarness/blob/main/test-bridge/README.md#what-this-does-not-protect): after your yes, your site runs on your Mac with your rights.
- **Your company's part is yours.** How your site starts and gets its test data are small programs that you write, in a folder of your own. The page leads from an empty folder to the first one in ten minutes.
- **Your own actions.** Hook up a small program of yours by a name you choose, and the machine asks for it by that name: `echo 'select count(*) from customers' | bridge ask database-read-only`. That example comes with it: your program keeps the sign-in on the Mac, and the machine gets the rows. What your program reaches, the machine reaches, so point it at things made for tests. [Try it in five minutes](https://github.com/DingyuZhou/TigerHarness/blob/main/test-bridge/README.md#a-live-line-of-your-own)
- **As if it sat at the Mac.** Switch on `chrome-remote-control`, and Playwright and Puppeteer in the machine steer the Mac's Chrome live; on our Mac Playwright took 0.7 milliseconds a command. It is off until you switch it on, and it has a price: without a filter of your own, whoever controls the machine can read files of your Mac through Chrome, and write some. The bridge says so and asks for a yes. A sample filter comes with it.
- Tried on one Mac so far (macOS 15.7, Apple silicon, with a Lima machine). Not on Windows yet.

## New for every team

- **A teammate's notes stay in the team, whichever AI plays them.** They are plain files in the team's folder, so they go into git with the team, and each AI writes them in its own way. Move a teammate to another AI, and it finds the notes of the one before: at its first task there it is told, once, that another AI wrote them, and notes that are not in git yet get a dated copy. Tried from Claude to Codex and back. A teammate who is on Codex already is told the same once after this update; the copy is yours to delete. A team on Claude alone sees no change. [More](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/vendors.md#a-personas-notebook)
- **Every team gets a page of shared lessons**, `knowledge/team-lessons.md`: what one teammate learned the hard way, every teammate reads, on any AI. `tigerharness init --refresh` adds it. A team that has such a page keeps its own as it is.
- **The front page** starts with what you get: a team you name yourself, different AIs that check each other, one monthly subscription (two AIs need two), and a computer of its own for the team. [Read it](https://github.com/DingyuZhou/TigerHarness#readme)

## New for helper computers

A helper is a second computer that builds for your team; for now it works on TigerHarness itself only.

- **It keeps itself current,** if you say yes when its setup asks, on Linux: it installs only what was merged into the project's `main`, six hours later, once GitHub's tests are green, and goes back when that fails. Each job starts from the newest files.
- **It takes several jobs at once,** as many as you allow: `tigerharness helper parallel`. While two of its sessions are open, it does not keep itself current.
- **It asks less.** `tigerharness helper update --all` updates it in one line, and asks only what is new.
- **It speaks up, and only then.** It reports trouble with TigerHarness to the lead by itself, in public on GitHub, checked for keys and private words first. The lead writes to you when a helper really does not answer, once for all that waits there. `tigerharness helpers status` shows which version it runs, what it has in hand, and what stands in line.
- Its setup now asks you to pick its model and effort.
- **A helper from before 0.10** needs this once: [To bring it up to date](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-computer.md#to-bring-it-up-to-date).

## Fixed

- When a task was stopped, its teammate still wrote you a Slack message about it. Now that goes to the team's log channel.
- After you raised a usage line, a worker went on for a while as if the old one held, and took the same task again and again.
- The upgrade guide's steps for going back to an older TigerHarness deleted rules that a team had written into its journal's `OPERATING.md`. Now they set that file aside, and you copy your rules back.
- When a file sat in the place of a team's journal folder, the watch over the task list saw an empty list. Now it says what is wrong.

**Updating from 0.9.0?** `uv tool install --force 'tigerharness[all]>=0.10'` (one install per teams folder: `uv add 'tigerharness[all]>=0.10'` there), then `tigerharness init --refresh` in each team's folder. Commit what changed: `AGENTS.md` gets a new part, and `knowledge/team-lessons.md` is a new file, so `git add` it. Open new chats, and with workers `tigerharness worker restart`. [Step by step, with the way back](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md#from-09). **From an older one?** Follow [the upgrade guide](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md): most of what is new came with [0.9.0](https://github.com/DingyuZhou/TigerHarness/blob/v0.9.0/docs/release-notes.md), and its known limits still hold. Two of them: commands may still change between versions (the upgrade guide then says what to do); and on Claude, if you turned on extra usage, work past the plan's limit is billed.
