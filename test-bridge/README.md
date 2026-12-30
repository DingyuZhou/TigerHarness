# Browser line: test a site in the Mac's own Safari and Chrome

You work in a Linux virtual machine on a Mac. Safari and Chrome are on the Mac, not in
the machine. This example lets somebody in the machine, a person or an AI session,
test a branch of a site in those real browsers, while you keep the last word: a site
that has changed since your last yes starts only after you typed `yes` at the Mac.

It is a first, small version, and no part of the `tigerharness` package. Python's
standard library is all it needs.

```text
 the virtual machine                    |  the Mac
                                        |
 box/ask.py click "Save"                |  mac/browser_line.py, in your Terminal
   |  writes a request                  |    |            |             |
   v                                    |    |            | starts      | drives
 ~/browser-line/requests/    <--- limactl shell, or ssh   v             v
 ~/browser-line/answers/     --->  or <---   |        the site       Safari, Chrome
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
Did you do all of them, some time ago? Then go to [the second
try](#a-second-try-in-five-minutes).

1. **Let Safari be driven.** Once for each Mac, in its Terminal. (Chrome needs nothing
   of the kind.)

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
   a few minutes. It fits in the window: which commit, who it says it is by, and the
   files of the site, five here. Later it shows only what has changed since your last
   yes. The command under `To read what is in them` shows what they say (space goes on,
   `q` ends). Then type the whole word `yes`, in small letters, and Enter.

   You should see: a Safari window with a list of customers. It comes in front, and then
   the window you were in is in front again. In the second window:
   `commit ... of develop runs in Safari, and / is open`. (`The window became ...`
   after it? Your screen has no room for 1440 x 900, and that is fine.) Do not click in
   that Safari window yourself.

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

   The picture is in the machine, as `first.png`. The last one is on the Mac too. To see
   it, in a third Terminal window, on the Mac:

   ```sh
   open ~/browser-line/picture.png
   ```

   (Not on your Desktop: macOS keeps programs in the Terminal out of there until you
   allow it.)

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

## A second try, in five minutes

For somebody who did the first try before Chrome was here. It shows two things: a test
in Chrome that you do not notice, and clicks that work in a Safari behind your window.

1. **Update both copies.** End the program in its window (Ctrl-C). Then, on the Mac, not in
   a window that is still inside the machine (`exit` leaves it):

   ```sh
   git -C ~/browser-line-program pull --ff-only
   limactl shell --workdir / helper git -C /home/tiger/browser-line-box pull --ff-only
   ```

   You should see: twice a list of files, or `Already up to date.` Your
   `mac/settings.toml` stays, and works as it is: what it does not say yet is as in
   `mac/settings.example.toml`.

2. **Start the program again**, and leave the window open:

   ```sh
   cd ~/browser-line-program/examples/browser-line
   python3 mac/browser_line.py
   ```

   You should see: `looking for requests in helper`. `It runs already`? The old program is
   still in another window: Ctrl-C there.

3. **Say yes, if it asks.** In a second window, go into the machine (skip this line in a
   window that is still inside it from the first try):

   ```sh
   limactl shell --workdir /home/tiger/browser-line-box/examples/browser-line/box helper
   ```

   Then ask:

   ```sh
   python3 ask.py test develop --browser chrome
   ```

   You should see: `commit ... of develop runs in Chrome, and / is open`, and no window
   of Chrome. A question comes first only if the site has changed since your last yes:
   then answer it as in step 7 above.
   `Chrome is not where the settings on the Mac say`? Install it, or write its place into
   `mac/settings.toml`, under `[mac]`: `chrome = "/..."`. Then Ctrl-C in the first window,
   step 2 again, and ask again: the settings are read at the start.

4. **Chrome, while you type somewhere else.** Open an empty text in any program. Then put
   this line into the second window, go to your text at once, and type there until you
   have counted to thirty:

   ```sh
   sleep 5; python3 ask.py type "Name" "Gerda Pinfold"; python3 ask.py click "Edit Bodo Marrowick"; python3 ask.py picture chrome.png; python3 ask.py console
   ```

   You should see: nothing of Chrome at all, and each letter of yours in your text. In
   the second window: `done`, `done`, `a picture: chrome.png` and `nothing`. In a third
   window, on the Mac, `open ~/browser-line/picture.png` shows the page with Bodo's data in
   the form: the click arrived. (Doing it again? Give the picture a new name, `chrome2.png`.)

   Is Chrome the browser you use yourself? Then also click a link in a mail while this
   test is on: it should open in your own Chrome. If nothing opens, tell the project. To
   macOS both are the same program, and nobody has seen yet which one gets the link.

5. **Safari, the same way.** The line starts the test too this time:

   ```sh
   sleep 5; python3 ask.py test develop --browser safari; python3 ask.py type "Name" "Gerda Pinfold"; python3 ask.py click "Edit Bodo Marrowick"; python3 ask.py picture safari.png
   ```

   You should see: Safari's window comes in front once, at the start. What you type in
   that moment goes to Safari. Then your text is in front again, and stays there while
   Safari works behind it. In the second window: `commit ... of develop runs in Safari, and
   / is open`, `done`, `done`, `a picture: safari.png`. Only after that last line is the
   picture on the Mac Safari's, and no longer Chrome's: `open ~/browser-line/picture.png`
   shows Bodo's data in the form here too. (Before this update the click said `done` as
   well, and the form still held Gerda. Doing it again? `safari2.png`.)

   Your text does not come back in front by itself? Click on it, and tell the project:
   that part has not been seen on every macOS.

6. **End it:** `python3 ask.py done`, then Ctrl-C in the first window.

## The requests

| Command | What happens |
|---|---|
| `ask.py test BRANCH` | The site starts from that branch, and the browser opens `/`. A test that runs ends first, also when the new one is refused |
| `ask.py test BRANCH --browser chrome` | The same in that browser, `safari` or `chrome`, if the settings allow it |
| `ask.py open /customers` | The browser goes to that page of the site |
| `ask.py click "Save"` | Clicks the one thing with these words; `css:#save` finds it by a CSS selector |
| `ask.py type "Name" "Gerda"` | Empties the field, and types. `ask.py type -- "Name" "-5"` for a text that starts with `-`. In a list it chooses the entry with these words; a date is `2026-12-31` |
| `ask.py picture out.png` | A picture of the page, in a new file in the machine, and in `~/browser-line/picture.png` on the Mac |
| `ask.py text` | The words on the page |
| `ask.py console` | The errors and warnings since the last time |
| `ask.py done` | The site and the browser close |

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
`address`. Only the site's folder is written to the Mac's disk. A site that needs files
from elsewhere in its repository takes `folder = "."`, with a command that says where to
begin; then each question is about the whole repository.

