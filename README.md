# slr-scripts — downloading Open Access articles from a Scopus export

![Python](https://img.shields.io/badge/python-3.9%2B-blue) ![License: MIT](https://img.shields.io/badge/license-MIT-green)

`scopus-oa-downloader.py` is for researchers doing **systematic literature reviews (SLR)** or bibliometric analyses who have exported their search results from **Scopus to CSV files**.

You point the script at a folder of CSV exports, and it:

1. **reads and merges** every `.csv` file in the folder and removes duplicates (by DOI),
2. **keeps records marked as Open Access** that have a DOI (or, with `--include-non-oa`, every record with a DOI),
3. **filters** them by your criteria: year, document type, citation count, Open Access type, source (journal) and keywords,
4. optionally **fetches abstracts** (from CrossRef, falling back to Semantic Scholar),
5. **looks for a legal, open copy** of each full text: Unpaywall first (all OA locations, not only the best one), then OpenAlex, Semantic Scholar / arXiv, Europe PMC and CORE (optional free API key). The next source is asked only if the previous one gave no working PDF,
6. **downloads the file** only if it really is a PDF (an HTML landing page is followed via its `citation_pdf_url` tag), and names it `Citations_Year_Title_Authors.pdf`, so files sort by citation count right away,
7. writes a **detailed log** (`download_log.csv`) and, optionally, an **abstracts file** (`abstracts.csv`), then prints a **summary**,
8. writes **`missing_articles.csv`**: articles it could not get, with links to open manually and the data needed to request them from your library (interlibrary loan) or from the authors.

> The script downloads **only** content that the sources above report as legally Open Access. It does not bypass paywalls, bot protection or captchas: such links land in `missing_articles.csv` for you to open in a browser.

---

## Table of contents

- [Requirements](#requirements)
- [Installation](#installation)
  - [Bash (Linux / macOS / WSL / Git Bash)](#bash-linux--macos--wsl--git-bash)
  - [PowerShell (Windows)](#powershell-windows)
- [Preparing your Scopus data](#preparing-your-scopus-data)
- [Quick start](#quick-start)
- [All arguments](#all-arguments)
- [One folder per CSV file (`--per-csv`)](#one-folder-per-csv-file---per-csv)
- [How the filters work (details)](#how-the-filters-work-details)
- [Usage examples](#usage-examples)
- [Output files](#output-files)
- [Summary printed at the end](#summary-printed-at-the-end)
- [Working with the results (bash and PowerShell)](#working-with-the-results-bash-and-powershell)
- [Data sources (APIs)](#data-sources-apis)
- [Running time](#running-time)
- [Limitations and important notes](#limitations-and-important-notes)
- [Troubleshooting](#troubleshooting)
- [Repository layout](#repository-layout)
- [License](#license)

---

## Requirements

- **Python 3.9** or newer
- The libraries in `requirements.txt`:
  - `pandas >= 2.0.0`
  - `requests >= 2.31.0`
- An internet connection
- An **email address**, which Unpaywall requires (its "polite pool"). It's free and needs no account or API key.
- CSV files exported from Scopus, encoded as **UTF-8**

---

## Installation

### Bash (Linux / macOS / WSL / Git Bash)

```bash
# 1. Clone the repository
git clone https://github.com/gfxmz/slr-scripts.git
cd slr-scripts

# 2. (Recommended) create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Check that the script runs
python scopus-oa-downloader.py --help
```

### PowerShell (Windows)

```powershell
# 1. Clone the repository
git clone https://github.com/gfxmz/slr-scripts.git
cd slr-scripts

# 2. (Recommended) create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Check that the script runs
python scopus-oa-downloader.py --help
```

> **Windows: getting "running scripts is disabled on this system" when activating the venv?**
> Allow scripts for the current PowerShell session only:
> ```powershell
> Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
> ```
> If the `python` command doesn't work, use the `py` launcher instead (e.g. `py -m venv .venv`, `py scopus-oa-downloader.py --help`).

---

## Preparing your Scopus data

1. Run your search in Scopus.
2. Select the results, then choose **Export → CSV**.
3. Include at least the fields below (some are on by default):

| CSV column | What the script uses it for | Required? |
|---|---|---|
| `DOI` | ID for Unpaywall / CrossRef / Semantic Scholar lookups; duplicate removal | **yes** |
| `Open Access` | selecting OA records; the `--oa-types` filter | **yes** |
| `Title` | file name; keyword filter | recommended |
| `Authors` | file name | recommended |
| `Year` | file name; the `--year-from` / `--year-to` filter | recommended |
| `Cited by` | file name (citation-count prefix); the `--min-citations` filter | recommended |
| `Document Type` | the `--doc-types` filter | optional |
| `Source title` | the `--exclude-sources` filter | optional |

4. Put all exported `.csv` files in **one folder**, e.g. `./data`. Scopus exports at most 2,000 records at a time, so larger result sets come in several files. The script **merges them itself** and removes duplicates.

Example layout:

```
slr-scripts/
├── data/                      <- put your Scopus exports here (ignored by git)
│   ├── scopus_part1.csv
│   └── scopus_part2.csv
├── scopus-oa-downloader.py
└── requirements.txt
```

Want to try the script first? Use the small sample file: `--folder examples` (see [Repository layout](#repository-layout)).

> The script only reads `*.csv` files **directly** inside the given folder, not in subfolders.

---

## Quick start

The simplest run downloads every Open Access article that has a DOI, with no extra filters.

### Simplest option — one command, without a virtual environment (venv)

If Python and the required packages are already installed, run this command from the project directory:

```powershell
python scopus-oa-downloader.py --folder data --output-dir pdf --email example@example.com
```

Replace `example@example.com` with your email address. Put your Scopus CSV exports in the `data` folder; downloaded files will be saved in `pdf`.

Without a venv, dependencies can be installed into your current Python environment using `python -m pip install -r requirements.txt` (if they are not already installed).

### Standard quick start

**Bash:**
```bash
python scopus-oa-downloader.py \
  --folder ./data \
  --output-dir ./downloaded_pdfs \
  --email you@email.com
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py `
  --folder .\data `
  --output-dir .\downloaded_pdfs `
  --email you@email.com
```

> **Line continuation:** bash uses `\`; PowerShell uses a backtick `` ` ``. In PowerShell the backtick must be the **very last character on the line**; even a space after it breaks the command. You can also just write the whole command on one line.

---

## All arguments

Run `python scopus-oa-downloader.py --help` for the full list.

### Basic

| Argument | Required | Default | Description |
|---|---|---|---|
| `--folder PATH` | **yes** | — | Folder containing the Scopus CSV files |
| `--email ADDRESS` | **yes** | — | Email address sent to Unpaywall (required) and to CrossRef (polite pool) |
| `--output-dir PATH` | no | `./downloaded_pdfs` | Folder for downloaded files and logs; created if it doesn't exist. With `--per-csv`: the folder in which the `pdf-<name>` folders are created (default: current folder) |
| `--per-csv` | no | off | Process each CSV file separately; results of `lista.csv` go to `pdf-lista/` (PDFs, `download_log.csv`, `missing_articles.csv`, `abstracts.csv`) |
| `--abstracts` | no | off | Fetch abstracts and save them to `abstracts.csv` |
| `--core-api-key KEY` | no | env `CORE_API_KEY` | Free key from <https://core.ac.uk/services/api>; enables CORE (institutional repositories) as an extra source |
| `--include-non-oa` | no | off | Also look up records **not** marked Open Access in Scopus. Many have a legal green-OA copy (repository, preprint) that Scopus does not flag |

### Metadata filters (run locally, before any request goes out to the internet)

| Argument | CSV column | Match type | Example |
|---|---|---|---|
| `--year-from YEAR` | `Year` | year ≥ value (inclusive) | `--year-from 2019` |
| `--year-to YEAR` | `Year` | year ≤ value (inclusive) | `--year-to 2024` |
| `--doc-types "A,B"` | `Document Type` | **exact** match, case-insensitive | `--doc-types "Article,Review"` |
| `--min-citations N` | `Cited by` | citation count ≥ N | `--min-citations 5` |
| `--oa-types "A,B"` | `Open Access` | **partial** match (substring), case-insensitive | `--oa-types "Gold,Green"` |
| `--exclude-sources "A,B"` | `Source title` | **partial** match: drops records whose source contains any of the strings | `--exclude-sources "Journal X,Proceedings"` |

### Keyword filters (check title + abstract)

| Argument | Logic | Example |
|---|---|---|
| `--include-keywords "a,b"` | keep the record if the title **or** abstract contains **any** of the words (OR) | `--include-keywords "misinformation,fake news"` |
| `--exclude-keywords "a,b"` | drop the record if the title **or** abstract contains **any** of the words | `--exclude-keywords "protocol,editorial"` |

Every filter is optional, and you can combine them freely.

---

## One folder per CSV file (`--per-csv`)

By default all CSV files are merged into one list. With `--per-csv` every file is processed on its own, and its results go to a folder named after it:

```
data/                     after running:   pdf-dezinfo dyskurs/
  dezinfo dyskurs.csv                          00042_2021_....pdf
  lessig.csv                                   download_log.csv
                                               missing_articles.csv
                                             pdf-lessig/
                                               ...
```

```powershell
python scopus-oa-downloader.py --folder data --email you@email.com --per-csv
```

All filters apply to every file. Duplicates are removed within each file only, so an article that appears in two CSV files is downloaded into both folders. A file without the `DOI` / `Open Access` columns is skipped with a message, and the rest are still processed. At the end a short summary lists every file.

---

## How the filters work (details)

### Processing order

```
All CSV files
   └─► merge + remove duplicates (by DOI)
         └─► keep only records with a non-empty "Open Access" column (skipped with --include-non-oa) AND a non-empty DOI
               └─► metadata filters, in order: year → document type → citations → OA type → excluded sources
                     └─► for each remaining record:
                           ├─ [if --abstracts or a keyword filter] fetch the abstract
                           ├─ [if --include-keywords] no match → rejected
                           ├─ [if --exclude-keywords] match → rejected
                           ├─ Unpaywall → arXiv DOI → OpenAlex → Semantic Scholar/arXiv → Europe PMC → CORE
                           │    (each candidate link is tried; stop at the first real PDF)
                           └─ not found → row in missing_articles.csv
```

Metadata filters run entirely on your machine, so use them to narrow the set as much as possible **before** downloading. Every network request costs time (see [Running time](#running-time)).

### Filter details

- **Year (`--year-from`, `--year-to`)**: when this filter is on, records with an empty or non-numeric `Year` are **dropped**. You can give just one bound, e.g. only `--year-from 2020`.
- **Document type (`--doc-types`)**: values must match the Scopus wording exactly (case and surrounding spaces don't matter). Common Scopus values are `Article`, `Review`, `Conference paper`, `Book chapter`, `Book`, `Editorial`, `Letter`, `Note` and `Erratum`.
- **Citations (`--min-citations`)**: an empty `Cited by` counts as **0**, so `--min-citations 1` drops every uncited article.
- **OA type (`--oa-types`)**: the Scopus `Open Access` column can list several types at once, e.g. `All Open Access; Gold Open Access; Green Open Access`. The filter looks for a **substring**, so:
  - `--oa-types "Gold"` also matches `Hybrid Gold Open Access`,
  - `--oa-types "Green"` matches any record that has a Green version, among others,
  - `--oa-types "Bronze"` selects records tagged Bronze.
- **Excluded sources (`--exclude-sources`)**: substring match, case-insensitive. For example, `--exclude-sources "Lecture Notes"` excludes every "Lecture Notes in …" series.
- **Keywords (`--include-keywords`, `--exclude-keywords`)**:
  - they search the combined **title + abstract** text, case-insensitive,
  - turning on either one makes the script **fetch abstracts automatically**, even without `--abstracts` (but it doesn't save them to a file),
  - if no abstract could be fetched, **only the title** is checked,
  - matching is by **substring**, not whole word: `ai` also matches "m**ai**ntain" and "tr**ai**ning". Use longer, unambiguous phrases such as `artificial intelligence`,
  - multi-word phrases are fine, e.g. `"fake news,social media"`,
  - `--include-keywords` is checked first, then `--exclude-keywords`.

> ⚠️ **Don't leave a trailing comma in a keyword list** (e.g. `"fake news,misinformation,"`). The empty item matches every text, so `--include-keywords` would let everything through and `--exclude-keywords` would reject everything.

---

## Usage examples

Every example is given for both **bash** and **PowerShell**.

### 1. Articles and reviews from 2019–2024

**Bash:**
```bash
python scopus-oa-downloader.py \
  --folder ./data \
  --output-dir ./pdfs_2019_2024 \
  --email you@email.com \
  --year-from 2019 --year-to 2024 \
  --doc-types "Article,Review"
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py `
  --folder .\data `
  --output-dir .\pdfs_2019_2024 `
  --email you@email.com `
  --year-from 2019 --year-to 2024 `
  --doc-types "Article,Review"
```

### 2. Only well-cited Gold OA papers

**Bash:**
```bash
python scopus-oa-downloader.py \
  --folder ./data \
  --output-dir ./pdfs_gold \
  --email you@email.com \
  --min-citations 10 \
  --oa-types "Gold"
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py `
  --folder .\data `
  --output-dir .\pdfs_gold `
  --email you@email.com `
  --min-citations 10 `
  --oa-types "Gold"
```

### 3. Excluding specific journals

**Bash:**
```bash
python scopus-oa-downloader.py \
  --folder ./data \
  --output-dir ./pdfs \
  --email you@email.com \
  --exclude-sources "Lecture Notes,Journal of Physics: Conference Series"
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py `
  --folder .\data `
  --output-dir .\pdfs `
  --email you@email.com `
  --exclude-sources "Lecture Notes,Journal of Physics: Conference Series"
```

### 4. Topic filtering with keywords

Keeps papers on misinformation and drops study protocols and editorials:

**Bash:**
```bash
python scopus-oa-downloader.py \
  --folder ./data \
  --output-dir ./pdfs_topic \
  --email you@email.com \
  --include-keywords "misinformation,disinformation,fake news" \
  --exclude-keywords "protocol,editorial"
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py `
  --folder .\data `
  --output-dir .\pdfs_topic `
  --email you@email.com `
  --include-keywords "misinformation,disinformation,fake news" `
  --exclude-keywords "protocol,editorial"
```

### 5. Full example: every filter plus saved abstracts

**Bash:**
```bash
python scopus-oa-downloader.py \
  --folder ./data \
  --output-dir ./downloaded_pdfs \
  --email you@email.com \
  --year-from 2019 --year-to 2024 \
  --doc-types "Article,Review" \
  --min-citations 3 \
  --oa-types "Gold,Green" \
  --exclude-sources "Lecture Notes" \
  --include-keywords "misinformation,fake news" \
  --exclude-keywords "protocol,editorial" \
  --abstracts
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py `
  --folder .\data `
  --output-dir .\downloaded_pdfs `
  --email you@email.com `
  --year-from 2019 --year-to 2024 `
  --doc-types "Article,Review" `
  --min-citations 3 `
  --oa-types "Gold,Green" `
  --exclude-sources "Lecture Notes" `
  --include-keywords "misinformation,fake news" `
  --exclude-keywords "protocol,editorial" `
  --abstracts
```

### 6. PowerShell: easier long commands (splatting)

Instead of backticks, you can collect the arguments in an array. That makes them easier to change or comment out:

```powershell
$params = @(
    "--folder",           ".\data",
    "--output-dir",       ".\downloaded_pdfs",
    "--email",            "you@email.com",
    "--year-from",        "2019",
    "--year-to",          "2024",
    "--doc-types",        "Article,Review",
    "--min-citations",    "3",
    # "--oa-types",       "Gold",
    "--exclude-keywords", "protocol,editorial",
    "--abstracts"
)
python scopus-oa-downloader.py @params
```

### 7. Bash: arguments in variables (e.g. in your own `.sh` script)

```bash
#!/usr/bin/env bash
set -euo pipefail

EMAIL="you@email.com"
DATA_DIR="./data"
OUT_DIR="./downloaded_pdfs"

python scopus-oa-downloader.py \
  --folder "$DATA_DIR" \
  --output-dir "$OUT_DIR" \
  --email "$EMAIL" \
  --year-from 2019 --year-to 2024 \
  --doc-types "Article,Review" \
  --abstracts
```

### 8. Abstracts for screening (no topic filters)

`--abstracts` saves abstracts for every record that passed the metadata filters. You can then load `abstracts.csv` into a screening tool (Rayyan, ASReview, Excel, etc.). PDFs are still downloaded as usual.

**Bash:**
```bash
python scopus-oa-downloader.py --folder ./data --output-dir ./screening --email you@email.com --abstracts
```

**PowerShell:**
```powershell
python scopus-oa-downloader.py --folder .\data --output-dir .\screening --email you@email.com --abstracts
```

### 9. Saving the whole run to a log file

Output appears on screen and goes to a file at the same time.

**Bash:**
```bash
python scopus-oa-downloader.py --folder ./data --email you@email.com 2>&1 | tee run.log
```

**PowerShell:**
```powershell
$env:PYTHONUTF8 = "1"   # safely writes titles with non-ASCII characters
python scopus-oa-downloader.py --folder .\data --email you@email.com 2>&1 | Tee-Object -FilePath run.log
```

---

## Output files

Everything goes into the folder given by `--output-dir`.

### Downloaded `*.pdf` files

Naming pattern:

```
CCCCC_YEAR_Article_title_Authors.pdf
```

| Part | Description |
|---|---|
| `CCCCC` | citation count (`Cited by`), zero-padded to 5 digits, e.g. `00042`; a missing value becomes `00000`. Sorting alphabetically therefore sorts by citations |
| `YEAR` | the `Year` value (or `no_year` if missing) |
| `Title` | the title with filesystem-unsafe characters removed and spaces replaced by `_`, max. 100 characters |
| `Authors` | the authors, cleaned the same way, max. 60 characters |

Example:
```
00127_2021_Fake_news_detection_on_social_media_a_systematic_review_Smith_J_Kowalski_A.pdf
```

- Accented and other diacritic characters (ó, ñ, í, ą…) are **kept**.
- If a file with the same name already exists, a counter is appended: `…_2.pdf`, `…_3.pdf` and so on. Nothing is overwritten.

### `download_log.csv`

One row for each processed record (after the metadata filters):

| Column | Description |
|---|---|
| `DOI` | the article's DOI |
| `Title` | title |
| `Status` | outcome (see below) |
| `Source` | the source that gave the PDF (`Unpaywall`, `arXiv`, `OpenAlex`, `Semantic Scholar`, `Europe PMC`, `CORE`) |
| `Details` | details: the file path or an error description |
| `URL` | the URL the PDF came from, or every failed attempt (`source: url -> reason`) |

| Status | Meaning | `Details` contains |
|---|---|---|
| `downloaded` | file downloaded | path to the saved file |
| `no_pdf` | no source knows an open version | `No OA version found in: Unpaywall, arXiv, ...` |
| `download_error` | OA links were found, but none of them gave a PDF | `N candidate URL(s) found, none returned a PDF` (reasons per URL in `URL`: `HTTP 403`, `bot-protection page`, `HTML page without a PDF link`, timeout...) |
| `rejected_keywords` | rejected by the keyword filter | `no matching include keywords` or `matched an exclude keyword` |

Records rejected by the **metadata filters** don't appear in the log.

### `missing_articles.csv`

Every record with status `no_pdf` or `download_error`, ready for an interlibrary-loan request or an e-mail to the authors:

| Column | Description |
|---|---|
| `DOI`, `DOI link` | DOI and a clickable `https://doi.org/...` link |
| `Title`, `Authors`, `Year`, `Source title` | bibliographic data |
| `Correspondence Address` | the corresponding author's address from Scopus (if exported) |
| `Status`, `Reason` | as in `download_log.csv` |
| `OA links to open manually` | open copies that exist but could not be fetched by script (often a bot-protection page or `403`). Usually they open fine in a browser |
| `Attempts` | every failed attempt: `source: url -> reason` |

Europe PMC and some repositories (e.g. HAL) block scripted downloads. The script does not work around this. Their links show up in `OA links to open manually`. Their numbers show up in the filtering-steps summary.

### `abstracts.csv` (only with `--abstracts`)

| Column | Description |
|---|---|
| `DOI` | DOI |
| `Title` | title |
| `Year` | year |
| `Authors` | authors |
| `Abstract` | the abstract text (empty if not found) |
| `Source` | where the abstract came from: `CrossRef`, `Semantic Scholar`, or empty |

The file includes every record the script tried to fetch an abstract for, **including those later rejected by the keyword filter**. Check each record's status in `download_log.csv` (join on DOI).

---

## Summary printed at the end

While it runs, the script prints progress for each record, e.g.:

```
[12/85] Fake news detection on social media: a systematic review... (DOI: 10.xxxx/xxxxx)
    -> Abstract found (CrossRef)
    -> Downloaded via OpenAlex: 00127_2021_Fake_news_detection_..._Smith_J.pdf
```

At the end it prints a summary:

```
Filtering steps:
  Records before filtering: 640
  After year filter (2019-2024): 512
  After document type filter (Article,Review): 430
  After min. citations filter (>= 3): 301

--- SUMMARY ---
Total unique records in CSV:            1250
Records marked as Open Access:          640
Records after metadata filters:         301
Rejected by keyword filter:             74
Successfully downloaded PDFs:           180
    via Unpaywall:                         151
    via OpenAlex:                          17
    via Semantic Scholar:                  12
No OA version found in any source:      35
OA links found, but no PDF obtained:    12
Abstracts found:                        280
Abstracts missing:                      21
```

(The numbers above are illustrative.)

---

## Working with the results (bash and PowerShell)

### How many records have each status?

**Bash** (using pandas, which is already installed):
```bash
python -c "import pandas as pd; print(pd.read_csv('downloaded_pdfs/download_log.csv')['Status'].value_counts())"
```

**PowerShell:**
```powershell
Import-Csv .\downloaded_pdfs\download_log.csv | Group-Object Status | Select-Object Name, Count
```

### Articles to fetch manually

They are already listed in `missing_articles.csv` (see [Output files](#missing_articlescsv)). Open the links from `OA links to open manually` in a browser. Order everything else through your library, or ask the authors for a copy.

### Most-cited files first

**Bash:**
```bash
ls -1 downloaded_pdfs/*.pdf | sort -r | head -20
```

**PowerShell:**
```powershell
Get-ChildItem .\downloaded_pdfs\*.pdf | Sort-Object Name -Descending | Select-Object -First 20 Name
```

---

## Data sources (APIs)

| Service | Used for | API key? | What is sent |
|---|---|---|---|
| [Unpaywall](https://unpaywall.org/products/api) | legal OA copies: every OA location (PDF links first, then landing pages) | no (email required) | DOI + email |
| arXiv | direct PDF for arXiv DOIs (`10.48550/arXiv.*`) | no | — |
| [OpenAlex](https://docs.openalex.org) | OA locations (`pdf_url`, landing pages) | no | DOI + email (`mailto`) |
| [Semantic Scholar](https://www.semanticscholar.org/product/api) | `openAccessPdf`, arXiv ID; abstracts (fallback) | no | DOI |
| [Europe PMC](https://europepmc.org/RestfulWebService) | open full texts in PubMed Central | no | DOI |
| [CORE](https://core.ac.uk/services/api) | institutional repositories | yes, free (`--core-api-key`) | DOI + key |
| [CrossRef](https://api.crossref.org) | abstracts (first choice) | no | DOI + email (`mailto`, polite pool) |

Sources are asked in the order above, and the script stops at the first link that returns a real PDF (the file must start with `%PDF`). When a link leads to an HTML page, the script follows the page's `citation_pdf_url` meta tag once. Pages behind bot protection (Cloudflare, Anubis, captchas) are **not** worked around: they are reported in `missing_articles.csv`. Europe PMC, CORE and HAL often answer scripts this way.

CrossRef abstracts often arrive as JATS XML. The script strips the tags and keeps plain text.

---

## Running time

The script **pauses 1 second** after each request (the `REQUEST_DELAY_SEC` constant in the code) so it doesn't overload the free APIs. Rough figures:

| Mode | Requests per record | Approx. time per record |
|---|---|---|
| no abstracts, found in Unpaywall | Unpaywall + file download | ~2–4 s |
| not found in Unpaywall | every source in turn + each candidate link | ~6–20 s |
| with abstracts / keyword filter | + 1–2 abstract requests | +1–2 s |

For 500 records that's roughly **30–90 minutes**. Timeouts: 15–20 s per API request, 30 s per file download.

> Tip: narrow the set first with the metadata filters (year, type, citations). They're instant and send no requests to the internet.

---

## Limitations and important notes

- **Legal Open Access only.** The script doesn't bypass paywalls or bot protection. It downloads only what the sources above report as openly available.
- **By default only records with a non-empty `Open Access` column and a DOI are processed.** Use `--include-non-oa` to also look up the others. Records without a DOI are always skipped.
- **Not every record Scopus marks as Open Access has a downloadable copy** (this affects some Hybrid Gold articles, for example). These end up in `missing_articles.csv`.
- **Re-running downloads everything again.** The script doesn't skip articles it already downloaded; new copies get `_2`, `_3`… suffixes. For a re-run, pass a new `--output-dir` or empty the old folder.
- **The script always processes the full list.** There's no option to resume from a given point. If you stop it (Ctrl+C), `download_log.csv`, `missing_articles.csv` and `abstracts.csv` **won't be written**, because they're only created at the end.
- **Duplicates are removed by DOI.** The same article with a differently written DOI (e.g. different letter case) isn't treated as a duplicate.
- **File encoding: UTF-8.** The script reads CSV files only as UTF-8, comma-separated.
- **The keyword filter matches substrings**, not whole words (see [details](#filter-details)).
- **Semantic Scholar has rate limits without an API key.** On large datasets some abstracts may not be fetched (they're counted as "missing").
- **Long paths on Windows.** File names can be around 180 characters. If `--output-dir` is deeply nested, you may exceed Windows' 260-character path limit. Use a short path (e.g. `C:\slr\pdfs`) or enable long-path support in Windows.

---

## Troubleshooting

| Problem | Cause / fix |
|---|---|
| `No CSV files found in folder: ...` | Wrong path in `--folder`, or the files are in a subfolder. Check with `ls ./data` (bash) / `Get-ChildItem .\data` (PowerShell). |
| `ERROR reading file ...` (e.g. `UnicodeDecodeError`) | The file isn't UTF-8 (e.g. it was re-saved in Excel). Export it from Scopus again, or save it as "CSV UTF-8". |
| `CSV files must contain the 'Open Access' and 'DOI' columns.` | These fields weren't selected in the Scopus export. Export again with the `DOI` and `Open Access` columns. |
| `Warning: '...' column not found - skipping ... filter.` | A column needed by that filter is missing. The filter is skipped and the script carries on. |
| File names are missing authors or year | The CSV lacks the `Authors`/`Year` column, or it has a different name (e.g. a BOM character at the start of the file when `Authors` is the first column). Export the file from Scopus again. |
| Lots of `download_error` with `HTTP 403` or `bot-protection page` | Some publishers and repositories block automated downloads. Open the links from `missing_articles.csv` in a browser. |
| Lots of `no_pdf` | This is normal: no source knows an open copy. Try `--include-non-oa` and a CORE key, or request the articles via your library. |
| PowerShell: `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| PowerShell: multi-line command doesn't work | There can't be a space after the backtick `` ` ``. Write the command on one line or use splatting (example 6). |
| Windows: `python` opens the Microsoft Store / doesn't work | Use `py` instead of `python`, or install Python from python.org with "Add to PATH" checked. |
| Encoding error when saving output to a file (Windows) | Set `$env:PYTHONUTF8 = "1"` before running the script. |

---

## Repository layout

```
slr-scripts/
├── scopus-oa-downloader.py        the script
├── requirements.txt               Python dependencies
├── examples/
│   └── sample_scopus_export.csv   4 records for a test run
├── data/                          your Scopus exports (ignored by git)
├── LICENSE
└── README.md
```

Test run on the sample file (takes about a minute):

```powershell
python scopus-oa-downloader.py --folder examples --output-dir test-run --email you@email.com --include-non-oa
```

> **What is never committed** (see `.gitignore`): Scopus exports in `data/`, downloaded PDFs and output folders (`pdf/`, `pdf-*/`, `downloaded_pdfs/`, `results/`), logs and `.env` files. Scopus terms don't allow sharing exported records, and full texts stay under copyright even when they are Open Access.

---

## License

This project is available under the [MIT License](LICENSE).
