#!/usr/bin/env python3
"""
oa-slr-metadata.py
------------------
Part of oa-slr-tools (https://github.com/gfxmz/slr-scripts)

Turns a plain DOI list into a Scopus-export-style bibliometric CSV. For every
DOI it queries the free CrossRef and OpenAlex APIs (and, with optional keys,
Scopus itself and CORE) and collects: authors, title, year,
source, volume/issue/pages, citation count, document type, publication stage,
Open Access status, abstract, affiliations, keywords, funders, FWCI, license,
external IDs and more. CORE (free key, core.ac.uk) acts as a gap-filler from
OA repository copies - useful for theses, reports and non-English literature.

The output uses Scopus column names ("Authors", "Title", "Year", "Source
title", "Cited by", "Document Type", "Open Access", "DOI", ...), so it can be
fed straight into oa-slr-tools.py for full-text download:

    python oa-slr-metadata.py --folder dois --email you@email.com --output bibliometrics.csv
    python oa-slr-tools.py --folder . --email you@email.com --include-non-oa

Input: CSV files with a DOI column, or .txt files with one DOI per line.
DOIs may be plain (10.1234/abc) or full URLs (https://doi.org/10.1234/abc).

Notes:
- EID is a Scopus-proprietary identifier: it is filled only when a Scopus API
  key is given (--scopus-api-key or env SCOPUS_API_KEY; requires institutional
  access to the Elsevier API). Without it the column stays empty.
- Without a Scopus key, "Cited by" comes from OpenAlex (CrossRef as fallback);
  these counts differ from Scopus, which has its own proprietary index.
- "Publication Stage" is a best-effort heuristic without a Scopus key
  (Preprint / Article in Press / Final).

Usage (full argument list: python oa-slr-metadata.py --help):
    python oa-slr-metadata.py --folder ./dois --email you@email.com
    python oa-slr-metadata.py --folder ./dois --email you@email.com --output meta.csv --resume

Required libraries: pip install -r requirements.txt
License: MIT (see LICENSE in the repository)
"""

import argparse
import atexit
import glob
import os
import re
import sys
import time

import pandas as pd
import requests

CROSSREF_URL = "https://api.crossref.org/works/{doi}"
OPENALEX_URL = "https://api.openalex.org/works/doi:{doi}"
SCOPUS_URL = "https://api.elsevier.com/content/abstract/doi/{doi}"
CORE_SEARCH_URL = "https://api.core.ac.uk/v3/search/works/"  # trailing slash: without it CORE redirects
REQUEST_DELAY_SEC = 1.0  # delay between requests to be polite to the free APIs
CORE_DELAY_SEC = 2.0  # CORE free tier: 5 single requests per 10 seconds

# Output columns: Scopus-export names first, then extra bibliometrics.
COLUMNS = [
    "Authors", "Author full names", "Affiliations", "Title", "Year", "EID",
    "Source title", "Volume", "Issue", "Pages", "Art. No.", "Cited by",
    "Source", "Document Type", "Publication Stage", "DOI", "Open Access",
    "Publisher", "ISSN", "eISSN", "ISBN", "Language", "Abstract",
    "Keywords", "Funders", "FWCI", "Citation percentile", "Citations (CrossRef)",
    "References count", "License", "OA link", "OpenAlex ID", "PMID", "PMCID",
    "arXiv ID", "CORE ID", "Metadata sources", "Lookup notes",
]

