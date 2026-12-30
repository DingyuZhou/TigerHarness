"""The live line with a real Chrome or Chromium, and with the tools that people
use, by a real ssh connection to this computer.

Each part skips where something is missing. No tool is a dependency:

    uv run --with playwright pytest test-bridge/tests/test_live_for_real.py -s

has Playwright (its own Chromium is not needed, `chromium` or `google-chrome` on
the PATH is). For Puppeteer: `node`, `npm install puppeteer-core` in a folder,
and that folder in PYTEST_PUPPETEER.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from test_live import Client, asks, children, over, shut
from test_ssh import introduced, pytestmark, server  # noqa: F401
from test_the_bridge import (PORTS, PRODUCT, Elsewhere, World, ask,  # noqa: F401
                             real, real_chrome, started, world)

from test_bridge import bridge
from test_bridge.requests import REMOTE

CLIENTS = Path(__file__).resolve().parent / "clients"


def restored(made: bridge.Bridge) -> None:
    """The one customer that the clients change is as in the beginning."""
    with contextlib.closing(http.client.HTTPConnection(
            made.settings.address.removeprefix("http://"))) as site:
        site.request("PUT", "/customers/2", json.dumps({
            "name": "Bodo Marrowick", "email": "bodo@example.com",
            "city": "Easterfold", "since": "2022-11"}),
            {"Content-Type": "application/json"})
        assert site.getresponse().read() == b"Saved."


@contextlib.contextmanager
def direct(made: bridge.Bridge, folder: Path):
    """The same Chrome, started in the same way, but with a port of its own:
    its address."""
    port = next(PORTS)
    process = subprocess.Popen(
        [made.settings.programs["chrome"], *(
            x for x in made.browser._switches()
            if not x.startswith(("--user-data-dir", "--remote-debugging"))),
         f"--user-data-dir={folder}", f"--remote-debugging-port={port}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True)
    address = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            with contextlib.suppress(OSError):
                if asks(address, f"/json/new?{made.settings.address}/",
                        "PUT")[0] == 200:
                    break
            time.sleep(0.05)
        yield address
    finally:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def in_any_order(network: list[list[object]]) -> None:
    """Sort what a page loads with itself. Chrome gets those parts side by
    side, and also without the bridge they come in another order each time."""
    parts = [x for x in network if x[3] in ("stylesheet", "script", "image")]
    assert network[1:len(parts) + 1] == parts, "after the page, before the rest"
    network[1:len(parts) + 1] = sorted(parts)


def playwright(address: str, site: str) -> list[object]:
    """The command for Playwright's part."""
    if importlib.util.find_spec("playwright") is None:
        pytest.skip("no Playwright here")
    return [sys.executable, CLIENTS / "with_playwright.py", address, site,
            "1000"]


def puppeteer(address: str, site: str) -> list[object]:
    """The command for Puppeteer's part."""
    folder = os.environ.get("PYTEST_PUPPETEER")
    if not folder or not shutil.which("node"):
        pytest.skip("no Puppeteer here")
    return ["node", CLIENTS / "with_puppeteer.mjs", folder, address, site]


@pytest.fixture
def by_ssh(world, server):  # noqa: F811
    """A test in a real Chrome, with a real ssh connection to the machine."""
    program = real_chrome(world.folder)
    if not program:
        pytest.skip("no Chrome or Chromium here")
    introduced(world, server.key("machine"))
    world.mac = {"chrome": str(program), "browser": "chrome"}
    return started(world)


