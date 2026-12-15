#!/usr/bin/env python3
"""
scihub-dl.py - Download PDFs from Sci-Hub mirrors by DOI.

Standalone downloader: give it a DOI, a CSV file (any CSV with a DOI column,
or one DOI per line in a TXT), or a folder of CSVs, and it fetches the PDFs
from Sci-Hub mirrors. It handles the page layouts Sci-Hub mirrors use today:

  * the classic layout (e.g. sci-hub.reatk.com, sci-hub.al) - the article page
    embeds the PDF directly (<embed id="pdf" src="https://sci.bban.top/pdf/...">),
  * the captcha-gated layout (e.g. sci-hub.pl) - an Altcha proof-of-work page
    ("Are you a robot?") is solved in-process (SHA-256 brute force, ~0.1 s),
    the session cookie is cached, and the PDF is read from <meta citation_pdf_url>.
  * Cloudflare Turnstile walls and Sci-Net "request this article" pages (papers
    not in the database) are detected and reported with a clear reason.

Mirrors are tried in order; if one walls or times out, the next is used.
As a final step, every mirror's PDFs are also served directly by the shared
storage host sci.bban.top (https://sci.bban.top/pdf/{doi}.pdf), which is
tried last - it covers papers the mirrors' own pages link to but whose
article pages were not rendered for us.

Usage:
    python scihub-dl.py 10.1038/nature12373
    python scihub-dl.py dois.csv
    python scihub-dl.py dois.csv --output-dir pdfs
    python scihub-dl.py data --output-dir pdfs --mirrors sci-hub.reatk.com,sci-hub.pl
    python scihub-dl.py 10.1038/nature12373 --mirrors sci-hub.al

Mirrors default to: sci-hub.reatk.com, sci-hub.pl, sci-hub.al
Session cookies are cached per mirror in <output-dir>/.scihub_session.json so a
long batch solves the captcha at most once per mirror.
"""

import argparse
import base64
import glob
import hashlib
import json
import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse

try:
    import requests
except ImportError:  # pragma: no cover
    sys.exit("scihub-dl.py needs 'requests':  pip install requests")


# --- configuration -----------------------------------------------------------

DEFAULT_MIRRORS = ["sci-hub.reatk.com", "sci-hub.pl", "sci-hub.al"]
BBAN_PDF_URL = "https://sci.bban.top/pdf/{doi}.pdf"  # shared storage host behind the mirrors
REQUEST_TIMEOUT = 60          # seconds per HTTP request
DELAY_SEC = 4.0               # pause between DOIs (politeness / rate limit)
MAX_NUMBER = 200_000          # Altcha PoW search space (mirrors report maxNumber)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")
SESSION_CACHE_NAME = ".scihub_session.json"


# --- small helpers ------------------------------------------------------------

def normalize_doi(doi):
    """Strip whitespace and any doi.org / dx.doi.org prefix."""
    doi = str(doi).strip()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
    return doi


def safe_filename(name):
    return re.sub(r'[\\/*?:"<>|\x00-\x1f]', "_", name).strip() or "paper.pdf"


def is_pdf(buf):
    """True when the bytes look like a complete-ish PDF (header + trailer)."""
    if not buf or buf[:5] != b"%PDF-":
        return False
    return b"%%EOF" in buf[-2048:]


def log(msg):
    print(msg, flush=True)


# --- DOI input ----------------------------------------------------------------

def _split_csv_line(line, sep):
    """Split one CSV line, respecting double-quoted fields (Scopus exports
    quote every field and titles/authors may contain commas)."""
    cols, cur, in_quotes = [], [], False
    i = 0
    while i < len(line):
        c = line[i]
        if in_quotes:
            if c == '"':
                if i + 1 < len(line) and line[i + 1] == '"':  # escaped quote
                    cur.append('"')
                    i += 1
                else:
                    in_quotes = False
            else:
                cur.append(c)
        else:
            if c == '"':
                in_quotes = True
            elif c == sep:
                cols.append("".join(cur))
                cur = []
            else:
                cur.append(c)
        i += 1
    cols.append("".join(cur))
    return [c.strip() for c in cols]


