# sitecheck

[![CI](https://github.com/zips/sitecheck/actions/workflows/ci.yml/badge.svg)](https://github.com/zips/sitecheck/actions/workflows/ci.yml)

Crawl a website and get a list of the technical SEO problems on it, most severe first.
One Python file, no dependencies, runs in CI.

The report looks like this:

```console
$ sitecheck https://example.com --max-pages 25
https://example.com/: 25 pages, score 84/100

ERROR (2)
  [broken-link] https://example.com/pricing-old
      HTTP 404 (linked from https://example.com/).
  [title-missing] https://example.com/blog/draft
      No <title> element.

WARNING (3)
  [image-alt-missing] https://example.com/about
      4 of 11 images have no alt attribute.
  ...
```

## Install

```bash
pip install git+https://github.com/zips/sitecheck
```

Python 3.10 or newer.

## Use

```bash
sitecheck example.com                         # text report, exit 1 on errors
sitecheck example.com --format markdown > audit.md
sitecheck example.com --format json | jq .score
sitecheck example.com --format json | jq .rules   # how many times each rule fired
sitecheck example.com --fail-on warning       # stricter gate for CI
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--max-pages N` | 50 | Stop after N pages |
| `--format` | `text` | `text`, `markdown` or `json` |
| `--fail-on` | `error` | Exit 1 if anything this severe or worse is found |
| `--ignore-robots` | off | Crawl URLs that `robots.txt` disallows |
| `--exclude PATH` | none | Skip URLs whose path starts with PATH; repeatable |

The crawl stays on the starting host, follows links breadth-first, and obeys `robots.txt` unless told otherwise.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Nothing at or above the `--fail-on` severity was found |
| 1 | At least one issue at or above the `--fail-on` severity |
| 2 | The arguments were wrong |

## What it checks

| Severity | Rules |
| --- | --- |
| error | `broken-link`, `unreachable`, `title-missing` |
| warning | `title-too-long`, `title-duplicate`, `description-missing`, `description-duplicate`, `h1-missing`, `noindex`, `viewport-missing`, `image-alt-missing`, `slow-response`, `page-too-large`, `not-https` |
| notice | `description-too-short`, `description-too-long`, `h1-multiple`, `canonical-missing`, `canonical-elsewhere`, `lang-missing`, `open-graph-incomplete`, `thin-content`, `redirect`, `blocked-by-robots` |

The score starts at 100 and loses 10 points per error, 3 per warning and 1 per notice, averaged over the pages crawled.

## As a library

```python
from sitecheck import crawl, http_fetch

report = crawl("https://example.com", http_fetch, max_pages=20)
for issue in report.issues:
    print(issue.severity, issue.rule, issue.url)
```

`crawl` takes the fetch function as an argument, so the tests run against an in-memory site and never open a socket.

## Limits

- It reads the HTML the server sends. Content rendered by JavaScript in the browser is not seen.
- Only links to the same host are checked; outbound links are not followed.
- Requests are sequential, which is polite but slow on large sites.

## Develop

```bash
pip install -e ".[dev]"
pytest
```

MIT licensed.
