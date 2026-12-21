"""A crawler that walks the portal the way a person clicks through it.

Starting from a few pages, it follows every link it finds, opens every form and sends each form
back exactly as the page filled it in (a person pressing Save without changing anything). It
records anything that breaks: server errors (5xx), pages that crash halfway, slow pages, and links
that point at pages that don't exist.

Used by tests/test_crawl.py (CI, small demo data) and by `manage.py crawl` (big test data, timings).
"""
import re
import time
from collections import deque
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

# Never followed: they sign out, hand over to other systems, or are machine endpoints.
SKIP_PREFIXES = ("/logout/", "/static/", "/admin/", "/oauth/", "/mcp", "/.well-known/", "/ingest/", "/api/",
                 "/media/", "/health/")
# Forms that do something on purpose (send, delete, start a live test...). The crawler opens their
# pages but doesn't press the button: on a test database it's harmless, but it would cut the crawl short
# (a deleted account takes its pages with it) and some reach the network.
ACTION_WORDS = ("delete", "logout", "resend", "send", "escalate", "disconnect", "start", "/action/", "switch",
                "capture", "rate/", "undo", "loss-intentional", "password", "telegram", "security", "/new/", "add",
                "bulk", "allocate", "/help/", "import", "/checks/", "documents", "tests/")


def shape(url):
    """Pages that differ only by ids or by filter values count as one kind of page."""
    p = urlsplit(url)
    path = re.sub(r"/\d+(?=[/.]|$)", "/N", p.path)
    keys = sorted({k for k, _ in parse_qsl(p.query, keep_blank_values=True)})
    return path + ("?" + "&".join(keys) if keys else "")


