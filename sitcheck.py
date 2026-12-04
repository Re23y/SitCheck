# Usage examples:
#   python checker.py -i sites.csv
#   python checker.py -i sites.csv -o report.md
#   python checker.py -i sites.csv --no-links --format csv -o uptime csv
#   python checker.py --help

import argparse
import csv
import io
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from dataclasses import asdict, dataclass, field
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

VERSION = "1.0"
HEADERS = {"User-Agent": f"sitcheck/{VERSION}"}

# Settings
# main() can change these with the values given on the command line
DELAY   = .5    # minimum seconds between two requests to the same website
TIMEOUT = 10    # seconds to wait for a response
RETRIES = 1     # extra attempts before a site counts as down

# Singular session for the whole run. Speeds up repeat requests.
session = requests.Session()
session.headers.update(HEADERS)

# Multi-threaded, so shared data needs a lock.
lock = threading.Lock()
last_request    = {}            # website -> time of last request
site_locks      = {}            # website -> a lock, to wait our turn
print_lock = threading.Lock()   # stops the spinner and progress messages printing over each other

# Words that bot-protection pages use.
CHALLENGE_MARKERS = ("one moment, please", "just a moment...", "checking your browser",
                     "please wait while your request is being verified", "verify you are human")

# Used to find possible URL column in inputted CSV file
URL_COLUMN_NAMES = ("url", "urls", "website", "site", "address", "link", "domain")

@dataclass
class SiteResult:
    row:        int                                 # row number in the CSV
    url:        str
    status:     str = ""                            # UP, DOWN, ERROR, BLOCKED, or INVALID
    code:       int | None = None                   # HTTP status code
    seconds:    float | None = None                 # response time
    slow:       bool = False
    final_url:  str = ""
    redirects:  list = field(default_factory=list)
    links:      list = field(default_factory=list)  # LinkResult for every link checked
    notes:      list = field(default_factory=list)

    def count(self, status):
        """How many links have the given status."""
        return sum(1 for link in self.links if link.status == status)

    @property
    def has_issue(self):
        """True if this site needs attention."""
        return self.status != "UP" or self.slow or self.count("BROKEN") > 0 or self.count("ERROR") > 0

@dataclass
class LinkResult:
    url:        str
    status:     str                 # OK, BROKEN, BLOCKED, or ERROR
    code:       int | None = None
    reason:     str = ""
    text:       str = ""            # text on the page

def read_urls(filename, column=None):
    """Return a list of (row number, address) pairs from a CSV file."""
    with open(filename, newline="", encoding="utf-8-sig") as file:
        rows = [row for row in csv.reader(file) if any(cell.strip() for cell in row)]
    if not rows:
        return []

    header = [cell.strip().lower() for cell in rows[0]]
    if column:
        if column.lower() not in header:
            raise ValueError(f"no column called '{column}'. Columns found: {', '.join(rows[0])}")
        index, first_data_row = header.index(column.lower()), 1
    else:
        index, first_data_row = 0, 0
        for name in URL_COLUMN_NAMES:
            if name in header:
                index, first_data_row = header.index(name), 1
                break
        else:
            # No known column name: the first row is a header only if it looks like a word
            if not re.search(r"[./:]", rows[0][0]):
                first_data_row = 1

    urls = []
    for number, row in enumerate(rows[first_data_row:], start=first_data_row + 1):
        if row[0].strip().startswith("#"):
            continue
        value = row[index].strip() if index < len(row) else ""
        if value:
            urls.append((number, value))
    return urls

def validate_url(value):
    """Return (is_valid, cleaned_url, message)"""
    if " " in value:
        return False, value, "contains spaces"
    message = ""
    if "://" not in value:
        value = "https://" + value
        message = "no http:// or https:// given, so https:// was assumed"
    parts = urlparse(value)
    if parts.scheme not in ("http", "https"):
        return False, value, f"'{parts.scheme}://' is not a web address (use http or https)"
    if not parts.hostname:
        return False, value, "no domain name"
    return True, value, message

