# DWR Partnerships Report

[![CI](https://github.com/ferg-dwr/dwr-partnerships-report/actions/workflows/ci.yml/badge.svg)](https://github.com/ferg-dwr/dwr-partnerships-report/actions/workflows/ci.yml)
[![Report](https://github.com/ferg-dwr/dwr-partnerships-report/actions/workflows/generate-report.yml/badge.svg)](https://github.com/ferg-dwr/dwr-partnerships-report/actions/workflows/generate-report.yml)

Automated report pipeline for the DWR Science & Technology Partnerships inventory in Microsoft Lists. It syncs the list, keeps a permanent history of every row, and builds an interactive report plus a supplemental PDF. GitHub Pages shows a public version built from sample data.

**[View the live report →](https://ferg-dwr.github.io/dwr-partnerships-report/)**

---

## How it works

**Real data (local, never published):**

```
Microsoft Lists
        ↓  python -m dwr_report.pipeline.live
data/private/history.db (every version of every row)
        ↓
reports/ (external report, internal report, networks, PDF)
```

**Public demo (GitHub Actions, sample data only):**

```
Push to main
    ├── Diffs data/latest.csv against the previous commit, runs the ID watchdog
    ├── Creates a GitHub Issue changelog
    ├── Builds the report from the sample CSV
    └── Publishes only index.html, treemap_coverage.html and report.pdf to Pages
```

The workflow triggers on changes to `data/**`, `templates/**`, or `src/dwr_report/**` — no manual trigger commits needed.

---

## Terminology

Two quantities in this report are easy to conflate, and the distinction is load-bearing:

| Term | Count | What it measures |
|---|---|---|
| **Partnership initiatives** | 119 | Rows in the inventory |
| **Science field tags** | 437 | Field assignments across those rows |

A single initiative tagged with four science fields contributes four field tags, so the treemap totals are always greater than or equal to the partnership count on the dashboard. Every label displaying either number pulls from shared constants in `src/dwr_report/content.py`, which is the one place to change the wording.

---

## Updating with real data

1. Set up the Microsoft Lists connection: see [SETUP.md](SETUP.md)
2. Run `python -m dwr_report.pipeline.live --pdf`
3. Open `reports/index.html` or `reports/internal_report.html`

> **Never commit the real inventory.** This repository, its issues and its Pages site are public, and the inventory contains partner contacts and named DWR staff. `data/latest.csv` must only ever hold sample data.

---

## Report features

### Science Field Coverage (treemap)
- Custom SVG treemap — no external charting library
- Blue hues scale with the number of partnership initiatives per subfield; grey hatched cells have **no recorded partnerships**
- Click a category header to zoom in; hover to see back affordance (gold cue)
- Stats bar always visible: science field tags · science areas covered · subfields covered · no recorded partnerships
- Category headers show a field-tag count, falling back to shorter forms in narrow panels rather than clipping mid-word
- Links out to the [science field taxonomy definitions](https://cadwr.app.box.com/s/bq56dj39aqzb5cc526ewcul5v5606eew)

### Organizational Network: Science ↔ Staff ↔ Division (tripartite)
- **POC self-service filter** — search your name to highlight all your partnerships
- Staff labels show `Last, F.` format with full name on hover
- Click any node to see connected science fields and divisions
- Accordion legend: How to use · Column Guide · Science Categories · Top 5 Staff · Top 5 Fields

### Organizational Network: DWR ↔ Partner Organizations (bipartite)
- Node size scales by total partnerships (degree-weighted)
- Click a node → expandable table of connected partners, colored by org type
- Click a connecting line → side-by-side entity header + flat partnership table
- Hover a table row → highlights that node in the network
- Accordion legend: How to use · Node Size · Partner Types · Top 5 Divisions · Top 5 Organizations

### Supplemental PDF
Generated with `--pdf`. Three pages of uniform size, each numbered `Page N of 3`:

1. **Title and introduction** — background, purpose, contact, last-updated stamp
2. **Summary dashboard** — headline figures, organization types, investment types, science fields, partnership activities
3. **Science field treemap** — with title, description, how-to-read guidance, and a clickable taxonomy link

Every figure is scaled to fit a shared landscape canvas so exported page dimensions match. Figures carry hover tooltips as PDF annotations, noted once on the intro page rather than above each figure. Tooltips and the taxonomy link render in Adobe Acrobat Reader; most browser PDF viewers ignore annotations.

### Diff banner
- Shows new / removed / updated counts after each upload
- Collapsed per-partnership cards showing before → after field changes
- Collision warnings block publishing; orphan warnings are informational
- Internal report only — the external report omits it

---

## Repo structure

```
dwr-partnerships-report/
├── .github/
│   └── workflows/
│       ├── ci.yml                  # Lint + type-check + test (Python 3.11 and 3.14)
│       └── generate-report.yml     # Report pipeline + Pages deploy
│
├── data/
│   ├── latest.csv                  # Pipeline input — git history = full audit trail
│   ├── inventory.csv               # Real 119-row inventory — GITIGNORED, local only
│   └── dwr_custom_taxonomy.csv     # Science field taxonomy (8 categories, 37 subfields)
│
├── src/
│   └── dwr_report/                 # Main Python package (src layout)
│       ├── content.py              # Shared vocabulary, report copy, external links
│       ├── ingest/
│       │   ├── loader.py           # PartnershipData class + column normalization
│       │   └── taxonomy.py         # enrich_science_fields()
│       ├── charts/
│       │   ├── theme.py            # Colors, fonts, shared chart constants
│       │   ├── summary.py          # Summary dashboard figure
│       │   ├── treemaps.py         # Browser treemap + standalone SVG renderer
│       │   └── networks.py         # network_tripartite(), network_bipartite()
│       └── pipeline/
│           ├── diff.py             # ID watchdog + change detection
│           ├── generate_report.py  # Orchestrator: data → charts → HTML report
│           ├── export_pdf.py       # 3-page supplemental PDF with annotations
│           └── create_issue.py     # GitHub Issue changelog on each upload
│
├── templates/
│   ├── report.html                 # Jinja2: main report page (header, nav, layout)
│   ├── summary_dashboard.html      # Jinja2: summary dashboard SVG
│   ├── treemap_coverage.html       # Custom SVG treemap (squarified layout)
│   ├── network_tripartite.html     # Jinja2 + vis.js: Science ↔ Staff ↔ Division
│   └── network_bipartite.html      # Jinja2 + vis.js: Division ↔ Partner Organization
│
├── tests/                          # 187 tests, ~91% coverage
│   ├── test_content.py             # Vocabulary guards
│   ├── test_export_pdf.py          # PDF structure, annotations, review fixes
│   ├── test_treemaps.py            # Layout + terminology guards
│   ├── test_networks.py
│   ├── test_generate_report.py
│   ├── test_create_issue.py
│   ├── test_diff.py
│   ├── test_loader.py
│   └── test_taxonomy.py
│
├── pyproject.toml                  # ruff · mypy · pytest · setuptools
└── SETUP.md                        # First-time configuration guide
```

---

## For developers

Full instructions are in **[SETUP.md](SETUP.md)**. The short version:

```bash
git clone git@github.com-fergDWR:ferg-dwr/dwr-partnerships-report.git
cd dwr-partnerships-report
sudo apt-get install -y libcairo2      # needed for PDF export
pip install -e ".[dev,pdf]"
```

### Running checks locally

```bash
ruff format --check src/ tests/
ruff check src/ tests/
mypy                                   # paths come from pyproject.toml
pytest                                 # runs with coverage via addopts
```

### Running the report locally

```bash
mkdir -p reports
echo '{"new_ids":[],"removed_ids":[],"changed_rows":[],"warnings":[]}' > reports/diff.json

python -m dwr_report.pipeline.generate_report \
  --csv data/latest.csv \
  --diff reports/diff.json \
  --output reports/index.html \
  --taxonomy data/dwr_custom_taxonomy.csv \
  --pdf

cd reports && python -m http.server 8000
```

> Hard-refresh (`Ctrl+Shift+R` / `Cmd+Shift+R`) after regenerating to bypass browser cache.

Swap in `--csv data/inventory.csv` for a realistic render — the treemap and network layouts behave differently at 119 rows than at 5, and the published site is built from the 5-row sample. Any PDF sent to reviewers should be built from `inventory.csv`. That file is gitignored and must stay that way; it contains partner email addresses and named DWR staff.

### Expanding the taxonomy

Edit `data/dwr_custom_taxonomy.csv` to add new science categories or fields. The treemap layout recalculates automatically — no code changes needed.

### Testing rendered output

Two classes of assertion in this suite are easy to get wrong:

- **Extracted PDF text** is a library's interpretation of a rendering, not something the code controls. pypdf infers word spacing from glyph positions and the heuristic changed between 5.x and 6.x, collapsing spaces in small text runs. `tests/test_export_pdf.py` normalises whitespace before comparing; keep new assertions doing the same, and prefer asserting against generated SVG where element boundaries are exact.
- **Annotation geometry** needs checking against the text it covers, not just against page bounds. A hotspot can sit entirely inside the page and still miss its label.

---

## ID watchdog

| Warning type | Meaning | Action |
|---|---|---|
| **Orphan** | An ID in the previous data is missing from the upload | Verify the partnership was intentionally deleted |
| **Collision** | A shared ID has a different organization name | Possible ID reuse — verify in Microsoft Lists before publishing |

Orphan warnings are informational. Collision warnings exit the workflow with code 2, blocking the report until resolved.

---

## GitHub Issue changelog

After every successful upload, a GitHub Issue is automatically created with:
- New / removed / updated partnership counts
- Per-partnership before → after field tables
- ID collision and orphan warnings

Labels (`data-update`, `new-partnerships`, `updated-partnerships`, `needs-review`) are created automatically, making the Issues tab a searchable change log over time.

---

## Branch strategy

- **`develop`** — active development; CI runs on every push
- **`main`** — production; pushes here trigger report generation and Pages deployment

Feature branches merge into `develop`; `develop` merges into `main` via PR, which is where CI runs as a gate. Merging into `develop` does **not** republish the site.

---