import argparse
import csv
import hashlib
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser
import re
import regex
import requests
import tldextract
from bs4 import BeautifulSoup

BASE = Path.cwd().resolve()
DB_PATH = BASE / "crawler_data.sqlite3"
SHARED_LOCKS = BASE / "shared_domain_locks"
SHARED_LOCKS.mkdir(exist_ok=True)
REQUEST_DELAY = 1.1
REQUEST_TIMEOUT = 5
MAX_REDIRECTS = 5
BOT_NAME = "AUEBStudentCrawler"
extractor = tldextract.TLDExtract(suffix_list_urls=())
session = requests.Session()
session.headers.update({"User-Agent": f"{BOT_NAME}/1.0 (university research project)"})
robots_cache = {}

def normalize_url(url):
    """
    Remove the fragment and accept only HTTP or HTTPS.
    """
    try:
        url, _ = urldefrag(url.strip())
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return None
        if not parts.hostname:
            return None
        # Do not crawl URLs containing credentials
        if parts.username or parts.password:
            return None
        return url
    except ValueError:
        return None


def get_domain(url):
    """
    Example:
    www.news.gr -> news.gr
    blog.news.gr -> news.gr
    """
    try:
        hostname = urlsplit(url).hostname
        if not hostname:
            return None
        extracted = extractor(hostname)
        if not extracted.domain or not extracted.suffix:
            return None
        return (
            f"{extracted.domain}.{extracted.suffix}"
            .lower()
        )
    except ValueError:
        return None


def get_origin(url):
    """
    Example:
    https://www.example.gr/page
    -> https://www.example.gr
    """
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def is_priority(url):
    """
    Priority for links containing:
    - gr between delimiters
    - hellas
    - greece
    """
    lower_url = url.lower()
    if "hellas" in lower_url or "greece" in lower_url:
        return True
    if re.search(
        r"(^|[^a-z0-9])gr([^a-z0-9]|$)",
        lower_url,
    ):
        return True
    return False


