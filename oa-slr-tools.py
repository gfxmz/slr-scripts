#!/usr/bin/env python3
"""
oa-slr-tools.py
---------------
Part of slr-scripts (https://github.com/gfxmz/slr-scripts)

Reads CSV files from a folder - a Scopus export, or any CSV with a DOI
column (a plain DOI list works too). A full Scopus export is the best
input: its metadata gives readable, citation-sorted file names and enables
all filters. A plain DOI list is fine too - files then get fallback names.
The script filters records according to
the criteria you specify (year, document type, citation count, Open Access
type, source, keywords), and then downloads the full text (PDF) of Open
Access articles using the Unpaywall service (https://unpaywall.org), which
legally finds free, open versions of publications based on DOI. If Unpaywall
has no working link, it falls back to other legal Open Access sources:
OpenAlex, Semantic Scholar (incl. arXiv), Europe PMC, CORE (optional API
key), BASE and OpenAIRE. Every download is checked to really be a PDF; HTML
landing pages are followed via their citation_pdf_url tag. As a last resort,
articles no OA source could provide can be requested from your own Sci-Hub
scraping API server (--scihub-api-url; run one with
"pip install scrapingapi && scrapingapi -s"). Articles that could not be
obtained are listed in missing_articles.csv (for interlibrary loan / author
requests; --request-drafts adds ready-to-send request emails).
Optionally also fetches abstracts from CrossRef / Semantic Scholar.

IMPORTANT: Unpaywall requires an email address in requests (the "polite
pool") - this is a standard requirement of this free API and does not
involve any account registration.

Usage (full argument list: python oa-slr-tools.py --help):
    python oa-slr-tools.py --folder ./data --output-dir ./downloaded_pdfs --email you@email.com
    python oa-slr-tools.py --folder ./data --email you@email.com --per-csv   # pdf-<name>/ per CSV

Required libraries:
    pip install -r requirements.txt

License: MIT (see LICENSE in the repository)
"""

import argparse
import atexit
import glob
import html
import os
import re
import sys
import time
from urllib.parse import urljoin

import pandas as pd
import requests

UNPAYWALL_URL = "https://api.unpaywall.org/v2/{doi}"
CROSSREF_URL = "https://api.crossref.org/works/{doi}"
SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}"
OPENALEX_URL = "https://api.openalex.org/works/doi:{doi}"
EUROPE_PMC_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EUROPE_PMC_PDF_URL = "https://europepmc.org/articles/{pmcid}?pdf=render"
CORE_SEARCH_URL = "https://api.core.ac.uk/v3/search/works/"  # trailing slash: without it CORE redirects
BASE_SEARCH_URL = "https://api.base-search.net/cgi-bin/BaseHttpSearchInterface.fcgi"
OPENAIRE_SEARCH_URL = "https://api.openaire.eu/search/publications"
ARXIV_PDF_URL = "https://arxiv.org/pdf/{arxiv_id}"
REQUEST_DELAY_SEC = 1.0  # delay between requests to be polite to the free APIs
MAX_HTML_BYTES = 3_000_000  # how much of a landing page to read when looking for a PDF link
SCIHUB_TIMEOUT_SEC = 180  # the scraping API fetches from Sci-Hub on demand - can take a while
# Pages served instead of the file by anti-bot systems (Anubis, Cloudflare, captchas).
# We do not try to get past them - the URL is reported so you can open it in a browser.
BOT_CHECK_RE = re.compile(r"not a bot|just a moment|captcha|cf-browser-verification|are you a robot",
                          re.IGNORECASE)


def clean_abstract(text):
    """CrossRef often returns abstracts as JATS XML - strip the tags."""
    if not text:
        return None
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if text else None


