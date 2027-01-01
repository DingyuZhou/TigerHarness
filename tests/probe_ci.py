"""TEMPORARY (issue #174): what each test process holds, for one CI run."""
import gc
import os
import resource
import threading
import time
from pathlib import Path

import pytest

OUT = Path(__file__).resolve().parents[1] / ".probe"
STACK = resource.getrlimit(resource.RLIMIT_STACK)[0]
peak = [0]
sleep = time.sleep


def held():
    with open("/proc/self/status") as f:
        d = dict(x.split(":", 1) for x in f if ":" in x)
    return [int(d[k].split()[0]) >> s for k, s in (("VmData", 10), ("VmRSS", 10), ("Threads", 0))]


def watch():
    while True:
        peak[0] = max(peak[0], held()[0])
        sleep(0.02)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    if not any(t.name == "probe" for t in threading.enumerate()):
        threading.Thread(target=watch, daemon=True, name="probe").start()
    before, more = held(), []
    if "ten_clients" in item.nodeid:
        names = [getattr(getattr(x, "_target", None), "__qualname__", x.name)
                 for x in threading.enumerate()]
        found = gc.collect()
        more = ["gc", found, held()[:2], names]
    peak[0] = 0
    got = yield
    after = held()
    OUT.mkdir(exist_ok=True)
    with open(OUT / str(os.getpid()), "a") as f:
        print(before[0], peak[0], after[0], "rss", after[1], "thr", before[2], after[2],
              *more, item.nodeid[-90:], file=f)
    return got


def pytest_terminal_summary(terminalreporter):
    say = terminalreporter.write_line
    if not OUT.is_dir() or "PYTEST_XDIST_WORKER" in os.environ:
        return
    say(f"PROBE stack {STACK} threshold {gc.get_threshold()}")
    for path in sorted(OUT.iterdir()):
        rows = [x.split(" ", 3) for x in path.read_text().splitlines()]
        say(f"PROBE == {path.name}: {len(rows)} tests")
        for what, key in (("held", 0), ("peak", 1)):
            for r in sorted(rows, key=lambda r: -int(r[key]))[:4]:
                say(f"PROBE {what} {' '.join(r)}")
        for r in sorted(rows, key=lambda r: int(r[0]) - int(r[2]))[:8]:
            say(f"PROBE left {int(r[2]) - int(r[0])} {' '.join(r)}")
        for r in rows:
            if "ten_clients" in r[3]:
                say(f"PROBE ten {' '.join(r)}")
