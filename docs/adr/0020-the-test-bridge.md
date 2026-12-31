# ADR 0020 — The test bridge

- Status: accepted (2026-12-30, after the check on a real Mac)
- Date: 2026-12-30
- Deciders: Operator (the direction: a small product of its own, and
  connectors that each company writes), a helper (the design)
- Replaces: the example `examples/browser-line/`
- The guide: [test-bridge/README.md](../../test-bridge/README.md)

## In short

A Mac program lets one Linux virtual machine (VM) test a company's website in
the Mac's own browser. The bridge knows how to open a browser on localhost and
what is forbidden there. What concerns a company's product (its login, its
data, how its stack starts) is a **connector**: a program that the company
writes and keeps.

It is a product of its own, in `test-bridge/`, with its own `pyproject.toml`.
It imports nothing from `tigerharness`, and `tigerharness` nothing from it.
Python's standard library is all it needs.

## The pieces

| Piece | What it does |
|---|---|
| `bridge serve`, on the Mac | Asks the VM for requests over ssh, one at a time, and answers. It takes none from a caller on the Mac |
| `bridge pair`, on the Mac | Shows the VM's ssh host key, asks, and stores it next to the settings |
| `bridge new FOLDER`, on the Mac | A connectors folder that works at once with the sample site |
| `bridge ask ...`, in the VM | Leaves a request in a folder and waits for the answer |
| `~/test-bridge/`, on the Mac | The settings, the VM's key, the yeses, the log |
| `connectors.toml` | Names each connector: a sentence, the command, a time limit, its inputs |
| `bridge ask chrome-remote-control`, in the VM | The live line, off until the settings switch it on: an address in the VM that a client of the DevTools protocol connects to, such as Playwright |
| `bridge ask NAME`, in the VM | A connector of the company's own. With `live = true` in its entry a live line: the caller's input and output, or with a `port` each client of that port in the VM, joined with a program on the Mac |

## What we chose

1. **Only the VM it was introduced to.** Each connection is ssh with our own
   file of one key, `StrictHostKeyChecking=yes`, and no shared connection. Lima
   does not replace this. Before 2.3 it checks no host key. From 2.3 it keeps
   the key that answers at the machine's first start, but a machine without
   that file is not checked at all, and no person has seen the key. So we call
   ssh with Lima's own config for the way there, and our file for who it is.
2. **It tests its own wall**, at the start and after each lost connection, in
   three ways. The VM tries to reach a throwaway port on the Mac's localhost.
   The VM opens two ports, and the Mac tries its own localhost for them: Lima
   forwards each port of a VM to the Mac unless told otherwise, so a VM could
   put a page of its own at the site's address. And the VM looks for a file
   with a random name that the Mac put next to its settings and its program.
   If one works, the bridge stops and says how to close it.
3. **A yes is for content.** A person types `yes` at the Mac for the site's
   files in a commit, and for the files of the connectors folder. What then
   runs is a copy of exactly those. The same content needs no second yes.
4. **One kind of connector: a program**, in any language. `start` runs for as
   long as the site does. One rule covers a server, `npm run dev` and `docker
   compose up`, and ending its process group ends the site. An optional `stop`
   is for what outlives that.
5. **Inputs are chosen, not written.** Each is one of the values listed, or a
   whole number in a range. It becomes one word of the command. No shell reads
   it. The VM gets the exit code, and output only where the entry allows it.
6. **Connectors run only during a test**, with the site's folder, its address
   and a folder for the test in their environment. So there is one state to
   understand, and one yes in front of it.
7. **Chrome is the default**, over two pipes, with a wall around its addresses.
   Safari is there for what only Safari shows. It cannot be held to an address
   while a page loads, so a person switches it on.
8. **`others` is one list:** what a page may load from is also where it may go.
   A sign-in page at a second address needs both.
9. **The live line looks like a Chrome with a debugging port**, in the VM, on
   its loopback alone. So each tool works unchanged. The Mac opens one more
   ssh connection, by the same rules, and the messages go over it into the pipe
   that Chrome has already. Nothing new listens on the Mac, and Chrome's start
   options stay as they are, with the walls they build.
10. **The client gets a browser session of its own** (`attachToBrowserTarget`).
    Its numbers are changed on the way, and a session that is not its own is
    refused. So the bridge's own steps go on, and one command at the end takes
    away all that the client attached. Its windows close then, too, and what
    it said about downloads is taken back.
11. **All of it ends together.** One client, once: when the client, the test,
    the ssh connection, the VM or the filter goes, the rest closes. A line that
    comes back by itself would need to know what the client missed.
12. **A filter is the company's program, and without one all passes.** What a
    client may do is a question about the company, not about the bridge, and a
    list of ours would look like a wall and not be one. So a person reads what
    it means and types yes, and a sample shows how it is done. With a filter
    the rule is strict: no answer, no message, and no line either.
13. **One list, `actions`, says what the VM may ask for.** A person takes a word
    out to switch it off. `chrome-remote-control` is not in it at first: it can
    do more than the others together. It has the browser in its name because
    another browser's would speak another protocol, and get a switch of its own.
14. **A connector is asked for by its own name**, and the commands of `bridge
    ask` stay ours: a connector from before with such a name goes on as `run
    NAME`. One switch, `run`, is for all of them, live or not, so no settings
    file needs an edit.
