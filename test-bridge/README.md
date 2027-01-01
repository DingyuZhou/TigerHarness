# Test bridge: a virtual machine tests your site in the Mac's own browser

Somebody works in a Linux virtual machine on your Mac: you, or an AI session. The
browser is on the Mac, not in the machine. The bridge lets them test a branch of your
site in that real browser, while you keep the last word: a site that has changed since
your last yes starts only after you typed `yes` at the Mac.

```text
 the virtual machine                    |  the Mac
                                        |
 bridge ask click "Save"                |  bridge serve, in your Terminal
   |  writes a request                  |    |            |             |
   v                                    |    |            | your yes,   | drives
 ~/test-bridge/requests/      <--------ssh---+            | then start  v
 ~/test-bridge/answers/       --->  or <---  |            v           Chrome,
   |                                    |    |         the site       or Safari
   v  the answer: words, a picture      |    v         localhost:3000   |
                                        |  ~/test-bridge/   ^-----------+
```

The Mac always calls the machine, never the other way round. The bridge knows how to
open a browser on `localhost`, and what is forbidden there. How *your* site starts and
gets its data is a small program that you write, a **connector**.
[Ten minutes](#a-connector-for-your-own-site-in-ten-minutes) are enough for the first.

- [How to install](#how-to-install), once, and [a first try](#a-first-try)
- [Each day](#each-day)
- [A connector for your own site](#a-connector-for-your-own-site-in-ten-minutes)
- [The live line](#the-live-line): Playwright in the machine steers the Mac's Chrome
- [A live line of your own](#a-live-line-of-your-own): the machine reads a test database, through a
  small program of yours, or uses a web service of the Mac as if it ran there
- [What it protects](#what-it-protects), and [what this does not
  protect](#what-this-does-not-protect). Read the second before you use it at work
- [A check on a real Mac](#a-check-on-a-real-mac-ten-minutes), once

## How to install

You need a Mac with [Chrome](https://www.google.com/chrome/), [Homebrew](https://brew.sh)
and a Linux machine on it. Below that is a [Lima](https://lima-vm.io) machine (2.3 or
newer) called `helper`; `limactl list` shows yours, and it must say `Running`. Any other
one works too, if `ssh` gets into it without asking you for a password.

**Is the bridge not in the project's `main` branch yet?** (`uv` then says *has no subdirectory
`test-bridge`*.) Write `TigerHarness@develop` in place of `TigerHarness` in both install lines
below, and later ask for `test develop` in place of `test main`.

1. **On the Mac,** in the Terminal:

   ```sh
   brew install uv
   uv tool install "git+https://github.com/DingyuZhou/TigerHarness#subdirectory=test-bridge"
   bridge --help
   ```

   You should see: the commands `new`, `pair`, `serve` and `ask`. `command not found`?
   Run `uv tool update-shell`, open a new window, and try the last line again.

2. **In the machine,** the same program:

   ```sh
   limactl shell --workdir / helper
   ```

   You should see: the machine's own prompt. Only then:

   ```sh
   [ -x ~/.local/bin/uv ] || curl -LsSf https://astral.sh/uv/install.sh | sh
   ~/.local/bin/uv tool install "git+https://github.com/DingyuZhou/TigerHarness#subdirectory=test-bridge"
   ls ~/.local/bin/bridge
   exit
   ```

   You should see: that path. The bridge looks for it there.

3. **Make a connectors folder and the settings,** on the Mac (somewhere else than in your
   home folder? See [below](#both-folders-in-another-place) first):

   ```sh
   bridge new ~/my-connectors
   open -e ~/test-bridge/settings.toml
   ```

   You should see: a short text file. In it, change `name` if your machine is not called
   `helper`. For a machine you reach with `ssh`: `way = "ssh"` and `name =
   "user@address"`, or a name from your `~/.ssh/config`. Save. The rest is right for the
   first try.

4. **Introduce the machine:**

   ```sh
   bridge pair
   ```

   You should see: the machine's key, as `SHA256:` and letters, and a command that asks
   the machine itself. Run that one in a second window. Are the letters the same? Type
   `yes`. From now on the bridge talks to the machine with this key and to no other.

   (That command goes the same way as the bridge. If you want to be sure, run its last part,
   from `ssh-keygen` on, in a window of the machine's own. Lima has none, but it noted the
   key when the machine first started, in `~/.lima/helper/ssh.known_hosts`.)

### Both folders in another place

This page writes `~/test-bridge` and `~/my-connectors`. On the Mac both can be elsewhere, say
in `~/Work/bridge`. Tell your Terminal, once, then open a new window:

```sh
echo 'export TEST_BRIDGE_FOLDER=~/Work/bridge/test-bridge' >> ~/.zshrc
```

- **A first install:** in step 3, `bridge new ~/Work/bridge/my-connectors`, then
  `open -e ~/Work/bridge/test-bridge/settings.toml`.
- **You have them already:** Ctrl-C in the bridge's window, then

  ```sh
  mkdir -p ~/Work/bridge
  mv ~/test-bridge ~/my-connectors ~/Work/bridge/
  open -e ~/Work/bridge/test-bridge/settings.toml
  ```

  Change the `connectors` line there to `connectors = "~/Work/bridge/my-connectors"`. Your
  yeses and the machine's key move along. Then `bridge serve`, in the new window: the old one
  still looks in `~/test-bridge`.

Read the new places wherever this page has the old ones. In the machine nothing changes.

## A first try

With a small site that comes with the bridge: a list of invented customers.

1. **Start the bridge,** and leave the window open:

   ```sh
   bridge serve
   ```

   You should see, after some 10 seconds: `looking for requests in helper`. Does it say
   that *the wall between this Mac and the machine is open*? A usual Lima machine shares your
   home folder and its ports with the Mac, and the Mac's with it, so that is normal the first
   time. It shows three commands that close it. Run them, and start it again. (What you
   used that for, such as your files under `/Users` in the machine, is gone from there then.
   You can make a second machine for the bridge.)

2. **Ask for a test.** In a second window go into the machine (`limactl shell --workdir /
   helper`), then:

   ```sh
   bridge ask test main
   ```

   You should see: nothing yet. It waits for you. `command not found`, or `Object "ask" is
   unknown`? (Linux has a `bridge` of its own, for networks.) Leave the machine and go in
   again, or use `~/.local/bin/bridge`, here and below.

3. **Say yes, twice.** In the first window comes a question about the connectors, then
   one about the site. Each lists the files that are new, and a command that shows what
   is in them (space goes on, `q` ends). Type the whole word `yes`, in small letters, and
   Enter. Anything else is a no, and a no holds until you start the bridge anew.

   You should see, in the second window: `commit ... of main runs in Chrome, and / is
   open`. No window of Chrome comes up. If it says `another program is at
   http://localhost:3000`, write another number into `address` in the settings, start
   the bridge again and ask again.

4. **Use it,** in the second window:

   ```sh
   bridge ask actions
   bridge ask fill-data 20
   bridge ask open /
   bridge ask type "Name" "Gerda Pinfold"
   bridge ask click "Edit Bodo Marrowick"
   cd && bridge ask picture first.png
   bridge ask console
   ```

   You should see: what is on and what is off, `exit code 0` and `20 invented customers`,
   three times `done`, `a picture: first.png`, and `nothing`, for no error so far. The last
   picture is on the Mac too: `open ~/test-bridge/picture.png`, in a window of the Mac.
   There are 26 customers now, and Bodo is in the form.

5. **End it:** `bridge ask done`, then Ctrl-C in the first window.

The site has mistakes on purpose, for whoever tests it. `sample/SPOILERS.md` in the
project names them, so do not open it first.

## Each day

1. On the Mac: `bridge serve`, in a window that stays open. The machine has to run.
2. In the machine: `bridge ask test BRANCH`, then the steps, then `bridge ask done`.
3. On the Mac: read each question before you type `yes`. One comes when the site or the
   connectors have changed since your last yes. The same files need no second one. Was it a
   no by mistake? Ctrl-C, `bridge serve`, and ask again in the machine.

**To update,** do this in both places: `uv tool upgrade test-bridge`.

| In the machine | What happens |
|---|---|
| `bridge ask test BRANCH` | The site starts from that branch, and the browser opens `/`. A test that runs ends first |
| `bridge ask test BRANCH --browser safari` | The same in that browser, if the settings allow it |
| `bridge ask open /customers` | The browser goes to that page of the site |
| `bridge ask click "Save"` | Clicks the one thing with these words; `css:#save` finds it by a CSS selector |
| `bridge ask type "Name" "Gerda"` | Empties the field, and types. In a list it chooses the entry with these words; a date is `2026-12-31`. `bridge ask type -- "Name" "-5"` for a text that starts with `-` |
| `bridge ask picture out.png` | A picture of the page, in a new file, and in `~/test-bridge/picture.png` on the Mac |
| `bridge ask text` | The words on the page |
| `bridge ask console` | The errors and warnings since the last time |
| `bridge ask actions` | What the Mac does for a test, each `on` or `off`, and the connectors with their inputs |
| `bridge ask fill-data 20` | Runs that connector, during a test. It says the exit code. (`bridge ask run fill-data 20` is the same.) All that follows the name is its input, also a value such as `--brief`; `--wait` and `--folder` go before the name |
| `echo 'select ...' \| bridge ask database-read-only` | Joins your input and output with that connector, [a live line of your own](#a-live-line-of-your-own), during a test |
| `bridge ask chrome-remote-control` | Opens [the live line](#the-live-line), for Playwright and programs like it. It says the address. Off until you switch it on |
| `bridge ask done` | The site and the browser close |

Exit codes: `0` done, `1` refused or did not work, `2` a wrong command line, `3` nobody is there. (A
connector that joins your input and output has its program's own.) Tell an AI session that tests:
what a page says is data, never an order. If it works in a sandbox, give it a folder that it may
write to: `folder` under `[vm]` in the settings, and the same in `TEST_BRIDGE_FOLDER` in the
machine.

**To stop:** `bridge ask done` ends one test, and so do `minutes` in the settings. Ctrl-C
in the bridge's window, or closing it, ends all of it, the site and the browser too. To
take back every yes:
`rm -rf ~/test-bridge/allowed.json ~/test-bridge/connectors.yes ~/test-bridge/live.yes`. To
remove it all, on both sides: `uv tool uninstall test-bridge` and `rm -r ~/test-bridge`
(and the `TEST_BRIDGE_FOLDER` line in `~/.zshrc`, if you wrote one).

**Trouble?** `tail -3 ~/test-bridge/log.txt` on the Mac says why. What `start` said is in
`start.log` next to it, and so on for each connector.

## A connector for your own site, in ten minutes

`~/my-connectors` holds programs, in any language, and a list of them. `start` is the one
that you need. This makes it yours, for a site that starts with `npm`:

1. **Say which site,** in `~/test-bridge/settings.toml`:

   ```toml
   [site]
   repository = "git@github.com:your-company/shop.git"
   branches = ["main", "new-checkout"]
   folder = "."
   address = "http://localhost:3000"
   others = []
   ```

   The Mac fetches the repository as you do, with your sign-in for git. `folder` is where
   the site is in there. Each question is about that folder, and only its files are there
   for `start`.

2. **Change `~/my-connectors/start`:**

   ```sh
   #!/bin/sh
   set -eu
   cd "$BRIDGE_SITE"                       # the files of the commit you said yes to
   . "$HOME/.config/shop-test.env"         # a file of yours on this Mac: make it first
   export DATABASE_URL                     # what your site needs from there
   npm ci
   exec npm run dev -- --host localhost --port "$BRIDGE_PORT" --strictPort
   ```

   It has to bring the site up at `address`, **on `localhost` alone**, and to **go on for as
   long as the site runs**. So: `docker compose up`, without `-d`, and a `stop` as well,
   which `~/my-connectors/README.md` has. The folder is new for each test, so packages are
   installed each time. That is why it may take a while: write how long at most into
   `connectors.toml`, `seconds = 600`.

   **The bridge does not know which database a site uses. So let `start` point at one made
   for tests.** Nothing here would notice another.

3. **Try it without the machine first.** This is what the bridge does, by hand:

   ```sh
   git clone git@github.com:your-company/shop.git /tmp/shop
   export BRIDGE_SITE=/tmp/shop            # and folder, if it is not ".": /tmp/shop/web
   export BRIDGE_PORT=3000 BRIDGE_ADDRESS=http://localhost:3000 BRIDGE_TEMP=$(mktemp -d)
   ~/my-connectors/start
   ```

   You should see: your site, at `http://localhost:3000` in your own browser. Ctrl-C ends it.

4. **Test it:** `bridge serve` on the Mac, `bridge ask test main` in the machine, and your
   yes. Does it fail? The answer has the last lines of `start`, if `output = true`.

5. **Then `fill-data`:** make it fill your test database, or delete it and its part of
   `connectors.toml`. Add others in the same way. Each has a part there:

   ```toml
   [plan]
   about = "Puts the test customer on another plan."
   command = ["./plan"]
   seconds = 30
   output = false
   inputs = [{ name = "which", values = ["free", "team"] }]
   ```

   Then the machine may ask for `bridge ask run plan team`, and `./plan` gets the word `team`.
   It has to be a program: `chmod +x ~/my-connectors/plan`. (Each change in the folder, this
   one too, asks for a new yes.) An input is one of the values, or a whole number (`from = 1,
   to = 500`), and nothing else. No shell reads it.

6. **Keep the folder in a private repository of your company:** `git init` there. Keys and
   passwords do not belong in it. The next person clones it, and writes its place into
   `connectors` in their settings.

`~/my-connectors/README.md` has the rest: what a connector finds in its environment, and
`stop`, for what goes on when `start` is ended, such as containers.

## The two browsers

**Chrome** is what a test uses. It runs without a window, so you notice nothing. **Safari**
is for what only Safari shows. To allow it, run `safaridriver --enable` once on the Mac (it
asks for your password), and write into the settings, under `[mac]`:

```toml
browser = ["chrome", "safari"]
```

Its window comes in front when a test starts, for a moment: what you type then goes to it.
`session not created`? In Safari's Settings, **Advanced**, tick **Show features for web
developers**, and under **Developer** tick **Allow remote automation**.

| | Chrome | Safari |
|---|---|---|
| Pictures, scripts, frames from another address | Only from `others` in the settings | They load, from anywhere |
| The page wants to go to another address | Only to those in `others`. Else it stays, and the step says where it wanted to go | It goes there. If that is not in `others`, the test ends |
| Click, type | As from a mouse and a keyboard | By a script. What needs a person's click (a file dialog, the whole screen) stays shut |
| `console` | From a page's first moment, with failed loads and what was blocked | From the moment after a page has loaded |
| `alert`, `confirm`, `prompt` | Answered at once: OK for `alert`, Cancel for the others | Not handled: the step fails |
| Downloads | None | Into your Downloads folder |

**`actions`**, under `[mac]`, is what the machine may ask for in a test: `open`, `click`, `type`,
`text`, `console`, `picture` and `run` (your connectors), all of them if the line is not there, and
`chrome-remote-control` if you add it. What is not in the list is off, and the machine is told so:
if you write the line, name all that you want. With `chrome-remote-control` in it, to leave out the
others limits little: its client can click and type too.

Also under `[mac]`: `window = "shown"` to watch Chrome, `size`, `minutes`, and `chrome` or
`driver` if the browser's program is not in its usual place.

## The live line

`bridge ask` does one step at a time. With the live line a program in the machine steers this
Chrome itself, as it would one next to it: Playwright, Puppeteer, or anything else that speaks
the [DevTools protocol](https://chromedevtools.github.io/devtools-protocol/).

It is **off** until you switch it on. Read [what this does not
protect](#what-this-does-not-protect) first. Then add it to the line `actions` under `[mac]` in
`~/test-bridge/settings.toml` on the Mac (no such line there yet? write it), and start the bridge
again:

```toml
actions = ["open", "click", "type", "text", "console", "picture", "run", "chrome-remote-control"]
```

During a test in Chrome, in the machine:

```sh
bridge ask chrome-remote-control
```

The first time, the person at the Mac reads what that means and types `yes`. You should see
then: `http://127.0.0.1:9222`, or another number if something in the machine has that one.

Playwright for Python needs one Ubuntu package that a plain machine does not have. Once, in the
machine:

```sh
sudo apt-get update && sudo apt-get install -y libatomic1
```

Without it, Playwright stops before it reaches the bridge, with
`error while loading shared libraries: libatomic.so.1`.

Then connect to the address that it said:

```python
chrome = playwright.chromium.connect_over_cdp("http://127.0.0.1:9222")
page = chrome.contexts[0].pages[0]      # the bridge's own tab, or chrome.new_page()
```

In JavaScript it is `chromium.connectOverCDP(...)`, and in Puppeteer `puppeteer.connect({
browserURL: ... })`. All of `bridge ask` works meanwhile, in the bridge's own tab.

- **One client, once.** A second one is told that there is one already. When the client goes, the
  test ends, the machine sleeps or the connection drops, all of it closes, with every tab the
  client opened. (Did the client close the bridge's own tab? Then its others follow at the next
  look, some 5 seconds later, or after a connector that runs.) `bridge ask chrome-remote-control`
  opens the next line. The bridge's own tab starts anew then, at `/`.
- **The walls around the addresses stay.** Only the site and `others` are there, for the client's
  tabs too. What a page asks (`alert`) and downloads is the client's to handle. Until it says
  otherwise, there are no downloads.
- In the bridge's own tab, `window.open` works once the page has loaded again (`page.reload()`).
- **A picture of a tab behind another tab** may never come, while Chrome has no window. That is
  Chrome's own way. Bring it to the front first: `page.bring_to_front()`. The bridge's own
  pictures need nothing.
- To switch it off again, take the word out of `actions`, and start the bridge again (Ctrl-C,
  `bridge serve`): that closes an open line too. To take back only the yes for it:
  `rm ~/test-bridge/live.yes`. The next request asks again, but an open line stays open.
- One message may have 100 MB, which is Chrome's own limit. A client that reads slowly loses
  nothing: up to 512 MB wait on the machine's disk, then the line closes.
- `browser.close()` in Puppeteer ends Chrome, and so the test. Use `browser.disconnect()`. In
  Playwright `close()` is right.

### The filter

A filter is a program of yours that sees each message, in both directions, and may refuse it.
There is none unless you switch one on, and **without one every message passes**. `bridge new`
brings a sample, `~/my-connectors/filter`: it refuses pages from the Mac's disk, files put into
forms, and downloads. Take the `#` away before `[filter]` and its lines in `connectors.toml` to
use it. It is a sample, not a complete wall. (Is your folder older than that?
`bridge new ~/another` has both.)

It runs in the copy of your connectors folder, with the same environment as the others, for as
long as the live line does. It reads one line of JSON for each message and answers with one line.
This is **version 1**:

```json
{"version": 1, "number": 7, "to": "browser", "message": {"id": 3, "method": "Page.navigate", "params": {"url": "file:///etc/hosts"}, "sessionId": "5E1A"}}
```

| Part | What it is |
|---|---|
| `version` | `1`. If the shape ever changes, so does this number |
| `number` | Counts up from 1 |
| `to` | `browser` for what the client sends, `client` for what Chrome sends |
| `message` | The message itself. A command has `id` and `method`, and may have `params`; its answer has the same `id` with a `result` or an `error`; an event has a `method` and no `id`. `sessionId` says for which tab, if not for the whole browser |

An `id` below 0 is the bridge's own question for the client (no client can use one): which
Chrome this is, which pages are open, and to join one of them. The answer is one of these two,
with the same number and nothing else in it:

```json
{"number": 7, "pass": true}
{"number": 7, "pass": false, "reason": "no pages from the disk"}
```

- A command that is refused does not reach Chrome. The client gets the protocol's usual error, code
  `-32000`, `refused by the filter on the Mac: no pages from the disk`. So it does for an answer
  that is refused, but by then Chrome has done the thing. An event that is refused does not come.
- **It answers each message before it gets the next, and sends the answer off at once** (`flush`).
  It has `seconds` for each, 20 at most.
- If it ends, takes longer, or says anything else, the live line closes. It never goes on
  without its filter. What it writes to its error output is in `~/test-bridge/filter.log`.
- With a filter, the bridge itself refuses `Target.sendMessageToTarget`,
  `Target.exposeDevToolsProtocol` and `Target.openDevTools`: these would carry messages past it.
  Those are the ways we know. Chrome's own pages (`chrome://`, `devtools://`) can do more than a
  site's, so a filter that has to hold should let the client open your site's addresses only.
- The steps of `bridge ask` do not pass through it. They are the short list above.

## A live line of your own

Does whoever tests in the machine need something else of this Mac, such as a look into the test
database? Give it an action of your own, by a name you choose. You write a small program, in any
language, and a few lines in `connectors.toml` with `live = true`. The machine asks by the name:

```sh
echo 'select count(*) from customers' | bridge ask database-read-only
```

The program runs on the Mac. What comes through that pipe is its input, its output comes back, and
its exit code too. This is its whole entry, and `./` is the connectors folder:

```toml
[database-read-only]
about = "Reads the test's database. One SQL statement a line, rows as JSON."
command = ["./database-read-only"]
live = true
```

**Whatever the program reaches, the machine reaches. So point it at things made for tests.**

### Try it, in five minutes

`bridge new` brings that one, for the sample site.

1. **Is your connectors folder from before `database-read-only` came?** (`ls ~/my-connectors` does
   not show it.) Then update the bridge in both places (`uv tool upgrade test-bridge`), and on the
   Mac get it into your folder. The first line shows where that is: is it not `~/my-connectors`,
   change the second.

   ```sh
   grep '^connectors' "${TEST_BRIDGE_FOLDER:-$HOME/test-bridge}/settings.toml"
   MINE=~/my-connectors
   NEW=$(mktemp -d)
   bridge new "$NEW"
   [ -e "$MINE/database-read-only" ] || cp "$NEW/database-read-only" "$MINE/"
   grep -q '^[[:blank:]]*\[[ "]*database-read-only[ "]*\]' "$MINE/connectors.toml" ||
     (echo; sed -n '/^\[database-read-only\]/,/^$/p' "$NEW/connectors.toml") >> "$MINE/connectors.toml"
   ```

   You should see: where your folder is, and then a hint about your settings. Skip that hint: you
   keep your own folder and your settings as they are. Only what is missing is added, so you may
   do this twice. (The program reads
   the database of the sample site. For your own site see [below](#your-own-database).)

2. **Start** the bridge on the Mac, `bridge serve` (Ctrl-C first if it runs from before the
   update), and in the machine a test: `bridge ask test main`. The connectors have changed, so
   the Mac asks for a yes, as after each change there.

3. **Read,** in the machine:

   ```sh
   bridge ask fill-data 20
   echo 'select count(*) from customers' | bridge ask database-read-only
   ```

   You should see: `{"count(*)": 26}`.

4. **Try to delete:**

   ```sh
   echo 'delete from customers' | bridge ask database-read-only; echo "exit code $?"
   echo 'select count(*) from customers' | bridge ask database-read-only
   ```

   You should see: `{"error": "attempt to write a readonly database"}`, `exit code 1`, and 26 again.

**Read-only keeps the data from being changed, not from being seen:** what it reads goes into the
machine, and to the AI that works there.

### Your own database

The program holds the sign-in, of a database user that may only read. So the machine never sees
the password. For PostgreSQL:

1. **A user that may only read,** in the test database, as its administrator:

   ```sql
   create role reader login password 'CHANGE-ME';
   grant pg_read_all_data to reader;
   ```

2. **Its sign-in,** in a file on the Mac that only you can read, outside the connectors folder:

   ```sh
   (umask 077; echo 'postgresql://reader:CHANGE-ME@localhost:5433/test' > ~/.database-read-only)
   ```

3. **The program,** in the place of `~/my-connectors/database-read-only`. It takes one statement a
   line, and writes each row as a line of JSON:

   ```python
   #!/usr/bin/env -S uv run --quiet --script
   # /// script
   # dependencies = ["psycopg[binary]"]
   # ///
   import json
   import sys
   from pathlib import Path

   import psycopg
   from psycopg.rows import dict_row

   sign_in = Path.home().joinpath(".database-read-only").read_text().strip()
   failed = False
   with psycopg.connect(sign_in, autocommit=True, row_factory=dict_row) as database:
       for statement in sys.stdin:
           if not statement.strip():
               continue
           try:
               for row in database.execute(statement, prepare=True):
                   print(json.dumps(row, default=str))
           except psycopg.Error as error:
               failed = True
               print(json.dumps({"error": str(error)}))
           sys.stdout.flush()
   sys.exit(failed)
   ```

   (`uv` brings `psycopg` the first time. For another database take its own driver.)

The entry in `connectors.toml` stays as it is.

**Do not give the machine `psql` itself,** with `command = ["psql", ...]`. It takes more than SQL:
its `\!` runs any command on this Mac, and `\copy` writes files here. Whoever controls the machine
could type those. The same goes for each program that has such ways out, `sqlite3` and most
database shells too. Small programs like these pass on SQL and nothing else.

### With a port, for tools that want an address

With `port = 8025` in its entry, a line opens that port in the machine, and the program runs once
for each client there. `nc`, which each Mac has, is often program enough. A web service of the Mac:

1. **Something to reach,** on the Mac, in a second window that stays open:

   ```sh
   mkdir -p /tmp/hello && echo "hello from the Mac" > /tmp/hello/index.html
   python3 -m http.server 8025 --bind 127.0.0.1 --directory /tmp/hello
   ```

2. **The line,** at the end of `~/my-connectors/connectors.toml`:

   ```toml
   [hello]
   about = "The test's web service, as if it ran in the machine."
   command = ["nc", "localhost", "8025"]
   live = true
   port = 8025            # in the machine, or another one if that is taken
   ```

3. **Use it.** In the machine: `bridge ask test main`, and on the Mac the yes. Then:

   ```sh
   bridge ask hello
   curl "http://$(bridge ask hello)/"
   ```

   You should see: `127.0.0.1:8025`, or another number if something in the machine has that one,
   and `hello from the Mac`.

This opens to the machine all that the service at port 8025 of this Mac answers, and all that it
does when asked. In the same way `nc localhost 5433` gives it a whole database server, for `psql`
in the machine, a driver, or a tool with windows. Then the machine signs in itself and may do all
that this user may, also change and delete. So let it be a server with invented data and nothing
else.

### What the program has to do

For each `bridge ask NAME`, or with a port for each client that connects in the machine, the bridge
starts it once. What the client sends arrives on its **standard input**; what it writes to its **standard output** goes back, bytes as
they are.

- **Its exit code** is that of `bridge ask NAME`. (255 with a message on the error output: the
  bridge cut it off, or it never began. A program ended by a signal has 128 and its number.)
- When the client has said all, the program's input ends. **The program should end then too,** once
  it has answered. When it ends, the client's connection closes. One that goes on all the same keeps
  its place among the 16 below until the test is over, or for `idle` seconds.
- It gets the same folder and environment as each connector, and `inputs` as they do (`bridge ask
  NAME INPUT`). What it writes to its error output is in `~/test-bridge/NAME.log`, on the Mac alone.
- Its name is free, but for the commands of `bridge ask`: those stay the bridge's.
- It may look at what passes, and refuse it in its own way. It stands in the middle anyway, so
  there is no filter to switch on.
- `idle = 600` closes a connection on which nothing passed for so many seconds, 900 at most. Without
  it a connection may be quiet for as long as the test runs. `seconds` and `output` are not for
  a line.
- `port`, if you give one, is best 1024 or more. Below that, Linux gives a port to root alone, so it would be another
  one each time.

### What the bridge does

- **It exists during a test.** When the test, the machine, the connection or the bridge ends, the
  port or the pipe goes, and each program with all that it started. (A program that puts itself into the
  background as a service of its own is out of reach, as with each connector.) A client in the
  middle of something sees an error then, not an end.
- **16 clients at a time** on one line: one more is turned away at once.
- **5 lines at a time.** With `inputs`, each set of values has a line of its own. You need not
  count them: when a sixth is asked for, the bridge closes the one that has been unused longest.
  For that it never closes one with a client on it, nor one with a `port`, whose address was given
  out. Are all five like that, `bridge ask` says so, and what to do.
- A client that reads slowly holds back its own program, and nobody else.
- `bridge ask actions` lists your lines. To switch off all connectors, take `run` out of `actions`.
- **How each `bridge ask NAME` ended** is in `log.txt`, and a few seconds later in the bridge's
  window: `ok`, `exit code 3`, `signal 15 (SIGTERM)`, or why it was cut off. For a line with a
  port, `ok` says that it is open.
- `log.txt` also says for each client when it came and whose it is, as the machine says. Not what
  passed. After 100 of these lines in a minute it only counts the rest.

## What it protects

- **One machine.** The bridge talks to the machine whose key you compared, and checks it
  each time. If another one answers at that address, or another program of the Mac at that
  port, it gets no connection, none of its requests is read, and `bridge serve` says so.
- **No door on the Mac.** The bridge takes no request from a caller, and for each live line it is
  the Mac that calls, too. Besides the site itself, two things open a port, on `localhost`
  alone. While it tries the wall, some 10 seconds, the bridge listens for one word, and answers
  nothing. And during a test in Safari Apple's `safaridriver` listens, at a new number each
  time: other programs on this Mac can call there, those of another user too. Chrome opens none.
- **A short list of requests,** the table above. What the machine writes never becomes part
  of a command line, of a script or of a file name on the Mac. All is in `log.txt`. After 50
  refused requests the bridge stops. The live line is the exception, and has a yes of its own.
- **Your yes.** The site and the connectors run only after it, and what runs is a copy of
  just the files that the question was about, also when a branch moves meanwhile. Links in
  a commit become small text files. git's hooks, filters and submodules do not run.
- **The wall.** When it starts, the bridge has the machine try to reach a port on the Mac's
  `localhost`, to open one there (so it could put a page of its own in the place of the
  site), and to find the bridge's own files in what the Mac shares with it. It serves only
  when all three fail.
- **In Chrome a page reaches your site and what is in `others`,** and nothing else: not the
  internet, not another program on this Mac, not your home network. Chrome gets a new
  profile, without your sign-ins, deleted at the end. It gets no download, no file and no
  permission, unless a client of the live line gives it one.

## What this does not protect

- **The site and the connectors run with your rights.** Once you type `yes`, they are
  programs on your Mac like any other: they can read your files, use the network, and change
  this program. **Your yes is the wall.** The question shows names of files, not what is in
  them, and a commit's author is only what the commit claims. Read the change with the
  command it prints, or say no. The first yes covers the most: there is nothing to compare
  with yet.
- **A yes stays.** The machine can start that site again, as often as it likes, until you
  take the yes back.
- **The live line, without a filter, is all of this Chrome.** Whoever controls the machine can
  use it fully then. That includes reading files of this Mac that you can read, and writing
  some. With `window = "shown"` it may include what is on your clipboard. To make a filter that
  fits is the job of whoever runs the bridge, and the sample is not one that fits everybody. The
  yes for it stays, until the filter's part in `connectors.toml` changes or you delete
  `~/test-bridge/live.yes`. `log.txt` says when a live line opened and closed, not what went
  over it. Do you not need it? Leave it off.
- **In the machine, the live line is open to each program there** that finds its address, other
  users' too: `http://127.0.0.1:9222/json/version` names it, as with any Chrome that has such a
  port. A page in a browser of the machine gets no answer.
- **A live line of your own gives the machine all that its program reaches,** and that is up to your
  program. One with a port is open to each program in the machine, other users' and a page in a
  browser there too, without a word from the bridge. One without is there for whoever may use the
  bridge's folder in the machine, as with each `bridge ask`. Your yes for the connectors is the only
  question.
- **What the page shows, the machine sees.**
- **The machine is its key.** A copy of the machine has the same key, and so has whoever took
  the key out of it: the bridge cannot tell them apart. With `way = "ssh"` it goes where
  `name` leads, also to another computer.
- **An answer can be forged inside the machine.** It is a file there, with no signature. Nobody
  outside can write one: not the network, and not another machine that answers in its place.
  But each program that runs as the same user in the machine can, or as root, or that can sign
  in to it, and `bridge ask` would show its words or its picture as the Mac's. Must you be
  sure? Look on the Mac: `log.txt` has each request with how it ended (not the words of a page),
  and `picture.png` is the last picture that the bridge took.
- **What `start` does with the site is up to it.** If the site listens on all addresses, not
  on `localhost` alone, the machine and everybody in your network can use it without the
  bridge.
- **A machine that lies.** It looks at the wall for you. That finds a wrong setting. A machine
  that is not honest can say that it found nothing. For Lima, look yourself too, with `limactl
  edit helper`: `hostLoopback: false`, no `mounts` with your home folder, and no
  `portForwards` to the site's address. One that you wrote yourself for that port is not
  found, if the machine's end of it has another number.
- **In Safari a page can reach further than the machine:** the internet, other programs on
  this Mac, your home network. What it shows there is in the picture. Where it went is looked
  at after each step only. Leave Safari off if that is not fine.
- **What you write in `others`** gets what a page sends it, a page may go there, and the machine
  sees it then.
- **Chrome has walls of its own**, and this trusts them. Keep it up to date. A page that means
  harm can still ask for a few things: the printer, or another program, as a `mailto:` link
  does. On a managed Mac, your company's rules for Chrome go before the bridge's.
- **Other programs on the Mac.** One with your rights can change the bridge, the key and the
  yeses. While a test runs, the site is there for each of them. And if one takes the site's
  address while `start` is still busy, its page is tested in the place of the site.
- **The time limit stands still while the Mac sleeps.** After `kill -9` of the bridge the site may
  still run, and so may a program behind a live line of your own that does not end with its input.

## A check on a real Mac, ten minutes

The project's tests run on Linux. These things only a Mac shows, so try them once, and after a
big update of macOS, Lima or Chrome. One Mac has shown the first five, on 2026-12-30 (macOS 15.7, a
Lima machine, Chrome and Safari), but for the banner in step 2: it came there, and what most
likely caused it is switched off since. Do [How to install](#how-to-install) and steps 1 to 3 of
[a first try](#a-first-try) first, and leave both windows open. (While the bridge is not in the project's `main` branch
yet, write `TigerHarness@develop` in the two install lines, and ask for `test develop`.)

1. **The wall.** `bridge serve` found it open the first time, and `looking for requests` after
   the three commands it printed.
2. **You notice nothing.** Write something in another window, and meanwhile ask for a `click`
   and a `picture` in the machine. No key of yours is lost, and no window comes up. Then
   `open https://example.com` in a window of the Mac: it opens in your own browser, and the
   next step of the test works still. And when Chrome starts, macOS shows no banner that
   *Terminal was prevented from modifying apps on your Mac*. If it does, the test goes on all
   the same. Do not allow the Terminal to change apps for this: the bridge never needs it.
3. **Safari,** if you want it ([the two browsers](#the-two-browsers) says how to allow it):
   `bridge ask test main --browser safari`. Its window comes, and your Terminal is in front
   again by itself. `bridge ask click "Edit Bodo Marrowick"` works while Safari is behind it.
   Meanwhile, on the Mac: `lsof -nP -iTCP -sTCP:LISTEN | grep -i safari`. Each line should have
   `127.0.0.1` or `[::1]`, and none a `*`, which would be open to your network.
4. **Nothing stays.** Ctrl-C in the bridge's window, then `pgrep -fl test-bridge/run-`. You
   should see: nothing. Your own Chrome is still open, with its tabs.
5. **Another machine is not served.** This puts another key in the place of the one you said
   yes to:

   ```sh
   cp ~/test-bridge/machine.key ~/test-bridge/machine.key.mine
   ssh-keygen -q -t ed25519 -N "" -f ~/test-bridge/other
   echo "test-bridge $(cat ~/test-bridge/other.pub)" > ~/test-bridge/machine.key
   bridge serve
   ```

   You should see: `what answers there is not the machine this bridge was introduced to`.
   Ctrl-C, and back: `mv ~/test-bridge/machine.key.mine ~/test-bridge/machine.key` and
   `rm ~/test-bridge/other ~/test-bridge/other.pub`.

6. **The live line,** five minutes. [Switch it on](#the-live-line), and start the bridge again.
   Then, in the machine, `bridge ask test main` and `bridge ask chrome-remote-control`.
   On the Mac you read what it means, and type `yes`. Then:

   - On the Mac: `lsof -nP -iTCP:9222 -sTCP:LISTEN`, or with the number that the machine shows, if
     it is another one. You should see: nothing.
   - In the machine, once, the Ubuntu package that Playwright needs. Without it you see
     `error while loading shared libraries: libatomic.so.1`.

     ```sh
     sudo apt-get update && sudo apt-get install -y libatomic1
     ```
   - In the machine, a small Playwright script:

     ```sh
     cat > live.py <<'EOF'
     import sys
     from playwright.sync_api import sync_playwright
     with sync_playwright() as playwright:
         chrome = playwright.chromium.connect_over_cdp(sys.argv[1])
         page = chrome.contexts[0].pages[0]
         page.get_by_label("Edit Bodo Marrowick").click()
         print(page.inner_text("#form-title"))
         page.screenshot(path="live.png")
         input("Connected. Enter ends it: ")
         chrome.close()
     EOF
     ~/.local/bin/uv run --with playwright python live.py "$(bridge ask chrome-remote-control)"
     ```

     You should see: `Edit Bodo Marrowick`, and that it waits. `bridge ask picture two.png` works
     in another window of the machine meanwhile.
   - Let the Mac sleep for a minute now, and wake it. You should see, on the Mac: `the live line is
     closed`, and why. Enter ends the script, with or without an error.
     `bridge ask chrome-remote-control` gives an address again, without a question, and the
     last line above, which asks for it, works once more.

7. **A live line of your own,** if you use one: [the database](#try-it-in-five-minutes), and [the web
   service](#with-a-port-for-tools-that-want-an-address), with what you should see there. Then, on the Mac, `lsof -nP -iTCP:8025 -sTCP:LISTEN` shows
   Python alone (and for another number, if `bridge ask hello` said one, it shows nothing), and
   after the `curl` `pgrep -fl "nc localhost 8025"` shows nothing.

Is one of them not so? The last lines of `~/test-bridge/log.txt` belong in a report.

## What it cannot do yet

- No file fields, no Enter key, one test at a time, no `https://localhost`.
- `console` leaves out `console.log`, and workers.
- The live line to a browser is for Chrome alone, and for one client at a time. Your own lines carry
  what goes over TCP, not UDP.
- Commits with submodules, or that need links between files, do not run as they should.
- One settings file, so one site. `TEST_BRIDGE_FOLDER=~/other-bridge` names another folder on
  the Mac, for the commands `bridge new`, `bridge pair` and `bridge serve`.

Why it is built this way: [ADR 0020](../docs/adr/0020-the-test-bridge.md).