def explain_error(error):
    """Turn a request exception into a readable reason"""
    text = str(error)
    if isinstance(error, requests.exceptions.Timeout):
        return "no response in time (timeout)"
    if isinstance(error, requests.exceptions.SSLError):
        return "SSL/certificate problem"
    if re.search(r"Name or service not known|getaddrinfo failed|nodename nor servname|NameResolution", text):
        return "the domain name does not exist (DNS failure)"
    if "Connection refused" in text or "actively refused" in text:
        return "connection refused (nothing is answering on that address)"
    if isinstance(error, requests.exceptions.ConnectionError):
        return "could not connect"
    return type(error).__name__

def is_challenge(html):
    """True if the page matches our bot-protection markers."""
    start_of_page = html[:20000].lower()
    return any(marker in start_of_page for marker in CHALLENGE_MARKERS)

def wait_your_turn(url):
    """Pause if we contacted this website less than DELAY seconds ago."""
    host = urlparse(url).hostname
    with lock:
        site_lock = site_locks.setdefault(host, threading.Lock())
    with site_lock:
        wait = DELAY - (time.monotonic() - last_request.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        last_request[host] = time.monotonic()

def fetch(url):
    """GET a page, trying again if it fails. Returns (response, error_message)."""
    message = ""
    for attempt in range (RETRIES + 1):
        try:
            wait_your_turn(url)
            return session.get(url, timeout=TIMEOUT), ""
        except requests.exceptions.RequestException as error:
            message = explain_error(error)
            if attempt < RETRIES:
                time.sleep(1)
    return None, message

link_cache = {}     # link address -> LinkResult, so each link is only run once

def check_link(link):
    """Check one link and return a LinkResult describing it."""
    with lock:
        if link in link_cache:
            return link_cache[link]
    try:
        wait_your_turn(link)
        response = session.head(link, timeout=TIMEOUT, allow_redirects=True)
        if response.status_code >= 400:
            wait_your_turn(link)
            response = session.get(link, timeout=TIMEOUT)
        code = response.status_code
        if code < 400:
            result = LinkResult(link, "OK", code)
        elif code in (401, 403, 429) or is_challenge(response.text):
            result = LinkResult(link, "BLOCKED", code, "refused the automated check - try it in a browser")
        else:
            result = LinkResult(link, "BROKEN", code, "not found" if code == 404 else "error page")
    except requests.exceptions.RequestException as error:
        reason = explain_error(error)
        # if it "does not exist" the domain is definitely broken otherwise might just be temporary
        status = "BROKEN" if "does not exist" in reason else "ERROR"
        result = LinkResult(link, status, None, reason)

    with lock:
        link_cache[link] = result
    return result

def find_links(soup, page_url, internal_only):
    """Return a list of (address, link text) for every real link on the page."""
    site = urlparse(page_url).hostname
    found = {}
    for tag in soup.find_all("a", href=True):
        link = urljoin(page_url, tag["href"]).split("#")[0]
        if not link.startswith("http"):
            continue    # mailto:, tel:, javascript:, etc...
        if "/cdn-cgi/l/email-protection" in link:
            continue    # it's a Cloudflare hidden email link
        if internal_only and urlparse(link).hostname != site:
            continue    # not an internal link
        if link not in found:
            found[link] = tag.get_text(" ", strip=True)[:60]
    return list(found.items())

def check_site(row, value, slow_limit, max_links=100, internal_only=False, check_links=True):
    """Check one website and return a SiteResult"""
    valid, url, message = validate_url(value)
    result = SiteResult(row=row, url=url)
    if message:
        result.notes.append(message)
    if not valid:
        result.status = "INVALID"
        return result

    response, error = fetch(url)
    if response is None and message.startswith("no http"):
        # https:// was added by the tool but failed, so try with plain http
        http_url = "http://" + url[len("https://"):]
        response, _ = fetch(http_url)
        if response is not None:
            result.url = http_url
            result.notes.append("https:// didn't work, but http:// did")
    if response is None:
        result.status = "DOWN"
        result.notes.append(error)
        return result

    result.code = response.status_code
    result.seconds = response.elapsed.total_seconds()
    result.final_url = response.url
    result.redirects = [f"{step.status_code} {step.url}" for step in response.history]

    if is_challenge(response.text) or response.status_code in (403, 429):
        result.status = "BLOCKED"
        result.notes.append("bot protection or access refused - check in a browser")
        return result
    if response.status_code >= 500:
        result.status = "DOWN"
        result.notes.append(f"server error {response.status_code}")
        return result
    if response.status_code >= 400:
        result.status = "ERROR"
        result.notes.append(f"the page returned {response.status_code}")
        return result

    result.status = "UP"
    result.slow = result.seconds > slow_limit
    if not check_links:
        return result

    soup = BeautifulSoup(response.text, "html.parser")
    links = find_links(soup, result.final_url, internal_only)
    if max_links and len(links) > max_links:
        result.notes.append(f"only the first {max_links} of {len(links)} links were checked")
        links = links[:max_links]

    for link, text, in links:
        link_result = check_link(link)
        result.links.append(LinkResult(link_result.url, link_result.status, link_result.code,
                                       link_result.reason, text))
    return result

# --- Reporting ---

COLOURS = {"UP": "32", "BLOCKED": "33", "INVALID": "33"}

def coloured(status, use_colour):
    """Wrap a status in an ANSI colour code, e.g. green for UP (only in a terminal)."""
    if not use_colour:
        return status
    return f"\033[{COLOURS.get(status, '31')}m{status}\033[0m"

def summary(results):
    counts = Counter(r.status for r in results)
    return {
        "sites": len(results), "up": counts["UP"], "down": counts["DOWN"], "error": counts["ERROR"],
        "blocked": counts["BLOCKED"], "invalid": counts["INVALID"], "slow": sum(r.slow for r in results),
        "links_checked": sum(len(r.links) for r in results),
        "links_broken": sum(r.count("BROKEN") for r in results),
        "links_error": sum(r.count("ERROR") for r in results),
        "links_blocked": sum(r.count("BLOCKED") for r in results),
    }

def render_text(results, use_colour=False):
    """Turn a list of SiteResults into a readable report."""
    s = summary(results)
    lines = [
        "WEBSITE CHECK REPORT",
        f"Sites: {s['sites']}  UP: {s['up']}  DOWN: {s['down']}  ERROR: {s['error']}  "
        f"BLOCKED: {s['blocked']}  INVALID: {s['invalid']}  SLOW: {s['slow']}",
        f"Links checked: {s['links_checked']}  broken: {s['links_broken']}  "
        f"errors: {s['links_error']}  blocked: {s['links_blocked']}",
        "",
    ]
    for r in results:
        time_text = f"{r.seconds:.2f}s" if r.seconds is not None else "-"
        # colour the word first, THEN pad it: "UP      " (with spaces) would not be found in COLOURS
        status = coloured(r.status, use_colour) + " " * (8 - len(r.status))
        lines.append(f"row {r.row:<3} {status} {str(r.code or '-'):>4}  {time_text:>7}  {r.url}")
        if r.slow:
            lines.append("             SLOW response")
        for step in r.redirects:
            lines.append(f"             redirect: {step}")
        for link in r.links:
            if link.status in ("BROKEN", "ERROR"):
                lines.append(f"             {link.status} LINK: {link.url} ({link.code or link.reason})"
                             + (f" - link text '{link.text}'" if link.text else ""))
        blocked = [link.url for link in r.links if link.status == "BLOCKED"]
        if blocked:
            lines.append(f"             {len(blocked)} link(s) refused the automated check: {', '.join(blocked)}")
        for note in r.notes:
            lines.append(f"             note: {note}")
    problems = sum(r.has_issue for r in results)
    lines += ["", f"{problems} of {len(results)} site(s) need attention." if problems else "No problems found."]
    return "\n".join(lines) + "\n"

def render_markdown(results):
    s = summary(results)
    lines = ["# Website Check Report", "",
             "| Sites | Up | Down | Error | Blocked | Invalid | Slow | Links Checked | Broken Links |",
             "| ----- | -- | ---- | ----- | ------- | ------- | ---- | ----- ------- | ------ ----- |",
             f"| {s['sites']} | {s['up']} | {s['down']} | {s['error']} | {s['blocked']} | {s['invalid']} "
             f"| {s['slow']} | {s['links_checked']} | {s['links_broken']} |", "",
             "| Row | Address | Status | Code | Response time | Broken links | Notes |",
             "| --- | ------- | ------ | ---- | -------- ---- | ------ ----- | ----- |"]
    for r in results:
        time_text = f"{r.seconds:.2f}s" if r.seconds is not None else "-"
        broken = "<br>".join(f"{l.url} ({l.code or l.reason})" for l in r.links if l.status in ("BROKEN", "ERROR"))
        lines.append(f"| {r.row} | {r.url} | {r.status}{' (slow)' if r.slow else ''} | {r.code or '-'} "
                     f"| {time_text} | {broken or '-'} | {'; '.join(r.notes) or '-'} |")
    return "\n".join(lines) + "\n"

def render_json(results):
    data = {"summary": summary(results),
            "results": [{**asdict(r), "has_issue": r.has_issue} for r in results]}
    return json.dumps(data, indent = 2)

def render_csv(results):
    buffer = io.StringIO()      # write the CSV into a string instead of a file
    writer = csv.writer(buffer)
    writer.writerow(["row", "url", "status", "code", "seconds", "slow", "links_checked",
                     "links_broken", "broken_links", "notes"])
    for r in results:
        broken = " ".join(l.url for l in r.links if l.status in ("BROKEN", "ERROR"))
        writer.writerow([r.row, r.url, r.status, r.code or "", r.seconds or "", "yes" if r.slow else "no",
                         len(r.links), r.count("BROKEN"), broken, "; ".join(r.notes)])
    return buffer.getvalue()

RENDERERS = {"text": render_text, "md": render_markdown, "json": render_json, "csv": render_csv}

def choose_format(args):
    """Use --format if given, otherwise guess from the output file's extension."""
    if args.format:
        return args.format
    extension = os.path.splitext(args.output or "")[1].lower()
    return {".md": "md", ".json": "json", ".csv": "csv"}.get(extension, "text")

# --- Banner and Spinner ---

BANNER = r"""
 ____ ___ _____ ____ _   _ _____ ____ _  __
/ ___|_ _|_   _/ ___| | | | ____/ ___| |/ /
\___ \| |  | || |   | |_| |  _|| |   | ' /
 ___) | |  | || |___|  _  | |__| |___| . \
|____/___| |_| \____|_| |_|_____\____|_|\_\ v{version}
 downtime  | response time  | broken links
"""

def show_banner(use_colour):
    """Print the banner to stderr, so it never ends up in a report."""
    text = BANNER.format(version=VERSION)
    if use_colour:
        text = f"\033[36m{text}\033[0m"
    print(text, file=sys.stderr)

class Spinner:
    FRAMES = "|/-\\"

    def __init__(self, total, enabled):
        self.total = total
        self.done = 0
        self.enabled = enabled
        self.started = time.monotonic()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._spin, daemon=True)
        self.width = 0

    def _draw(self, text):
        sys.stderr.write("\r" + text.ljust(self.width))
        sys.stderr.flush()
        self.width = len(text)

    def _clear(self):
        sys.stderr.write("\r" + " " * self.width + "\r")
        sys.stderr.flush()
        self.width = 0

    def _spin(self):
        frame = 0
        while not self.stop_event.wait(0.1):
            seconds = time.monotonic() - self.started
            with print_lock:
                self._draw(f"{self.FRAMES[frame % len(self.FRAMES)]} Checking websites..."
                           f"{self.done}/{self.total} done ({seconds:.1f}s)")
            frame += 1

    def start(self):
        if self.enabled:
            self.thread.start()

    def message(self, text):
        """Print a progress message above the spinner line."""
        with print_lock:
            if self.enabled:
                self._clear()             # remove the spinner, print the message, and the
            print(text, file=sys.stderr, flush=True)   # next frame redraws it underneath

    def site_finished(self, text):
        with print_lock:
            self.done += 1
        self.message(text)

    def stop(self):
        self.stop_event.set()
        if self.enabled:
            self.thread.join()            # wait for the spinner thread to finish
            with print_lock:
                self._clear()