@contextmanager
def domain_lock(domain):
    """Lock one domain across all cooperating processes on this computer."""
    key = hashlib.sha256(domain.encode("utf-8")).hexdigest()
    lock_path = SHARED_LOCKS / (key + ".lock")
    state_path = SHARED_LOCKS / (key + ".time")
    with open(lock_path, "a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"0")
                lock_file.flush()
            while True:
                try:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield state_path
        finally:
            if os.name == "nt":
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def send_one_request(url):
    domain = get_domain(url)
    if domain is None:
        raise ValueError(f"Invalid domain: {url}")
    # Hold the domain lock through the request to avoid overlapping requests.
    with domain_lock(domain) as state_path:
        try:
            last_time = float(state_path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            last_time = 0.0
        remaining = REQUEST_DELAY - (time.time() - last_time)
        if remaining > 0:
            time.sleep(remaining)
        state_path.write_text(str(time.time()), encoding="ascii")
        return session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=False)


def get_robots_rules(url):
    """
    Load robots.txt for the exact scheme and host.
    Returns:
        (parser, status)
    Status values:
        available
        absent
        unavailable
    """
    origin = get_origin(url)
    if origin in robots_cache:
        return robots_cache[origin]
    robots_url = origin + "/robots.txt"
    try:
        response = send_one_request(robots_url)
        # Do not automatically follow a robots.txt redirect:
        # it would require separate checks and rate limiting.
        if 300 <= response.status_code < 400:
            outcome = (None, "unavailable: robots redirect")
        elif response.status_code == 404:
            outcome = (None, "absent")
        elif 200 <= response.status_code < 300:
            parser = RobotFileParser()
            parser.set_url(robots_url)
            parser.parse(response.text.splitlines())
            outcome = (parser, "available")
        else:
            outcome = (
                None,
                f"unavailable: HTTP {response.status_code}",
            )
    except requests.RequestException as error:
        outcome = (
            None,
            f"unavailable: {type(error).__name__}",
        )
    robots_cache[origin] = outcome
    return outcome


def allowed_by_robots(url):
    parser, status = get_robots_rules(url)
    if status == "absent":
        return True, "robots.txt not found (404)"
    if parser is None:
        return False, status
    if parser.can_fetch(BOT_NAME, url):
        return True, "allowed"
    return False, "disallowed by robots.txt"


def get_page_text_and_links(html, page_url):
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for element in soup.find_all("a", href=True):
        try:
            absolute_url = normalize_url(urljoin(page_url, element["href"]))
            if absolute_url is not None:
                links.append(absolute_url)
        except ValueError:
            # Skip malformed hyperlinks without interrupting the crawl.
            continue
    for element in soup(
        ["script", "style", "noscript", "template"]
    ):
        element.decompose()
    text = soup.get_text(separator=" ", strip=True)
    return text, links


def greek_percentage(text):
    words = regex.findall(r"\p{L}+", text)
    if not words:
        return None
    greek_count = 0
    for word in words:
        if regex.fullmatch(
            r"[\u0370-\u03FF\u1F00-\u1FFF]+",
            word,
        ):
            greek_count += 1
    return 100 * greek_count / len(words)


def fetch_page(start_url):
    current_url = start_url
    original_domain = get_domain(start_url)
    for _ in range(MAX_REDIRECTS + 1):
        if get_domain(current_url) != original_domain:
            return None, current_url, "redirect to another domain"
        allowed, reason = allowed_by_robots(current_url)
        if not allowed:
            return None, current_url, reason
        try:
            response = send_one_request(current_url)
        except requests.RequestException as error:
            return None, current_url, f"request error: {type(error).__name__}"
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("Location")
            if not location:
                return None, current_url, "redirect without location"
            current_url = normalize_url(urljoin(current_url, location))
            if not current_url:
                return None, start_url, "invalid redirect"
            continue
        if not 200 <= response.status_code < 300:
            return None, current_url, f"HTTP {response.status_code}"
        if "text/html" not in response.headers.get("Content-Type", "").lower():
            return None, current_url, "not an HTML page"
        return response, current_url, "success"
    return None, current_url, "too many redirects"


def init_db(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("""CREATE TABLE IF NOT EXISTS domains (
        domain TEXT PRIMARY KEY,
        homepage_url TEXT NOT NULL,
        source TEXT NOT NULL,
        priority INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',
        worker TEXT,
        claimed_at REAL,
        status TEXT,
        final_url TEXT,
        is_greek TEXT,
        greek_percentage REAL,
        homepage_text TEXT,
        updated_at REAL NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS queue_index ON domains(state, priority, updated_at)")


def add_url(db, url, source):
    url = normalize_url(url)
    domain = get_domain(url) if url else None
    if not domain:
        return False
    homepage = get_origin(url) + "/"
    result = db.execute("""INSERT OR IGNORE INTO domains
        (domain, homepage_url, source, priority, updated_at)
        VALUES (?, ?, ?, ?, ?)""",
        (domain, homepage, source, 0 if is_priority(url) else 1, time.time()))
    return result.rowcount == 1


def claim_next(db, worker):
    db.execute("BEGIN IMMEDIATE")
    try:
        # Abandoned work is eligible for recovery after one hour.
        db.execute("UPDATE domains SET state='pending', worker=NULL WHERE state='working' AND claimed_at < ?", (time.time()-3600,))
        row = db.execute("SELECT domain, homepage_url FROM domains WHERE state='pending' ORDER BY priority, updated_at LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE domains SET state='working', worker=?, claimed_at=? WHERE domain=?", (worker, time.time(), row[0]))
        db.commit()
        return row
    except BaseException:
        db.rollback()
        raise


def save_result(db, domain, worker, status, final_url, is_greek, percent, text, links):
    db.execute("BEGIN IMMEDIATE")
    try:
        # Do not let an expired claim overwrite a newer worker's result.
        owned = db.execute("SELECT 1 FROM domains WHERE domain=? AND state='working' AND worker=?", (domain, worker)).fetchone()
        if not owned:
            db.rollback()
            return 0
        inserted = sum(add_url(db, link, final_url) for link in links)
        db.execute("""UPDATE domains SET state='done', status=?, final_url=?, is_greek=?,
                   greek_percentage=?, homepage_text=?, updated_at=?, worker=NULL
                   WHERE domain=? AND worker=?""",
                   (status, final_url, is_greek, percent, text, time.time(), domain, worker))
        db.commit()
        return inserted
    except BaseException:
        db.rollback()
        raise


def main():
    args = argparse.ArgumentParser(description="Cooperating Greek-site crawler")
    args.add_argument("--seed", action="append", default=[], help="Starting URL; can be repeated")
    args.add_argument("--export", action="store_true", help="Export current database to CSV and exit")
    options = args.parse_args()
    db = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    init_db(db)
    if options.export:
        export_data(db)
        db.close()
        return
    for url in options.seed:
        print("Seed added:", url, add_url(db, url, "seed"))
    worker = str(uuid.uuid4())
    active = None
    print("Database:", DB_PATH, "\nPress Ctrl+C to stop.", flush=True)
    try:
        while True:
            item = claim_next(db, worker)
            if not item:
                print("Queue empty; waiting for new work. Press Ctrl+C to stop.", flush=True)
                time.sleep(10)
                continue
            domain, homepage = item
            active = domain
            print("Checking:", domain, homepage, flush=True)
            response, final_url, status = fetch_page(homepage)
            text = None
            percentage = None
            is_greek = None
            links = []
            if response is not None:
                text, links = get_page_text_and_links(response.text, final_url)
                percentage = greek_percentage(text)
                if percentage is None:
                    status = "blank"
                else:
                    is_greek = "Yes" if percentage >= 50 else "No"
                    status = "checked"
            elif status == "redirect to another domain":
                links = [final_url]
            new_count = save_result(db, domain, worker, status, final_url, is_greek, percentage, text, links)
            active = None
            print("Result:", status, "Greek:", is_greek, "Percentage:", percentage, "New domains:", new_count, flush=True)
    except KeyboardInterrupt:
        print("Stopping worker.")
    finally:
        if active:
            db.execute("UPDATE domains SET state='pending', worker=NULL WHERE domain=? AND worker=? AND state='working'", (active, worker))
        session.close()
        db.close()
        print("Progress is saved in:", DB_PATH)


def export_data(db):
    output = BASE / "crawler_export" / (time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6])
    output.mkdir(parents=True, exist_ok=False)
    tables = [
        ("visited_sites.csv", """SELECT domain, is_greek, greek_percentage, status,
          homepage_url, final_url, source, updated_at FROM domains
          WHERE state='done' ORDER BY updated_at ASC, domain ASC"""),
        ("pending_sites.csv", """SELECT domain, homepage_url, source, priority, state
          FROM domains WHERE state!='done' ORDER BY priority, updated_at, domain"""),
        ("homepage_texts.csv", """SELECT domain, homepage_text FROM domains
          WHERE state='done' AND homepage_text IS NOT NULL ORDER BY updated_at ASC, domain ASC"""),
    ]
    # All exports use the same consistent database snapshot, even during crawling.
    db.execute("BEGIN")
    try:
        for filename, query in tables:
            cursor = db.execute(query)
            with open(output / filename, "w", encoding="utf-8-sig", newline="") as file:
                writer = csv.writer(file)
                writer.writerow([column[0] for column in cursor.description])
                writer.writerows(cursor)
        with open(output / "greek_websites.txt", "w", encoding="utf-8", newline="\n") as file:
            for (domain,) in db.execute("""SELECT domain FROM domains
                    WHERE state='done' AND is_greek='Yes' AND greek_percentage>=50
                    AND homepage_text IS NOT NULL AND TRIM(homepage_text)!=''
                    ORDER BY updated_at ASC, domain ASC"""):
                file.write(domain + "\n")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    print("Exported CSV and domain list:", output)
    return output


if __name__ == "__main__":
    main()
