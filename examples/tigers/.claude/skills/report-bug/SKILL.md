---
name: report-bug
description: Report a bug in tigerharness itself (its CLI, hooks, drive timer, journal or bundled skills) to the people who make it, as a GitHub issue that a person submits. Use when tigerharness crashes or does something else than its docs say, or when the Operator asks to report a problem with it.
---

# report-bug

An issue on tigerharness's GitHub is public, so a person posts it. You
prepare it; never post one yourself, with any tool. A team that builds
tigerharness itself queues a journal task instead.

1. **Is it tigerharness's?** Not a mistake in how it was called, nor an edit
   of the team's own. If the team can work around it, do that first.
2. **Write the report** to a file of the task's (`artifacts/bug.md`, or a
   temporary file): the title in the first line, then what happened and what
   you expected, the command, and the end of its error in a fenced code
   block. Short: one bug, a screenful at most. No names of the team, its
   project, tasks or people, and nothing of what they work on.
3. **Run** `tigerharness report <file>`. It adds the versions, takes out
   keys, `.env` values, home folders, the user name and email addresses, and
   shows what everybody would read. Read it as a stranger would; change the
   file and run it again until nothing private is left. It sends nothing.
4. **Give it to the Operator**: the text it showed, and its link, whole, as
   a Markdown link. They open it, read the page and submit it. With nobody
   watching (a drive, a worker), leave the file in the task's `artifacts/`
   and say in your done note that a report waits to be posted, with the
   command that shows it.

**A security hole** (something an attacker, or a misled agent, could use)
never goes in an issue: give the Operator the private address the command
prints, and the text apart from it.