class _Page(HTMLParser):
    """Collects links and forms from a page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.forms = [], []
        self._form = self._select = self._textarea = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        elif tag == "form":
            self._form = {"action": a.get("action") or "", "method": (a.get("method") or "get").lower(),
                          "fields": [], "files": False}
            self.forms.append(self._form)
        elif self._form is None:
            return
        elif tag == "input":
            t = (a.get("type") or "text").lower()
            if t == "file":
                self._form["files"] = True
            if not a.get("name") or t in ("submit", "button", "image", "reset", "file"):
                return
            if t in ("checkbox", "radio") and "checked" not in a:
                return
            self._form["fields"].append([a["name"], a.get("value", "on" if t in ("checkbox", "radio") else "")])
        elif tag == "select" and a.get("name"):
            self._select = [a["name"], None, None, "multiple" in a]
        elif tag == "option" and self._select is not None:
            v = a.get("value", "")
            if self._select[2] is None:
                self._select[2] = v
            if "selected" in a:
                if self._select[3]:
                    self._form["fields"].append([self._select[0], v])
                    self._select[1] = v
                elif self._select[1] is None:
                    self._select[1] = v
        elif tag == "textarea" and a.get("name"):
            self._textarea = [a["name"], ""]

    def handle_data(self, data):
        if self._textarea is not None:
            self._textarea[1] += data

    def handle_endtag(self, tag):
        if tag == "select" and self._select is not None:
            name, sel, first, multi = self._select
            if not multi:
                self._form["fields"].append([name, sel if sel is not None else (first or "")])
            self._select = None
        elif tag == "textarea" and self._textarea is not None and self._form is not None:
            self._form["fields"].append(self._textarea)
            self._textarea = None
        elif tag == "form":
            self._form = None


def parse(html):
    p = _Page()
    p.feed(html)
    return p


def _refused(response):
    """A page that redirects after a POST can still have refused it, with an error message on the next page."""
    from django.contrib.messages import ERROR, get_messages
    return any(m.level >= ERROR for m in get_messages(response.wsgi_request))


class Problem:
    def __init__(self, kind, url, detail="", via=""):
        self.kind, self.url, self.detail, self.via = kind, url, detail, via

    def __repr__(self):
        return f"{self.kind}: {self.url} {self.detail} (from {self.via})"


def summarize_crawl_timings(timings, threshold=0.4, top=15):
    """One slow-page list across logins, retaining the slowest visit per role and URL."""
    slow = {}
    for role, seconds, url in timings:
        if seconds > threshold:
            key = (role, url)
            slow[key] = max(slow.get(key, 0), seconds)
    rows = sorted(((seconds, role, url) for (role, url), seconds in slow.items()), reverse=True)[:top]
    lines = ["Slow for people (over 400 ms):"]
    lines += [f"  {seconds * 1000:.0f}ms {role}: {url}" for seconds, role, url in rows]
    if not rows:
        lines.append("  None")
    return "\n".join(lines)


class Crawler:
    def __init__(self, client, start=("/",), per_shape=2, slow_seconds=2.0, max_pages=1500, post_forms=True,
                 skip=()):
        self.client, self.start, self.per_shape = client, list(start), per_shape
        self.slow_seconds, self.max_pages, self.post_forms = slow_seconds, max_pages, post_forms
        self.skip = tuple(skip)
        self.seen, self.shapes, self.problems, self.timings = set(), {}, [], []
        self.statuses = {}
        self.filter_names = {}  # page path -> names of its filter boxes (GET forms), even ones left blank
        self.saved_forms = []  # (action, fields, page) of every form the crawler pressed Save on

    def _want(self, url):
        p = urlsplit(url)
        if p.scheme not in ("", "http") or (p.netloc and p.netloc != "testserver"):
            return False
        if p.path.startswith(SKIP_PREFIXES) or any(p.path.startswith(s) for s in self.skip):
            return False
        return True

    def _norm(self, href, base):
        if href.startswith(("mailto:", "tel:", "javascript:", "#", "data:")):
            return None
        u = urlsplit(urljoin("http://testserver" + base, href))
        return u.path + ("?" + u.query if u.query else "")

    def _get(self, url, via):
        t = time.monotonic()
        try:
            r = self.client.get(url)
        except Exception as e:  # the test client re-raises view exceptions
            self.problems.append(Problem("crash", url, f"{type(e).__name__}: {e}", via))
            return None
        took = time.monotonic() - t
        self.timings.append((took, url))
        self.statuses[url] = r.status_code
        if r.status_code == 200 and "text/html" in r.get("Content-Type", "") and b"{{" in r.content:
            self.problems.append(Problem("unrendered template", url, "", via))
        if r.status_code >= 500:
            self.problems.append(Problem("500", url, "", via))
        elif r.status_code in (403, 404):
            self.problems.append(Problem(str(r.status_code), url, "", via))
        if took > self.slow_seconds:
            self.problems.append(Problem("slow", url, f"{took:.1f}s", via))
        return r

    def run(self):
        q = deque((u, "start") for u in self.start)
        while q and len(self.seen) < self.max_pages:
            url, via = q.popleft()
            if url in self.seen or not self._want(url):
                continue
            sh = shape(url)
            if self.shapes.get(sh, 0) >= self.per_shape:
                continue
            self.seen.add(url)
            self.shapes[sh] = self.shapes.get(sh, 0) + 1
            r = self._get(url, via)
            if r is None or r.status_code != 200 or "text/html" not in r.get("Content-Type", ""):
                if r is not None and r.status_code in (301, 302) and r.get("Location"):
                    loc = self._norm(r["Location"], url)
                    if loc:
                        q.append((loc, url))
                continue
            page = parse(r.content.decode("utf-8", "replace"))
            for href in page.links:
                u = self._norm(href, url)
                if u:
                    q.append((u, url))
            for f in page.forms:
                action = self._norm(f["action"], url) or url
                if f["method"] == "get":
                    self.filter_names.setdefault(urlsplit(action).path, set()).update(k for k, _ in f["fields"])
                    qs = urlencode([(k, v) for k, v in f["fields"] if v not in ("", None)])
                    target = urlsplit(action).path + ("?" + qs if qs else "")
                    q.append((target, url))
                elif self.post_forms and self._want(action) and not any(w in action for w in ACTION_WORDS):
                    self._post(action, f, url)
        return self

    def _post(self, action, form, via):
        key = ("POST", shape(action))
        if self.shapes.get(key, 0) >= self.per_shape:
            return
        self.shapes[key] = self.shapes.get(key, 0) + 1
        data = {}
        for k, v in form["fields"]:
            data.setdefault(k, []).append(v)
        try:
            r = self.client.post(action, data)
        except Exception as e:
            self.problems.append(Problem("crash on save", action, f"{type(e).__name__}: {e}", via))
            return
        if r.status_code in (200, 302):
            self.saved_forms.append((action, form["fields"], via))
        if r.status_code >= 500:
            self.problems.append(Problem("500 on save", action, "", via))
        elif r.status_code == 403:
            self.problems.append(Problem("form shown but saving is refused (403)", action, "", via))

    BAD_VALUES = ("abc", "-1", "99999999999999999999", "2026-13-45", "<x>'\"", "1.5", "")

    def fuzz_filters(self, max_urls=400):
        """Every filter and page number a page accepts, with values a person might type or a
        broken link might carry. None of them may crash the page."""
        done, failed = set(), set()
        for url in sorted(self.seen):
            p = urlsplit(url)
            if self.statuses.get(url) != 200:
                continue
            params = parse_qsl(p.query, keep_blank_values=True)
            extra = [(k, "") for k in sorted(self.filter_names.get(p.path, ())) if k not in dict(params)]
            for i, (k, _) in enumerate(params + extra + [("page", ""), ("sort", ""), ("per", "")]):
                key = (shape(url), k)
                if key in done or len(done) >= max_urls:
                    continue
                done.add(key)
                for bad in self.BAD_VALUES:
                    q = [(kk, vv) for j, (kk, vv) in enumerate(params) if j != i and kk != k] + [(k, bad)]
                    target = p.path + "?" + urlencode(q)
                    try:
                        r = self.client.get(target)
                        err = f"status {r.status_code}" if r.status_code >= 500 else None
                    except Exception as e:
                        err = f"{type(e).__name__}: {str(e)[:120]}"
                    if err and (p.path, k) not in failed:
                        failed.add((p.path, k))
                        self.problems.append(Problem("crash on odd filter", target, err, url))
        return self

    # Field name -> values that must never be saved. Each is something a person could paste by mistake
    # and that would break a bind, a route or a bill if it reached the switch.
    BAD_INPUT = {
        "ip": ["999.1.1.1", "not an ip", "10.0.0.1/99"],
        "host": ["bad host!", "http://x.example.com", "a b"],
        "port": ["0", "70000", "-5", "abc"],
        "tps": ["-1", "0", "abc"],
        "window": ["-1", "0"],
        "rate": ["-1", "abc", "NaN", "Infinity"],
        "url": ["not a url", "javascript:alert(1)"],
        "dlr_url": ["not a url", "javascript:alert(1)"],
        "reply_url": ["not a url"],
        "prefix": ["abc", "+44 7"],
        "username": ["x" * 17],
        "password": ["x" * 9],
        "system_type": ["x" * 14],
        "email": ["nope"],
        "priority": ["-1", "abc"],
        "test_delivered_pct": ["150", "-1"],
    }

    def fuzz_forms(self):
        """Take every form that saved fine, change one field to a bad value and send it again.
        The page must refuse it (show the form again), never save it."""
        tried = set()
        for action, fields, via in self.saved_forms:
            names = {k for k, _ in fields}
            for name, bads in self.BAD_INPUT.items():
                if name not in names or (shape(action), name) in tried:
                    continue
                tried.add((shape(action), name))
                for bad in bads:
                    data = {}
                    for k, v in fields:
                        data.setdefault(k, []).append(bad if k == name else v)
                    try:
                        r = self.client.post(action, data)
                    except Exception as e:
                        self.problems.append(Problem("crash on bad input", action, f"{name}={bad!r}: {type(e).__name__}: {str(e)[:120]}", via))
                        break
                    if r.status_code >= 500:
                        self.problems.append(Problem("500 on bad input", action, f"{name}={bad!r}", via))
                        break
                    if r.status_code == 302 and not _refused(r):
                        self.problems.append(Problem("bad input saved", action, f"{name}={bad!r}", via))
                        # put the good value back so the next tries start clean
                        self.client.post(action, {k: [v for kk, v in fields if kk == k] for k in names})
                        break
        return self

    def slow_for_people(self, threshold=0.4, top=15):
        """Report pages over the interaction target without marking them as failures."""
        return sorted(((seconds, url) for seconds, url in self.timings if seconds > threshold),
                      reverse=True)[:top]

    def timing_summary(self):
        lines = ["Slow for people (over 400 ms):"]
        lines += [f"  {seconds * 1000:.0f}ms {url}" for seconds, url in self.slow_for_people()]
        if len(lines) == 1:
            lines.append("  None")
        return "\n".join(lines)

    def report(self, top=15):
        lines = [f"{len(self.seen)} pages, {len(self.shapes)} kinds, {len(self.problems)} problems"]
        lines += [repr(p) for p in self.problems]
        lines += ["slowest:"] + [f"  {t:.2f}s {u}" for t, u in sorted(self.timings, reverse=True)[:top]]
        return "\n".join(lines)