def dois_from_csv(path):
    """Read DOIs from a CSV (any column named DOI, else the first column)
    or a TXT (one DOI per line)."""
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    # CSV? (a header line containing commas / a DOI column)
    first = lines[0]
    if "," in first or "\t" in first:
        sep = "\t" if "\t" in first else ","
        header = [h.strip().strip('"').lower() for h in _split_csv_line(first, sep)]
        if "doi" in header:
            idx = header.index("doi")
            dois = []
            for ln in lines[1:]:
                cols = _split_csv_line(ln, sep)
                if len(cols) > idx:
                    dois.append(cols[idx].strip().strip('"'))
            dois = [d for d in dois if d.startswith("10.")]
            if dois:
                return dois
            # no DOIs found below a "DOI" header - maybe the header line is
            # itself a DOI row (a CSV exported without column names)
        # fall through: treat every line's first column as a candidate
    # plain list (or DOI-column CSV without usable values): keep DOI-looking tokens
    dois = []
    for ln in lines:
        if ln.startswith("10."):
            dois.append(ln)
        else:
            m = re.search(r"10\.\d{4,9}/\S+", ln)
            if m:
                dois.append(m.group(0))
    return dois


def collect_dois(target):
    """target is a DOI, a CSV/TXT file, or a folder of CSV/TXT files."""
    if os.path.isdir(target):
        files = sorted(glob.glob(os.path.join(target, "*.csv")) +
                       glob.glob(os.path.join(target, "*.txt")))
        dois = []
        for f in files:
            dois.extend(dois_from_csv(f))
        return dois
    if os.path.isfile(target):
        return dois_from_csv(target)
    # a bare DOI (or doi.org URL) given on the command line
    return [normalize_doi(target)]


# --- Sci-Hub client -----------------------------------------------------------