OPENALEX_TYPE_MAP = {
    "article": "Article", "review": "Review", "book-chapter": "Book chapter",
    "book": "Book", "preprint": "Preprint", "dataset": "Dataset",
    "report": "Report", "editorial": "Editorial", "letter": "Letter",
    "erratum": "Erratum", "dissertation": "Thesis", "paratext": "Note",
    "conference-paper": "Conference paper", "standard": "Note",
    "peer-review": "Note", "other": "Note",
}
CROSSREF_TYPE_MAP = {
    "journal-article": "Article", "proceedings-article": "Conference paper",
    "book-chapter": "Book chapter", "book": "Book", "monograph": "Book",
    "edited-book": "Book", "reference-book": "Book", "book-set": "Book",
    "dissertation": "Thesis", "posted-content": "Preprint", "report": "Report",
    "report-series": "Report", "dataset": "Dataset", "reference-entry": "Note",
    "standard": "Note", "journal-issue": "Note", "journal-volume": "Note",
    "component": "Note", "peer-review": "Note", "other": "Note",
}
OPENALEX_SOURCE_MAP = {
    "journal": "Journal", "conference": "Conference Proceedings",
    "repository": "Repository", "book series": "Book Series",
    "ebook platform": "Book", "other": "Other",
}
CROSSREF_SOURCE_MAP = {
    "journal-article": "Journal", "proceedings-article": "Conference Proceedings",
    "book-chapter": "Book", "book": "Book", "monograph": "Book",
    "edited-book": "Book", "posted-content": "Repository", "report": "Report",
    "dataset": "Repository", "dissertation": "Other",
}
OA_STATUS_MAP = {
    "diamond": "All Open Access; Diamond Open Access",
    "gold": "All Open Access; Gold Open Access",
    "hybrid": "All Open Access; Hybrid Gold Open Access",
    "green": "All Open Access; Green Open Access",
    "bronze": "All Open Access; Bronze Open Access",
    "closed": "",
}
CORE_TYPE_MAP = {
    "research": "Article", "article": "Article", "thesis": "Thesis",
    "dissertation": "Thesis", "preprint": "Preprint", "report": "Report",
    "workingPaper": "Report", "book": "Book", "bookPart": "Book chapter",
    "review": "Review", "conferenceObject": "Conference paper",
    "presentation": "Conference paper", "dataset": "Dataset",
    "software": "Dataset", "patent": "Note", "lecture": "Note",
    "annotation": "Note", "other": "Note",
}


def normalize_doi(raw):
    """DOIs are case-insensitive and sometimes written as full URLs."""
    doi = str(raw).strip().lower()
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)


