"""sitecheck: crawl a website and report the technical SEO problems on it.

Standard library only. The crawler takes its fetch function as an argument,
so every rule can be tested without touching the network.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from typing import Callable, Iterable
from urllib.parse import urldefrag, urljoin, urlsplit

__version__ = "0.1.0"

USER_AGENT = f"sitecheck/{__version__}"
TITLE_MAX = 60
DESCRIPTION_MIN = 50
DESCRIPTION_MAX = 160
SLOW_SECONDS = 2.0
THIN_WORDS = 150
PAGE_MAX_CHARS = 500_000

SEVERITIES = ("error", "warning", "notice")


@dataclass(frozen=True)
class Response:
    """What a fetch returned. `status` is 0 when the request never completed."""

    url: str
    status: int
    content_type: str = "text/html"
    body: str = ""
    seconds: float = 0.0
    error: str = ""


@dataclass(frozen=True)
class Issue:
    severity: str
    rule: str
    url: str
    detail: str


@dataclass
class Page:
    """The parts of an HTML document the rules look at."""

    url: str
    title: str | None = None
    description: str | None = None
    canonical: str | None = None
    robots: str = ""
    lang: str | None = None
    viewport: bool = False
    h1: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    images_total: int = 0
    images_without_alt: int = 0
    words: int = 0
    open_graph: set[str] = field(default_factory=set)


Fetch = Callable[[str], Response]


class _PageParser(HTMLParser):
    """Collects the tags the rules need. Text inside script/style is ignored."""

    _SKIP = {"script", "style", "noscript", "template"}

    def __init__(self, page: Page) -> None:
        super().__init__(convert_charrefs=True)
        self.page = page
        self._capture: str | None = None
        self._buffer: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        page = self.page
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag == "html" and a.get("lang", "").strip():
            page.lang = a["lang"].strip()
        elif tag in ("title", "h1") and self._capture is None:
            self._capture, self._buffer = tag, []
        elif tag == "meta":
            name = a.get("name", "").lower()
            content = a.get("content", "").strip()
            if name == "description":
                page.description = content
            elif name == "robots":
                page.robots = content.lower()
            elif name == "viewport":
                page.viewport = True
            prop = a.get("property", "").lower()
            if prop.startswith("og:") and content:
                page.open_graph.add(prop)
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            page.canonical = urljoin(page.url, a.get("href", "").strip())
        elif tag == "a" and a.get("href", "").strip():
            page.links.append(a["href"].strip())
        elif tag == "img":
            page.images_total += 1
            # alt="" is valid for decorative images; only a missing attribute counts.
            if "alt" not in a:
                page.images_without_alt += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag == self._capture:
            text = " ".join("".join(self._buffer).split())
            if tag == "title":
                if self.page.title is None:
                    self.page.title = text
            else:
                self.page.h1.append(text)
            self._capture = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._capture:
            self._buffer.append(data)
        self.page.words += len(data.split())


def parse_page(url: str, html: str) -> Page:
    page = Page(url=url)
    parser = _PageParser(page)
    parser.feed(html)
    parser.close()
    return page


def normalize(url: str) -> str:
    """Drop the fragment and give a bare host a path, so equal pages compare equal."""
    url, _ = urldefrag(url)
    parts = urlsplit(url)
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}{query}"


def internal_links(page: Page, origin: str) -> list[str]:
    """Absolute, de-duplicated http(s) links on the page that stay on `origin`."""
    seen: dict[str, None] = {}
    for href in page.links:
        target = urljoin(page.url, href)
        parts = urlsplit(target)
        if parts.scheme in ("http", "https") and parts.netloc.lower() == origin:
            seen.setdefault(normalize(target))
    return list(seen)


def check_page(page: Page, response: Response) -> list[Issue]:
    """Every rule that can be decided from one page alone."""
    issues: list[Issue] = []

    def add(severity: str, rule: str, detail: str) -> None:
        issues.append(Issue(severity, rule, page.url, detail))

    if not page.title:
        add("error", "title-missing", "No <title> element.")
    elif len(page.title) > TITLE_MAX:
        add("warning", "title-too-long", f"Title is {len(page.title)} characters; search results cut it near {TITLE_MAX}.")

    if not page.description:
        add("warning", "description-missing", "No meta description.")
    elif len(page.description) < DESCRIPTION_MIN:
        add("notice", "description-too-short", f"Meta description is {len(page.description)} characters (aim for {DESCRIPTION_MIN}-{DESCRIPTION_MAX}).")
    elif len(page.description) > DESCRIPTION_MAX:
        add("notice", "description-too-long", f"Meta description is {len(page.description)} characters (aim for {DESCRIPTION_MIN}-{DESCRIPTION_MAX}).")

    if not page.h1:
        add("warning", "h1-missing", "No <h1> heading.")
    elif len(page.h1) > 1:
        add("notice", "h1-multiple", f"{len(page.h1)} <h1> headings; one is clearer.")

    if "noindex" in page.robots:
        add("warning", "noindex", "Page asks search engines not to index it.")
    if page.canonical is None:
        add("notice", "canonical-missing", "No canonical link.")
    elif normalize(page.canonical) != normalize(page.url):
        add("notice", "canonical-elsewhere", f"Canonical points to {page.canonical}.")

    if not page.lang:
        add("notice", "lang-missing", "<html> has no lang attribute.")
    if not page.viewport:
        add("warning", "viewport-missing", "No viewport meta tag; the page will not scale on phones.")
    if page.images_without_alt:
        add("warning", "image-alt-missing", f"{page.images_without_alt} of {page.images_total} images have no alt attribute.")
    if not {"og:title", "og:image"} <= page.open_graph:
        add("notice", "open-graph-incomplete", "Missing og:title or og:image; shared links will look bare.")
    if page.words < THIN_WORDS:
        add("notice", "thin-content", f"Only {page.words} words of text.")
    if len(response.body) > PAGE_MAX_CHARS:
        add("warning", "page-too-large", f"HTML is {len(response.body) // 1000} KB; large pages load slowly on phones.")
    if response.seconds > SLOW_SECONDS:
        add("warning", "slow-response", f"Took {response.seconds:.1f}s to respond.")
    if page.url.startswith("http://"):
        add("warning", "not-https", "Served over plain HTTP.")
    return issues


def check_duplicates(pages: Iterable[Page]) -> list[Issue]:
    """Titles and descriptions shared by more than one page."""
    pages = list(pages)
    issues: list[Issue] = []
    for attr, rule in (("title", "title-duplicate"), ("description", "description-duplicate")):
        counts = Counter(getattr(p, attr) for p in pages if getattr(p, attr))
        for page in pages:
            value = getattr(page, attr)
            if value and counts[value] > 1:
                issues.append(Issue("warning", rule, page.url, f"Same {attr} as {counts[value] - 1} other page(s): {value!r}"))
    return issues


@dataclass
class Report:
    start: str
    pages: list[Page] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    def count(self, severity: str) -> int:
        return sum(1 for issue in self.issues if issue.severity == severity)

    @property
    def score(self) -> int:
        """0-100. Errors cost 10 points, warnings 3, notices 1, averaged per page."""
        if not self.pages:
            return 0
        cost = 10 * self.count("error") + 3 * self.count("warning") + self.count("notice")
        return max(0, round(100 - cost / len(self.pages)))


def crawl(start: str, fetch: Fetch, max_pages: int = 50, allowed: Callable[[str], bool] | None = None, exclude: Iterable[str] = ()) -> Report:
    """Breadth-first crawl of one origin, running every rule along the way."""
    start = normalize(start)
    origin = urlsplit(start).netloc
    report = Report(start=start)
    queue: deque[tuple[str, str]] = deque([(start, "")])
    seen = {start}
    visited: set[str] = set()
    excluded = tuple(exclude)

    while queue and len(report.pages) < max_pages:
        url, referrer = queue.popleft()
        if allowed and not allowed(url):
            report.issues.append(Issue("notice", "blocked-by-robots", url, "robots.txt disallows this URL; skipped."))
            continue
        response = fetch(url)
        where = f" (linked from {referrer})" if referrer else ""
        if response.status == 0:
            report.issues.append(Issue("error", "unreachable", url, f"{response.error or 'Request failed'}{where}."))
            continue
        if response.status >= 400:
            report.issues.append(Issue("error", "broken-link", url, f"HTTP {response.status}{where}."))
            continue
        final = normalize(response.url)
        if final != url:
            report.issues.append(Issue("notice", "redirect", url, f"Redirects to {final}{where}."))
        if urlsplit(final).netloc != origin:
            continue  # redirected off the site
        if final in visited:
            continue  # the redirect landed on a page already audited
        visited.add(final)
        if "html" not in response.content_type:
            continue
        page = parse_page(final, response.body)
        report.pages.append(page)
        report.issues.extend(check_page(page, response))
        for link in internal_links(page, origin):
            if link not in seen and not urlsplit(link).path.startswith(excluded):
                seen.add(link)
                queue.append((link, final))

    report.issues.extend(check_duplicates(report.pages))
    report.issues.sort(key=lambda i: (SEVERITIES.index(i.severity), i.rule, i.url))
    return report


def http_fetch(url: str, timeout: float = 10.0) -> Response:
    """The real fetcher. Never raises: failures come back as a Response."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            content_type = reply.headers.get_content_type()
            raw = reply.read(2_000_000) if "html" in content_type else b""
            charset = reply.headers.get_content_charset() or "utf-8"
            return Response(reply.geturl(), reply.status, content_type, raw.decode(charset, "replace"), time.monotonic() - started)
    except urllib.error.HTTPError as exc:
        return Response(url, exc.code, seconds=time.monotonic() - started)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return Response(url, 0, error=str(getattr(exc, "reason", exc)))