# --- Command Line ---

def build_parser():
    parser = argparse.ArgumentParser(
        prog="sitcheck",
        description="Check websites listed in a CSV file for downtime, slow responses, and broken links.",
        epilog="Exit codes: 0 = no problems, 1 = problems found, 2 = input error.")
    parser.add_argument("-i", "--input", required=True, help="CSV file containing the website addresses")
    parser.add_argument("-c", "--column", help="name of the column with the addresses (default: found automatically)")
    parser.add_argument("-o", "--output", help="save the report to this file (.txt, .md, .json or .csv)")
    parser.add_argument("-f", "--format", choices=sorted(RENDERERS), help="report format (default: from the file extension)")
    parser.add_argument("--slow", type=float, default=3.0, help="seconds before a site counts as slow (default 3)")
    parser.add_argument("-t", "--timeout", type=float, default=10, help="seconds to wait for a response (default 10)")
    parser.add_argument("-r", "--retries", type=int, default=1, help="extra attempts before a site counts as down (default 1)")
    parser.add_argument("--no-links", action="store_true", help="skip the link checks (faster)")
    parser.add_argument("--max-links", type=int, default=100, help="most links to check per site, 0 = all (default 100)")
    parser.add_argument("--internal-only", action="store_true", help="only check links to the same website")
    parser.add_argument("-d", "--delay", type=float, default=0.5, help="seconds between requests to the same website (default 0.5)")
    parser.add_argument("-w", "--workers", type=int, default=4, help="how many websites to check at the same time (default 4)")
    parser.add_argument("-q", "--quiet", action="store_true", help="don't show progress messages")
    parser.add_argument("--no-colour", action="store_true", help="plain text, no colours")
    parser.add_argument("--no-banner", action="store_true", help="don't show the banner")
    parser.add_argument("-V", "--version", action="version", version=f"checker {VERSION}")
    return parser