## The two browsers

These are in `mac/settings.toml`, all under `[mac]` but the last, which is under `[site]`:

| Setting | What it says |
|---|---|
| `browser` | `"safari"`, `"chrome"`, or both in a list: `["safari", "chrome"]`. The first is used when a request names none |
| `driver`, `chrome` | Where the program for Safari and the one for Chrome are |
| `window` | For Chrome alone: `"hidden"`, or `"shown"` if you want to watch |
| `size` | The window's width and height. A smaller screen gives what fits, and the answer to `test` says which size it became. In Chrome with `"hidden"` no screen limits it |
| `others` | Addresses that a page may load from besides its own, in Chrome: `["https://fonts.example.com"]`. Empty: none. Safari cannot hold a page to it |

**What you notice at the start of a test:**

- **Chrome, `"hidden"`:** nothing. There is no window.
- **Chrome, `"shown"`:** a window opens, and is meant to stay behind yours. If it does come
  in front, your program gets its place back.
- **Safari:** its window comes in front, for Safari has no hidden one. As soon as it is
  there, your program gets its place back. What you type in that moment goes to Safari.

After that no request needs the window in front or your keyboard. A click may have the page
open another window: that is closed at once, and your program gets its place back again.

Where a window can come up, macOS says only which program is in front, not which window. So
if you work in Safari yourself when a test in Safari starts, its new window stays in front:
click on yours. And if you change to your own Safari in that very moment, you may land in
the program before it once more. The same goes for a shown Chrome and your own Chrome. A
hidden Chrome has no window, and nothing is moved for it.

