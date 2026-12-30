"""A fake GitHub for the helper's tests (ADR 0015).

A real HTTP server on 127.0.0.1, so the tests go through ``urllib`` as a
helper does. It knows the few calls a helper makes: who is signed in, an
account by login, a repository, its open issues, one issue, its comments,
a new comment, and an issue closed. Each issue and comment is written by an account
number. ``fail`` holds what the next answers do instead of answering:
``"500"``, ``"hang"`` (no answer for a second), ``"late"`` (the call
does what it should, then answers 500, as when GitHub's answer is lost),
or ``"raw:<text>"`` (that text, with status 200: not JSON, or JSON of the
wrong shape).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.parse
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "fake-token"
#: The helper's own account, and the accounts that write issues.
HELPER = (900, "helper-bot")
OPERATOR = (100, "the-operator")
STRANGER = (666, "a-stranger")


@dataclass
class Issue:
    number: int
    author: int
    body: str
    state: str = "open"
    pull_request: bool = False
    comments: list[tuple[int, str]] = field(default_factory=list)
    updated: int = 0
    labels: list[str] = field(default_factory=list)
    title: str = "An issue"
    created: str = "2026-12-17T12:00:00Z"
    state_reason: str | None = None
    #: Comments, by their place from 1, that lists leave out: *hidden*
    #: ones are still there (the pages shifted), *deleted* ones are gone.
    hidden: set[int] = field(default_factory=set)
    deleted: set[int] = field(default_factory=set)
    #: When it last changed, if after it was opened.
    changed: str = ""


@dataclass
class Pull:
    """A pull request: its head ("login:branch"), whether it is a draft,
    its state, and maybe when it was last updated. Its author, and the
    owner of its head's repository, are account numbers; by default both
    are the account of the head's login."""

    head: str
    draft: bool
    state: str
    updated: str = "2026-12-17T12:00:00Z"
    author: int | None = None
    owner: int | None = None


