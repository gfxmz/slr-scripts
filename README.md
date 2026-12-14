# scopus-oa-downloader — a tool for systematic literature reviews

![Python](https://img.shields.io/badge/python-3.9%2B-blue) ![License](https://img.shields.io/badge/license-MIT-green)

A command-line tool for researchers doing **systematic literature reviews (SLR)** and bibliometric analyses. It takes your **Scopus search export (CSV)**, applies your screening criteria, and automatically downloads the full texts (PDFs) of every article that has a **legal Open Access copy** — so you can start reading and screening instead of clicking through publisher pages one by one.

> The tool downloads **only** content that its sources report as legally Open Access (publisher OA, institutional/subject repositories, PubMed Central, arXiv). It does not bypass paywalls, bot protection or captchas. Articles it cannot obtain are listed in `missing_articles.csv`, ready for interlibrary loan or a copy request to the authors.

---

## What it does

1. **Reads and merges** every `.csv` Scopus export in a folder and removes duplicates by DOI (DOIs are normalized: case and `https://doi.org/` prefixes are handled).
2. **Filters** records by your criteria: year range, document type, citation count, Open Access type, excluded journals, and keywords (title + abstract).
3. Optionally **fetches abstracts** (CrossRef, falling back to Semantic Scholar) for screening in Rayyan, ASReview, Excel, etc.
4. **Finds a legal open copy** of each full text, asking sources in order and stopping at the first real PDF:
   **Unpaywall → arXiv → OpenAlex → Semantic Scholar → Europe PMC → CORE (optional free key) → BASE → OpenAIRE**.
5. **Verifies every download** is a complete PDF (`%PDF` header and `%%EOF` trailer); HTML landing pages are followed via their `citation_pdf_url` meta tag. Truncated files and bot-protection pages are rejected, never saved.
6. **Names files** `Citations_Year_Title_Authors.pdf`, so your folder sorts by citation count out of the box.
7. **Writes detailed logs**: `download_log.csv` (every record's outcome), `abstracts.csv` (optional), and `missing_articles.csv` — with links to open manually and, optionally, **ready-to-send author request emails** (`--request-drafts`).
8. **Resumes interrupted runs**: logs are saved every 10 records and on exit; re-run with `--resume` and the same output folder to skip what you already have.

## Requirements

- Python 3.9+
- `pandas >= 2.0.0`, `requests >= 2.31.0` (see `requirements.txt`)
- An email address — required by the free Unpaywall API ("polite pool"); no account or registration needed
- Scopus CSV exports encoded as UTF-8, containing at least the `DOI` and `Open Access` columns

## Installation

```bash
git clone <this-repository-url>
cd NEW
python -m venv .venv
# Linux/macOS: source .venv/bin/activate   |   Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Quick start

Put your Scopus exports in `data/`, then:

```bash
python scopus-oa-downloader.py --folder data --output-dir pdfs --email you@email.com --include-non-oa
```

Try it first on the bundled sample (4 records):

```bash
python scopus-oa-downloader.py --folder examples --output-dir test-run --email you@email.com --include-non-oa
```

> **Tip:** `--include-non-oa` also looks up records Scopus does *not* flag as Open Access. Many of them have a legal green-OA copy (repository, accepted manuscript) that Scopus doesn't know about — for a literature review you usually want this on.

### Resuming a run

```bash
python scopus-oa-downloader.py --folder data --output-dir pdfs --email you@email.com --include-non-oa --resume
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
| `--core-api-key KEY` | Free CORE API key (or env `CORE_API_KEY`); enables CORE as a source |
| `--per-csv` | Process each CSV separately into its own `pdf-<name>/` folder |
| `--year-from / --year-to` | Publication year range |
| `--doc-types "A,B"` | Allowed document types, e.g. `"Article,Review"` |
| `--min-citations N` | Minimum citation count |
| `--oa-types "A,B"` | Open Access types (substring match), e.g. `"Gold,Green"` |
| `--exclude-sources "A,B"` | Exclude journals/sources (substring match) |
| `--include-keywords / --exclude-keywords` | Keyword filters on title + abstract |

Full list: `python scopus-oa-downloader.py --help`.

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

Requests are rate-limited (1 s delay) and retried with backoff on 429/5xx, to be polite to the free APIs.

## Repository layout

```
NEW/
├── scopus-oa-downloader.py        the tool
├── requirements.txt               Python dependencies
├── examples/
│   └── sample_scopus_export.csv   4 records for a test run
├── data/                          put your Scopus exports here (ignored by git)
├── .gitignore
├── LICENSE                        MIT
└── README.md
```

> **Never committed** (see `.gitignore`): your Scopus exports, downloaded PDFs and logs. Scopus terms don't allow sharing exported records, and full texts stay under copyright even when Open Access.

## License

[MIT](LICENSE)