**What stays different:**

| | Safari | Chrome |
|---|---|---|
| Click | By a script. No such event is trusted (`isTrusted` is `false`), so what a browser gives only to a person's click stays shut: a file dialog, the whole screen, often the clipboard. `:hover` and `:active` do not show | The browser's own mouse events, as from a mouse |
| Type | An edit of the field, as a paste. The page gets `input`, and no key presses | A key press for each character |
| `console` | From the moment after a page has loaded | From a page's first moment, with frames, failed loads and what was blocked |
| The page wants to go to another address | It goes there, and then the test ends | It is not asked. The page stays, and the step does not say `done` but where it wanted to go |
| A link to a new window | The window opens, and is closed | No window, and the click says `done`. `console` tells |
| Pictures, scripts, frames from another address | They load | Only from `others` |
| `alert`, `confirm`, `prompt` | Not handled: the step fails | Answered at once: OK for `alert`, Cancel for the others. `console` tells |
| Downloads | Into your Downloads folder | None |
| Permissions (camera, place, notices) | Safari may ask you | Refused without a question |

A list (`type "Country" "France"`), a date, a time, a colour: both set these by script.

Each browser is one file: `mac/line_safari.py` and `mac/line_chrome.py`, with what they have
in common in `mac/line_browser.py`. A third one needs a file like them, and its name and its
program in `mac/browser_line.py`.

## How to stop it

- **One test:** `ask.py done`, or wait: it ends after `minutes`.
- **All of it:** Ctrl-C in the program's window, or close that window. The site and
  the browser end too.
- **After a no,** the program does not ask about that commit again until you restart it.
- **It was killed by force** (`kill -9`): the site and Safari's driver may still run.
  `lsof -nP -iTCP:3000 -sTCP:LISTEN` shows the site, and `kill` with the number under
  `PID` ends it. `pkill safaridriver` ends the driver. The Chrome of the test ends by
  itself. The site's files and that Chrome's profile stay in `~/browser-line/run-...`
  until you delete them. Wait ten seconds before you start the program again: what it
  left in the machine may take the first request.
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

- The machine can ask for the things in the table of requests and nothing else. A request never
  becomes part of a command line, of a script or of a file name on the Mac. What is not
  allowed is refused, and all is in `~/browser-line/log.txt`. After 50 refusals the
  program stops.
- A site runs only after a `yes` typed in the Terminal. A later commit whose site is the
  same, file for file, needs no new one. What runs is that commit's site, byte for byte,
  in a new folder, also when the branch moves meanwhile. Links in it become small text
  files. git's hooks, filters and submodules do not run.
- What the question is about is all there is to run. Only the site's folder is written to
  the disk: what else the commit holds is not there for the site to use.
- The site gets the one database address of the settings, and a small environment:
  none of your tokens. If your Terminal or the settings name another address, it does
  not start.
- Safari opens a clean window of its own, without your sign-ins. Chrome gets a new
  profile, deleted at the end: a Chrome that you have open is another one, and neither
  sees the other. When the page is not at the allowed address after a step, the test ends,
  and nothing of that page is handed back, nor its address. No file of the Mac goes into a
  page: `type` cannot fill a file field.
- In Chrome a page reaches its own address and those in `others`, and nothing else: not the
  internet, not another program on this Mac, not your home network. Chrome looks up no
  other name and connects to no other number or port, for pictures, frames, scripts,
  workers and sockets alike.
- Chrome is driven over two pipes that only this program holds. No port opens on the Mac
  for it. It gets no download, no file and no permission, and its dialogs have their
  answer at once.

## What this does not protect