@pytest.mark.parametrize("tool", [playwright, puppeteer])
def test_a_tool_sees_the_same_through_the_bridge(
        world, by_ssh, tool, tmp_path):  # noqa: F811
    site, seen, times = by_ssh.settings.address, [], []
    tool("", site)  # or skip

    def works(address: str) -> None:
        restored(by_ssh)
        done = subprocess.run(tool(address, site), capture_output=True,
                              text=True, timeout=120)
        assert done.returncode == 0, done.stderr + world.log()
        seen.append(json.loads(done.stdout))
        for steps in (seen[-1].get("own"), seen[-1].get("new"), seen[-1]):
            if steps and "network" in steps:
                in_any_order(steps["network"])
        times.append(seen[-1].pop("times", None))
    with direct(by_ssh, tmp_path / "direct") as address:
        works(address)
    world.answers = ["yes"]
    ok, address = ask(by_ssh, REMOTE)
    assert ok, address
    works(address)
    over(by_ssh, "the client closed it")
    assert seen[0] == seen[1]
    steps = seen[0].get("own", seen[0])
    assert steps["clicked"] == "Edit Bodo Marrowick"
    assert steps["typed"] == "Lanner \u4e16" and steps["saved"] == "Saved."
    assert ["PUT", "/customers/2", 200, "fetch"] in steps["network"]
    assert steps["console"][0][1] == "hello 7" and steps["dialog"] is True
    assert steps["tab"] == ["/customers", "Customers"]
    assert steps["picture"][0] > 900 and steps["big"] == 12_000_000
    if times[0]:
        print("\nms for a small command (median, the worst of 1,000), and for "
              "a picture:")
        for name, one in zip(("direct", "by the bridge"), times):
            print(f"  {name:<14} {one['median']:.2f}  {one['worst']:.2f}  "
                  f"{one['picture']:.1f}")


def test_the_script_on_the_page(world, by_ssh, tmp_path):  # noqa: F811
    """The one of the README's check on a real Mac, as it stands there."""
    playwright("", "")  # or skip
    text = textwrap.dedent((PRODUCT / "README.md").read_text(
        encoding="utf-8").partition("cat > live.py <<'EOF'\n")[2].partition(
        "     EOF\n")[0])
    world.answers = ["yes"]
    ok, address = ask(by_ssh, REMOTE)
    assert ok and text.count("http://127.0.0.1:9222") == 1
    done = subprocess.run(
        [sys.executable, "-c", text.replace("http://127.0.0.1:9222", address)],
        input="\n", capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ("Edit Bodo Marrowick\nConnected. Enter ends it: ")
    assert (tmp_path / "live.png").read_bytes().startswith(b"\x89PNG")
    over(by_ssh, "the client closed it")


def test_a_stranger_gets_no_live_line(world, by_ssh, server):  # noqa: F811
    """Another machine answers there when the line is asked for."""
    server.answers_as("stranger")
    before = (server.folder / "log").read_text().count("Accepted")
    world.answers = ["yes"]
    ok, said = ask(by_ssh, REMOTE)
    assert not ok and "is not the machine this bridge was introduced" in said
    assert by_ssh.live is None
    assert (server.folder / "log").read_text().count("Accepted") == before
    assert "Alva" in ask(by_ssh, "text")[1]


def test_a_machine_that_falls_asleep(world, by_ssh, server):  # noqa: F811
    """No end of the connection arrives, there is only silence."""
    world.answers = ["yes"]
    ok, address = ask(by_ssh, REMOTE)
    assert ok, address
    client = Client(address)
    below = children(server.process.pid)
    assert len(below) >= 2
    for pid in below:
        os.kill(pid, signal.SIGSTOP)
    try:
        start = time.monotonic()
        while not by_ssh.live.over() and time.monotonic() - start < 40:
            time.sleep(0.2)
        assert by_ssh.live.why == (
            "nothing comes from the machine any more: it may sleep")
        by_ssh.watch()
        assert by_ssh.live is None and "Alva" in ask(by_ssh, "text")[1]
    finally:
        for pid in below:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGCONT)
    assert client.closed()[0] == 1001 and shut(address), "it woke up"


