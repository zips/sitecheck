import json

import sitecheck
from sitecheck import Response, check_page, crawl, parse_page

GOOD = """<!doctype html><html lang="en"><head>
<title>Handmade oak tables</title>
<meta name="description" content="Solid oak dining tables built to order in our workshop, delivered in six weeks.">
<meta name="viewport" content="width=device-width">
<meta property="og:title" content="Oak tables"><meta property="og:image" content="/t.jpg">
<link rel="canonical" href="https://shop.test/">
</head><body><h1>Oak tables</h1><img src="a.jpg" alt="table">
<p>{words}</p><a href="/about">About</a><a href="/missing">Gone</a>
<a href="https://elsewhere.test/">Out</a><a href="#top">Top</a></body></html>""".format(words="wood " * 200)

BARE = "<html><body><img src=x.png><script>var hidden = 'not counted';</script></body></html>"


def site(pages):
    """A fake fetcher serving `pages` (url -> html or status) and recording calls."""
    calls = []

    def fetch(url):
        calls.append(url)
        value = pages.get(url, 404)
        if isinstance(value, int):
            return Response(url, value)
        return Response(url, 200, body=value)

    fetch.calls = calls
    return fetch


def rules(issues):
    return {issue.rule for issue in issues}


def test_clean_page_has_no_issues():
    page = parse_page("https://shop.test/", GOOD)
    assert check_page(page, Response("https://shop.test/", 200)) == []


def test_parser_reads_the_head_and_skips_script_text():
    page = parse_page("https://shop.test/", GOOD)
    assert page.title == "Handmade oak tables"
    assert page.lang == "en" and page.viewport
    assert page.h1 == ["Oak tables"]
    assert parse_page("https://shop.test/x", BARE).words == 0


def test_bare_page_trips_the_expected_rules():
    page = parse_page("http://shop.test/x", BARE)
    found = rules(check_page(page, Response("http://shop.test/x", 200, seconds=3.2)))
    assert {
        "title-missing", "description-missing", "h1-missing", "viewport-missing",
        "image-alt-missing", "lang-missing", "canonical-missing", "thin-content",
        "slow-response", "not-https", "open-graph-incomplete",
    } == found


def test_empty_alt_is_allowed():
    page = parse_page("https://shop.test/", '<img src="a.png" alt="">')
    assert page.images_without_alt == 0


def test_long_title_and_noindex():
    html = f"<title>{'x' * 80}</title><meta name='robots' content='NOINDEX, follow'>"
    found = rules(check_page(parse_page("https://shop.test/", html), Response("https://shop.test/", 200)))
    assert {"title-too-long", "noindex"} <= found


def test_crawl_follows_internal_links_only_and_reports_broken_ones():
    fetch = site({"https://shop.test/": GOOD, "https://shop.test/about": GOOD})
    report = crawl("https://shop.test", fetch)
    assert fetch.calls == ["https://shop.test/", "https://shop.test/about", "https://shop.test/missing"]
    broken = [i for i in report.issues if i.rule == "broken-link"]
    assert [i.url for i in broken] == ["https://shop.test/missing"]
    assert "linked from https://shop.test/" in broken[0].detail


def test_crawl_flags_duplicate_titles_and_canonical_elsewhere():
    report = crawl("https://shop.test/", site({"https://shop.test/": GOOD, "https://shop.test/about": GOOD}))
    found = rules(report.issues)
    assert "title-duplicate" in found and "description-duplicate" in found
    assert [i.url for i in report.issues if i.rule == "canonical-elsewhere"] == ["https://shop.test/about"]


def test_redirects_are_reported_and_the_target_is_audited_once():
    def fetch(url):
        if url.endswith("/old"):
            return Response("https://shop.test/about", 200, body=GOOD)
        return site({"https://shop.test/": GOOD.replace("/missing", "/old"), "https://shop.test/about": GOOD.replace("/missing", "/old")})(url)

    report = crawl("https://shop.test/", fetch)
    redirects = [i for i in report.issues if i.rule == "redirect"]
    assert [i.url for i in redirects] == ["https://shop.test/old"]
    assert "Redirects to https://shop.test/about" in redirects[0].detail
    assert [p.url for p in report.pages] == ["https://shop.test/", "https://shop.test/about"]


def test_excluded_paths_are_never_fetched():
    fetch = site({"https://shop.test/": GOOD, "https://shop.test/about": GOOD})
    report = crawl("https://shop.test/", fetch, exclude=["/miss", "/abo"])
    assert fetch.calls == ["https://shop.test/"] and len(report.pages) == 1


def test_very_large_html_is_flagged():
    html = GOOD.replace("</body>", "<!-- " + "x" * 600_000 + " --></body>")
    found = rules(check_page(parse_page("https://shop.test/", html), Response("https://shop.test/", 200, body=html)))
    assert found == {"page-too-large"}


def test_crawl_stops_at_max_pages():
    pages = {f"https://shop.test/{n}": f'<a href="/{n + 1}">next</a>' for n in range(20)}
    pages["https://shop.test/"] = '<a href="/0">start</a>'
    assert len(crawl("https://shop.test/", site(pages), max_pages=5).pages) == 5


def test_crawl_respects_the_robots_predicate():
    fetch = site({"https://shop.test/": GOOD, "https://shop.test/about": GOOD})
    report = crawl("https://shop.test/", fetch, allowed=lambda url: "about" not in url)
    assert "https://shop.test/about" not in fetch.calls
    assert "blocked-by-robots" in rules(report.issues)


def test_unreachable_start_is_an_error_and_scores_zero():
    report = crawl("https://down.test/", lambda url: Response(url, 0, error="timed out"))
    assert rules(report.issues) == {"unreachable"} and report.score == 0


def test_issues_are_sorted_most_severe_first():
    report = crawl("https://shop.test/", site({"https://shop.test/": GOOD}))
    order = [sitecheck.SEVERITIES.index(i.severity) for i in report.issues]
    assert order == sorted(order)


def test_output_formats():
    report = crawl("https://shop.test/", site({"https://shop.test/": GOOD, "https://shop.test/about": BARE}))
    data = json.loads(sitecheck.to_json(report))
    assert data["pages"] == 2 and data["counts"]["error"] == report.count("error")
    assert len(data["issues"]) == len(report.issues)
    assert data["rules"]["title-missing"] == 1 and sum(data["rules"].values()) == len(report.issues)
    assert sitecheck.to_markdown(report).count("\n| ") == len(report.issues) + 2  # header and divider rows
    assert "ERROR (" in sitecheck.to_text(report)


def test_main_exit_code_follows_fail_on(monkeypatch, capsys):
    monkeypatch.setattr(sitecheck, "http_fetch", site({"https://shop.test/": GOOD.replace('<a href="/missing">Gone</a>', "").replace('<a href="/about">About</a>', "")}))
    monkeypatch.setattr(sitecheck, "robots_rule", lambda url: lambda u: True)
    assert sitecheck.main(["shop.test"]) == 0
    assert "No problems found." in capsys.readouterr().out
    monkeypatch.setattr(sitecheck, "http_fetch", site({"https://shop.test/": BARE}))
    assert sitecheck.main(["shop.test", "--fail-on", "warning"]) == 1