def strip_tags(text):
    """CrossRef titles/abstracts can contain JATS XML tags - keep plain text."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(text))
    return re.sub(r"\s+", " ", text).strip()


def initials(given):
    """'John Alan' -> 'J.A.' (Scopus author-initial style)."""
    parts = re.split(r"[\s.\-]+", str(given or "").strip())
    return "".join(p[0].upper() + "." for p in parts if p)


def authors_from_crossref(authors):
    scopus, full = [], []
    for a in authors or []:
        family, given, name = a.get("family"), a.get("given"), a.get("name")
        if family:
            scopus.append(f"{family} {initials(given)}".strip())
            full.append(f"{given or ''} {family}".strip())
        elif name:  # consortium / organization names
            scopus.append(name)
            full.append(name)
    return ", ".join(scopus), ", ".join(full)


def authors_from_openalex(authorships):
    scopus, full, affiliations = [], [], []
    for auth in authorships or []:
        display = (auth.get("author") or {}).get("display_name") or ""
        if not display:
            continue
        full.append(display)
        parts = display.split()
        if len(parts) >= 2:
            scopus.append(f"{parts[-1]} {initials(' '.join(parts[:-1]))}")
        else:
            scopus.append(display)
        for inst in auth.get("institutions") or []:
            n = inst.get("display_name")
            # "OpenAlex" itself appears as a placeholder institution in some records
            if n and n != "OpenAlex" and n not in affiliations:
                affiliations.append(n)
    return ", ".join(scopus), ", ".join(full), "; ".join(affiliations)


def abstract_from_inverted(inv):
    """OpenAlex serves abstracts as an inverted index {word: [positions]}."""
    if not inv:
        return ""
    positions = [(i, word) for word, idxs in inv.items() for i in idxs]
    positions.sort()
    return " ".join(w for _, w in positions)


def crossref_year(message):
    for key in ("published-print", "published-online", "issued", "posted", "created"):
        parts = (message.get(key) or {}).get("date-parts") or [[]]
        if parts and parts[0] and parts[0][0]:
            return parts[0][0]
    return None


def publication_stage(doc_type, cr, oa, scopus_stage):
    """Best-effort heuristic; Scopus itself is authoritative when available."""
    if scopus_stage:
        return scopus_stage
    if doc_type == "Preprint":
        return "Preprint"
    biblio = oa.get("biblio") or {}
    has_locator = any([cr.get("volume"), cr.get("issue"), cr.get("page"),
                       cr.get("article-number"), biblio.get("volume"),
                       biblio.get("issue"), biblio.get("first_page")])
    if has_locator:
        return "Final"
    if cr.get("published-online") and not cr.get("published-print"):
        return "Article in Press"
    return "Final"


def arxiv_from_locations(oa):
    for loc in oa.get("locations") or []:
        for u in (loc.get("landing_page_url"), loc.get("pdf_url")):
            m = re.search(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+)", u or "")
            if m:
                return re.sub(r"\.pdf$", "", m.group(1))
    return ""


def _json_get(session, url, retries=2, **kwargs):
    """GETs a JSON API. Retries with backoff on rate limits / transient errors."""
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


def fetch_crossref(doi, ctx):
    try:
        data = _json_get(ctx["session"], CROSSREF_URL.format(doi=doi),
                         params={"mailto": ctx["email"]})
        if not data:
            return None, "CrossRef: not found"
        return data.get("message") or {}, None
    except Exception as e:
        return None, f"CrossRef: lookup failed ({e})"


def fetch_openalex(doi, ctx):
    try:
        data = _json_get(ctx["session"], OPENALEX_URL.format(doi=doi),
                         params={"mailto": ctx["email"]})
        if not data:
            return None, "OpenAlex: not found"
        return data, None
    except Exception as e:
        return None, f"OpenAlex: lookup failed ({e})"


def fetch_scopus(doi, ctx):
    """Optional: needs an institutional Elsevier API key. Fills EID and the
    authoritative Scopus citation count / document type. Defensive parsing -
    anything missing simply falls back to the free sources."""
    if not ctx.get("scopus_api_key") or ctx.get("scopus_disabled"):
        return None, None
    try:
        resp = ctx["session"].get(
            SCOPUS_URL.format(doi=doi),
            headers={"X-ELS-APIKey": ctx["scopus_api_key"], "Accept": "application/json"},
            timeout=20,
        )
        if resp.status_code in (401, 403):
            ctx["scopus_disabled"] = True
            return None, f"Scopus: HTTP {resp.status_code} (key rejected or no entitlement) - skipping Scopus for this run"
        if resp.status_code != 200:
            return None, f"Scopus: HTTP {resp.status_code}"
        core = (resp.json().get("abstracts-retrieval-response") or {}).get("coredata") or {}
        return core, None
    except Exception as e:
        return None, f"Scopus: lookup failed ({e})"


def fetch_core(doi, ctx):
    """Optional: needs a free CORE API key (core.ac.uk). CORE aggregates OA
    repository copies - a gap-filler for records CrossRef/OpenAlex miss
    (theses, reports, non-English literature). No citation index of its own."""
    if not ctx.get("core_api_key") or ctx.get("core_disabled"):
        return None, None
    try:
        resp = ctx["session"].get(
            CORE_SEARCH_URL,
            params={"q": f'doi:"{doi}"', "limit": 5, "exclude": "fullText"},
            headers={"Authorization": f"Bearer {ctx['core_api_key']}"},
            timeout=20,
        )
        if resp.status_code in (401, 403):
            ctx["core_disabled"] = True
            return None, f"CORE: HTTP {resp.status_code} (key rejected) - skipping CORE for this run"
        if resp.status_code != 200:
            return None, f"CORE: HTTP {resp.status_code}"
        results = resp.json().get("results") or []
        if not results:
            return None, "CORE: not found"
        # prefer the result whose DOI matches exactly
        for r in results:
            if normalize_doi(r.get("doi") or "") == doi:
                return r, None
        return results[0], None
    except Exception as e:
        return None, f"CORE: lookup failed ({e})"


def core_authors(work):
    """CORE author names arrive as 'Given Family' or 'Family, Given' strings."""
    scopus, full = [], []
    for a in work.get("authors") or []:
        name = a.get("name") if isinstance(a, dict) else str(a)
        name = (name or "").strip()
        if not name:
            continue
        full.append(name)
        if "," in name:
            family, _, given = name.partition(",")
            scopus.append(f"{family.strip()} {initials(given)}".strip())
        else:
            parts = name.split()
            if len(parts) >= 2:
                scopus.append(f"{parts[-1]} {initials(' '.join(parts[:-1]))}")
            else:
                scopus.append(name)
    return ", ".join(scopus), ", ".join(full)


def build_row(doi, cr, oa, sc, co=None):
    """Merges the sources into one Scopus-style row.
    Priority: Scopus (if given) > CrossRef (publisher-deposited) > OpenAlex > CORE (gap-filler)."""
    cr = cr or {}
    oa = oa or {}
    sc = sc or {}
    co = co or {}
    notes = []

    # --- Authors / affiliations ---
    cr_authors, cr_full = authors_from_crossref(cr.get("author"))
    oa_authors, oa_full, affiliations = authors_from_openalex(oa.get("authorships"))
    authors = cr_authors or oa_authors
    full_names = cr_full or oa_full
    if not authors and co:
        authors, full_names = core_authors(co)

    # --- Title / year / source ---
    title = strip_tags((cr.get("title") or [""])[0])
    subtitle = strip_tags((cr.get("subtitle") or [""])[0])
    if subtitle:
        title = f"{title}: {subtitle}"
    if not title:
        title = oa.get("display_name") or co.get("title") or ""
    year = crossref_year(cr) or oa.get("publication_year")
    if not year and co:
        year = co.get("yearPublished") or str(co.get("publishedDate") or "")[:4] or None
    if sc.get("coverDate"):
        year = str(sc["coverDate"])[:4]
    core_journal = ((co.get("journals") or [{}])[0] or {}).get("title") or ""
    source_title = ((cr.get("container-title") or [""])[0]
                    or (cr.get("event") or {}).get("name")
                    or ((oa.get("primary_location") or {}).get("source") or {}).get("display_name")
                    or core_journal
                    or sc.get("publicationName") or "")
    if sc.get("publicationName"):
        source_title = sc["publicationName"]

    # --- Volume / issue / pages ---
    biblio = oa.get("biblio") or {}
    volume = sc.get("volume") or cr.get("volume") or biblio.get("volume") or ""
    issue = sc.get("issueIdentifier") or cr.get("issue") or biblio.get("issue") or ""
    pages = sc.get("pageRange") or cr.get("page") or ""
    if not pages and (biblio.get("first_page") or biblio.get("last_page")):
        pages = "-".join(p for p in (biblio.get("first_page"), biblio.get("last_page")) if p)
    art_no = cr.get("article-number") or ""

    # --- Citation counts ---
    cited_by = sc.get("citedby-count")
    if cited_by in (None, ""):
        cited_by = oa.get("cited_by_count")
    if cited_by in (None, ""):
        cited_by = cr.get("is-referenced-by-count")
    if cited_by in (None, "") and co.get("citationCount"):
        cited_by = co["citationCount"]
        notes.append("Citation count from CORE (MAG enrichment, may be outdated)")
    cited_cr = cr.get("is-referenced-by-count")

    # --- Types / stage / OA ---
    oa_type = oa.get("type") or ""
    cr_type = cr.get("type") or ""
    doc_type = (sc.get("subtypeDescription")
                or OPENALEX_TYPE_MAP.get(oa_type)
                or CROSSREF_TYPE_MAP.get(cr_type)
                or CORE_TYPE_MAP.get(co.get("documentType") or "")
                or "Note")
    oa_source = ((oa.get("primary_location") or {}).get("source") or {}).get("type") or ""
    source_kind = OPENALEX_SOURCE_MAP.get(oa_source) or CROSSREF_SOURCE_MAP.get(cr_type) or "Other"
    if source_kind == "Conference Proceedings" and doc_type == "Article":
        doc_type = "Conference paper"
    stage = publication_stage(doc_type, cr, oa, sc.get("publicationStage"))
    oa_status = (oa.get("open_access") or {}).get("oa_status") or ""
    oa_string = OA_STATUS_MAP.get(oa_status, "")
    if not oa_string and not oa and any("creativecommons" in (lic.get("URL") or "")
                                        for lic in cr.get("license") or []):
        oa_string = "All Open Access; Gold Open Access"
        notes.append("OA inferred from a Creative Commons license (no OpenAlex record)")
    if not oa_string and co:
        oa_string = "All Open Access; Green Open Access"
        notes.append("OA type inferred from a CORE repository copy")

    # --- Identifiers ---
    ids = oa.get("ids") or {}
    pmid = (ids.get("pmid") or "").replace("https://pubmed.ncbi.nlm.nih.gov/", "")
    pmcid = (ids.get("pmcid") or "").replace("https://www.ncbi.nlm.nih.gov/pmc/articles/", "")
    if not pmid:
        pmid = co.get("pubmedId") or ""
    arxiv_id = arxiv_from_locations(oa) or co.get("arxivId") or ""

    # --- Abstract / keywords / funders ---
    abstract = (strip_tags(cr.get("abstract"))
                or abstract_from_inverted(oa.get("abstract_inverted_index"))
                or strip_tags(co.get("abstract") or co.get("abstractText")))
    keywords = "; ".join(k.get("display_name") or "" for k in oa.get("keywords") or [])
    if not keywords:
        keywords = "; ".join(cr.get("subject") or [])
    if not keywords:
        keywords = co.get("fieldOfStudy") or ""
    funders = "; ".join(
        f"{g.get('funder_display_name') or ''} ({g.get('award') or ''})".strip(" ()")
        for g in oa.get("grants") or []
    )

    # --- ISSN / eISSN / ISBN / publisher / language / license ---
    issn = eissn = ""
    issn_types = cr.get("issn-type") or []
    if issn_types:
        issn = "; ".join(i.get("value", "") for i in issn_types if i.get("type") == "print")
        eissn = "; ".join(i.get("value", "") for i in issn_types if i.get("type") == "electronic")
    if not issn and not eissn:
        issn = "; ".join(cr.get("ISSN") or [])
    oa_source_obj = ((oa.get("primary_location") or {}).get("source") or {})
    if not issn:
        issn = oa_source_obj.get("issn_l") or "; ".join(oa_source_obj.get("issn") or [])
    isbn = "; ".join(cr.get("ISBN") or [])
    publisher = cr.get("publisher") or oa_source_obj.get("host_organization_name") or co.get("publisher") or ""
    language = cr.get("language") or oa.get("language") or ""
    if not language and co:
        lang = co.get("language")
        language = (lang.get("code") if isinstance(lang, dict) else lang) or ""
    licenses = cr.get("license") or []
    license_url = "; ".join(dict.fromkeys(lic.get("URL") or "" for lic in licenses)) or (oa.get("license") or "")

    best_oa = oa.get("best_oa_location") or {}
    oa_link = best_oa.get("pdf_url") or best_oa.get("landing_page_url") or ""
    if not oa_link and co:
        oa_link = co.get("downloadUrl") or (co.get("sourceFulltextUrls") or [""])[0] or ""

    percentile = (oa.get("citation_normalized_percentile") or {}).get("value")

    sources_used = []
    if cr:
        sources_used.append("CrossRef")
    if oa:
        sources_used.append("OpenAlex")
    if sc:
        sources_used.append("Scopus")
    if co:
        sources_used.append("CORE")
    if not sources_used:
        notes.append("DOI not found in any source")

    return {
        "Authors": authors, "Author full names": full_names, "Affiliations": affiliations,
        "Title": title, "Year": year, "EID": sc.get("eid") or "",
        "Source title": source_title, "Volume": volume, "Issue": issue,
        "Pages": pages, "Art. No.": art_no, "Cited by": cited_by,
        "Source": source_kind, "Document Type": doc_type, "Publication Stage": stage,
        "DOI": doi, "Open Access": oa_string,
        "Publisher": publisher, "ISSN": issn, "eISSN": eissn, "ISBN": isbn,
        "Language": language, "Abstract": abstract, "Keywords": keywords,
        "Funders": funders, "FWCI": oa.get("fwci"), "Citation percentile": percentile,
        "Citations (CrossRef)": cited_cr, "References count": cr.get("reference-count"),
        "License": license_url, "OA link": oa_link,
        "OpenAlex ID": ids.get("openalex") or "", "PMID": pmid, "PMCID": pmcid,
        "arXiv ID": arxiv_id, "CORE ID": co.get("id") or "",
        "Metadata sources": "; ".join(sources_used), "Lookup notes": "; ".join(notes),
    }


def read_dois(folder):
    """Reads DOIs from every CSV (DOI column) and TXT (one DOI per line) in folder."""
    files = sorted(glob.glob(os.path.join(folder, "*.csv")) + glob.glob(os.path.join(folder, "*.txt")))
    if not files:
        print(f"No CSV or TXT files found in folder: {folder}")
        sys.exit(1)
    dois = []
    for file in files:
        try:
            if file.lower().endswith(".csv"):
                df = pd.read_csv(file, encoding="utf-8")
                if "DOI" not in df.columns:
                    print(f"Warning: {os.path.basename(file)} has no 'DOI' column - skipped.")
                    continue
                values = df["DOI"].dropna().astype(str).tolist()
            else:
                with open(file, encoding="utf-8") as f:
                    values = [line.strip() for line in f
                              if line.strip() and not line.strip().startswith("#")]
            dois += [normalize_doi(d) for d in values if str(d).strip()]
        except Exception as e:
            print(f"Warning: could not read {os.path.basename(file)}: {e} - skipped.")
    unique = list(dict.fromkeys(dois))
    print(f"Found {len(files)} file(s), {len(unique)} unique DOI(s) ({len(dois) - len(unique)} duplicate(s) removed).")
    return unique


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Enrich a DOI list with full bibliometric metadata (Scopus-export-style CSV)")
    parser.add_argument("--folder", required=True,
                        help="Folder with DOI lists: CSV files with a DOI column, or TXT files (one DOI per line)")
    parser.add_argument("--email", required=True,
                        help="Email address for the CrossRef/OpenAlex polite pools (no registration needed)")
    parser.add_argument("--output", default="bibliometrics.csv",
                        help="Output CSV path (default: ./bibliometrics.csv)")
    parser.add_argument("--scopus-api-key", default=os.environ.get("SCOPUS_API_KEY"),
                        help="Optional Elsevier/Scopus API key (institutional access). Fills EID and the "
                             "authoritative Scopus citation count and document type (or set SCOPUS_API_KEY)")
    parser.add_argument("--core-api-key", default=os.environ.get("CORE_API_KEY"),
                        help="Optional free CORE API key (core.ac.uk/services/api). Adds CORE as a "
                             "gap-filling metadata source for repository copies (or set CORE_API_KEY)")
    parser.add_argument("--resume", action="store_true",
                        help="Skip DOIs already present in the output CSV and keep their rows")
    args = parser.parse_args()

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; oa-slr-tools/1.0)"})
    ctx = {"session": session, "email": args.email,
           "scopus_api_key": args.scopus_api_key, "core_api_key": args.core_api_key}
    if args.scopus_api_key:
        print("Scopus API key given - EID and Scopus citation counts will be filled where available.")
    else:
        print("Note: no Scopus API key - EID stays empty; citation counts come from OpenAlex/CrossRef.")
    if args.core_api_key:
        print("CORE API key given - CORE will fill metadata gaps from repository copies.")
    else:
        print("Note: no CORE API key - CORE will be skipped (free key: core.ac.uk/services/api).")
    print()

    dois = read_dois(args.folder)

    rows = []
    done = set()
    if args.resume and os.path.exists(args.output):
        try:
            prev = pd.read_csv(args.output, encoding="utf-8")
            rows = prev.reindex(columns=COLUMNS).to_dict("records")
            done = {normalize_doi(d) for d in prev["DOI"].dropna()}
            print(f"--resume: {len(done)} DOI(s) already in {args.output} - they will be skipped.")
        except Exception as e:
            print(f"Warning: could not read {args.output} for --resume: {e}")

    def save_progress():
        pd.DataFrame(rows, columns=COLUMNS).to_csv(args.output, index=False, encoding="utf-8")

    atexit.register(save_progress)

    found_cr = found_oa = found_sc = found_core = not_found = 0
    total = len(dois)
    for i, doi in enumerate(dois, start=1):
        if i % 10 == 0:
            save_progress()
        if doi in done:
            print(f"[{i}/{total}] {doi} -> already in output (--resume), skipping")
            continue

        cr, cr_note = fetch_crossref(doi, ctx)
        time.sleep(REQUEST_DELAY_SEC)
        oa, oa_note = fetch_openalex(doi, ctx)
        time.sleep(REQUEST_DELAY_SEC)
        sc, sc_note = fetch_scopus(doi, ctx)
        if sc is not None or sc_note:
            time.sleep(REQUEST_DELAY_SEC)
        co, co_note = fetch_core(doi, ctx)
        if co is not None or co_note:
            time.sleep(CORE_DELAY_SEC)

        row = build_row(doi, cr, oa, sc, co)
        lookup_notes = "; ".join(n for n in (cr_note, oa_note, sc_note, co_note) if n)
        if lookup_notes:
            row["Lookup notes"] = "; ".join(x for x in (row["Lookup notes"], lookup_notes) if x)
        rows.append(row)

        found_cr += bool(cr)
        found_oa += bool(oa)
        found_sc += bool(sc)
        found_core += bool(co)
        if not cr and not oa and not sc and not co:
            not_found += 1
        title = (row["Title"] or "(no title)")[:70]
        print(f"[{i}/{total}] {doi} -> {title} ({row['Year'] or '?'}) "
              f"[{row['Metadata sources'] or 'not found'}]")

    save_progress()

    print("\n--- SUMMARY ---")
    print(f"Unique DOIs processed:        {total}")
    print(f"Found in CrossRef:            {found_cr}")
    print(f"Found in OpenAlex:            {found_oa}")
    if args.scopus_api_key:
        print(f"Found in Scopus:              {found_sc}")
    if args.core_api_key:
        print(f"Found in CORE:                {found_core}")
    print(f"Not found in any source:      {not_found}")
    print(f"\nBibliometric data saved to: {args.output}")
    print("You can now download the full texts with:")
    print(f"    python oa-slr-tools.py --folder {os.path.dirname(args.output) or '.'} "
          f"--email {args.email} --include-non-oa")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted - progress saved. Re-run with --resume to continue where you stopped.")
        sys.exit(130)