def test_a_client_in_a_real_chrome(
        world, real, tmp_path, monkeypatch):  # noqa: F811
    """What the stand-in only plays, and the wall around the addresses."""
    program, shown = real
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    world.mac = {"chrome": program, "browser": "chrome",
                 "window": "shown" if shown else "hidden"}
    made, other = started(world), Elsewhere()
    world.answers = ["yes"]
    ok, address = ask(made, REMOTE)
    assert ok, address
    client = Client(address)
    site = made.settings.address

    def tab(**more: str) -> str:
        """A new tab with the site: the client's session for it."""
        page = client.does("Target.createTarget", url="about:blank",
                           **more)["targetId"]
        session = client.does("Target.attachToTarget", targetId=page,
                              flatten=True)["sessionId"]
        client.does("Page.enable", session)
        client.does("Page.navigate", session, url=f"{site}/")
        for _ in range(100):
            if runs(session, "document.readyState === 'complete' && "
                             "document.title") == "Customers":
                return session
            time.sleep(0.05)
        raise AssertionError(world.log())

    def runs(session: str, script: str) -> object:
        """What *script* gives in that tab."""
        return client.does("Runtime.evaluate", session, expression=script,
                           awaitPromise=True, returnByValue=True)[
            "result"].get("value")
    try:
        assert "Chrome" in client.does("Browser.getVersion")["product"]
        one = tab()
        # The bridge's own steps go on, in its own page.
        assert ask(made, "type", target="Name", text="Gerda")[0]
        assert ask(made, "picture")[0]
        assert runs(one, "document.querySelector('[name=name]').value") == ""
        # Also behind the client's tab, each time, and as it is by now.
        client.does("Page.bringToFront", one)
        seen = []
        for name in ("Ada", "Ada", "Ada", "Ada", "Gerda with a long name"):
            assert ask(made, "type", target="Name", text=name)[0]
            start = time.monotonic()
            assert ask(made, "picture")[0]
            assert time.monotonic() - start < 10
            seen.append((world.home / "picture.png").read_bytes())
        assert seen[3] != seen[4]
        assert ask(made, "open", path="/customers")[0]
        assert all(ask(made, "picture")[0] for _ in range(4))
        assert ask(made, "open", path="/")[0]
        picture = base64.b64decode(client.does("Page.captureScreenshot", one)[
            "data"])
        assert picture.startswith(b"\x89PNG")
        # Nearly the longest that Chrome takes, there and back.
        assert len(runs(one, f"'{'x' * 95_000_000}'")) == 95_000_000
        # Popups are not closed under the client's hands.
        client.does("Runtime.evaluate", one, expression="open('/customers')",
                    userGesture=True)
        time.sleep(0.5)
        pages = [x for x in client.does("Target.getTargets")["targetInfos"]
                 if x["type"] == "page"]
        assert len(pages) == 3, pages
        # Whatever the client asks for, only the site is there.
        away = [f"{name}:{other.port}" for name in ("localhost", "127.0.0.1")]
        for there in away:
            assert runs(one, f"fetch('http://{there}/').then(() => 'there',"
                             " () => 'no')") == "no"
            assert runs(one, "new Promise((done) => {"
                             f"const x = new WebSocket('ws://{there}/');"
                             "x.onopen = () => done('there');"
                             "x.onerror = () => done('no')})") == "no"
            assert client.does("Page.navigate", one, url=f"http://{there}/")[
                "errorText"]
            for kind in ("http", "socks5"):
                context = client.does("Target.createBrowserContext",
                                      proxyServer=f"{kind}://{there}")
                if "browserContextId" in context:
                    page = client.does(
                        "Target.createTarget", url=f"{site}/customers",
                        browserContextId=context["browserContextId"])
                    assert page["targetId"]
        time.sleep(0.5)
        assert other.came == []
        assert client.does("Page.navigate", one, url="file:///etc/hostname")[
            "errorText"] == "net::ERR_BLOCKED_BY_CLIENT"
        # Nobody allowed downloads, also not in a context of the client's.
        context = client.does("Target.createBrowserContext")
        runs(tab(**context), """(() => {
            const link = document.createElement("a");
            link.href = URL.createObjectURL(new Blob(["left"]));
            link.download = "left.txt";
            document.body.append(link);
            link.click();
        })()""")
        time.sleep(1)
        assert not list(home.rglob("*left*"))
        # What it had is gone at once, not only when the program looks.
        its = made.live
        client.close()
        its._keeper.join(20)
        for _ in range(100):
            kept = made.browser._ask("Target.getTargets", {}, "")
            if len([x for x in kept["targetInfos"] if x["type"] == "page"]
                   ) == 1:
                break
            time.sleep(0.05)
        assert [x["targetId"] for x in kept["targetInfos"]
                if x["type"] == "page"] == [made.browser._page]
        over(made, "went away")
        kept = made.browser._ask("Target.getTargets", {}, "")["targetInfos"]
        assert [x["targetId"] for x in kept if x["type"] == "page"] == [
            made.browser._page]
        assert made.browser._ask("Target.getBrowserContexts", {}, "")[
            "browserContextIds"] == []
        assert "Alva" in ask(made, "text")[1]
        assert ask(made, "type", target="Name", text="Gerda")[0]
        assert ask(made, "console") == (True, "nothing")
        assert ask(made, REMOTE)[0]
    finally:
        other.server.close()
        other.words.close()
