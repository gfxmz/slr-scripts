#!/usr/bin/env python3
"""
snowball.py
-----------
Part of oa-slr-tools (https://github.com/gfxmz/slr-scripts)

Citation snowballing for systematic literature reviews. For a set of seed
DOIs it retrieves:
  - backward snowballing: the works each seed CITES (its references),
  - forward snowballing:  the works that CITE each seed,
from OpenAlex (primary, free) or Semantic Scholar (fallback / alternative).

Results go into a candidate queue (candidates.csv) with a DOI column, so the
queue feeds straight into the other tools:

    python snowball.py --folder seeds --email you@email.com
    python oa-slr-metadata.py --folder . --email you@email.com --output bibliometrics.csv
    python oa-slr-tools.py --folder . --email you@email.com --include-non-oa

Queue behaviour:
  - candidates are deduplicated against the seed set and the existing queue,
  - a paper found from several seeds / both directions gets one row with all
    provenance ("Seed DOI", "Direction" joined with "; "),
  - every run is one snowballing round ("Round" column); --resume continues
    the queue and skips seeds already processed (state in <output>.state.json),
  - to snowball the next generation, run again with the queue as input:
        python snowball.py --folder . --email you@email.com --resume
    (candidates.csv has a DOI column; already-queued DOIs are never re-added).

Input: CSV files with a DOI column, or TXT files with one DOI per line.
Only legally open metadata is used; no full texts are downloaded here.

Usage (full argument list: python snowball.py --help):
    python snowball.py --folder ./seeds --email you@email.com
    python snowball.py --folder ./seeds --email you@email.com --direction backward --max-forward 100

Required libraries: pip install -r requirements.txt
License: MIT (see LICENSE in the repository)
"""

import argparse
import atexit
import glob
import json
import os
import re
import sys
import time

import pandas as pd
import requests

OPENALEX_WORK_URL = "https://api.openalex.org/works/doi:{doi}"
OPENALEX_SEARCH_URL = "https://api.openalex.org/works"
S2_REFERENCES_URL = "https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}/references"
S2_CITATIONS_URL = "https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}/citations"
S2_FIELDS = "title,year,authors,citationCount,externalIds,openAccessPdf"
REQUEST_DELAY_SEC = 1.0  # delay between requests to be polite to the free APIs
OPENALEX_BATCH_SIZE = 50  # max OR-ed values in one OpenAlex filter

COLUMNS = [
    "DOI", "Title", "Year", "Authors", "Cited by", "Open Access", "OA link",
    "Direction", "Seed DOI", "Round", "Source", "OpenAlex ID", "Status", "Notes",
]

OA_STATUS_MAP = {
    "diamond": "All Open Access; Diamond Open Access",
    "gold": "All Open Access; Gold Open Access",
    "hybrid": "All Open Access; Hybrid Gold Open Access",
    "green": "All Open Access; Green Open Access",
    "bronze": "All Open Access; Bronze Open Access",
    "closed": "",
}


def normalize_doi(raw):
    doi = str(raw).strip().lower()
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)


def initials(given):
    parts = re.split(r"[\s.\-]+", str(given or "").strip())
    return "".join(p[0].upper() + "." for p in parts if p)


def authors_from_names(names):
    """'Given Family' display names -> Scopus-style 'Family G.I.' list."""
    scopus = []
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        if "," in name:
            family, _, given = name.partition(",")
            scopus.append(f"{family.strip()} {initials(given)}".strip())
        else:
            parts = name.split()
            if len(parts) >= 2:
                scopus.append(f"{parts[-1]} {initials(' '.join(parts[:-1]))}")
            else:
                scopus.append(name)
    return ", ".join(scopus)


def openalex_short_id(url_or_id):
    """'https://openalex.org/W123' -> 'W123'."""
    return str(url_or_id or "").rsplit("/", 1)[-1]


def _json_get(session, url, retries=3, **kwargs):
    """GETs a JSON API. Retries with backoff on rate limits / transient errors
    (Semantic Scholar throttles aggressively without an API key)."""
    for attempt in range(retries + 1):
        resp = session.get(url, timeout=30, **kwargs)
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


# ---------------------------------------------------------------------------
# OpenAlex
# ---------------------------------------------------------------------------

def fetch_seed_openalex(doi, ctx):
    return _json_get(ctx["session"], OPENALEX_WORK_URL.format(doi=doi),
                     params={"mailto": ctx["email"]})