def fetch_abstract(doi, email, session):
    """Tries to fetch an abstract, first from CrossRef, then from Semantic Scholar."""
    # 1. CrossRef
    try:
        resp = session.get(
            CROSSREF_URL.format(doi=doi),
            params={"mailto": email},
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            abstract = data.get("message", {}).get("abstract")
            abstract = clean_abstract(abstract)
            if abstract:
                return abstract, "CrossRef"
    except Exception:
        pass

    # 2. Semantic Scholar (fallback)
    try:
        resp = session.get(
            SEMANTIC_SCHOLAR_URL.format(doi=doi),
            params={"fields": "abstract"},
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            abstract = clean_abstract(data.get("abstract"))
            if abstract:
                return abstract, "Semantic Scholar"
    except Exception:
        pass

    return None, None


def apply_filters(data, args):
    """Applies filters to the data one by one and returns (filtered_data, step_log)."""
    step_log = []
    df = data.copy()
    step_log.append(("Records before filtering", len(df)))

    # --- Year range ---
    if args.year_from is not None or args.year_to is not None:
        if "Year" not in df.columns:
            print("Warning: 'Year' column not found - skipping year range filter.")
        else:
            year_num = pd.to_numeric(df["Year"], errors="coerce")
            if args.year_from is not None:
                df = df[year_num >= args.year_from]
                year_num = pd.to_numeric(df["Year"], errors="coerce")
            if args.year_to is not None:
                df = df[year_num <= args.year_to]
            step_log.append((f"After year filter ({args.year_from or '-'}-{args.year_to or '-'})", len(df)))

    # --- Document type ---
    if args.doc_types:
        if "Document Type" not in df.columns:
            print("Warning: 'Document Type' column not found - skipping document type filter.")
        else:
            allowed = {t.strip().lower() for t in args.doc_types.split(",") if t.strip()}
            df = df[df["Document Type"].astype(str).str.strip().str.lower().isin(allowed)]
            step_log.append((f"After document type filter ({args.doc_types})", len(df)))

    # --- Minimum citation count ---
    if args.min_citations is not None:
        if "Cited by" not in df.columns:
            print("Warning: 'Cited by' column not found - skipping citation count filter.")
        else:
            citations_num = pd.to_numeric(df["Cited by"], errors="coerce").fillna(0)
            df = df[citations_num >= args.min_citations]
            step_log.append((f"After min. citations filter (>= {args.min_citations})", len(df)))

    # --- Open Access type ---
    if args.oa_types:
        if "Open Access" not in df.columns:
            print("Warning: 'Open Access' column not found - skipping Open Access type filter.")
        else:
            patterns = [t.strip().lower() for t in args.oa_types.split(",") if t.strip()]
            mask = df["Open Access"].astype(str).str.lower().apply(
                lambda text: any(pattern in text for pattern in patterns)
            )
            df = df[mask]
            step_log.append((f"After Open Access type filter ({args.oa_types})", len(df)))

    # --- Excluded sources/journals ---
    if args.exclude_sources:
        if "Source title" not in df.columns:
            print("Warning: 'Source title' column not found - skipping excluded sources filter.")
        else:
            excluded = [t.strip().lower() for t in args.exclude_sources.split(",") if t.strip()]
            mask = ~df["Source title"].astype(str).str.lower().apply(
                lambda text: any(w in text for w in excluded)
            )
            df = df[mask]
            step_log.append((f"After excluding sources ({args.exclude_sources})", len(df)))

    return df, step_log


def matches_keywords(title, abstract, keywords):
    text = f"{title} {abstract or ''}".lower()
    return any(k in text for k in keywords)


def request_email_draft(title, doi):
    """A polite copy-request email for missing_articles.csv (--request-drafts).
    Authors are generally allowed to share private copies of their own work."""
    return (
        "Dear Author,\n\n"
        "I am conducting a systematic literature review and would like to include "
        f"your article \"{title}\" (DOI: {doi}). Unfortunately I do not have access "
        "to it through my institution. Would you be willing to share a copy with me "
        "for research purposes?\n\n"
        "Thank you very much for your time and consideration.\n\n"
        "Best regards"
    )


def safe_filename(text, limit=120):
    """Turns an article title/author string into a filesystem-safe name."""
    text = re.sub(r"[^\w\s-]", "", str(text)).strip()
    text = re.sub(r"[\s]+", "_", text)
    return text[:limit] if text else "article"


def list_csv_files(folder):
    files = sorted(glob.glob(os.path.join(folder, "*.csv")))
    if not files:
        print(f"No CSV files found in folder: {folder}")
        sys.exit(1)
    return files


def normalize_doi(raw):
    """DOIs are case-insensitive and sometimes exported as full URLs. Normalizing
    makes API lookups reliable and dedup catch '10.1234/ABC' vs '10.1234/abc'."""
    doi = str(raw).strip().lower()
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)


def read_csv_file(file):
    df = pd.read_csv(file, encoding="utf-8")
    if "DOI" in df.columns:
        df["DOI"] = df["DOI"].map(lambda d: normalize_doi(d) if pd.notna(d) else d)
        return df.drop_duplicates(subset=["DOI"])
    return df.drop_duplicates()


def read_data(folder):
    files = list_csv_files(folder)

    print(f"Found {len(files)} CSV file(s):")
    for f in files:
        print(f"  - {os.path.basename(f)}")

    frames = []
    for file in files:
        try:
            df = pd.read_csv(file, encoding="utf-8")
            frames.append(df)
        except Exception as e:
            print(f"ERROR reading file {file}: {e}")
            sys.exit(1)

    data = pd.concat(frames, ignore_index=True)
    if "DOI" in data.columns:
        data["DOI"] = data["DOI"].map(lambda d: normalize_doi(d) if pd.notna(d) else d)
        data = data.drop_duplicates(subset=["DOI"])
    else:
        data = data.drop_duplicates()
    return data


# ---------------------------------------------------------------------------
# Open Access sources. Each function returns a list of candidate URLs (PDF links
# first, landing pages after them). All of them only report legal, open copies:
# publisher OA, institutional/subject repositories, PubMed Central, arXiv.
# ---------------------------------------------------------------------------

def _json_get(session, url, retries=2, **kwargs):
    """GETs a JSON API. Retries with backoff on rate limits (429) and transient
    server errors, so a throttled lookup is not mistaken for 'no OA version'."""
    for attempt in range(retries + 1):
        resp = session.get(url, timeout=20, **kwargs)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            wait = 2.0 * (2 ** attempt)
            retry_after = resp.headers.get("Retry-After")
            if retry_after:
                try:
                    wait = max(wait, float(retry_after))
                except ValueError:
                    pass
            time.sleep(wait)
            continue
        return None
    return None


def urls_from_unpaywall(doi, ctx):
    """All OA locations from Unpaywall, not just best_oa_location."""
    data = _json_get(ctx["session"], UNPAYWALL_URL.format(doi=doi), params={"email": ctx["email"]})
    if not data:
        return []
    locations = []
    if data.get("best_oa_location"):
        locations.append(data["best_oa_location"])
    locations += data.get("oa_locations") or []
    pdfs = [loc.get("url_for_pdf") for loc in locations]
    landings = [loc.get("url_for_landing_page") or loc.get("url") for loc in locations]
    return pdfs + landings


def urls_from_openalex(doi, ctx):
    data = _json_get(ctx["session"], OPENALEX_URL.format(doi=doi), params={"mailto": ctx["email"]})
    if not data:
        return []
    locations = []
    if data.get("best_oa_location"):
        locations.append(data["best_oa_location"])
    locations += [loc for loc in (data.get("locations") or []) if loc.get("is_oa")]
    pdfs = [loc.get("pdf_url") for loc in locations]
    landings = [loc.get("landing_page_url") for loc in locations]
    return pdfs + landings


def urls_from_semantic_scholar(doi, ctx):
    """Semantic Scholar's openAccessPdf, plus the arXiv PDF if the paper has an arXiv ID."""
    data = _json_get(ctx["session"], SEMANTIC_SCHOLAR_URL.format(doi=doi),
                     params={"fields": "openAccessPdf,externalIds"})
    if not data:
        return []
    urls = [(data.get("openAccessPdf") or {}).get("url")]
    arxiv_id = (data.get("externalIds") or {}).get("ArXiv")
    if arxiv_id:
        urls.append(ARXIV_PDF_URL.format(arxiv_id=arxiv_id))
    return urls


def urls_from_arxiv_doi(doi, ctx):
    """DOIs minted by arXiv itself (10.48550/arXiv.XXXX) map directly to a PDF."""
    m = re.match(r"10\.48550/arxiv\.(.+)", doi, re.IGNORECASE)
    return [ARXIV_PDF_URL.format(arxiv_id=m.group(1))] if m else []


def urls_from_europe_pmc(doi, ctx):
    data = _json_get(ctx["session"], EUROPE_PMC_URL,
                     params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"})
    if not data:
        return []
    urls = []
    for result in (data.get("resultList") or {}).get("result") or []:
        for ft in (result.get("fullTextUrlList") or {}).get("fullTextUrl") or []:
            if ft.get("documentStyle") == "pdf" and ft.get("availabilityCode") in ("OA", "F"):
                urls.append(ft.get("url"))
        pmcid = result.get("pmcid")
        if pmcid and result.get("isOpenAccess") == "Y":
            urls.append(EUROPE_PMC_PDF_URL.format(pmcid=pmcid))
    return urls


def urls_from_core(doi, ctx):
    """CORE aggregates institutional repositories. Needs a free API key (core.ac.uk)."""
    if not ctx.get("core_api_key"):
        return []
    data = _json_get(ctx["session"], CORE_SEARCH_URL,
                     params={"q": f'doi:"{doi}"', "limit": 5},
                     headers={"Authorization": f"Bearer {ctx['core_api_key']}"})
    if not data:
        return []
    urls = []
    for r in data.get("results") or []:
        urls.append(r.get("downloadUrl"))
        # original repository links - core.ac.uk itself often answers scripts with a Cloudflare check
        urls += r.get("sourceFulltextUrls") or []
    return urls


def urls_from_base(doi, ctx):
    """BASE (base-search.net) indexes institutional repositories worldwide -
    strong on non-English and social-science copies other aggregators miss.
    Free, no key, but it refuses some networks (e.g. datacenter IPs); in that
    case it is skipped for the rest of the run with a one-time note."""
    if ctx.get("base_disabled"):
        return []
    data = _json_get(ctx["session"], BASE_SEARCH_URL,
                     params={"func": "PerformSearch", "query": f'dcdoi:"{doi}"', "format": "json"})
    if not data:
        return []
    if data.get("error"):
        print(f"Note: BASE refused the lookup ({data['error']}) - skipping BASE for this run.")
        ctx["base_disabled"] = True
        return []
    urls = []
    for doc in (data.get("response") or {}).get("docs") or []:
        link = doc.get("dclink")  # repository landing page; may be a string or a list
        if isinstance(link, list):
            urls += link
        elif link:
            urls.append(link)
    return urls


def urls_from_openaire(doi, ctx):
    """OpenAIRE aggregates European research repositories (EU-funded research).
    Free, no key. URLs sit under children.instance[].webresource; only instances
    marked OPEN are used, and only those whose DOI matches - OpenAIRE's dedup
    sometimes groups related but different records together."""
    data = _json_get(ctx["session"], OPENAIRE_SEARCH_URL, params={"doi": doi, "format": "json"})
    if not data:
        return []
    urls = []
    results = ((data.get("response") or {}).get("results") or {}).get("result") or []
    for r in results:
        entity = ((r.get("metadata") or {}).get("oaf:entity") or {}).get("oaf:result") or {}
        instances = (entity.get("children") or {}).get("instance") or []
        if isinstance(instances, dict):
            instances = [instances]
        for inst in instances:
            if (inst.get("accessright") or {}).get("@classid") != "OPEN":
                continue
            pids = inst.get("pid") or []
            if isinstance(pids, dict):
                pids = [pids]
            doi_pids = [str(p.get("$", "")).strip().lower() for p in pids if p.get("@classid") == "doi"]
            if doi_pids and doi.strip().lower() not in doi_pids:
                continue
            resources = inst.get("webresource") or []
            if isinstance(resources, dict):
                resources = [resources]
            for res in resources + [inst]:  # inst itself also carries a url
                url = (res or {}).get("url")
                if isinstance(url, dict):
                    url = url.get("$")
                if isinstance(url, list):
                    urls += [u.get("$") if isinstance(u, dict) else u for u in url]
                elif url:
                    urls.append(url)
    return list(dict.fromkeys(urls))  # dedup, keep order


OA_SOURCES = [
    ("Unpaywall", urls_from_unpaywall),
    ("arXiv", urls_from_arxiv_doi),
    ("OpenAlex", urls_from_openalex),
    ("Semantic Scholar", urls_from_semantic_scholar),
    ("Europe PMC", urls_from_europe_pmc),
    ("CORE", urls_from_core),
    ("BASE", urls_from_base),
    ("OpenAIRE", urls_from_openaire),
]


def extract_pdf_link(html_text, base_url):
    """Finds the PDF link that repository/publisher landing pages declare for indexers
    (<meta name="citation_pdf_url" content="...">)."""
    for tag in re.findall(r"<meta\b[^>]*>", html_text, re.IGNORECASE):
        if re.search(r"""name\s*=\s*["']citation_pdf_url["']""", tag, re.IGNORECASE):
            m = re.search(r"""content\s*=\s*["']([^"']+)["']""", tag, re.IGNORECASE)
            if m:
                return urljoin(base_url, html.unescape(m.group(1).strip()))
    return None


def _pdf_complete(path):
    """A complete PDF ends with %%EOF (within the last KB). Catches downloads
    interrupted mid-file, which would otherwise pass the %PDF header check."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        f.seek(max(0, size - 1024))
        return b"%%EOF" in f.read()


def download_pdf(url, path, session, follow_landing_page=True):
    """Downloads url to path only if the response really is a PDF (starts with %PDF).
    If it is an HTML landing page, follows its citation_pdf_url once.
    Returns (True, final_url) or (False, reason)."""
    tmp_path = path + ".part"
    resp = None
    try:
        resp = session.get(url, timeout=30, stream=True)
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}"

        chunks = resp.iter_content(chunk_size=8192)
        head = b""
        for chunk in chunks:
            head += chunk
            if len(head) >= 1024:
                break

        if b"%PDF" in head[:1024]:
            with open(tmp_path, "wb") as f:
                f.write(head)
                for chunk in chunks:
                    f.write(chunk)
            if os.path.getsize(tmp_path) < 1024 or not _pdf_complete(tmp_path):
                return False, "truncated PDF (no %%EOF marker)"
            os.replace(tmp_path, path)
            return True, resp.url

        content_type = resp.headers.get("Content-Type", "").lower()
        if follow_landing_page and "html" in content_type:
            body = head
            for chunk in chunks:
                body += chunk
                if len(body) > MAX_HTML_BYTES:
                    break
            text = body.decode(resp.encoding or "utf-8", errors="ignore")
            if BOT_CHECK_RE.search(text[:5000]):
                return False, "bot-protection page (open the link manually in a browser)"
            pdf_link = extract_pdf_link(text, resp.url)
            if pdf_link and pdf_link not in (url, resp.url):
                resp.close()
                return download_pdf(pdf_link, path, session, follow_landing_page=False)
            return False, "HTML page without a PDF link"
        if not follow_landing_page and "html" in content_type and BOT_CHECK_RE.search(head.decode("utf-8", "ignore")):
            return False, "bot-protection page (open the link manually in a browser)"
        return False, f"not a PDF ({content_type or 'unknown type'})"
    except Exception as e:
        return False, str(e)
    finally:
        if resp is not None:
            resp.close()
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def find_and_download(doi, path, ctx):
    """Goes through OA_SOURCES in order; for each candidate URL tries to download a real PDF.
    Stops at the first success, so later sources are only queried when needed.
    Returns (success, source, url_or_reason, attempts, tried_urls)."""
    tried = []
    attempts = []          # "Source: reason" for every failed URL
    sources_queried = []
    for source_name, get_urls in OA_SOURCES:
        try:
            urls = get_urls(doi, ctx)
        except Exception as e:
            urls = []
            attempts.append(f"{source_name}: lookup failed ({e})")
        time.sleep(REQUEST_DELAY_SEC)
        sources_queried.append(source_name)
        for url in urls:
            if not url or url in tried:
                continue
            tried.append(url)
            ok, info = download_pdf(url, path, ctx["session"])
            if ok:
                return True, source_name, info, attempts, tried
            attempts.append(f"{source_name}: {url} -> {info}")
            time.sleep(REQUEST_DELAY_SEC)
    if not tried:
        reason = "No OA version found in: " + ", ".join(sources_queried)
    else:
        reason = f"{len(tried)} candidate URL(s) found, none returned a PDF"
    return False, None, reason, attempts, tried


def find_and_download_scihub(doi, path, ctx):
    """Last-resort fallback for articles no Open Access source could provide:
    asks your Sci-Hub scraping API server for the PDF.

    The server is the official scraper API (https://github.com/scdb-io/scrapingapi):
    "pip install scrapingapi && scrapingapi -s" starts it (default http://127.0.0.1:5000),
    POST /articles with {"doi": ...} returns the PDF bytes on success, 404 when the
    article is not in Sci-Hub's database.

    Returns (success, url_or_reason). If the server is not reachable at all, it is
    disabled for the rest of the run (one-time note, like BASE) instead of failing
    every remaining article."""
    base = ctx.get("scihub_api_url")
    if not base:
        return False, "Sci-Hub fallback not configured"
    if ctx.get("scihub_disabled"):
        return False, "Sci-Hub API not reachable (skipped for this run)"
    url = base.rstrip("/") + "/articles"
    tmp_path = path + ".part"
    resp = None
    try:
        resp = ctx["session"].post(url, json={"doi": doi}, timeout=SCIHUB_TIMEOUT_SEC)
        if resp.status_code == 404:
            return False, "not in Sci-Hub"
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}"
        content = resp.content
        if b"%PDF" not in content[:1024]:
            return False, "API response is not a PDF"
        with open(tmp_path, "wb") as f:
            f.write(content)
        if os.path.getsize(tmp_path) < 1024 or not _pdf_complete(tmp_path):
            return False, "truncated PDF (no %%EOF marker)"
        os.replace(tmp_path, path)
        return True, url
    except requests.exceptions.ConnectionError:
        ctx["scihub_disabled"] = True
        print(f"Note: Sci-Hub scraping API not reachable at {base} - skipping Sci-Hub for this run "
              "(start it with: scrapingapi -s, or fix --scihub-api-url).")
        return False, "Sci-Hub API not reachable"
    except Exception as e:
        return False, str(e)
    finally:
        if resp is not None:
            resp.close()
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def main():
    # On Windows, redirected output (pipe, Tee-Object, > file) uses the ANSI code page (e.g. cp1250),
    # which can't encode every character in titles/author names. Never crash on printing.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="Download Open Access articles by DOI (Scopus export or a plain DOI list)")
    parser.add_argument("--folder", required=True, help="Folder containing the CSV files")
    parser.add_argument("--output-dir", default=None,
                        help="Destination folder for downloaded files (default ./downloaded_pdfs; with --per-csv: the folder in which the pdf-<name> folders are created, default current folder)")
    parser.add_argument("--email", required=True, help="Email address required by the Unpaywall API")
    parser.add_argument("--abstracts", action="store_true", help="Save fetched abstracts to a separate abstracts.csv file")
    parser.add_argument("--core-api-key", default=os.environ.get("CORE_API_KEY"),
                        help="Free API key from https://core.ac.uk/services/api (or set CORE_API_KEY); "
                             "enables CORE as an extra repository source")
    parser.add_argument("--include-non-oa", action="store_true",
                        help="Also look up records NOT marked Open Access in Scopus - many have a legal "
                             "green-OA copy (repository, preprint) that Scopus does not flag")
    parser.add_argument("--resume", action="store_true",
                        help="Skip articles already downloaded in a previous run: reads download_log.csv "
                             "in the output folder and skips DOIs whose PDF file still exists")
    parser.add_argument("--request-drafts", action="store_true",
                        help="Add a ready-to-send author request email draft to each row of missing_articles.csv")
    parser.add_argument("--scihub-api-url", default=os.environ.get("SCIHUB_API_URL"),
                        help="URL of a Sci-Hub scraping API server (default of the server itself: http://127.0.0.1:5000; "
                             "or set env SCIHUB_API_URL). Run one yourself: pip install scrapingapi && scrapingapi -s. "
                             "When set, articles that no Open Access source could provide are requested from it as a "
                             "last resort - it is only tried after all legal OA sources have failed")

    # --- Filtering ---
    parser.add_argument("--year-from", type=int, default=None, help="Only articles published from this year (inclusive)")
    parser.add_argument("--year-to", type=int, default=None, help="Only articles published up to this year (inclusive)")
    parser.add_argument("--doc-types", type=str, default=None,
                         help="Comma-separated list of allowed document types, e.g. 'Article,Review'")
    parser.add_argument("--min-citations", type=int, default=None, help="Minimum citation count (Cited by)")
    parser.add_argument("--oa-types", type=str, default=None,
                         help="Comma-separated list of allowed Open Access types, e.g. 'Gold' or 'Gold,Green'")
    parser.add_argument("--exclude-sources", type=str, default=None,
                         help="Comma-separated list of excluded journals/sources (partial, case-insensitive match)")
    parser.add_argument("--include-keywords", type=str, default=None,
                         help="Comma-separated keywords - keep the record if the title OR abstract contains ANY of them")
    parser.add_argument("--exclude-keywords", type=str, default=None,
                         help="Comma-separated keywords - drop the record if the title OR abstract contains ANY of them")
    parser.add_argument("--per-csv", action="store_true",
                        help="Process every CSV file in --folder separately and save each one's results to its "
                             "own folder 'pdf-<CSV file name>' (created inside --output-dir, default: current folder)")

    args = parser.parse_args()
    if args.output_dir is None:
        args.output_dir = "." if args.per_csv else "./downloaded_pdfs"

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; oa-slr-tools/1.0)"})
    ctx = {"session": session, "email": args.email, "core_api_key": args.core_api_key,
           "scihub_api_url": args.scihub_api_url}
    if not args.core_api_key:
        print("Note: no CORE API key given (--core-api-key or CORE_API_KEY) - CORE will be skipped.\n")
    if args.scihub_api_url:
        print(f"Note: Sci-Hub fallback enabled - articles no OA source provides will be requested "
              f"from the Sci-Hub scraping API at {args.scihub_api_url}.\n")

    if not args.per_csv:
        data = read_data(args.folder)
        if not has_required_columns(data):
            sys.exit(1)
        process_dataset(data, args.output_dir, args, ctx)
        return

    # --- One output folder per CSV file: pdf-<file name> ---
    files = list_csv_files(args.folder)
    print(f"Found {len(files)} CSV file(s), each will be processed separately:")
    jobs = []
    for file in files:
        out_dir = os.path.join(args.output_dir, "pdf-" + safe_folder_name(os.path.splitext(os.path.basename(file))[0]))
        jobs.append((file, out_dir))
        print(f"  - {os.path.basename(file)}  ->  {out_dir}")

    results = []
    for n, (file, out_dir) in enumerate(jobs, start=1):
        print("\n" + "=" * 78)
        print(f"CSV {n}/{len(jobs)}: {os.path.basename(file)}  ->  {out_dir}")
        print("=" * 78)
        try:
            data = read_csv_file(file)
        except Exception as e:
            print(f"ERROR reading file {file}: {e} - skipping it.")
            results.append((os.path.basename(file), out_dir, None))
            continue
        if not has_required_columns(data):
            print("Skipping this file.")
            results.append((os.path.basename(file), out_dir, None))
            continue
        results.append((os.path.basename(file), out_dir, process_dataset(data, out_dir, args, ctx)))

    print("\n" + "=" * 78)
    print("ALL CSV FILES - SUMMARY")
    print("=" * 78)
    for name, out_dir, stats in results:
        if stats is None:
            print(f"{name}: skipped (read error or missing columns)")
        else:
            print(f"{name}: {stats['downloaded']} PDF(s) downloaded, {stats['missing']} missing  ->  {out_dir}")


def has_required_columns(data):
    if "DOI" not in data.columns:
        print("CSV files must contain a 'DOI' column.")
        return False
    return True


def safe_folder_name(name):
    """Keeps the CSV name readable (spaces, Polish letters) but removes characters Windows forbids."""
    name = re.sub(r'[<>:"/\|?*\x00-\x1f]', "_", name).strip().rstrip(".")
    return name or "csv"


def process_dataset(data, output_dir, args, ctx):
    """Filters one set of records, downloads the PDFs into output_dir and writes the logs there.
    Returns a small dict with counts for the overall summary."""
    os.makedirs(output_dir, exist_ok=True)
    session = ctx["session"]

    no_oa_column = "Open Access" not in data.columns
    if no_oa_column:
        print("Note: no 'Open Access' column - processing every record with a DOI (as with --include-non-oa).")
    if args.include_non_oa or no_oa_column:
        oa_data = data
    else:
        oa_data = data[data["Open Access"].notna() & (data["Open Access"].astype(str).str.strip() != "")]
    oa_data = oa_data[oa_data["DOI"].notna() & (oa_data["DOI"].astype(str).str.strip() != "")]

    total_records = len(data)
    total_oa = len(oa_data)

    print(f"\nTotal unique records: {total_records}")
    if args.include_non_oa or no_oa_column:
        print(f"Records with a DOI: {total_oa}")
    else:
        print(f"Records marked Open Access with a DOI: {total_oa}")

    # --- Metadata-based filters (year, document type, citations, OA type, sources) ---
    oa_data, filter_log = apply_filters(oa_data, args)
    if len(filter_log) > 1:
        print("\nFiltering steps:")
        for label, count in filter_log:
            print(f"  {label}: {count}")

    # Do we need to fetch abstracts before further processing? (the keyword filter
    # checks the title AND the abstract)
    keywords_needed = bool(args.include_keywords or args.exclude_keywords)
    fetch_abstracts = args.abstracts or keywords_needed

    total_after_metadata = len(oa_data)
    print(f"\nRecords after metadata filters: {total_after_metadata}\n")

    downloaded = 0
    no_pdf = 0
    download_errors = 0
    abstracts_found = 0
    abstracts_missing = 0
    rejected_by_keywords = 0
    skipped_resumed = 0
    scihub_tried = 0

    log_rows = []
    abstract_rows = []
    missing_rows = []
    downloaded_by_source = {}

    # Empty items (e.g. a trailing comma) would match every text - drop them.
    include_keywords = [s.strip().lower() for s in args.include_keywords.split(",") if s.strip()] if args.include_keywords else None
    exclude_keywords = [s.strip().lower() for s in args.exclude_keywords.split(",") if s.strip()] if args.exclude_keywords else None

    # --- Resume: carry over articles already downloaded in a previous run ---
    resumed_dois = set()
    if args.resume:
        prev_log_path = os.path.join(output_dir, "download_log.csv")
        if os.path.exists(prev_log_path):
            try:
                prev = pd.read_csv(prev_log_path, encoding="utf-8")
                for _, r in prev[prev["Status"] == "downloaded"].iterrows():
                    saved_path = r.get("Details")
                    if pd.isna(r.get("DOI")) or not isinstance(saved_path, str) or not os.path.exists(saved_path):
                        continue
                    prev_doi = normalize_doi(r["DOI"])
                    resumed_dois.add(prev_doi)
                    log_rows.append({"DOI": prev_doi, "Title": r.get("Title", ""),
                                     "Status": "downloaded", "Source": r.get("Source", ""),
                                     "Details": saved_path, "URL": r.get("URL", "")})
                if resumed_dois:
                    print(f"--resume: {len(resumed_dois)} article(s) already downloaded - they will be skipped.")
            except Exception as e:
                print(f"Warning: could not read previous download_log.csv for --resume: {e}")
        if args.abstracts and resumed_dois:
            prev_abs_path = os.path.join(output_dir, "abstracts.csv")
            if os.path.exists(prev_abs_path):
                try:
                    pa = pd.read_csv(prev_abs_path, encoding="utf-8")
                    pa = pa[pa["DOI"].map(normalize_doi).isin(resumed_dois)]
                    abstract_rows.extend(pa.to_dict("records"))
                except Exception:
                    pass

    # Logs are written periodically (and at exit), so an interrupted run keeps its progress.
    log_path = os.path.join(output_dir, "download_log.csv")
    missing_path = os.path.join(output_dir, "missing_articles.csv")
    abstracts_path = os.path.join(output_dir, "abstracts.csv") if args.abstracts else None
    missing_columns = [
        "DOI", "DOI link", "Title", "Authors", "Year", "Source title",
        "Correspondence Address", "Status", "Reason", "OA links to open manually", "Attempts",
    ]
    if args.request_drafts:
        missing_columns.append("Request email draft")

    def save_progress():
        pd.DataFrame(log_rows).to_csv(log_path, index=False, encoding="utf-8")
        pd.DataFrame(missing_rows, columns=missing_columns).to_csv(missing_path, index=False, encoding="utf-8")
        if abstracts_path:
            pd.DataFrame(abstract_rows).to_csv(abstracts_path, index=False, encoding="utf-8")

    atexit.register(save_progress)

    for i, (_, row) in enumerate(oa_data.iterrows(), start=1):
        if i % 10 == 0:
            save_progress()
        doi = normalize_doi(row["DOI"])
        title = row.get("Title", f"article_{i}")
        year = row.get("Year", "")
        authors = row.get("Authors", "")
        citations = row.get("Cited by", None)

        print(f"[{i}/{total_after_metadata}] {title[:80]}... (DOI: {doi})")

        if doi in resumed_dois:
            skipped_resumed += 1
            print("    -> Already downloaded in a previous run (--resume) - skipping")
            continue

        abstract, source = (None, None)
        if fetch_abstracts:
            abstract, source = fetch_abstract(doi, args.email, session)
            time.sleep(REQUEST_DELAY_SEC)
            if abstract:
                abstracts_found += 1
                print(f"    -> Abstract found ({source})")
            else:
                abstracts_missing += 1
                print("    -> Abstract unavailable")
            if args.abstracts:
                abstract_rows.append({
                    "DOI": doi,
                    "Title": title,
                    "Year": year,
                    "Authors": authors,
                    "Abstract": abstract or "",
                    "Source": source or "",
                })

        # --- Keyword filter (title + abstract) ---
        if include_keywords and not matches_keywords(title, abstract, include_keywords):
            print("    -> Rejected: missing required keywords")
            rejected_by_keywords += 1
            log_rows.append({"DOI": doi, "Title": title, "Status": "rejected_keywords", "Details": "no matching include keywords"})
            continue
        if exclude_keywords and matches_keywords(title, abstract, exclude_keywords):
            print("    -> Rejected: contains an excluded keyword")
            rejected_by_keywords += 1
            log_rows.append({"DOI": doi, "Title": title, "Status": "rejected_keywords", "Details": "matched an exclude keyword"})
            continue

        try:
            citation_count = int(float(citations)) if pd.notna(citations) else 0
        except (ValueError, TypeError):
            citation_count = 0

        citations_part = f"{citation_count:05d}"
        year_part = str(year).strip() if pd.notna(year) and str(year).strip() else "no_year"
        title_part = safe_filename(title, limit=100)
        authors_part = safe_filename(authors, limit=60)
        filename = f"{citations_part}_{year_part}_{title_part}_{authors_part}.pdf"
        path = os.path.join(output_dir, filename)

        # If a file with this name already exists (two different articles with a
        # similar title), append a counter so we don't overwrite a previous download
        if os.path.exists(path):
            base, ext = os.path.splitext(filename)
            counter = 2
            while os.path.exists(path):
                filename = f"{base}_{counter}{ext}"
                path = os.path.join(output_dir, filename)
                counter += 1

        success, source, info, attempts, tried_urls = find_and_download(doi, path, ctx)

        # Sci-Hub fallback: only when every Open Access source failed.
        if not success and ctx.get("scihub_api_url"):
            scihub_tried += 1
            print("    -> No OA copy - trying the Sci-Hub scraping API...")
            sh_ok, sh_info = find_and_download_scihub(doi, path, ctx)
            time.sleep(REQUEST_DELAY_SEC)
            if sh_ok:
                success = True
                source = "Sci-Hub (API)"
                info = sh_info
            else:
                attempts.append(f"Sci-Hub API: {sh_info}")
                info = f"{info}; Sci-Hub API: {sh_info}"
                if ctx.get("scihub_disabled"):
                    print(f"    -> Sci-Hub API not reachable: {sh_info}")
                else:
                    print(f"    -> Sci-Hub API: {sh_info}")

        if success:
            print(f"    -> Downloaded via {source}: {filename}")
            downloaded += 1
            downloaded_by_source[source] = downloaded_by_source.get(source, 0) + 1
            log_rows.append({"DOI": doi, "Title": title, "Status": "downloaded", "Source": source,
                             "Details": path, "URL": info})
            continue

        status = "download_error" if tried_urls else "no_pdf"
        if status == "no_pdf":
            no_pdf += 1
        else:
            download_errors += 1
        print(f"    -> Not downloaded: {info}")
        log_rows.append({"DOI": doi, "Title": title, "Status": status, "Source": "",
                         "Details": info, "URL": " | ".join(attempts)})
        missing_row = {
            "DOI": doi,
            "DOI link": f"https://doi.org/{doi}",
            "Title": title,
            "Authors": authors,
            "Year": year,
            "Source title": row.get("Source title", ""),
            "Correspondence Address": row.get("Correspondence Address", ""),
            "Status": status,
            "Reason": info,
            "OA links to open manually": " | ".join(tried_urls),
            "Attempts": " | ".join(attempts),
        }
        if args.request_drafts:
            missing_row["Request email draft"] = request_email_draft(title, doi)
        missing_rows.append(missing_row)

    # Save logs (also written periodically during the run and at exit)
    save_progress()

    print("\n--- SUMMARY ---")
    print(f"Total unique records in CSV:            {total_records}")
    if args.include_non_oa or no_oa_column:
        print(f"Records with a DOI:                     {total_oa}")
    else:
        print(f"Records marked as Open Access:          {total_oa}")
    print(f"Records after metadata filters:         {total_after_metadata}")
    if include_keywords or exclude_keywords:
        print(f"Rejected by keyword filter:             {rejected_by_keywords}")
    print(f"Successfully downloaded PDFs:           {downloaded}")
    for source_name, count in downloaded_by_source.items():
        print(f"    via {source_name + ':':<34} {count}")
    if args.resume:
        print(f"Skipped, already downloaded (--resume): {skipped_resumed}")
    print(f"No OA version found in any source:      {no_pdf}")
    print(f"OA links found, but no PDF obtained:    {download_errors}")
    if ctx.get("scihub_api_url"):
        print(f"Sci-Hub API requested (last resort):       {scihub_tried}")
    if fetch_abstracts:
        print(f"Abstracts found:                        {abstracts_found}")
        print(f"Abstracts missing:                      {abstracts_missing}")
    print(f"\nDetailed log saved to: {log_path}")
    print(f"Articles not downloaded ({len(missing_rows)}) saved to: {missing_path}")
    if args.request_drafts:
        print("  (request them via your library / interlibrary loan, or send the email drafts in the last column)")
    else:
        print("  (request them via your library / interlibrary loan, or ask the authors - see --request-drafts)")
    if abstracts_path:
        print(f"Abstracts saved to: {abstracts_path}")
    print(f"Downloaded files are located in: {output_dir}")
    return {"downloaded": downloaded, "missing": len(missing_rows)}


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # Logs are saved periodically and via atexit, so nothing is lost.
        print("\nInterrupted - progress saved. Re-run with --resume to continue where you stopped.")
        sys.exit(130)