class SciHub:
    """Talks to one Sci-Hub mirror: captcha wall, article page, PDF storage."""

    def __init__(self, host, session_cache_path=None):
        self.host = host
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Origin": f"https://{host}",
            "Referer": f"https://{host}/",
        })
        self.cache_path = session_cache_path
        self._load_cached_cookies()

    # -- cookie cache ---------------------------------------------------------
    def _load_cached_cookies(self):
        if not self.cache_path or not os.path.exists(self.cache_path):
            return
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                data = json.load(f)
            for name, value in data.get(self.host, {}).items():
                self.session.cookies.set(name, value, domain=self.host)
        except Exception:
            pass

    def _save_cached_cookies(self):
        if not self.cache_path:
            return
        data = {}
        if os.path.exists(self.cache_path):
            try:
                with open(self.cache_path, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        jar = {}
        for c in self.session.cookies:
            if c.domain.endswith(self.host) or not c.domain:
                jar[c.name] = c.value
        data[self.host] = jar
        try:
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    # -- Altcha proof-of-work --------------------------------------------------
    @staticmethod
    def _solve_altcha(challenge):
        """sha256(salt + number) == challenge, number < maxNumber.
        The salt is used raw, including any '?expires=...&' query string."""
        salt = challenge["salt"]
        target = challenge["challenge"]
        max_number = int(challenge.get("maxNumber") or MAX_NUMBER)
        started = time.time()
        for n in range(max_number):
            if hashlib.sha256((salt + str(n)).encode("utf-8")).hexdigest() == target:
                return n, int((time.time() - started) * 1000)
        return None, None

    def _solve_captcha(self, page_html):
        m = re.search(r"/captcha/challenge/(\d+)", page_html)
        if not m:
            raise RuntimeError("captcha page without a challenge id")
        cid = m.group(1)

        r = self.session.get(f"https://{self.host}/captcha/challenge/{cid}",
                             timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        challenge = r.json()

        number, took = self._solve_altcha(challenge)
        if number is None:
            raise RuntimeError("Altcha challenge not solved within maxNumber")

        payload = base64.b64encode(json.dumps({
            "algorithm": challenge.get("algorithm", "SHA-256"),
            "challenge": challenge["challenge"],
            "number": number,
            "salt": challenge["salt"],
            "signature": challenge.get("signature", ""),
            "took": took,
        }).encode("utf-8")).decode("ascii")

        r = self.session.post(f"https://{self.host}/captcha/solution/{cid}",
                              json={"captcha": payload}, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        if not r.json().get("success"):
            raise RuntimeError("captcha solution rejected by the mirror")
        self._save_cached_cookies()
        return took

    # -- PDF link extraction ---------------------------------------------------
    @staticmethod
    def _extract_pdf_url(html, base):
        """Find the PDF URL across the layouts Sci-Hub mirrors use."""
        url = None
        # 1) sci-hub.pl: <meta name="citation_pdf_url" content="/storage/...">
        m = re.search(r'citation_pdf_url"\s+content="([^"]+)"', html)
        # 2) <object type="application/pdf" data="/storage/...">
        if not m:
            m = re.search(r'<object[^>]+data="([^"]+\.pdf[^"]*)"', html, re.IGNORECASE)
        # 3) reatk/al: <embed ... src="https://sci.bban.top/pdf/....pdf?...">
        if not m:
            m = re.search(r'<embed[^>]+src="([^"]+\.pdf[^"]*)"', html, re.IGNORECASE)
        # 4) download button: location.href='...pdf...'
        if not m:
            m = re.search(r'location\.href=\\?["\']([^"\']*\.pdf[^"\']*)\\?["\']', html)
            if m:
                url = m.group(1).replace("\\/", "/").replace("\\u0026", "&")
        if url is None and m:
            url = m.group(1)
        if not url:
            return None
        url = url.split("#")[0]
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("/"):
            url = urljoin(base, url)
        return url

    # -- page classification ---------------------------------------------------
    @staticmethod
    def classify(html):
        """'captcha' | 'turnstile' | 'request' | 'article' - what did the mirror serve?"""
        if "/captcha/" in html:
            return "captcha"
        if "cf-turnstile" in html or "verify-turnstile" in html:
            return "turnstile"
        if 'id ="about"' in html or "mutual aid community" in html or "no matching proxies" in html:
            return "request"
        return "article"

    # -- main fetch -------------------------------------------------------------
    def fetch_pdf(self, doi):
        """Return (pdf_bytes, source_url) or raise RuntimeError with a reason."""
        url = f"https://{self.host}/{doi}"
        r = self.session.get(url, timeout=REQUEST_TIMEOUT)
        html = r.text

        kind = self.classify(html)
        if kind == "captcha":
            took = self._solve_captcha(html)
            log(f"      captcha solved on {self.host} ({took} ms)")
            r = self.session.get(url, timeout=REQUEST_TIMEOUT)
            html = r.text
            self._save_cached_cookies()
            kind = self.classify(html)

        if kind == "turnstile":
            raise RuntimeError("Cloudflare Turnstile wall (needs a real browser once)")
        if kind == "request":
            raise RuntimeError("not in the database - Sci-Net request page shown")

        pdf_url = self._extract_pdf_url(html, url)
        if not pdf_url:
            raise RuntimeError("no PDF link on the page (not in the database?)")

        pr = self.session.get(pdf_url, timeout=REQUEST_TIMEOUT)
        if not is_pdf(pr.content):
            raise RuntimeError(f"PDF host returned HTTP {pr.status_code}, not a PDF")
        return pr.content, pdf_url


def fetch_via_bban(doi, session):
    """Last resort: the shared storage host every mirror links to.
    https://sci.bban.top/pdf/{doi}.pdf serves the PDF directly when the paper
    is in Sci-Hub's collection, even if no mirror rendered an article page."""
    url = BBAN_PDF_URL.format(doi=doi)
    r = session.get(url, timeout=REQUEST_TIMEOUT,
                    headers={"User-Agent": UA, "Referer": "https://sci-hub.al/"})
    if not is_pdf(r.content):
        raise RuntimeError(f"sci.bban.top returned HTTP {r.status_code}")
    name = os.path.basename(urlparse(url).path)
    return r.content, url


# --- batch driver --------------------------------------------------------------

def download_all(dois, mirrors, output_dir, delay):
    os.makedirs(output_dir, exist_ok=True)
    cache_path = os.path.join(output_dir, SESSION_CACHE_NAME)

    clients = {}  # lazily built, reused across DOIs so cookies/captcha persist

    def client_for(host):
        if host not in clients:
            clients[host] = SciHub(host, cache_path)
        return clients[host]

    ok, failed = 0, []
    total = len(dois)
    for i, doi in enumerate(dois, start=1):
        doi = normalize_doi(doi)
        log(f"[{i}/{total}] {doi}")
        result = None
        errors = []
        for host in mirrors:
            try:
                buf, src = client_for(host).fetch_pdf(doi)
                name = safe_filename(os.path.basename(urlparse(src).path)) or f"{doi.replace('/', '_')}.pdf"
                out_path = os.path.join(output_dir, name)
                with open(out_path, "wb") as f:
                    f.write(buf)
                log(f"      OK via {host} -> {name} ({len(buf) // 1024} KB)")
                result = out_path
                ok += 1
                break
            except Exception as e:
                errors.append(f"{host}: {e}")
                log(f"      {host}: {e}")
            time.sleep(min(delay, 2.0))  # short pause between mirror attempts
        if result is None:
            # last resort: the shared storage host behind all mirrors
            try:
                buf, src = fetch_via_bban(doi, requests.Session())
                name = safe_filename(os.path.basename(urlparse(src).path)) or f"{doi.replace('/', '_')}.pdf"
                out_path = os.path.join(output_dir, name)
                with open(out_path, "wb") as f:
                    f.write(buf)
                log(f"      OK via sci.bban.top -> {name} ({len(buf) // 1024} KB)")
                result = out_path
                ok += 1
            except Exception as e:
                errors.append(f"sci.bban.top: {e}")
                log(f"      sci.bban.top: {e}")
                failed.append((doi, errors))
                log(f"      FAILED ({len(errors)} source(s))")
        if i < total:
            time.sleep(delay)

    log("")
    log("=" * 60)
    log(f"Done: {ok} downloaded, {len(failed)} failed  ->  {output_dir}")
    if failed:
        log("")
        log("Failed DOIs:")
        for doi, errors in failed:
            log(f"  {doi}")
            for e in errors:
                log(f"      {e}")
        # write a retry list
        retry_path = os.path.join(output_dir, "failed_dois.txt")
        with open(retry_path, "w", encoding="utf-8") as f:
            f.write("\n".join(d for d, _ in failed))
        log(f"\nRetry list written to {retry_path}")
    return ok, failed


def main():
    parser = argparse.ArgumentParser(
        description="Download PDFs from Sci-Hub mirrors by DOI (single DOI, CSV, TXT or folder).")
    parser.add_argument("target", nargs="?",
                        help="A DOI, a CSV/TXT file, or a folder of CSV/TXT files")
    parser.add_argument("--output-dir", "-o", default="./scihub_pdfs",
                        help="Destination folder for the PDFs (default ./scihub_pdfs)")
    parser.add_argument("--mirrors", "-m", default=",".join(DEFAULT_MIRRORS),
                        help="Comma-separated mirrors, tried in order "
                             "(default: %(default)s)")
    parser.add_argument("--delay", "-d", type=float, default=DELAY_SEC,
                        help="Seconds to wait between DOIs (default %(default)s)")
    args = parser.parse_args()

    if not args.target:
        parser.print_help()
        sys.exit(1)

    mirrors = [m.strip() for m in args.mirrors.split(",") if m.strip()]
    dois = collect_dois(args.target)
    # de-duplicate, keep order
    seen, unique = set(), []
    for d in dois:
        d = normalize_doi(d)
        if d and d not in seen:
            seen.add(d)
            unique.append(d)

    log(f"{len(unique)} unique DOI(s) | mirrors: {', '.join(mirrors)} | out: {args.output_dir}")
    log("")
    download_all(unique, mirrors, args.output_dir, args.delay)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("\nInterrupted.")
        sys.exit(130)