15. **Without a port, a live line goes through named pipes** in the bridge's
    folder in the VM. A port is open to each user there, and to a page in a
    browser; the folder is its owner's. And an AI's sandbox may have the folder
    and no sockets. The exit code comes back in a file, just before the end:
    without it, what came was cut off.
16. **A live line of the company's own is a program with a standard input and
    output**, once for each client. So `nc` is one, any language can write one,
    and the bridge knows no protocol. There is no filter for it: the program
    stands in the middle already. And no yes of its own: a person wrote the
    entry, and the yes for the connectors covers it, as with `run`.
17. **Each line has an ssh connection of its own**, and its clients share it.
    So no line can hold up another, nor Chrome's. Within a line, 512 KB of a
    client may be under way in one direction, and the other end reads no more
    of it until some of that was taken. So a slow one is held back, as TCP
    itself does it. (Chrome's line has a file on the disk instead: there, one
    pipe carries the bridge's own steps too, and must not stand still.)
18. **A connection that is cut is reset, not ended.** Half an answer must not
    look like a whole one when a test ends in the middle.

## What we chose not to do

- **Databases, logins, passwords.** The example compared one database address.
  That said little: a commit can open what it likes. The bridge does not know
  which database a site uses, so `start` points at one made for tests.
- **A language for recipes** (steps, conditions, variables in
  `connectors.toml`). A program does that already, and can be tested.
- **Connectors from a shared place**, or a list of ready ones. Each would be
  code with a person's rights on their Mac, from somebody they do not know.
- **Free text to a connector.** The day a company needs it, the connector can
  offer a list of named cases.
- **Several tests at a time, Windows, Firefox, MCP.** Nobody has asked yet.
- **`--remote-debugging-port` and an ssh tunnel.** Shorter by far, but each
  program on the Mac could call that port, the VM would get the bridge's own
  sessions too, and there is no place for a filter.
- **A library for WebSockets.** The part that this needs is small, and the
  bridge has no dependency so far.
- **For the live line to a browser: Safari, several clients, a recording**, and
  a filter that is on by itself.
- **`ssh -R` for a company's own line.** It needs no code, but it leads to an
  address, not to a program that may look and refuse. Nor can it end a program
  with its client, say who came, or limit how many do.
- **UDP, and a line that opens again by itself.** Nobody has asked yet.
- **A program in the background.** A person must be there for the yes, so it
  lives in a Terminal window and ends with it.
- **Our own ssh code, or a server on the Mac.** The Mac has ssh. A server
  would be a door.
- **Finding out the Lima machine's shared folders from Lima.** The file with a
  random name works for every kind of VM, and tells what is so, not what the
  configuration says.

## What it cannot protect against

- **The code you said yes to.** The site and the connectors run with your
  rights: they can read your files, use the network and change the bridge. The
  yes is the wall, and the question shows names, not meaning.
- **A program on the Mac with your rights.** It can change the stored key, the
  yeses and the bridge itself. The bridge holds back other machines and
  programs that would like to be served, not one that already is you.
- **A VM that lies about the wall.** The check has the VM try, and a hostile VM
  can say that it found nothing. It finds a wrong setting, not an enemy.
- **A copy of the VM, or its key in other hands.** The key is all that tells it
  apart.
- **A program in the VM that forges an answer.** Answers are files there, not
  signed: a key to sign with would lie next to them. The Mac's log and its own
  copy of the last picture are what to compare with.
- **The first look at the key.** `bridge pair` trusts the person to compare it.
- **A site that listens on every address of the Mac.** Lima's
  `hostLoopback: false` closes only localhost. `start` has to say `localhost`.
- **A hole in the browser**, and what a page does in Safari, which loads what
  it likes.
- **Another program on the Mac at the site's address**, while `start` is busy.
  Its page is taken for the site. To tell them apart would need to know how
  each stack listens (docker has a program of its own for that).
- **What a client does over the live line**, if no filter refuses it. The
  DevTools protocol reads files with the person's rights (into a form's file
  field, for one) and writes some (downloads). Only the addresses stay
  walled.
- **A VM that sends the longest message there may be**, 100 MB of empty lists.
  The Mac's program reads each one whole, so that can cost it some GB of
  memory for a moment.
- **What a program behind a line of the company's own reaches.** The VM reaches
  it too, and so does every program in the VM.
- **What the page shows.** The VM sees it. So do the addresses in `others`.

## What only a Mac can show

The tests run on Linux: a stand-in for each browser, a real ssh server, and a
real Chrome where there is one. Safari, Lima itself, the front window and
Chrome for macOS have to be seen once on a Mac. The guide's [check on a real
Mac](../../test-bridge/README.md#a-check-on-a-real-mac-ten-minutes) lists them.

The Operator walked it on 2026-12-30, on macOS 15.7 with a Lima machine, in
Chrome and in Safari, and all of it held. One thing came up that no stand-in
shows: a banner of macOS, "Terminal was prevented from modifying apps on your
Mac", when Chrome started. Chrome links its own program into a copy of its app
at each start (`MacAppCodeSignClone`), and that is most likely what macOS
stopped. The bridge now switches it off, and Chrome's wake-up call to its
updater, which others saw bring the same banner. Whether it is gone, only the
next start on a Mac says.