def main():
    global DELAY, TIMEOUT, RETRIES
    args = build_parser().parse_args()

    # Check the options make sense before doing anything
    if args.slow <= 0 or args.timeout <= 0 or args.delay < 0 or args.retries < 0 or args.workers < 1 or args.max_links < 0:
        print("error: --slow and --timeout must be above 0, --workers at least 1, "
              "and --delay, --retries and --max-links can't be negative", file=sys.stderr)
        return 2
    DELAY, TIMEOUT, RETRIES = args.delay, args.timeout, args.retries
    use_colour = sys.stdout.isatty() and not args.no_colour   # colours only in a real terminal
    if not args.quiet and not args.no_banner:
        show_banner(use_colour and sys.stderr.isatty())

    def progress(message):
        """Progress goes to stderr, so it never ends up mixed into a saved or piped report."""
        if not args.quiet:
            print(message, file=sys.stderr, flush=True)

    try:
        entries = read_urls(args.input, args.column)
    except (OSError, ValueError, UnicodeDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not entries:
        print("error: no website addresses found in the file", file=sys.stderr)
        return 2

    # The spinner only animates in a real terminal (not when output is redirected or in --quiet mode)
    spinner = Spinner(len(entries), enabled=sys.stderr.isatty() and not args.quiet)

    def check_and_report(entry):
        row, value = entry
        result = check_site(row, value, args.slow, args.max_links, args.internal_only, not args.no_links)
        if not args.quiet:
            spinner.site_finished(f"  checked row {row}: {coloured(result.status, use_colour)} {result.url}")
        return result

    progress(f"Checking {len(entries)} websites, {args.workers} at a time ...")
    started = time.monotonic()
    spinner.start()
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            results = list(pool.map(check_and_report, entries))   # results stay in CSV order
    finally:
        spinner.stop()            # always remove the spinner line, even if something goes wrong
    progress(f"Finished in {time.monotonic() - started:.1f} seconds\n")

    report_format = choose_format(args)
    if args.output:
        report = RENDERERS[report_format](results)            # files never get colour codes
        with open(args.output, "w", encoding="utf-8", newline="") as file:
            file.write(report)
        progress(f"Report saved to {args.output} ({report_format})")
        if not args.quiet:
            print(render_text(results, use_colour))           # still show the summary on screen
    elif report_format == "text":
        print(render_text(results, use_colour))
    else:
        print(RENDERERS[report_format](results))

    # Exit code: 0 if everything is fine, 1 if any site needs attention
    return 1 if any(r.has_issue for r in results) else 0

if __name__ == "__main__":
    sys.exit(main())