@dataclass
class FakeGitHub:
    repo: str = "owner/project"
    me: tuple[int, str] = HELPER
    users: dict[str, int] = field(default_factory=lambda: {
        OPERATOR[1]: OPERATOR[0], STRANGER[1]: STRANGER[0],
        HELPER[1]: HELPER[0]})
    issues: dict[int, Issue] = field(default_factory=dict)
    fail: list[str] = field(default_factory=list)
    #: The same, for the calls of one method and path only, such as
    #: ``"POST /repos/owner/project/issues"``: they come first.
    fail_on: dict[str, list[str]] = field(default_factory=dict)
    #: Pull requests: each a :class:`Pull`, or a tuple of its fields.
    pulls: list = field(default_factory=list)
    #: More of each pull request, by its number (its place from 1): its
    #: ``body``, ``merged_at``, or a ``user`` other than its author.
    pull_extra: dict[int, dict] = field(default_factory=dict)
    #: When a comment was made, by (issue, its place from 1); others were
    #: made at noon.
    times: dict[tuple[int, int], str] = field(default_factory=dict)
    #: When a comment was last edited, by the same key; others, as made.
    edited: dict[tuple[int, int], str] = field(default_factory=dict)
    #: The time an edit gets now ("": none is noted).
    now: str = ""
    #: The repository's default branch, as GitHub names it.
    default_branch: str = "main"
    #: What the helper's account may do in the repository.
    rights: dict[str, bool] = field(default_factory=lambda: {
        "admin": False, "maintain": False, "push": False, "triage": False,
        "pull": True})
    calls: list[str] = field(default_factory=list)
    #: The query of each call, in the same order as `calls`.
    queries: list[dict] = field(default_factory=list)
    url: str = ""
    #: Whether the helper's account has its fork of the project.
    forked: bool = True
    #: How many next reads of an issue's comments leave out the newest,
    #: as GitHub may for a moment just after a post.
    stale: int = 0
    #: Run once, as the next comment is posted: before it and after it.
    before_post: object = None
    after_post: object = None
    #: Pull requests by number: title, body, head, base, draft, author.
    prs: dict[int, dict] = field(default_factory=dict)
    #: Commits by id, of any repository: the day, and each file's content.
    commits: dict[str, tuple[str, dict[str, str]]] = field(
        default_factory=dict)
    #: The files of a commit that are executable, by its id.
    executable: dict[str, set[str]] = field(default_factory=dict)
    #: The commit ``develop`` is on ("": there is no such branch).
    develop: str = ""
    #: The one ``main`` is on ("": the same).
    main: str = ""
    #: What GitHub shows of a commit's checks, by its id: its check runs,
    #: its check suites and its statuses' state, each as the test gives it.
    checks: dict[str, tuple[list[dict], list[dict], dict]] = field(
        default_factory=dict)
    #: The state of a comparison, by "<one>...<other>"; "ahead" else.
    compared: dict[str, str] = field(default_factory=dict)
    #: The commit where the two of a comparison parted, by the same name.
    met: dict[str, str] = field(default_factory=dict)

    def green(self, commit: str, **runs: str) -> None:
        """Give *commit* finished checks, a success each but those of
        *runs*, by name, which end as it says."""
        ends = {"unit": "success", "docs": "success", **runs}
        self.checks[commit] = ([
            {"name": name, "status": "completed", "conclusion": end,
             "head_sha": commit} for name, end in ends.items()], [
            {"status": "completed", "conclusion": "success" if set(
                ends.values()) == {"success"} else "failure",
             "latest_check_runs_count": len(ends),
             "app": {"slug": "github-actions"}}],
            {"state": "pending", "total_count": 0})

    def issue(self, number: int, author: int, body: str, **kw) -> Issue:
        self.issues[number] = Issue(number, author, body, **kw)
        return self.issues[number]

    def comment(self, number: int, author: int, body: str) -> None:
        issue = self.issues[number]
        issue.comments.append((author, body))
        issue.updated += 1

    def posted(self, number: int) -> list[str]:
        """The comments the helper's account wrote in issue *number*."""
        return [b for a, b in self.issues[number].comments if a == self.me[0]]

    # -------------------------------------------------------------- answers

    def _user(self, number: int) -> dict:
        login = next((k for k, v in self.users.items() if v == number), "x")
        return {"id": number, "login": login}

    @staticmethod
    def _changed(issue: Issue) -> str:
        """When *issue* last changed: when it was opened or last changed
        by a test, a second on for each comment."""
        at = datetime.fromisoformat(max(issue.created, issue.changed)
                                    .replace("Z", "+00:00"))
        return (at + timedelta(seconds=issue.updated)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")

    def _issue(self, issue: Issue) -> dict:
        item = {"number": issue.number, "state": issue.state,
                "title": issue.title, "created_at": issue.created,
                "user": self._user(issue.author), "body": issue.body,
                "comments": len(issue.comments),
                "labels": [{"name": name} for name in issue.labels],
                "updated_at": self._changed(issue)}
        if issue.pull_request:
            item["pull_request"] = {}
        return item

    def _pull_at(self, n: int) -> Pull:
        """Pull request *n* (its place from 1) as a :class:`Pull`."""
        pull = self.pulls[n - 1]
        return pull if isinstance(pull, Pull) else Pull(*pull)

    def _pull(self, n: int) -> dict:
        pull = self._pull_at(n)
        login, _, ref = pull.head.partition(":")
        own = self.users.get(login, 0)
        owner = own if pull.owner is None else pull.owner
        return {"number": n, "draft": pull.draft, "state": pull.state,
                "user": self._user(own if pull.author is None
                                   else pull.author),
                "head": {"ref": ref, "repo": {"owner": {
                    "id": owner, "login": login}}},
                "updated_at": pull.updated, "body": None, "merged_at": None,
                **self.pull_extra.get(n, {})}

    def _git(self, what: str) -> tuple[int, object]:
        kind, _, name = what.partition("/")
        branch = {"heads/develop": self.develop,
                  "heads/main": self.main or self.develop}.get(name)
        if kind == "ref" and branch:
            return 200, {"object": {"sha": branch, "type": "commit"}}
        if name in self.commits:
            day, files = self.commits[name]
            if kind == "commits":
                return 200, {"sha": name,
                             "committer": {"date": f"{day}T05:09:40Z"}}
            runs = self.executable.get(name, ())
            return 200, {"truncated": False, "tree": [
                {"path": "src", "type": "tree", "mode": "040000", "sha": day},
                *({"path": p, "type": "blob", "sha": text,
                   "mode": "100755" if p in runs else "100644"}
                  for p, text in files.items())]}
        return 404, {"message": "Not Found"}

    def answer(self, method: str, path: str, query: dict, body: dict | None,
               ) -> tuple[int, object]:
        page = int(query.get("page", ["1"])[0])
        per = int(query.get("per_page", ["30"])[0])

        def paged(items: list) -> list:
            return items[(page - 1) * per:page * per]

        base = f"/repos/{self.repo}"
        parts = path[len(base):].strip("/").split("/") \
            if path.startswith(base) else []
        if method == "GET" and parts[:1] == ["compare"]:
            # Where the two parted: at the second, unless *met* says so.
            return 200, {"status": self.compared.get(parts[1], "ahead"),
                         "merge_base_commit": {"sha": self.met.get(
                             parts[1], parts[1].split("...")[1])}}
        if (method == "GET" and len(parts) == 3 and parts[0] == "commits"
                and parts[1] in self.checks):
            given = self.checks[parts[1]]
            if parts[2] == "status":
                return 200, given[2]
            at = ["check-runs", "check-suites"].index(parts[2])
            return 200, {"total_count": len(given[at]),
                         ["check_runs", "check_suites"][at]: paged(given[at])}
        if method == "GET" and "/git/" in path:
            return self._git(path.split("/git/", 1)[1])
        if method == "GET" and path == "/user":
            return 200, {"id": self.me[0], "login": self.me[1]}
        if method == "GET" and path.startswith("/user/"):
            number = int(path[len("/user/"):])
            known = {**self.users, self.me[1]: self.me[0]}
            for login, account in known.items():
                if account == number:
                    return 200, {"id": number, "login": login}
            return 404, {"message": "Not Found"}
        if method == "GET" and path.startswith("/users/"):
            login = path[len("/users/"):]
            if login not in self.users:
                return 404, {"message": "Not Found"}
            return 200, {"id": self.users[login], "login": login}
        if method == "GET" and path == base:
            return 200, {"full_name": self.repo, "has_issues": True,
                         "default_branch": self.default_branch,
                         "permissions": self.rights}
        if method == "GET" and parts == ["pulls"]:
            head = query.get("head", [None])[0]
            wanted = query.get("state", ["open"])[0]
            found = []
            for n in range(1, len(self.pulls) + 1):
                pull = self._pull_at(n)
                if (head is None or pull.head == head) and wanted in (
                        "all", pull.state):
                    found.append(self._pull(n))
            return 200, paged(found)
        if (parts[:1] == ["pulls"] and len(parts) == 2 and parts[1].isdigit()
                and 0 < int(parts[1]) <= len(self.pulls)):
            n = int(parts[1])
            if method == "PATCH":
                self.pulls[n - 1] = replace(self._pull_at(n),
                                            state=body["state"])
            return 200, self._pull(n)
        if method == "POST" and parts == ["issues"]:
            number = max(self.issues, default=0) + 1
            self.issue(number, self.me[0], body["body"],
                       title=body.get("title", "An issue"),
                       labels=list(body.get("labels", [])))
            return 201, {"number": number}
        fork = f"/repos/{self.me[1]}/{self.repo.split('/')[1]}"
        if method == "GET" and path == fork and self.forked:
            return 200, {"full_name": fork[len("/repos/"):], "fork": True,
                         "parent": {"full_name": self.repo},
                         "owner": {"id": self.me[0], "login": self.me[1]}}
        if method == "GET" and parts == ["issues"]:
            since = query.get("since", [""])[0]
            found = [i for _n, i in sorted(self.issues.items())
                     if i.state == "open" and self._changed(i) >= since]
            if query.get("sort") == ["updated"]:
                found.sort(key=self._changed,
                           reverse=query.get("direction") == ["desc"])
            elif query.get("sort") == ["created"]:
                found.sort(key=lambda i: i.created)
            return 200, paged([self._issue(i) for i in found])
        if (method == "GET" and parts[:2] == ["issues", "comments"]
                and len(parts) == 3 and parts[2].isdigit()):
            number, index = divmod(int(parts[2]), 1000)
            issue = self.issues.get(number)
            if (issue is None or not 0 < index <= len(issue.comments)
                    or index in issue.deleted):
                return 404, {"message": "Not Found"}
            author, text = issue.comments[index - 1]
            return 200, {"id": int(parts[2]), "user": self._user(author),
                         "body": text}
        if (method == "PATCH" and parts[:2] == ["issues", "comments"]
                and len(parts) == 3 and parts[2].isdigit()):
            number, index = divmod(int(parts[2]), 1000)
            issue = self.issues.get(number)
            if (issue is None or not 0 < index <= len(issue.comments)
                    or index in issue.deleted):
                return 404, {"message": "Not Found"}
            author, _old = issue.comments[index - 1]
            if author != self.me[0]:
                return 403, {"message": "Forbidden"}
            issue.comments[index - 1] = (author, body["body"])
            issue.updated += 1
            if self.now:
                self.edited[number, index] = self.now
            return 200, {"id": int(parts[2])}
        if method == "POST" and parts == ["pulls"]:
            number = max([0, *self.issues, *self.prs]) + 1
            self.prs[number] = {**body, "author": self.me[0]}
            return 201, {"number": number}
        if len(parts) == 2 and parts[0] == "pulls" and parts[1].isdigit():
            pr = self.prs.get(int(parts[1]))
            if pr is None:
                return 404, {"message": "Not Found"}
            if method == "PATCH":
                pr.update(body)
            return 200, {"number": int(parts[1]),
                         "user": self._user(pr["author"])}
        if len(parts) >= 2 and parts[0] == "issues" and parts[1].isdigit():
            issue = self.issues.get(int(parts[1]))
            if issue is None:
                return 404, {"message": "Not Found"}
            if method == "GET" and len(parts) == 2:
                return 200, self._issue(issue)
            if method == "PATCH" and len(parts) == 2:
                issue.state = body.get("state", issue.state)
                issue.body = body.get("body", issue.body)
                issue.updated += 1
                issue.state_reason = body.get("state_reason")
                n = issue.number
                if issue.pull_request and 0 < n <= len(self.pulls):
                    # A pull request is an issue too: closed as one.
                    self.pulls[n - 1] = replace(self._pull_at(n),
                                                state=issue.state)
                return 200, self._issue(issue)
            if method == "GET" and parts[2:] == ["comments"]:
                shown = issue.comments
                if self.stale:
                    self.stale -= 1
                    shown = shown[:-1]
                return 200, paged([
                    {"id": issue.number * 1000 + n + 1,
                     "user": self._user(a), "body": b,
                     "created_at": self.times.get((issue.number, n + 1),
                                                  "2026-12-17T12:00:00Z"),
                     "updated_at": self.edited.get(
                         (issue.number, n + 1),
                         self.times.get((issue.number, n + 1),
                                        "2026-12-17T12:00:00Z"))}
                    for n, (a, b) in enumerate(shown)
                    if n + 1 not in issue.hidden | issue.deleted])
            if method == "POST" and parts[2:] == ["comments"]:
                before, self.before_post = self.before_post, None
                if before:
                    before()
                self.comment(issue.number, self.me[0], body["body"])
                after, self.after_post = self.after_post, None
                if after:
                    after()
                return 201, {"id": issue.number * 1000 + len(issue.comments)}
        return 404, {"message": "Not Found"}

    # --------------------------------------------------------------- server

    def start(self) -> ThreadingHTTPServer:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _serve(self) -> None:
                url = urllib.parse.urlsplit(self.path)
                fake.calls.append(f"{self.command} {url.path}")
                fake.queries.append(urllib.parse.parse_qs(url.query))
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                aimed = fake.fail_on.get(f"{self.command} {url.path}")
                trouble = (aimed.pop(0) if aimed else
                           fake.fail.pop(0) if fake.fail else "")
                # GitHub sends what is left of the rate limit every time.
                extra = {"x-ratelimit-remaining": "4999"}
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    status, data = 401, b'{"message": "Bad credentials"}'
                elif trouble.isdigit():  # "500", "410": that status
                    status, data = int(trouble), b"{}"
                elif trouble[:3].isdigit() and trouble[4:] == "cut":
                    # "403 cut": that status, its answer cut short
                    self.send_response(int(trouble[:3]))
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b'{"m')
                    self.close_connection = True
                    return
                elif trouble[:3].isdigit() and trouble[4:] in (
                        "chunked", "chunked cut", "unsized"):
                    # That status, its answer chunked (with a length that
                    # does not count there, as a proxy may add), chunked
                    # and cut short, or of no length: ended by the close.
                    whole = b'{"message": "Resource not accessible"}'
                    self.send_response(int(trouble[:3]))
                    if trouble[4:] != "unsized":
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(
                        whole if trouble[4:] == "unsized" else
                        b"40\r\n" + whole[:3] if trouble.endswith("cut")
                        else b"%x\r\n%s\r\n0\r\n\r\n" % (len(whole), whole))
                    self.close_connection = True
                    return
                elif trouble[:3].isdigit() and trouble[3:4] == " ":
                    # "403 retry-after: 60": that status, with that header;
                    # '403 {"message": ...}', "403 [": with that answer.
                    status, rest = int(trouble[:3]), trouble[4:]
                    if rest[:1] in ("{", "["):
                        data = rest.encode()
                    else:
                        data = b"{}"
                        name, _, value = rest.partition(": ")
                        extra[name] = value
                elif trouble.startswith("raw:"):
                    status, data = 200, trouble[4:].encode()
                elif trouble == "late":
                    fake.answer(self.command, url.path,
                                urllib.parse.parse_qs(url.query), body)
                    status, data = 500, b"{}"
                elif trouble == "hang":
                    time.sleep(1.0)
                    status, data = 200, b"[]"
                else:
                    status, answer = fake.answer(
                        self.command, url.path,
                        urllib.parse.parse_qs(url.query), body)
                    data = json.dumps(answer).encode()
                    # GitHub's answer to "only if changed".
                    tag = f'W/"{hashlib.sha256(data).hexdigest()}"'
                    if self.command == "GET" and status == 200:
                        extra["ETag"] = tag
                        if self.headers.get("If-None-Match") == tag:
                            status, data = 304, b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in extra.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = _serve

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        # Shutdown waits for the loop's next look; the default is half a second.
        threading.Thread(target=server.serve_forever, args=(0.02,),
                         daemon=True).start()
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        return server