def backward_openalex(seed_work, ctx, cap):
    """The works this seed cites: referenced_works IDs, resolved in batches."""
    ids = [openalex_short_id(w) for w in seed_work.get("referenced_works") or []]
    results = []
    for start in range(0, min(len(ids), cap), OPENALEX_BATCH_SIZE):
        chunk = ids[start:start + OPENALEX_BATCH_SIZE]
        data = _json_get(ctx["session"], OPENALEX_SEARCH_URL,
                         params={"filter": "ids.openalex:" + "|".join(chunk),
                                 "per-page": OPENALEX_BATCH_SIZE, "mailto": ctx["email"]})
        time.sleep(REQUEST_DELAY_SEC)
        results += (data or {}).get("results") or []
        if len(results) >= cap:
            break
    return results[:cap]


def forward_openalex(seed_work, ctx, cap):
    """Works citing this seed, most-cited first (cursor pagination)."""
    seed_id = openalex_short_id(seed_work.get("id"))
    results, cursor = [], "*"
    while len(results) < cap and cursor:
        data = _json_get(ctx["session"], OPENALEX_SEARCH_URL,
                         params={"filter": f"cites:{seed_id}", "sort": "cited_by_count:desc",
                                 "per-page": min(cap - len(results), 200),
                                 "cursor": cursor, "mailto": ctx["email"]})
        time.sleep(REQUEST_DELAY_SEC)
        if not data:
            break
        results += data.get("results") or []
        cursor = (data.get("meta") or {}).get("next_cursor")
    return results[:cap]


def row_from_openalex(work, direction, seed_doi, round_no):
    ids = work.get("ids") or {}
    doi = normalize_doi(ids.get("doi") or "") if ids.get("doi") else ""
    names = [(a.get("author") or {}).get("display_name") or ""
             for a in work.get("authorships") or []]
    oa_status = (work.get("open_access") or {}).get("oa_status") or ""
    best_oa = work.get("best_oa_location") or {}
    notes = [] if doi else ["no DOI - resolve manually (OpenAlex ID kept)"]
    return {
        "DOI": doi,
        "Title": work.get("display_name") or work.get("title") or "",
        "Year": work.get("publication_year"),
        "Authors": authors_from_names(names),
        "Cited by": work.get("cited_by_count"),
        "Open Access": OA_STATUS_MAP.get(oa_status, ""),
        "OA link": best_oa.get("pdf_url") or best_oa.get("landing_page_url") or "",
        "Direction": direction,
        "Seed DOI": seed_doi,
        "Round": round_no,
        "Source": "OpenAlex",
        "OpenAlex ID": openalex_short_id(work.get("id")),
        "Status": "candidate",
        "Notes": "; ".join(notes),
    }


# ---------------------------------------------------------------------------
# Semantic Scholar (fallback / alternative)
# ---------------------------------------------------------------------------

def s2_papers(url, doi, ctx, cap):
    """Paginates /references (citedPaper) or /citations (citingPaper)."""
    papers, offset = [], 0
    while len(papers) < cap:
        limit = min(cap - len(papers), 1000)
        data = _json_get(ctx["session"], url.format(doi=doi),
                         params={"fields": S2_FIELDS, "limit": limit, "offset": offset})
        time.sleep(REQUEST_DELAY_SEC)
        if not data:
            break
        batch = data.get("data") or []
        for item in batch:
            paper = item.get("citedPaper") or item.get("citingPaper") or {}
            if paper:
                papers.append(paper)
        if len(batch) < limit or not data.get("next"):
            break
        offset = data["next"]
    return papers[:cap]


def row_from_s2(paper, direction, seed_doi, round_no):
    ext = paper.get("externalIds") or {}
    doi = normalize_doi(ext.get("DOI") or "") if ext.get("DOI") else ""
    names = [a.get("name") or "" for a in paper.get("authors") or []]
    oa_pdf = (paper.get("openAccessPdf") or {}).get("url") or ""
    notes = [] if doi else ["no DOI - resolve manually (title/year kept)"]
    return {
        "DOI": doi,
        "Title": paper.get("title") or "",
        "Year": paper.get("year"),
        "Authors": authors_from_names(names),
        "Cited by": paper.get("citationCount"),
        "Open Access": "All Open Access" if oa_pdf else "",
        "OA link": oa_pdf,
        "Direction": direction,
        "Seed DOI": seed_doi,
        "Round": round_no,
        "Source": "Semantic Scholar",
        "OpenAlex ID": "",
        "Status": "candidate",
        "Notes": "; ".join(notes),
    }