def robots_rule(start: str) -> Callable[[str], bool]:
    """A predicate that honours the site's robots.txt. A missing file allows all."""
    parts = urlsplit(start)
    parser = urllib.robotparser.RobotFileParser(f"{parts.scheme}://{parts.netloc}/robots.txt")
    try:
        parser.read()
    except (urllib.error.URLError, TimeoutError, ValueError):
        return lambda url: True
    return lambda url: parser.can_fetch(USER_AGENT, url)


def to_text(report: Report) -> str:
    lines = [f"{report.start}: {len(report.pages)} pages, score {report.score}/100", ""]
    for severity in SEVERITIES:
        found = [i for i in report.issues if i.severity == severity]
        if not found:
            continue
        lines.append(f"{severity.upper()} ({len(found)})")
        for issue in found:
            lines.append(f"  [{issue.rule}] {issue.url}")
            lines.append(f"      {issue.detail}")
        lines.append("")
    if not report.issues:
        lines.append("No problems found.")
    return "\n".join(lines).rstrip() + "\n"


def to_markdown(report: Report) -> str:
    lines = [
        f"# SEO audit: {report.start}",
        "",
        f"**Score {report.score}/100** across {len(report.pages)} pages: "
        f"{report.count('error')} errors, {report.count('warning')} warnings, {report.count('notice')} notices.",
        "",
        "| Severity | Rule | URL | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for issue in report.issues:
        detail = issue.detail.replace("|", "\\|")
        lines.append(f"| {issue.severity} | `{issue.rule}` | {issue.url} | {detail} |")
    return "\n".join(lines) + "\n"


def to_json(report: Report) -> str:
    return json.dumps(
        {
            "start": report.start,
            "pages": len(report.pages),
            "score": report.score,
            "counts": {s: report.count(s) for s in SEVERITIES},
            "rules": dict(sorted(Counter(i.rule for i in report.issues).items())),
            "issues": [asdict(i) for i in report.issues],
        },
        indent=2,
    )


FORMATS = {"text": to_text, "markdown": to_markdown, "json": to_json}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sitecheck", description="Crawl a site and report technical SEO problems.")
    parser.add_argument("url", help="where to start, e.g. https://example.com")
    parser.add_argument("--max-pages", type=int, default=50, help="stop after this many pages (default 50)")
    parser.add_argument("--format", choices=FORMATS, default="text")
    parser.add_argument("--fail-on", choices=SEVERITIES, default="error", help="exit 1 if anything this severe or worse is found (default error)")
    parser.add_argument("--ignore-robots", action="store_true", help="crawl URLs that robots.txt disallows")
    parser.add_argument("--exclude", action="append", default=[], metavar="PATH", help="skip URLs whose path starts with PATH (repeatable)")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    url = args.url if "://" in args.url else f"https://{args.url}"
    allowed = None if args.ignore_robots else robots_rule(url)
    report = crawl(url, http_fetch, args.max_pages, allowed, args.exclude)
    sys.stdout.write(FORMATS[args.format](report))

    failing = SEVERITIES[: SEVERITIES.index(args.fail_on) + 1]
    return 1 if any(report.count(s) for s in failing) else 0


if __name__ == "__main__":
    raise SystemExit(main())
