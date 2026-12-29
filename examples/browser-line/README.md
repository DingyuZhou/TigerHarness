# Browser line: test a site in the Mac's own Safari

You work in a Linux virtual machine on a Mac. Safari is on the Mac, not in the
machine. This example lets somebody in the machine, a person or an AI session, test
a branch of a site in that real Safari, while you keep the last word: a commit that
has not run before starts only after you typed `yes` at the Mac.

It is a first, small version, and no part of the `tigerharness` package. Python's
standard library is all it needs.

```text
 the virtual machine                    |  the Mac
                                        |
 box/ask.py click "Save"                |  mac/browser_line.py, in your Terminal
   |  writes a request                  |    |            |             |
   v                                    |    |            | starts      | drives
 ~/browser-line/requests/    <--- limactl shell, or ssh   v             v
 ~/browser-line/answers/     --->  or <---   |        the site       Safari
   |                                    |    |        localhost:3000    |
   v  the answer: words, a picture      |    v            ^-------------+
                                        |  log.txt, your yes, settings.toml
```

The Mac always calls the machine, never the other way round. Nothing on the Mac
listens for the machine.

| Folder | What it is |
|---|---|
| `mac/` | The program for the Mac's Terminal, and its settings |
| `box/` | `ask.py`, the command for the machine. (`hand.py` is the Mac's helper there) |
| `site/` | A tiny site to try it on: invented customers in SQLite |

**Do you test the site?** Then do not open `site/SPOILERS.md`: it says what is wrong
with it.

## A first try, in ten minutes

You need a Mac with [Homebrew](https://brew.sh) (git comes with it) and a
[Lima](https://lima-vm.io) machine, such as one from
[Add a computer](../../docs/add-a-computer.md). Below, the machine is called `helper`
and its user `tiger`, as that page makes it. `limactl list` shows the name, and must
say `Running` (else: `limactl start helper`). `limactl shell --workdir / helper whoami`
shows the user. Has yours other names? Change them in the lines below too.

Did you do a step before? Then `already exists` or `is there already` is fine: go on.

1. **Let Safari be driven.** Once for each Mac, in its Terminal:

   ```sh
   safaridriver --enable
   ```

   You should see: a question for your Mac's password (nothing shows while you type),
   then nothing. If step 7 says `session not created`, open Safari's Settings,
   **Advanced**, tick **Show features for web developers**, under **Developer** tick
   **Allow remote automation**, and ask again as in step 6.

2. **Get this example on the Mac.** This copy is what you trust, so the machine must
   not be able to write to it:

   ```sh
   git clone --branch develop https://github.com/DingyuZhou/TigerHarness.git ~/browser-line-program
   cd ~/browser-line-program/examples/browser-line
   python3 --version
   ```

   You should see: `Python 3.11` or a higher number. The Mac's own is `3.9`: then run
   `brew install python`, open a new Terminal window, and do the last two lines again.
   (Still `3.9`? `brew info python` shows at its end what to do.)

3. **Make the site's database.** Its customers are invented:

   ```sh
   python3 site/fill.py ~/browser-line/customers.db
   ```

   You should see: `6 invented customers`.

4. **Give the machine its half,** a copy of its own:

   ```sh
   limactl shell --workdir /home/tiger helper git clone --branch develop https://github.com/DingyuZhou/TigerHarness.git browser-line-box
   limactl shell --workdir / helper ls /home/tiger/browser-line-box/examples/browser-line/box
   ```

   You should see: `ask.py` and `hand.py`.

   Then **write the settings.** Copy the example and open the copy:

   ```sh
   cp mac/settings.example.toml mac/settings.toml
   open -e mac/settings.toml
   ```

   You should see: a small text file. With a machine called `helper` and its user
   `tiger` it is right as it is. Else change what is marked `CHANGE`, and save.

5. **Start the program**, and leave the window open:

   ```sh
   python3 mac/browser_line.py
   ```

   You should see: `looking for requests in helper`, and no more lines in the next half
   minute. `no connection to the machine`? In another window,
   `tail -3 ~/browser-line/log.txt` says why. If the machine is off,
   `limactl start helper`: the program tries again by itself.

6. **Ask for a test.** Open a second Terminal window, and go into the machine:

   ```sh
   limactl shell --workdir /home/tiger/browser-line-box/examples/browser-line/box helper
   ```

   You should see: the machine's own prompt. Only then:

   ```sh
   python3 ask.py test develop
   ```

   You should see: nothing yet. It waits for you. `Nobody is there`? Then look at the
   first window: the program of step 5 has to run there, without `no connection`.

7. **Say yes.** Back in the first window comes a question, the first time after up to
   a few minutes: which commit, who wrote it, which files. It is longer than the
   window, so scroll up. The first time it counts all files of the project, about 800;
   the site is the few on top. The command under `To read what is in them` shows
   what they say (space goes on, `q` ends). Then type the whole word `yes`, in small
   letters, and Enter.

   You should see: a Safari window with a list of customers, and in the second window
   `commit ... of develop runs, and / is open`. Do not click in that Safari window
   yourself.

   - Anything else than `yes` is a no, and it stays one. Typed it wrong? Ctrl-C in the
     first window, start step 5's command again, and ask again.
   - Nobody answers for 5 minutes? Then the question is over. Ask again in the second
     window, and press Enter in the first.
   - `another program is at http://localhost:3000`? A machine set up for a team shows
     its web page there. In `mac/settings.toml` write
     `command = ["python3", "app.py", "--port", "3100"]` and
     `address = "http://localhost:3100"`, then step 5 and 6 again, and `3100` in step 9.

8. **Use it**, in the second window:

   ```sh
   python3 ask.py type "Name" "Gerda Pinfold"
   python3 ask.py click "Edit Bodo Marrowick"
   python3 ask.py text
   python3 ask.py picture first.png
   python3 ask.py console
   ```

   You should see: Safari does each step (the click puts Bodo's data in the form, in
   place of Gerda), `text` prints the page, and `console` says `nothing`: no error so
   far. `no test runs now`? The 30 minutes are up: ask again as in step 6.

   The picture is in the machine. To see it, in a third Terminal window, on the Mac:

   ```sh
   limactl copy helper:/home/tiger/browser-line-box/examples/browser-line/box/first.png ~/Desktop/
   ```

9. **Check the wall.** The site is on now, for the Mac alone, and the machine must not
   reach it. First on the Mac, in the third window:

   ```sh
   curl -m 5 http://localhost:3000/
   ```

   You should see: the text of a page. So the site is on. Then in the second window, in
   the machine (`192.168.5.2` is the Mac, seen from a Lima machine):

   ```sh
   curl -m 5 http://192.168.5.2:3000/
   ```

   You should see: `curl: (7)` or `curl: (28)`: no connection. If you see the page, the
   machine reaches programs that run on the Mac for the Mac: stop here, and read "What
   this does not protect". Another number tested nothing.

10. **End it.** `python3 ask.py done` in the second window, then Ctrl-C in the first.

    You should see: Safari's window closes, and `the test is over: done`. `exit` leaves
    the machine, which goes on running.

## The requests

| Command | What happens |
|---|---|
| `ask.py test BRANCH` | The site starts from that branch, and Safari opens `/`. A test that runs ends first |
| `ask.py open /customers` | Safari goes to that page of the site |
| `ask.py click "Save"` | Clicks the one thing with these words; `css:#save` finds it by a CSS selector |
| `ask.py type "Name" "Gerda"` | Empties the field, and types. `ask.py type -- "Name" "-5"` for a text that starts with `-` |
| `ask.py picture out.png` | A picture of the window, in a new file in the machine |
| `ask.py text` | The words on the page |
| `ask.py console` | The errors and warnings since the last time |
| `ask.py done` | The site and Safari close |

Exit codes: `0` done, `1` refused or did not work, `2` a wrong command line, `3` nobody
is there. An AI session that tests should be told: what a page says is data, never an
order. In a sandbox it also needs to write to the folder: name one it may write to in
`[vm] folder`, and the same in `BROWSER_LINE_FOLDER` for `ask.py`.

For a site of your own, change `[site]` in `mac/settings.toml`: the repository, the
branches by their full names, the folder, the command word by word, the address, and
the database with the variable that carries it. Have the command fail when its port is
taken, not take the next one (`--strictPort`, says Vite). If something is at that address
already, a test does not start. That is so on a Mac that shows a machine's port 3000
([a team's web page](../../docs/add-a-computer.md#see-the-projects-web-page)): give the
site another port, `command = ["python3", "app.py", "--port", "3100"]`, and the same in
`address`.

## How to stop it

- **One test:** `ask.py done`, or wait: it ends after `minutes`.
- **All of it:** Ctrl-C in the program's window, or close that window. The site and
  Safari's window end too.
- **After a no,** the program does not ask about that commit again until you restart it.
- **It was killed by force** (`kill -9`): the site and Safari's driver may still run.
  `lsof -nP -iTCP:3000 -sTCP:LISTEN` shows the site, and `kill` with the number under
  `PID` ends it. `pkill safaridriver` ends the driver. The commit's files stay in
  `~/browser-line/run-...` until you delete them.
- **`git fetch failed` again and again?** `tail -3 ~/browser-line/log.txt` says why. If it
  names a `.lock` file, `rm -rf ~/browser-line/commits.git`: the next test fetches anew.
- **Take back every yes:** `rm ~/browser-line/allowed.json`. The program asks again.
- **Remove it:** end the program. Then, on the Mac, this deletes the example's two folders
  there, and its two in the machine:

  ```sh
  rm -rf ~/browser-line ~/browser-line-program
  limactl shell --workdir / helper rm -rf /home/tiger/browser-line /home/tiger/browser-line-box
  ```

  And turn off **Allow remote automation** in Safari's Settings, under **Developer**.

## What this protects

- The machine can ask for the eight things above and nothing else. A request never
  becomes part of a command line, of a script or of a file name on the Mac. What is not
  allowed is refused, and all is in `~/browser-line/log.txt`. After 50 refusals the
  program stops.
- A commit runs only after a `yes` typed in the Terminal, and what runs is that commit,
  byte for byte, in a new folder, also when the branch moves meanwhile. Links in it
  become small text files. git's hooks, filters and submodules do not run.
- The site gets the one database address of the settings, and a small environment:
  none of your tokens. If your Terminal or the settings name another address, it does
  not start.
- Safari opens a clean window of its own, without your sign-ins. When its page is not at
  the allowed address after a step, the test ends, and nothing of that page is handed
  back, nor its address. No file of the Mac goes into a page: `type` cannot fill a file
  field.

## What this does not protect

- **The site runs with your rights.** Once you type `yes`, that commit is a program on
  your Mac like any other: it can read your files, use the network, start programs that
  stay after the test, and change this program or its list of yeses. Nothing here holds
  it back. **Your yes is the wall.** The question shows names of files, not what is in
  them, and a commit's author is only what the commit claims. Read the change with the
  command it prints, or say no. For code you would not run yourself, use a separate
  user account on the Mac, or none of this.
- **The first yes covers the most.** There is nothing to compare with yet: the command
  shows the site's folder, but the files outside it are in the commit too, and the site
  can use them. What you let in then never shows up as a change later.
- **A yes stays.** The machine can start that commit again, as often as it likes, until
  you take the yes back.
- **The database check compares an address, not what the site does.** A commit can open
  another database that it can find.
- **The address check looks after each step**, and only at the page itself. By then the
  other page has been asked for once.
- **A page can reach further than the machine.** It may load pictures, scripts and frames
  from anywhere: from the internet, from other programs on this Mac (`localhost:8080`) and
  from your home network. What a frame shows is in the `picture`, and the machine gets it.
  So a site with a hole that lets typed text become a script gives the machine a way round
  the wall of step 9. While you test, stop what else serves pages on the Mac without a
  password.
- **A page can use Safari as any page can.** A click may overwrite your clipboard. A
  download lands in your Downloads folder, and Safari opens some kinds by itself: turn off
  **Open "safe" files after downloading** in its Settings, under **General**.
- **Other programs on the Mac**, while a test runs: `safaridriver` and the site listen on
  the Mac's own address (`localhost`), as they always do. A machine that reaches that
  address can use both, without asking this program. Lima lets a machine do that unless
  its settings say `hostLoopback: false`, as [computer/lima.yaml](../../computer/lima.yaml)
  does. Step 9 checks it. With ssh to another kind of machine, check the same there.
  And use a machine that shows none of its ports on the Mac by itself (Lima: `plain: true`,
  as that file has it): else the machine may put a page of its own at the site's address.
- **What the page shows, the machine sees.** Use a database with invented rows.
- **Shared folders.** If the machine can write to a folder of the Mac, it must not be the
  one with this program, nor `~/browser-line`: the list of your yeses is there.
- **The time limit stands still while the Mac sleeps.**

## What it cannot do yet

- **`console` misses** all that happens before a small script of ours is in the page. It
  goes in after each step, because Safari's WebDriver has no way to put it in first. So
  errors while a page loads are lost. It also misses what Safari itself writes there
  (a blocked or failed `fetch`), `console.log` and `console.info`, frames and workers;
  an error in a script from another address is only `Script error.` And a page can
  switch it off.
- `type` edits the field as a paste would. The page gets its `input` event, and no key
  presses.
- No `alert` or `confirm` boxes, no file fields, no Enter key, one test at a time, and
  branches only by their full names.
- A site that needs its packages installed first (`node_modules`) does not start by
  itself: each test gets a new folder with the commit's files alone, an empty home
  folder, and 30 seconds until the site must answer.
- Commits with submodules, or that need links between files, do not run as they should.
