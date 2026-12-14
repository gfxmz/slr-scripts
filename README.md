# oa-slr-tools — a tool for systematic literature reviews

![Python](https://img.shields.io/badge/python-3.9%2B-blue) ![License](https://img.shields.io/badge/license-MIT-green)

A command-line tool for researchers doing **systematic literature reviews (SLR)** and bibliometric analyses. It takes your **Scopus search export (CSV)** — or **any CSV with a DOI column, even a plain DOI list** — applies your screening criteria, and automatically downloads the full texts (PDFs) of every article that has a **legal Open Access copy** — so you can start reading and screening instead of clicking through publisher pages one by one. The repository also covers the next stage of a review: **meta-prompts for synthesizing the downloaded corpus** in a RAG notebook such as NotebookLM (see [`prompts/`](#meta-prompts-for-rag-notebooks-prompts)).

> The tool downloads **only** content that its sources report as legally Open Access (publisher OA, institutional/subject repositories, PubMed Central, arXiv). It does not bypass paywalls, bot protection or captchas. Articles it cannot obtain are listed in `missing_articles.csv`, ready for interlibrary loan or a copy request to the authors.

---

## What it does

1. **Reads and merges** every `.csv` file in a folder (Scopus exports or plain DOI lists) and removes duplicates by DOI (DOIs are normalized: case and `https://doi.org/` prefixes are handled).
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

> **Best workflow: a full Scopus export.** Export your search results from Scopus with the `DOI`, `Open Access`, `Title`, `Authors`, `Year` and `Cited by` fields — the metadata gives readable, citation-sorted file names and enables all filters. **A plain DOI list is also fine** (see [below](#a-plain-doi-list-no-scopus-export-needed)) — you only lose the metadata-based naming and filters, not the downloads.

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

Without `Title`/`Authors`/`Year`/`Cited by` columns, files get fallback names (`00000_no_year_article_N.pdf`); add those columns if you want readable, citation-sorted file names. Metadata filters that need a missing column are skipped with a warning; abstracts and keyword filters still work (they fetch abstracts by DOI).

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

Requests are rate-limited (1 s delay) and retried with backoff on 429/5xx, to be polite to the free APIs.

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

## Repository layout

```
slr-scripts/
├── oa-slr-tools.py                the tool
├── requirements.txt               Python dependencies
├── prompts/                       meta-prompts for RAG notebooks (NotebookLM)
│   ├── dark_markets_meta-analysis.md / .xml
│   ├── dark_markets_theories_and_paradigms_review.md / .xml
│   └── dark_markets_methodology_review.md / .xml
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
