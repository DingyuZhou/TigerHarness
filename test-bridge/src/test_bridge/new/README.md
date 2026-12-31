# Connectors for the test bridge

The [test bridge](https://github.com/DingyuZhou/TigerHarness/tree/main/test-bridge)
lets a virtual machine test a website in this Mac's browser. These are the
programs it may run for that. Keep this folder in a private repository.

| File | What it is |
|---|---|
| `connectors.toml` | Names each connector, its command, its time limit and its inputs |
| `start` | Brings the site up. The one that has to be here |
| `fill-data` | Puts invented customers into the test's database |
| `database-read-only` | Reads the test's database for the machine: SQL in, rows as JSON out. It cannot change it |
| `filter` | A sample, switched off: it sees each message of the live line and may refuse it |

As they are, they run the bridge's sample site. For a site of your own, change
`start`, then `fill-data` and `database-read-only`, or delete those here and in `connectors.toml`.

**What a connector finds in its environment:**

| Name | What it is |
|---|---|
| `BRIDGE_SITE` | The folder with the site's files, from the commit that got the yes. New for each test |
| `BRIDGE_ADDRESS`, `BRIDGE_PORT` | Where the site has to be, such as `http://localhost:3000`, and `3000` |
| `BRIDGE_TEMP` | An empty folder for this test. It is gone when the test is over |

And `HOME`, `PATH`, `LANG`, `SHELL`, `TMPDIR` and your name, as in the Terminal
where the bridge runs. Nothing else of yours: what a connector needs besides, such as
a key, it reads from a file in your home folder.

**What `start` has to do:**

- Bring the site up at `BRIDGE_ADDRESS`, on `localhost` alone, from the files in
  `BRIDGE_SITE`. It may install packages there.
- **Go on for as long as the site runs.** `exec npm run dev`, or `docker compose
  up` without `-d`. When it ends, the test is over.
- Fail when the port is taken, not take the next one (`--strictPort`, says Vite).

At the end the bridge ends `start` and all it started. They have 5 seconds to tidy up.
What does not belong to `start` goes on, such as containers. That is for `stop`, a second
program here. With Docker:

```sh
#!/bin/sh
cd "$BRIDGE_SITE"       # this folder has no compose file, the site's has
exec docker compose down
```

Make it a program (`chmod +x stop`), and take the `#` away before `[stop]` and its lines in
`connectors.toml`.

**`filter` is for the live line** (`bridge ask chrome-remote-control`), with which a program in the
machine steers this Mac's Chrome itself. Without a filter each message passes, so whoever
controls the machine can use this Chrome fully, which includes reading files of this Mac that
you can read, and writing some. The one here is a sample, not a complete wall. What it reads
and what it has to answer is in the
[bridge's README](https://github.com/DingyuZhou/TigerHarness/tree/main/test-bridge#the-filter).
Take the `#` away before `[filter]` and its lines in `connectors.toml` to switch it on. The
machine cannot ask for it with `bridge ask run`.

**An entry with `live = true` is a live line of your own,** such as `database-read-only`: in the
machine, `echo 'select count(*) from customers' | bridge ask database-read-only` runs the program
here, with that as its standard input, and gets its output and its exit code. Whatever the program
reaches, the machine reaches, so do not put `psql` there: its `\!` runs any command on this Mac.
With a `port` the line opens that one in the machine instead, for tools that want an address. The
bridge's README has
[a program for your own database](https://github.com/DingyuZhou/TigerHarness/tree/main/test-bridge#your-own-database).

**All of them:**

- run in a copy of this folder, as it was at your last yes. So use `./name` for a file
  here, and an absolute path for one that is elsewhere;
- may not be links;
- end with exit code 0 if they worked. The machine gets that number, and the last 20 lines
  they said only with `output = true`. The Mac has it all, in `start.log` in the bridge's
  folder (`~/test-bridge`, if you did not move it) and so on.
