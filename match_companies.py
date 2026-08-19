#!/usr/bin/env python3
"""
Resolve supplied organisation names to UK legal entities via Companies House.

    export COMPANIES_HOUSE_API_KEY='your-key'
    python match_companies.py
    python match_companies.py --offline      # replay cached responses only

For each supplied name: generate several search queries, pool the candidates,
fetch full profiles for the most promising, score everything, and then decide
whether the evidence supports asserting a match. Identity fields are populated
only when it does. Every input record is preserved regardless of outcome.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from companies_house import CompaniesHouseClient, MissingAPIKey
from matching import (
    Assessment,
    Candidate,
    assess,
    confidence_band,
    rank_disagreement,
    score_candidate,
    search_variants,
)
from sic_codes import describe_all

# The search endpoint returns neither SIC codes nor previous names, so each
# candidate needs a second call. Fetch the best few, then deepen if nothing
# resolves: a company matched only through a FORMER name scores badly on its
# current name and would otherwise never be looked at.
PROFILE_FETCH_LIMIT = 5
PROFILE_FETCH_DEEPENED = 12

OUTPUT_COLUMNS = [
    "original_supplied_name",
    "outcome",
    "retrieval_status",
    "matched_company_name",
    "company_number",
    "company_status",
    "incorporation_date",
    "registered_office_address",
    "sic_codes",
    "previous_company_names",
    "match_confidence",
    "match_score",
    "matched_on",
    "blocking_reason",
    "notes",
    "candidates_considered",
    "likely_operating_location",
    "operating_location_source",
    "manually_reviewed",
    "fields_overridden",
]

# The overlay may only write these. Anything else is rejected loudly rather
# than silently applied, so a typo cannot quietly rewrite the output.
OVERLAY_ALLOWED_FIELDS = {
    "decision", "company_number", "likely_operating_location",
    "operating_location_source", "reviewer", "reviewed_on", "notes_append",
}
OVERLAY_DECISIONS = {"matched", "no_match", "review_required"}


# ---------------------------------------------------------------------------
# Flattening API shapes
# ---------------------------------------------------------------------------

def format_address(address: dict | None) -> str:
    if not address:
        return ""
    parts = [address.get(k) for k in
             ("premises", "address_line_1", "address_line_2", "locality",
              "region", "postal_code", "country")]
    return ", ".join(p.strip() for p in parts if p and p.strip())


def candidate_from_search_item(item: dict, rank: int = 999) -> Candidate:
    return Candidate(
        company_name=item.get("title", "") or "",
        company_number=item.get("company_number", "") or "",
        company_status=item.get("company_status", "") or "",
        date_of_creation=item.get("date_of_creation", "") or "",
        address_snippet=item.get("address_snippet", "") or "",
        search_rank=rank,
    )


def enrich_from_profile(cand: Candidate, profile: dict) -> Candidate:
    """Add fields only the profile endpoint returns.

    Defaults to the existing value so that a sparse profile response degrades
    the record rather than erasing what the search already told us.
    """
    cand.company_name = profile.get("company_name", cand.company_name)
    cand.company_status = profile.get("company_status", cand.company_status)
    cand.date_of_creation = profile.get("date_of_creation", cand.date_of_creation)
    cand.registered_office = format_address(profile.get("registered_office_address"))
    cand.sic_codes = profile.get("sic_codes", []) or []
    cand.previous_names = [p.get("name", "") for p
                           in (profile.get("previous_company_names") or []) if p.get("name")]
    cand.profile_fetched = True
    return cand


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def gather_candidates(client, supplied_name: str, verbose: bool) -> tuple[list[Candidate], bool, list[str]]:
    """Run every search variant and pool the results, de-duplicated by number.

    Returns the candidates, whether every search succeeded, and any errors. A
    failed search is not the same as one that returned nothing.
    """
    pooled: dict[str, Candidate] = {}
    all_ok = True
    errors: list[str] = []

    for variant in search_variants(supplied_name):
        result = client.search_companies(variant)
        if not result.ok:
            all_ok = False
            errors.append(f"search '{variant}': {result.error}")
            if verbose:
                print(f"    search '{variant}' FAILED: {result.error}")
            continue
        items = (result.payload or {}).get("items", [])
        if verbose:
            print(f"    search '{variant}': {len(items)} result(s)")
        for rank, item in enumerate(items):
            number = item.get("company_number")
            if not number:
                continue
            if number not in pooled:
                pooled[number] = candidate_from_search_item(item, rank)
            else:
                # Keep the best position this company reached across all queries.
                pooled[number].search_rank = min(pooled[number].search_rank, rank)

    return list(pooled.values()), all_ok, errors


def fetch_profiles(client, candidates: list[Candidate], limit: int,
                   supplied_name: str, verbose: bool) -> bool:
    """Fetch and re-score candidates. Returns False on any failure.

    Two selection rules, not one. The top `limit` by our own score, plus any
    candidate Companies House ranked highly that we scored poorly. That second
    rule is what makes former-name matches reachable at all: the API matches on
    former names, so such a candidate arrives near the top of the search and at
    the bottom of our ranking, and selecting purely on our score guarantees we
    never look at it.
    """
    all_ok = True
    selected = list(candidates[:limit])
    for cand in candidates[limit:]:
        if rank_disagreement(cand):
            selected.append(cand)
            if verbose:
                print(f"    rank disagreement: CH ranked {cand.company_name} at "
                      f"#{cand.search_rank + 1}, we scored it {cand.score:.0f} - fetching")

    for cand in selected:
        if cand.profile_fetched:
            continue
        result = client.company_profile(cand.company_number)
        if not result.ok:
            all_ok = False
            if verbose:
                print(f"    profile {cand.company_number} FAILED: {result.error}")
            continue
        if result.payload:
            enrich_from_profile(cand, result.payload)
            score_candidate(supplied_name, cand)
    return all_ok


def process_record(client, supplied_name: str, verbose: bool) -> tuple[Assessment, str]:
    if verbose:
        print(f"\n  {supplied_name}")

    candidates, search_ok, _errors = gather_candidates(client, supplied_name, verbose)

    if not search_ok and not candidates:
        # Every search failed and nothing came back. We genuinely do not know.
        return assess(supplied_name, [], retrieval_ok=False), "failed"

    for cand in candidates:
        score_candidate(supplied_name, cand)
    candidates.sort(key=lambda c: c.score, reverse=True)

    profiles_ok = fetch_profiles(client, candidates, PROFILE_FETCH_LIMIT, supplied_name, verbose)
    candidates.sort(key=lambda c: c.score, reverse=True)

    # Deepen when nothing resolves. A company matched only through a previous
    # name scores badly on its current name, so it never enters the first few
    # and its former names are never seen. Widening here is the only way that
    # candidate can surface.
    if candidates and confidence_band(candidates[0].score) != "high":
        if verbose:
            print(f"    nothing resolved cleanly, deepening profile fetch")
        profiles_ok = fetch_profiles(
            client, candidates, PROFILE_FETCH_DEEPENED, supplied_name, verbose) and profiles_ok
        candidates.sort(key=lambda c: c.score, reverse=True)

    considered = [c for c in candidates if c.profile_fetched] or candidates[:PROFILE_FETCH_LIMIT]
    considered.sort(key=lambda c: c.score, reverse=True)

    status = "ok" if (search_ok and profiles_ok) else "partial"
    result = assess(supplied_name, considered)

    if verbose:
        if result.outcome == "matched":
            print(f"    -> MATCHED {result.match.company_name} ({result.match.company_number}) "
                  f"[{result.confidence} {result.score:.0f}]")
        elif result.outcome == "review_required":
            print(f"    -> REVIEW  best: {result.match.company_name} "
                  f"({result.match.company_number}) [{result.blocking_reason}]")
        else:
            print(f"    -> {result.outcome.upper()}")

    return result, status


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def candidate_dict(cand: Candidate) -> dict:
    """The structured form a reviewer works from."""
    return {
        "company_name": cand.company_name,
        "company_number": cand.company_number,
        "company_status": cand.company_status,
        "incorporation_date": cand.date_of_creation,
        "registered_office_address": cand.registered_office or cand.address_snippet,
        "sic_codes": describe_all(cand.sic_codes),
        "previous_company_names": cand.previous_names,
        "score": round(cand.score, 1),
        "score_reasons": cand.score_reasons,
        "companies_house_url": cand.url,
    }


def result_to_row(supplied_name: str, result: Assessment, retrieval_status: str) -> dict:
    summary = "; ".join(f"{c.company_name} ({c.company_number}) {c.score:.0f}"
                        for c in result.candidates)
    row = {c: "" for c in OUTPUT_COLUMNS}
    row.update({
        "original_supplied_name": supplied_name,
        "outcome": result.outcome,
        "retrieval_status": retrieval_status,
        "match_confidence": result.confidence,
        "match_score": f"{result.score:.0f}" if result.score else "",
        "blocking_reason": result.blocking_reason,
        "notes": " ".join(result.notes).strip(),
        "candidates_considered": summary,
        "manually_reviewed": "no",
    })

    # The invariant: identity fields are populated only for an asserted match.
    if result.outcome == "matched" and result.match:
        m = result.match
        row.update({
            "matched_company_name": m.company_name,
            "company_number": m.company_number,
            "company_status": m.company_status,
            "incorporation_date": m.date_of_creation,
            "registered_office_address": m.registered_office or m.address_snippet,
            "sic_codes": "; ".join(describe_all(m.sic_codes)),
            "previous_company_names": "; ".join(m.previous_names),
            "matched_on": m.matched_on,
        })
    return row


def apply_overlay(rows: list[dict], results: dict[str, Assessment],
                  review_path: Path, verbose: bool) -> None:
    """Merge human review decisions, with validation.

    Anything a person decided stays distinguishable from anything the script
    derived: every override is recorded, promoting a record to `matched`
    requires a company number and a source, and the legal fields are re-derived
    from the candidate already retrieved rather than hand-typed.
    """
    if not review_path.exists():
        return

    try:
        review = json.loads(review_path.read_text())
    except json.JSONDecodeError as exc:
        print(f"  WARNING: {review_path.name} is not valid JSON ({exc}); overlay skipped",
              file=sys.stderr)
        return

    by_name = {r["original_supplied_name"]: r for r in rows}
    applied = 0

    for name, entry in review.items():
        if name.startswith("__"):
            continue  # comment keys
        row = by_name.get(name)
        if row is None:
            print(f"  WARNING: overlay names '{name}', which is not an input record", file=sys.stderr)
            continue

        unknown = set(entry) - OVERLAY_ALLOWED_FIELDS
        if unknown:
            print(f"  WARNING: overlay for '{name}' has unrecognised field(s) "
                  f"{sorted(unknown)}; those are ignored", file=sys.stderr)

        decision = entry.get("decision")
        if decision and decision not in OVERLAY_DECISIONS:
            print(f"  WARNING: overlay for '{name}' has invalid decision "
                  f"'{decision}'; skipped", file=sys.stderr)
            continue

        overridden: list[str] = []

        if decision == "matched":
            number = entry.get("company_number", "").strip()
            if not number:
                print(f"  WARNING: promoting '{name}' to matched requires a company_number; "
                      f"skipped", file=sys.stderr)
                continue
            # Re-derive the legal fields from the candidate we already hold, so
            # a reviewer cannot introduce details that drift from the register.
            source = next((c for c in results[name].candidates
                           if c.company_number == number), None)
            if source is None:
                print(f"  WARNING: '{name}' promoted to {number}, which was not among the "
                      f"candidates considered; promotion skipped",
                      file=sys.stderr)
                continue

            # The selected identity and its decision metadata must describe the
            # same candidate. Retaining the automated winner's score or blocker
            # here would make the final row internally inconsistent.
            automated_notes = row["notes"]
            if automated_notes:
                automated_notes = automated_notes.replace(
                    "Identity fields are left blank because the evidence does not support "
                    "asserting this match.",
                    "The automated stage withheld identity because its evidence did not "
                    "support asserting the original candidate.",
                )
                row["notes"] = f"AUTOMATED ASSESSMENT (before manual review): {automated_notes}"

            row.update({
                "matched_company_name": source.company_name,
                "company_number": source.company_number,
                "company_status": source.company_status,
                "incorporation_date": source.date_of_creation,
                "registered_office_address": source.registered_office or source.address_snippet,
                "sic_codes": "; ".join(describe_all(source.sic_codes)),
                "previous_company_names": "; ".join(source.previous_names),
                "match_confidence": confidence_band(source.score),
                "match_score": f"{source.score:.0f}",
                "matched_on": source.matched_on,
                "blocking_reason": "",
            })
            overridden += ["company_number", "match_confidence", "match_score",
                           "blocking_reason"]
            row["outcome"] = "matched"
            overridden.append("outcome")
        elif decision:
            # Demoting a record must also withhold the identity, or the invariant
            # breaks in the one direction nobody checks: a row saying
            # "review_required" while still carrying a company number is exactly
            # the contradiction the four-outcome model exists to prevent.
            row["outcome"] = decision
            overridden.append("outcome")
            if row["company_number"]:
                for f in ("matched_company_name", "company_number", "company_status",
                          "incorporation_date", "registered_office_address",
                          "sic_codes", "previous_company_names", "matched_on"):
                    row[f] = ""
                overridden.append("identity_withheld")

        location = entry.get("likely_operating_location", "").strip()
        if location:
            if not entry.get("operating_location_source", "").strip():
                print(f"  WARNING: operating location for '{name}' has no source; skipped",
                      file=sys.stderr)
            else:
                row["likely_operating_location"] = location
                row["operating_location_source"] = entry["operating_location_source"]
                overridden += ["likely_operating_location", "operating_location_source"]

        if entry.get("notes_append"):
            row["notes"] = (row["notes"] + " " + entry["notes_append"]).strip()

        if overridden:
            reviewer = entry.get("reviewer", "unattributed")
            when = entry.get("reviewed_on", date.today().isoformat())
            row["manually_reviewed"] = f"yes ({reviewer}, {when})"
            row["fields_overridden"] = "; ".join(sorted(set(overridden)))
            applied += 1

    if verbose and applied:
        print(f"\n  Applied {applied} manual review decision(s)")


def flag_duplicates(rows: list[dict]) -> None:
    """Note where two input names resolved to the same company.

    Runs AFTER the overlay, so a human correction is included in the check
    rather than bypassing it.
    """
    by_number: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        if row["company_number"]:
            by_number[row["company_number"]].append(row["original_supplied_name"])

    for number, names in by_number.items():
        if len(names) > 1:
            listed = ", ".join(f"'{n}'" for n in names)
            for row in rows:
                if row["company_number"] == number:
                    row["notes"] = (
                        f"{row['notes']} Duplicate input: {listed} all resolve to {number}, "
                        f"so these appear to be one organisation supplied under several names."
                    ).strip()


def write_review_queue(rows: list[dict], results: dict[str, Assessment], path: Path) -> int:
    """Write only the records needing a human, with their candidates laid out.

    A reviewer should not have to scan the full output to find the rows that
    need them. The work queue is an output of the run.
    """
    needing = [r for r in rows if r["outcome"] in {"review_required", "retrieval_error"}
               and r["manually_reviewed"] == "no"]

    lines = ["# Review queue", "",
             f"{len(needing)} of {len(rows)} records need a decision. "
             f"Record each one in `input/manual_review.json` and re-run.", ""]

    for row in needing:
        name = row["original_supplied_name"]
        lines += [f"## {name}", "",
                  f"- **Outcome:** {row['outcome']}",
                  f"- **Why it is not asserted:** {row['blocking_reason']}", ""]
        if row["notes"]:
            lines += [f"> {row['notes']}", ""]

        candidates = results[name].candidates
        if candidates:
            lines.append("| # | Company | Number | Status | Incorporated | Filed activity | Score |")
            lines.append("|---|---------|--------|--------|--------------|----------------|-------|")
            for i, c in enumerate(candidates, 1):
                sic = "<br>".join(describe_all(c.sic_codes)) or "not retrieved"
                lines.append(
                    f"| {i} | [{c.company_name}]({c.url}) | {c.company_number} | "
                    f"{c.company_status} | {c.date_of_creation} | {sic} | {c.score:.0f} |")
            lines.append("")
            for i, c in enumerate(candidates, 1):
                if c.previous_names:
                    lines.append(f"- Candidate {i} previously named: {', '.join(c.previous_names)}")
            lines.append("")
        lines.append("---")
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
    return len(needing)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def read_input(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.strip().startswith("#")]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="input/companies.txt")
    parser.add_argument("--outdir", default="output")
    parser.add_argument("--cache", default="cache")
    parser.add_argument("--review", default="input/manual_review.json")
    parser.add_argument("--offline", action="store_true",
                        help="Replay cached responses only; makes no network calls.")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    verbose = not args.quiet
    input_path = Path(args.input)
    if not input_path.exists():
        print(f"Input file not found: {input_path}", file=sys.stderr)
        return 1

    names = read_input(input_path)
    if verbose:
        print(f"Read {len(names)} input record(s) from {input_path}")

    try:
        client = CompaniesHouseClient(Path(args.cache), offline=args.offline, verbose=verbose)
    except MissingAPIKey as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        return 2

    results: dict[str, Assessment] = {}
    rows: list[dict] = []
    for name in names:
        assessment, status = process_record(client, name, verbose)
        results[name] = assessment
        rows.append(result_to_row(name, assessment, status))

    apply_overlay(rows, results, Path(args.review), verbose)
    flag_duplicates(rows)

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    csv_path = outdir / "matched_companies.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    json_rows = []
    for row in rows:
        enriched = dict(row)
        enriched["candidates"] = [candidate_dict(c)
                                  for c in results[row["original_supplied_name"]].candidates]
        json_rows.append(enriched)
    (outdir / "matched_companies.json").write_text(
        json.dumps(json_rows, indent=2), encoding="utf-8")

    queued = write_review_queue(rows, results, outdir / "review_queue.md")

    if verbose:
        counts: dict[str, int] = defaultdict(int)
        for row in rows:
            counts[row["outcome"]] += 1
        print(f"\n{'-' * 62}")
        print(f"Input records:  {len(rows)} (all preserved)")
        for outcome in ("matched", "review_required", "no_match", "retrieval_error"):
            if counts[outcome]:
                print(f"  {outcome:<16} {counts[outcome]}")
        print(f"Needing review: {queued}")
        print(f"API calls:      {client.calls_made}   cache hits: {client.cache_hits}"
              f"   failures: {client.failures}")
        print(f"Written:        {csv_path}")
        print(f"                {outdir / 'matched_companies.json'}")
        print(f"                {outdir / 'review_queue.md'}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