- **The site runs with your rights.** Once you type `yes`, that commit is a program on
  your Mac like any other: it can read your files, use the network, start programs that
  stay after the test, and change this program or its list of yeses. Nothing here holds
  it back. **Your yes is the wall.** The question shows names of files, not what is in
  them, and a commit's author is only what the commit claims. Read the change with the
  command it prints, or say no. For code you would not run yourself, use a separate
  user account on the Mac, or none of this.
- **The first yes covers the most.** There is nothing to compare with yet, so every file of
  the site is new. What you let in then never shows up as a change later.
- **The question lists six files at most**, and says how many more there are. The command
  under it shows them all.
- **A yes stays.** The machine can start that site again, as often as it likes, until
  you take the yes back.
- **The database check compares an address, not what the site does.** A commit can open
  another database that it can find.
- **In Safari the address check looks after each step**, and only at the page itself. By
  then the other page has been asked for once.
- **In Safari a page can reach further than the machine.** It may load pictures, scripts and
  frames from anywhere: from the internet, from other programs on this Mac
  (`localhost:8080`) and from your home network. What a frame shows is in the `picture`, and the machine gets it.
  So a site with a hole that lets typed text become a script gives the machine a way round
  the wall of step 9. While you test, stop what else serves pages on the Mac without a
  password. Or allow Chrome alone: `browser = "chrome"`.
- **What you write in `others` gets what the page sends it**, and a page can send all that it
  shows.
- **Chrome has walls of its own**, and this trusts them: a page that breaks out of Chrome is
  a program on your Mac. Keep Chrome up to date.
- **A page that means harm can still ask for some things in Chrome:** another window (closed
  before it loads anything), the printer, the mouse pointer, or another program on the Mac, as a `mailto:` link
  does. What holds that back is only a script in the page, and such a page finds a way round
  it. Then a program such as Mail may open.
- **A company's rules for Chrome go before these switches.** On a managed Mac they may keep
  Chrome from starting here (`test` says `the browser ended`), or put an extension of theirs
  into it. `chrome://policy` in your own Chrome shows them.
- **A page can use Safari as any page can.** A click may overwrite your clipboard (in a
  `"shown"` Chrome too). A download lands in your Downloads folder, and Safari opens some
  kinds by itself: turn off **Open "safe" files after downloading** in its Settings, under
  **General**.
- **Other programs on the Mac**, while a test runs: the site, and in Safari `safaridriver`,
  listen on the Mac's own address (`localhost`), as they always do. A machine that reaches
  that address can use them, without asking this program. Lima lets a machine do that unless
  its settings say `hostLoopback: false`, as [computer/lima.yaml](../../computer/lima.yaml)
  does. Step 9 checks it. With ssh to another kind of machine, check the same there.
  And use a machine that shows none of its ports on the Mac by itself (Lima: `plain: true`,
  as that file has it): else the machine may put a page of its own at the site's address.
- **What the page shows, the machine sees.** Use a database with invented rows.
- **Shared folders.** If the machine can write to a folder of the Mac, it must not be the
  one with this program, nor `~/browser-line`: the list of your yeses is there.
- **The time limit stands still while the Mac sleeps.**

## What it cannot do yet

- **In Safari `console` misses** all that happens before a small script of ours is in the
  page. It goes in after each step, because Safari's WebDriver has no way to put it in
  first. So errors while a page loads are lost. It also misses what Safari itself writes
  there (a blocked or failed `fetch`), frames and workers; an error in a script from
  another address is only `Script error.` And a page can switch it off.
- In both browsers `console` leaves out `console.log` and `console.info`, and workers, and
  keeps 200 lines between two looks. In Chrome also a missing `/favicon.ico`: Chrome asks
  every site for one by itself.
- In Chrome a PDF of the site gives `done` and no words: Chrome's own viewer is held back.
- No file fields, no Enter key, one test at a time, and branches only by their full names.
  In Safari no `alert` or `confirm` boxes.
- A site that needs its packages installed first (`node_modules`) does not start by
  itself: each test gets a new folder with the site's files alone, an empty home
  folder, and 30 seconds until the site must answer.
- Commits with submodules, or that need links between files, do not run as they should.