# ---------------------------------------------------------------------------
# Candidate queue
# ---------------------------------------------------------------------------

def queue_key(row):
    """DOI when available; otherwise the source ID, so nothing is lost."""
    if row.get("DOI"):
        return "doi:" + row["DOI"]
    if row.get("OpenAlex ID"):
        return "openalex:" + row["OpenAlex ID"]
    return "title:" + re.sub(r"\W+", "", str(row.get("Title") or "").lower())[:80] + ":" + str(row.get("Year") or "")


class Queue:
    def __init__(self, rows=None):
        self.rows = {}
        for row in rows or []:
            self.rows[queue_key(row)] = row

    def add(self, row, seed_dois):
        """Adds a candidate; merges provenance if already queued.
        Returns True if it was new. Never re-adds a seed DOI."""
        if row.get("DOI") and row["DOI"] in seed_dois:
            return False
        key = queue_key(row)
        existing = self.rows.get(key)
        if existing is None:
            self.rows[key] = row
            return True
        for col in ("Direction", "Seed DOI"):
            values = list(dict.fromkeys(
                str(existing.get(col) or "").split("; ") + str(row.get(col) or "").split("; ")))
            existing[col] = "; ".join(v for v in values if v)
        # fill metadata gaps in the existing row from the new sighting
        for col in COLUMNS:
            if existing.get(col) in (None, "") and row.get(col) not in (None, ""):
                existing[col] = row[col]
        return False

    def frame(self):
        return pd.DataFrame(list(self.rows.values()), columns=COLUMNS)


