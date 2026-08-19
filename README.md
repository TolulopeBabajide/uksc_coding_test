# UKSC coding test: matching organisation names to UK legal entities

Takes the organisation names in Appendix 1, matches them against Companies
House, and writes a cleaned output file. Every input record is preserved, and no
match is asserted where the evidence does not support one.

---

## Running it

Python 3.10 or later.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export COMPANIES_HOUSE_API_KEY='your-key-here'
python match_companies.py
```

### Supplying the API key

The key is read from the environment variable `COMPANIES_HOUSE_API_KEY` at
runtime. **It is not stored in any file in this submission** and does not appear
in the code, the cache or the output.

To obtain one: register at
<https://developer.company-information.service.gov.uk/>, create an application,
and generate a REST API key for the **Live** environment. Companies House uses
HTTP Basic auth with the key as the username and an empty password; the client
handles that.

To avoid the key entering your shell history, prefix the command instead of
exporting it:

```bash
COMPANIES_HOUSE_API_KEY='your-key-here' python match_companies.py
```

### Options

| Flag | Default | Purpose |
|---|---|---|
| `--input` | `input/companies.txt` | One organisation name per line |
| `--outdir` | `output` | Where results are written |
| `--cache` | `cache` | Cached API responses |
| `--review` | `input/manual_review.json` | Human review decisions |
| `--offline` | off | Replay cached responses; makes no network calls |
| `--quiet` | off | Suppress per-record progress |

Responses are cached by request. With unchanged code, inputs and review decisions,
an offline run against a complete cache makes no API calls and reproduces the
same output. Delete `cache/` to force a refetch.

### Tests

```bash
python test_matching.py     # 26 tests: normalisation, scoring, outcomes
python test_pipeline.py     # 20 tests: record preservation, failures, overlay
```

No API key or network needed for either.

---

## Output

Written to `output/`:

- **`matched_companies.csv`** and **`matched_companies.json`** — the cleaned
  output. The JSON additionally carries every candidate considered, with scores
  and Companies House links.
- **`review_queue.md`** — records still awaiting human review. A reviewed record
  may remain unresolved without remaining in this queue.

### Columns

| Column | |
|---|---|
| `original_supplied_name` | Reproduced exactly as given |
| `outcome` | `matched`, `review_required`, `no_match`, `retrieval_error` |
| `retrieval_status` | Whether the lookup completed |
| `matched_company_name`, `company_number`, `company_status`, `incorporation_date`, `registered_office_address`, `sic_codes`, `previous_company_names` | From Companies House |
| `match_confidence`, `match_score`, `matched_on`, `blocking_reason` | Evidence for the final selected candidate. If review selects a different candidate, these fields are updated with it. |
| `notes` | Ambiguity, and why a match was or was not made |
| `candidates_considered` | Alternatives and their scores |
| `likely_operating_location`, `operating_location_source` | Where it operates, and on whose authority |
| `manually_reviewed`, `fields_overridden` | Whether a person changed anything |

**Registered office and operating location are separate fields.** They are
frequently different places: a registered office is often an accountant's
address. The registered office comes from Companies House. An operating location
is only ever recorded with a named source, and only through human review.

---

## How match confidence works

Each candidate scores 0 to 100. The best of five routes wins:

| Route | Score |
|---|---|
| Exact match on the normalised current name | 100 |
| Exact match on a former name | 88 |
| Identical apart from a UK jurisdiction marker | 80 |
| Every supplied word present, less 9 per extra word in the candidate | 82 down |
| Otherwise, character similarity × 55 | varies |

Adjusted for company status (active +4, dissolved −30), a one-word input matched
to a much longer name (−10), and branch registrations of foreign companies
(−20). Bands: **high** at 88, **medium** at 70, **low** at 55, nothing recorded
below 55.

**The score is not the decision.** It records how well the names agreed.
Whether that is enough to assert an identity is decided separately, because a
perfect string match can still be the wrong company. A match requires a high
score **and** no blocking caution. The blocking cautions are:

- the supplied name carries a non-UK legal form, so it names a foreign parent
- the only filed activity on an exact-name match is property or dormancy
- a jurisdiction sibling exists that is more specific than the supplied name
- the runner-up is too close to separate on name evidence
- the record is a branch registration rather than a UK-incorporated company

**A company number appears only when the outcome is `matched`.** Where identity
is withheld, the candidates, scores and reason are still reported, so a
withheld match is as legible as an asserted one.

When manual review selects a different candidate, the final identity, score,
confidence and blocking fields are updated together so they always describe the
same company. The preceding automated assessment is retained in `notes` and
labelled explicitly as pre-review evidence.

Most records in this run required review. That reflects the supplied list, which
is built around cases the register cannot settle on its own.

---

## Files

```
match_companies.py          Pipeline and output
matching.py                 Normalisation, scoring, outcomes (pure functions)
companies_house.py          API client: auth, cache, throttling, retries
sic_codes.py                SIC code descriptions
test_matching.py            26 tests
test_pipeline.py            20 tests
input/companies.txt         The supplied names
input/manual_review.json    Auditable review decisions and supporting evidence
output/                     Results
NOTES.md                    Assumptions, limitations, AI tool usage
```

Assumptions, limitations and the tools used are in [`NOTES.md`](NOTES.md).
