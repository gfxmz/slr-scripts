# oa-slr-tools — a tool for systematic literature reviews

![Python](https://img.shields.io/badge/python-3.9%2B-blue) ![License](https://img.shields.io/badge/license-MIT-green)

A command-line tool for researchers doing **systematic literature reviews (SLR)** and bibliometric analyses. It takes your **Scopus search export (CSV)** — or **any CSV with a DOI column, even a plain DOI list** — applies your screening criteria, and automatically downloads the full texts (PDFs) of every article that has a **legal Open Access copy** — so you can start reading and screening instead of clicking through publisher pages one by one. A companion script, **`oa-slr-metadata.py`**, reconstructs a full Scopus-style bibliometric record from a bare DOI list (see [below](#bibliometric-metadata-from-a-doi-list-oa-slr-metadatapy)), and **`snowball.py`** grows the corpus by citation snowballing (see [below](#citation-snowballing-snowballpy)). The repository also covers the next stage of a review: **meta-prompts for synthesizing the downloaded corpus** in a RAG notebook such as NotebookLM (see [`prompts/`](#meta-prompts-for-rag-notebooks-prompts)).

> The tool downloads **only** content that its sources report as legally Open Access (publisher OA, institutional/subject repositories, PubMed Central, arXiv). It does not bypass paywalls, bot protection or captchas. Optionally, articles with no open copy anywhere can be requested from **your own Sci-Hub scraping API server** (`--scihub-api-url` — off by default, tried only after every OA source fails). Articles nothing could obtain are listed in `missing_articles.csv`, ready for interlibrary loan or a copy request to the authors.

---

## What it does

1. **Reads and merges** every `.csv` file in a folder (Scopus exports or plain DOI lists) and removes duplicates by DOI (DOIs are normalized: case and `https://doi.org/` prefixes are handled).
2. **Filters** records by your criteria: year range, document type, citation count, Open Access type, excluded journals, and keywords (title + abstract).
3. Optionally **fetches abstracts** (CrossRef, falling back to Semantic Scholar) for screening in Rayyan, ASReview, Excel, etc.
4. **Finds a legal open copy** of each full text, asking sources in order and stopping at the first real PDF:
   **Unpaywall → arXiv → OpenAlex → Semantic Scholar → Europe PMC → CORE (optional free key) → BASE → OpenAIRE**.
5. **Verifies every download** is a complete PDF (`%PDF` header and `%%EOF` trailer); HTML landing pages are followed via their `citation_pdf_url` meta tag. Truncated files and bot-protection pages are rejected, never saved.
6. **Optionally falls back to Sci-Hub** (`--scihub-api-url`): articles that *no* Open Access source could provide are requested from your own Sci-Hub scraping API server as a last resort — the legal OA chain is always tried first.
7. **Names files** `Citations_Year_Title_Authors.pdf`, so your folder sorts by citation count out of the box.
8. **Writes detailed logs**: `download_log.csv` (every record's outcome), `abstracts.csv` (optional), and `missing_articles.csv` — with links to open manually and, optionally, **ready-to-send author request emails** (`--request-drafts`).
9. **Resumes interrupted runs**: logs are saved every 10 records and on exit; re-run with `--resume` and the same output folder to skip what you already have.

## Requirements

- Python 3.9+
- `pandas >= 2.0.0`, `requests >= 2.31.0` (see `requirements.txt`)
- An email address — required by the free Unpaywall API ("polite pool"); no account or registration needed
- CSV files encoded as UTF-8 with at least a `DOI` column — a full Scopus export (recommended: `Title`, `Authors`, `Year`, `Cited by`, `Open Access` enable naming and filters), or just a list of DOIs

## Installation

```bash
git clone https://github.com/gfxmz/slr-scripts.git
cd slr-scripts
python -m venv .venv
# Linux/macOS: source .venv/bin/activate   |   Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Quick start

> **Best workflow: a full Scopus export.** Export your search results from Scopus with the `DOI`, `Open Access`, `Title`, `Authors`, `Year` and `Cited by` fields — the metadata gives readable, citation-sorted file names and enables all filters. **A plain DOI list is also fine** (see [below](#a-plain-doi-list-no-scopus-export-needed)) — and if you run [`oa-slr-metadata.py`](#bibliometric-metadata-from-a-doi-list-oa-slr-metadatapy) first, it reconstructs the Scopus-style metadata for you, so you lose nothing but the Scopus-proprietary fields (EID, exact Scopus citation counts).

Put your Scopus exports in `data/`, then:

```bash
python oa-slr-tools.py --folder data --output-dir pdfs --email you@email.com --include-non-oa
```

Try it first on the bundled sample (4 records):

```bash
python oa-slr-tools.py --folder examples --output-dir test-run --email you@email.com --include-non-oa
```

> **Tip:** `--include-non-oa` also looks up records Scopus does *not* flag as Open Access. Many of them have a legal green-OA copy (repository, accepted manuscript) that Scopus doesn't know about — for a literature review you usually want this on.

### A plain DOI list (no Scopus export needed)

A DOI list is a perfectly good input when you already have the DOIs — from a reference list, another database, or a colleague. The Scopus export remains the recommended workflow because its metadata powers file naming and filtering, but nothing about the download itself depends on it.

Any CSV with a `DOI` column works. If there is no `Open Access` column, every record with a DOI is processed automatically (same as `--include-non-oa`):

```csv
DOI
10.7717/peerj.4375
10.48550/arXiv.1706.03762
10.1038/nature14539
```

```bash
python oa-slr-tools.py --folder dois --output-dir pdfs --email you@email.com
```

Without `Title`/`Authors`/`Year`/`Cited by` columns, files get fallback names (`00000_no_year_article_N.pdf`); add those columns if you want readable, citation-sorted file names — or let [`oa-slr-metadata.py`](#bibliometric-metadata-from-a-doi-list-oa-slr-metadatapy) reconstruct them from the DOIs automatically. Metadata filters that need a missing column are skipped with a warning; abstracts and keyword filters still work (they fetch abstracts by DOI).

### Resuming a run

```bash
python oa-slr-tools.py --folder data --output-dir pdfs --email you@email.com --include-non-oa --resume
```

Skips articles whose PDF is already in the output folder (verified against `download_log.csv`) and retries everything else.

## Main arguments

| Argument | Description |
|---|---|
| `--folder PATH` | Folder with the Scopus CSV files (required) |
| `--email ADDRESS` | Email for the Unpaywall/CrossRef APIs (required) |
| `--output-dir PATH` | Destination for PDFs and logs (default `./downloaded_pdfs`) |
| `--include-non-oa` | Also look up records not marked OA in Scopus |
| `--resume` | Skip articles already downloaded in a previous run |
| `--abstracts` | Save fetched abstracts to `abstracts.csv` |
| `--request-drafts` | Add author copy-request email drafts to `missing_articles.csv` |
| `--scihub-api-url URL` | Sci-Hub fallback: URL of your scraping API server (e.g. `http://127.0.0.1:5000`, or env `SCIHUB_API_URL`); last resort after all OA sources fail |
| `--core-api-key KEY` | Free CORE API key (or env `CORE_API_KEY`); enables CORE as a source |
| `--per-csv` | Process each CSV separately into its own `pdf-<name>/` folder |
| `--year-from / --year-to` | Publication year range |
| `--doc-types "A,B"` | Allowed document types, e.g. `"Article,Review"` |
| `--min-citations N` | Minimum citation count |
| `--oa-types "A,B"` | Open Access types (substring match), e.g. `"Gold,Green"` |
| `--exclude-sources "A,B"` | Exclude journals/sources (substring match) |
| `--include-keywords / --exclude-keywords` | Keyword filters on title + abstract |

Full list: `python oa-slr-tools.py --help`.

## Output files

| File | Content |
|---|---|
| `*.pdf` | Downloaded full texts, named `Citations_Year_Title_Authors.pdf` |
| `download_log.csv` | One row per processed record: status (`downloaded`, `no_pdf`, `download_error`, `rejected_keywords`), source, details |
| `missing_articles.csv` | Articles not obtained: DOI links, bibliographic data, links to open manually, failed attempts, optional email drafts |
| `abstracts.csv` | Abstracts for screening (only with `--abstracts`) |

For articles no open source has: request them via your library (**interlibrary loan**) or send the email draft to the corresponding author — authors are generally allowed to share private copies of their own work.

## Data sources

| Service | Used for | Key? |
|---|---|---|
| [Unpaywall](https://unpaywall.org) | all OA locations (PDF links first) | no (email required) |
| [arXiv](https://arxiv.org) | direct PDFs for arXiv DOIs | no |
| [OpenAlex](https://openalex.org) | OA locations | no |
| [Semantic Scholar](https://www.semanticscholar.org) | `openAccessPdf`, arXiv IDs, abstracts | no |
| [Europe PMC](https://europepmc.org) | PubMed Central full texts | no |
| [CORE](https://core.ac.uk) | institutional repositories | free key |
| [BASE](https://www.base-search.net) | repositories worldwide (some networks are refused; then skipped) | no |
| [OpenAIRE](https://www.openaire.eu) | European repositories (OPEN instances with matching DOI only) | no |
| [CrossRef](https://www.crossref.org) | abstracts | no |
| [Sci-Hub](https://sci-hub.se) *(optional, last resort)* | full texts no OA source has — via your own [scraping API](https://github.com/scdb-io/scrapingapi) server (`--scihub-api-url`) | your own server |

Requests are rate-limited (1 s delay) and retried with backoff on 429/5xx, to be polite to the free APIs.

### Sci-Hub fallback (optional)

For articles **no** Open Access source could provide, the tool can query Sci-Hub as a final step. It uses the official scraper API — a small server you run yourself, which does the Sci-Hub fetching (including mirror rotation and captcha handling) and answers `POST /articles` with the PDF bytes, or 404 when the article isn't in Sci-Hub's database:

```bash
pip install scrapingapi
scrapingapi -s                                        # serves http://127.0.0.1:5000

# in another terminal:
python oa-slr-tools.py --folder data --output-dir pdfs --email you@email.com --scihub-api-url http://127.0.0.1:5000
```

- **Off by default** — enable it by giving `--scihub-api-url` (or the env var `SCIHUB_API_URL`); any other server implementing the same endpoint works too.
- **Strictly a last resort**: the full legal OA chain (Unpaywall → … → OpenAIRE) is always tried first; Sci-Hub is only queried for articles that produced no PDF anywhere else.
- Downloads are verified like every other source (`%PDF` + `%%EOF`), logged with `Source = "Sci-Hub (API)"` in `download_log.csv`, and counted in the summary; failures append their reason (e.g. `not in Sci-Hub`) to `missing_articles.csv`.
- If the server isn't running, it's skipped for the whole run with a one-time note — no per-article delays.

> **Note:** Sci-Hub copies are not indexed by legal-OA aggregators, so treat this as a convenience for your own reading/screening. Cite and screen as usual; the OA sources remain the "clean" route.

## Bibliometric metadata from a DOI list (`oa-slr-metadata.py`)

`oa-slr-metadata.py` reconstructs a **Scopus-export-style bibliometric CSV from a plain DOI list**: authors, title, year, source, volume/issue/pages, citation count, document type, publication stage, Open Access status — plus abstract, affiliations, keywords, funders, FWCI, citation percentile, license, OA link and external IDs (OpenAlex, PMID, PMCID, arXiv, CORE). With a free [CORE](https://core.ac.uk/services/api) key it also fills metadata gaps from OA repository copies — valuable for theses, reports and non-English literature.

```bash
python oa-slr-metadata.py --folder dois --email you@email.com --output dois/bibliometrics.csv
```

- **Input:** CSV files with a `DOI` column, or TXT files with one DOI per line. Plain DOIs and `https://doi.org/...` URLs both work; duplicates are removed.
- **Output:** one row per DOI with Scopus column names (`Authors`, `Title`, `Year`, `EID`, `Source title`, `Volume`, `Issue`, `Pages`, `Cited by`, `Source`, `Document Type`, `Publication Stage`, `DOI`, `Open Access`, …) plus extra bibliometric columns.
- **`--resume`** skips DOIs already in the output CSV; progress is saved every 10 records and on exit, so Ctrl+C loses nothing.
- **`--core-api-key KEY`** (or env `CORE_API_KEY`) enables CORE as a gap-filling source — the same free key the downloader uses. **`--scopus-api-key`** (or env `SCOPUS_API_KEY`) adds EID and authoritative Scopus counts.
- Roughly **2–3 s per DOI** (polite 1 s delays between API requests; 2 s for CORE's free-tier rate limit).

### The two scripts together

The output uses Scopus column names, so it feeds straight into the downloader — a bare DOI list becomes a full Scopus-style workflow:

```bash
python oa-slr-metadata.py --folder dois --email you@email.com --output dois/bibliometrics.csv
python oa-slr-tools.py --folder dois --email you@email.com --include-non-oa
```

PDFs then get proper `Citations_Year_Title_Authors.pdf` names, and all metadata filters (`--year-from`, `--doc-types`, `--min-citations`, `--oa-types`, …) work on the reconstructed data.

### Where each field comes from

| Fields | Source | Key? |
|---|---|---|
| Authors, title, year, source title, volume/issue/pages, article number, publisher, ISSN/ISBN, language, license, abstract, reference count, CrossRef citation count | [CrossRef](https://api.crossref.org) | no (email) |
| "Cited by", Open Access status, document type, affiliations, keywords, funders, FWCI, citation percentile, OpenAlex/PMID/PMCID/arXiv IDs, OA link | [OpenAlex](https://openalex.org) | no (email) |
| **EID**, authoritative Scopus citation count, exact document type, publication stage | [Scopus API](https://dev.elsevier.com) (optional) | **yes** — institutional (`--scopus-api-key` or env `SCOPUS_API_KEY`) |
| Gap-filling: title, authors, year, abstract, publisher, journal, language, document type, repository OA link, CORE ID (only for fields the sources above left empty) | [CORE](https://core.ac.uk/services/api) (optional) | yes, free (`--core-api-key` or env `CORE_API_KEY`) |

Priority: Scopus (when a key is given) → CrossRef (publisher-deposited) → OpenAlex → CORE (gap-filler). CORE never overrides data from the higher-priority sources.

### Important notes

- **EID is Scopus-proprietary.** No free API provides it; the column stays empty unless you give a Scopus API key (institutional access to the Elsevier API).
- **Citation counts differ by index.** Without a Scopus key, `Cited by` is OpenAlex's count (CrossRef as fallback); Scopus has its own proprietary index, so numbers won't match a Scopus export exactly. `Citations (CrossRef)` is kept alongside for transparency.
- **Publication Stage** is a best-effort heuristic without Scopus: `Preprint` / `Article in Press` (online-first, no volume/pages yet) / `Final`.
- **Open Access** uses Scopus-style labels (`All Open Access; Gold Open Access`, `… Green …`, `… Hybrid Gold …`, `… Bronze …`, `… Diamond …`), so the downloader's `--oa-types` filter works on the reconstructed CSV.
- **arXiv DOIs** (`10.48550/arXiv.*`) are registered with DataCite, not CrossRef — OpenAlex covers them, so they still get full metadata.
- **CORE only knows OA repository copies** — it won't find a paywalled paper with no repository deposit, and it has no citation index of its own. Its occasional `citationCount` (a Microsoft Academic Graph enrichment) is used only as a last resort and flagged in `Lookup notes`; when CORE is the only OA evidence, the Open Access label is inferred as Green and flagged too.
- DOIs not found in any source still get a row, with the reason in `Lookup notes`.

## Citation snowballing (`snowball.py`)

`snowball.py` grows your corpus beyond the database search — the classic SLR technique of **citation snowballing**:

- **backward snowballing** — the works each seed article *cites* (its reference list),
- **forward snowballing** — the works that *cite* each seed article (newer research building on it).

Sources: **OpenAlex** (primary, free, no key) with **Semantic Scholar** as automatic fallback for DOIs OpenAlex doesn't know (`--source semantic-scholar` to use it alone). Only bibliographic metadata is fetched — no full texts are downloaded at this stage.

```bash
python snowball.py --folder seeds --email you@email.com
```

Input: CSV files with a `DOI` column (your Scopus export, `bibliometrics.csv`, or a previous `candidates.csv`) or TXT files with one DOI per line.

### The candidate queue

Results land in **`candidates.csv`** — a screening queue with one row per discovered paper:

| Column | Meaning |
|---|---|
| `DOI`, `Title`, `Year`, `Authors`, `Cited by` | bibliographic data (Scopus-style author initials) |
| `Open Access`, `OA link` | OA status label and best open link, when known |
| `Direction` | `backward`, `forward`, or both (`backward; forward`) |
| `Seed DOI` | which seed article(s) led to this paper |
| `Round` | snowballing generation (1, 2, …) |
| `Source` | `OpenAlex` or `Semantic Scholar` |
| `Status` | `candidate` — edit to `included` / `excluded` while screening |
| `Notes` | e.g. `no DOI - resolve manually` (the OpenAlex ID is kept) |

Queue semantics: candidates are **deduplicated** against the seed set and the existing queue; a paper found from several seeds or both directions gets **one merged row** with full provenance. Papers without a DOI are kept (with their OpenAlex ID) rather than silently dropped.

### Options

| Argument | Default | Description |
|---|---|---|
| `--direction backward\|forward\|both` | `both` | which snowballing direction(s) to run |
| `--source auto\|openalex\|semantic-scholar` | `auto` | OpenAlex first, Semantic Scholar fallback |
| `--max-backward N` | 200 | max references fetched per seed |
| `--max-forward N` | 200 | max citing works per seed, **most-cited first** |
| `--output PATH` | `candidates.csv` | queue location |
| `--resume` | off | keep the queue, skip already-processed seeds (state in `<output>.state.json`), increment the round |

### Iterative snowballing (rounds)

The queue is itself a valid seed input, so you can snowball generation after generation:

```bash
# round 1: snowball your original seeds
python snowball.py --folder seeds --email you@email.com
# screen candidates.csv (Status column), then round 2: snowball the survivors
python snowball.py --folder . --email you@email.com --resume
```

Already-queued DOIs are never re-added; new discoveries get `Round` 2, 3, … so you can trace how each paper entered the review. Stop when a round yields few or no new relevant candidates (saturation).

### The full pipeline

```
Scopus export / DOI list
   └─► snowball.py            → candidates.csv (screen the queue)
         └─► oa-slr-metadata.py → bibliometrics.csv (Scopus-style metadata)
               └─► oa-slr-tools.py → PDFs + download_log.csv + missing_articles.csv
                     └─► prompts/  → synthesis in NotebookLM
```

Every stage's output is the next stage's input (all share the `DOI` column). Notes: forward snowballing of highly-cited papers is capped (`--max-forward`) and sorted by citation count, so you get the most influential citing works first; Semantic Scholar without an API key is rate-limited — the script retries with backoff, but OpenAlex is the more reliable workhorse.

## Meta-prompts for RAG notebooks (`prompts/`)

The repository also includes **meta-prompts for the synthesis stage** of a literature review — instruction documents for RAG notebook tools such as **Google NotebookLM**, where you upload the downloaded PDFs as sources and let the model synthesize them.

Three example meta-prompts are provided (from a research project on dark markets), each in two formats with identical content:

| Prompt | What it produces |
|---|---|
| `dark_markets_meta-analysis` | Systematic review and meta-analytic synthesis: descriptive map of the corpus, standardized extraction codebook, comparability groups, effect-direction synthesis, risk-of-bias and certainty-of-evidence appraisal, evidence gap map, extraction sheets, CSV coding data and APA/BibTeX bibliography |
| `dark_markets_theories_and_paradigms_review` | Critical map of the theoretical landscape: theories and paradigms used, their origins, how they are operationalised, empirical support and counter-evidence, debates, and paths to an integrated conceptual framework |
| `dark_markets_methodology_review` | Methodological review: research designs, data collection and cleaning, measurement, analysis, validation, ethical and legal handling — with technical parameters, sample sizes and reported limitations |

- **`.md`** — Markdown, for pasting into a chat or uploading as a notebook source.
- **`.xml`** — the same instructions in a structured XML format, for tools that prefer marked-up input.

**How to use them (NotebookLM-style workflow):**

1. Download your corpus with `oa-slr-tools.py` (the PDFs land in your output folder).
2. Create a notebook and upload the PDFs as sources.
3. Upload **one** meta-prompt file as an additional source. Each file starts with a notice — *"TASK INSTRUCTIONS — NOT A SCIENTIFIC SOURCE"* — telling the model to treat it as instructions only, never to cite it or count it as literature.
4. In the chat, ask the notebook to follow the instruction document (e.g. "Follow the task instructions and produce Part I"). The prompts support partial outputs and continuation (`[CONTINUED — type: continue from chapter / sheet X]`) for long syntheses.

**Built-in scholarly-integrity rules** (shared by all three prompts): use only the attached sources; fabricate nothing (missing data is marked `[NO DATA]`, unknown pages `[PAGE UNKNOWN]`); copy numbers exactly with units, periods and page references; mark computed values `[COMPUTED]` and the model's own synthesis `[SYNTHESIS]` / `[APPRAISAL]` / `[INTERPRETATION]`; verbatim quotations with page numbers; APA 7 citations for every claim; flag shared datasets so they are not counted as independent evidence.

The prompts are topic-specific examples, but their structure — parameters, integrity rules, codebook, output structure — can be adapted to any review topic by editing the `PARAMETERS` section and the topic-specific codebook/outcome sections.

# sci-hub-dl.py — a tool for downloading PDFs from Sci-Hub by DOI

A standalone downloader for the **last-resort stage** of a literature review: give it DOIs and it fetches the full texts from **Sci-Hub mirrors**, handling the bot protection the mirrors use today. It complements `oa-slr-tools.py` (which downloads the *legal Open Access* copies first) — use it for the articles no OA source could provide.

```bash
python scihub-dl.py 10.1038/nature12373                      # one DOI
python scihub-dl.py dois.csv --output-dir pdfs               # a CSV with a DOI column
python scihub-dl.py data --output-dir pdfs                   # a folder of CSV/TXT files
python scihub-dl.py 10.1038/nature12373 --mirrors sci-hub.al,sci-hub.pl
```

- **Input:** a single DOI, a CSV (any column named `DOI`, or the first column), a TXT with one DOI per line, or a folder of such files. `https://doi.org/...` prefixes are stripped; duplicates are removed.
- **Output:** PDFs in `--output-dir` (default `./scihub_pdfs`), named after the file Sci-Hub serves; a `failed_dois.txt` retry list for anything that could not be obtained.
- **Mirrors:** `--mirrors` takes a comma-separated list, tried in order (default `sci-hub.reatk.com, sci-hub.pl, sci-hub.al`). If one walls or times out, the next is used.
- **Politeness:** `--delay` seconds between DOIs (default 4).

### How it gets past the walls

Sci-Hub mirrors protect themselves differently; the script detects and handles each case:

| Wall | Where | Handling |
|---|---|---|
| **Altcha proof-of-work** ("Are you a robot?") | `sci-hub.pl` | Solved in-process: brute-forces `sha256(salt + number)` (~0.1 s), posts the base64 payload to `/captcha/solution/{id}`. The session cookie (valid for months) is cached in `<output-dir>/.scihub_session.json`, so a batch solves the captcha **once per mirror**, not per DOI. |
| **Cloudflare Turnstile** | `sci-hub.reatk.com` | Detected and reported — needs one manual solve in a real browser; the `scihub_verified` cookie then lasts 30 min. Not solvable by script (by design). |
| **Sci-Net request page** | `sci-hub.al` | Paper not in the database — the mirror asks you to request it from the Sci-Net community. Reported as "not in the database". |
| **Shared storage host** | all mirrors | Final fallback: `https://sci.bban.top/pdf/{doi}.pdf` serves the PDF directly for any paper in Sci-Hub's collection, even when no mirror rendered an article page. |

Every download is verified (`%PDF` header + `%%EOF` trailer) — HTML wall pages are never saved as PDFs.

> **Note:** Sci-Hub copies are not indexed by legal-OA aggregators. Use them for your own reading and screening; the OA sources in `oa-slr-tools.py` remain the "clean" route.

## Repository layout

```
slr-scripts/
├── oa-slr-tools.py                full-text downloader (Scopus export or DOI list)
├── oa-slr-metadata.py             DOI list -> Scopus-style bibliometric CSV
├── snowball.py                    citation snowballing -> candidate queue
├── scihub-dl.py                   Sci-Hub PDF downloader (DOI / CSV / folder)
├── requirements.txt               Python dependencies
├── prompts/                       meta-prompts for RAG notebooks (NotebookLM)
│   ├── dark_markets_meta-analysis.md / .xml
│   ├── dark_markets_theories_and_paradigms_review.md / .xml
│   └── dark_markets_methodology_review.md / .xml
├── examples/
│   ├── sample_scopus_export.csv   4 records for a test run
│   └── sample_scihub_dois.csv     3 DOIs for a scihub-dl.py test run
├── data/                          put your Scopus exports here (ignored by git)
├── .gitignore
├── LICENSE                        MIT
└── README.md
```

> **Never committed** (see `.gitignore`): your Scopus exports, downloaded PDFs and logs. Scopus terms don't allow sharing exported records, and full texts stay under copyright even when Open Access.

## License

[MIT](LICENSE)