def read_dois(folder):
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
    print(f"Found {len(files)} file(s), {len(unique)} unique seed DOI(s).")
    return unique


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Citation snowballing: backward (references) and forward (citing works) "
                    "from OpenAlex / Semantic Scholar into a candidate queue")
    parser.add_argument("--folder", required=True,
                        help="Folder with seed DOI lists: CSV files with a DOI column, or TXT (one DOI per line). "
                             "candidates.csv itself is a valid input for the next round")
    parser.add_argument("--email", required=True, help="Email address for the OpenAlex polite pool")
    parser.add_argument("--output", default="candidates.csv",
                        help="Candidate queue CSV (default: ./candidates.csv)")
    parser.add_argument("--direction", choices=["backward", "forward", "both"], default="both",
                        help="backward = works the seeds cite; forward = works citing the seeds (default: both)")
    parser.add_argument("--source", choices=["auto", "openalex", "semantic-scholar"], default="auto",
                        help="auto = OpenAlex first, Semantic Scholar when OpenAlex doesn't know the DOI (default)")
    parser.add_argument("--max-backward", type=int, default=200,
                        help="Max references fetched per seed (default: 200)")
    parser.add_argument("--max-forward", type=int, default=200,
                        help="Max citing works fetched per seed, most-cited first (default: 200)")
    parser.add_argument("--resume", action="store_true",
                        help="Continue the existing queue: keep its rows, skip seeds already processed "
                             "(state in <output>.state.json), increment the round number")
    args = parser.parse_args()
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; oa-slr-tools/1.0)"})
    ctx = {"session": session, "email": args.email}

    seeds = read_dois(args.folder)
    seed_set = set(seeds)
    state_path = args.output + ".state.json"
    state = {"processed_seeds": [], "round": 0}
    queue = Queue()

    if args.resume:
        if os.path.exists(args.output):
            try:
                prev = pd.read_csv(args.output, encoding="utf-8")
                queue = Queue(prev.reindex(columns=COLUMNS).fillna("").to_dict("records"))
                print(f"--resume: {len(queue.rows)} candidate(s) already in the queue.")
            except Exception as e:
                print(f"Warning: could not read {args.output} for --resume: {e}")
        if os.path.exists(state_path):
            try:
                with open(state_path, encoding="utf-8") as f:
                    state = json.load(f)
            except Exception as e:
                print(f"Warning: could not read state file: {e}")
    round_no = int(state.get("round", 0)) + 1
    processed = set(state.get("processed_seeds") or [])
    print(f"Snowballing round {round_no}: {len(seeds)} seed(s), direction={args.direction}, source={args.source}\n")

    def save_progress():
        queue.frame().to_csv(args.output, index=False, encoding="utf-8")
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"processed_seeds": sorted(processed), "round": round_no}, f, indent=1)

    atexit.register(save_progress)

    added = merged = skipped_seeds = failed = 0
    backward_total = forward_total = 0
    for i, doi in enumerate(seeds, start=1):
        if i % 5 == 0:
            save_progress()
        if doi in processed:
            print(f"[{i}/{len(seeds)}] {doi} -> already processed (--resume), skipping")
            skipped_seeds += 1
            continue

        print(f"[{i}/{len(seeds)}] {doi}")
        new_before = len(queue.rows)
        seed_work = None
        if args.source in ("auto", "openalex"):
            seed_work = fetch_seed_openalex(doi, ctx)
            time.sleep(REQUEST_DELAY_SEC)

        if seed_work:
            title = (seed_work.get("display_name") or "")[:70]
            print(f"    OpenAlex: {title} (cites {len(seed_work.get('referenced_works') or [])}, "
                  f"cited by {seed_work.get('cited_by_count')})")
            if args.direction in ("backward", "both"):
                refs = backward_openalex(seed_work, ctx, args.max_backward)
                backward_total += len(refs)
                for w in refs:
                    if queue.add(row_from_openalex(w, "backward", doi, round_no), seed_set):
                        added += 1
                    else:
                        merged += 1
                print(f"    backward: {len(refs)} reference(s)")
            if args.direction in ("forward", "both"):
                citing = forward_openalex(seed_work, ctx, args.max_forward)
                forward_total += len(citing)
                for w in citing:
                    if queue.add(row_from_openalex(w, "forward", doi, round_no), seed_set):
                        added += 1
                    else:
                        merged += 1
                print(f"    forward:  {len(citing)} citing work(s) (cap {args.max_forward})")
        elif args.source in ("auto", "semantic-scholar"):
            print("    Not in OpenAlex - trying Semantic Scholar...")
            got = False
            if args.direction in ("backward", "both"):
                refs = s2_papers(S2_REFERENCES_URL, doi, ctx, args.max_backward)
                if refs:
                    got = True
                    backward_total += len(refs)
                    for p in refs:
                        if queue.add(row_from_s2(p, "backward", doi, round_no), seed_set):
                            added += 1
                        else:
                            merged += 1
                    print(f"    backward: {len(refs)} reference(s) [Semantic Scholar]")
            if args.direction in ("forward", "both"):
                citing = s2_papers(S2_CITATIONS_URL, doi, ctx, args.max_forward)
                if citing:
                    got = True
                    forward_total += len(citing)
                    for p in citing:
                        if queue.add(row_from_s2(p, "forward", doi, round_no), seed_set):
                            added += 1
                        else:
                            merged += 1
                    print(f"    forward:  {len(citing)} citing work(s) [Semantic Scholar]")
            if not got:
                failed += 1
                print("    Not found in either source (or rate-limited) - no candidates from this seed.")
        else:
            failed += 1
            print("    Not found in OpenAlex - no candidates from this seed.")

        processed.add(doi)
        print(f"    queue: +{len(queue.rows) - new_before} new candidate(s)")

    save_progress()

    print("\n--- SUMMARY ---")
    print(f"Round:                        {round_no}")
    print(f"Seeds processed:              {len(seeds) - skipped_seeds - failed}/{len(seeds)}"
          f" ({skipped_seeds} skipped via --resume, {failed} not found)")
    print(f"Backward references fetched:  {backward_total}")
    print(f"Forward citing works fetched: {forward_total}")
    print(f"New candidates added:         {added}")
    print(f"Duplicates merged/skipped:    {merged}")
    print(f"Total queue size:             {len(queue.rows)}")
    print(f"\nCandidate queue saved to: {args.output}")
    print("Next steps:")
    print("  - screen the queue (Status column), then enrich / download:")
    print(f"      python oa-slr-metadata.py --folder {os.path.dirname(args.output) or '.'} --email {args.email}")
    print(f"      python oa-slr-tools.py --folder {os.path.dirname(args.output) or '.'} --email {args.email} --include-non-oa")
    print("  - or snowball the next generation (the queue is a valid seed input):")
    print(f"      python snowball.py --folder {os.path.dirname(args.output) or '.'} --email {args.email} --resume")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted - queue and state saved. Re-run with --resume to continue.")
        sys.exit(130)
