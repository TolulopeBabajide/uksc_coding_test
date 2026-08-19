"""
Pipeline tests.

These cover guarantees that sit above the matching rules: that every input
survives to the output, that identity is never published for an unasserted
match, that a failed lookup is not reported as absent data, and that the manual
overlay is validated. A stub client stands in for the API, so no key and no
network are needed.

    python test_pipeline.py     or     python -m pytest test_pipeline.py -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import types
from pathlib import Path

# match_companies imports the client, which imports requests. Stub it so the
# pipeline is testable without the dependency. Never called: tests supply their
# own client.
sys.modules.setdefault("requests",
                       types.SimpleNamespace(get=None, RequestException=Exception))

from companies_house import Result  # noqa: E402
from matching import confidence_band  # noqa: E402
from match_companies import (  # noqa: E402
    OUTPUT_COLUMNS,
    apply_overlay,
    flag_duplicates,
    process_record,
    result_to_row,
    write_review_queue,
)


class StubClient:
    """Canned search results and profiles. Optionally fails."""

    def __init__(self, search=None, profiles=None, search_fails=False, profile_fails=False):
        self.search = search or {}
        self.profiles = profiles or {}
        self.search_fails = search_fails
        self.profile_fails = profile_fails
        self.calls_made = self.cache_hits = self.failures = 0

    def search_companies(self, query, items_per_page=20):
        if self.search_fails:
            return Result(ok=False, error="network error: ConnectionError")
        head = query.upper().split()[0] if query.strip() else ""
        for key, items in self.search.items():
            if head and (key.upper().startswith(head) or head.startswith(key.upper())):
                return Result(ok=True, payload={"items": items})
        return Result(ok=True, payload={"items": []})

    def company_profile(self, number):
        if self.profile_fails:
            return Result(ok=False, error="server error 503")
        return Result(ok=True, payload=self.profiles.get(number))


def item(title, number, status="active", created="2000-01-01"):
    return {"title": title, "company_number": number, "company_status": status,
            "date_of_creation": created, "address_snippet": "1 Example St, EX1 1EX"}


def profile(name, status="active", created="2000-01-01", sic=None, prev=None):
    return {"company_name": name, "company_status": status, "date_of_creation": created,
            "sic_codes": sic or [], "registered_office_address": {"locality": "Exampleton"},
            "previous_company_names": [{"name": p} for p in (prev or [])]}


def run(client, names):
    results, rows = {}, []
    for n in names:
        a, status = process_record(client, n, verbose=False)
        results[n] = a
        rows.append(result_to_row(n, a, status))
    return results, rows


# --- preservation ----------------------------------------------------------

def test_every_input_appears_in_the_output():
    """The brief requires every source record preserved. A dropped row is the
    one error a reader cannot detect."""
    names = ["ARM LIMITED", "Nonexistent Xyzzy Co", "GSS"]
    client = StubClient(
        search={"ARM": [item("ARM LIMITED", "02557590")],
                "GSS": [item("GSS LIMITED", "00713802")]},
        profiles={"02557590": profile("ARM LIMITED", sic=["82990"]),
                  "00713802": profile("GSS LIMITED", sic=["68209"])})
    _, rows = run(client, names)
    assert len(rows) == len(names)
    assert [r["original_supplied_name"] for r in rows] == names


def test_supplied_name_is_never_altered():
    client = StubClient()
    _, rows = run(client, ["  A-GAS (UK)  "])
    assert rows[0]["original_supplied_name"] == "  A-GAS (UK)  "


def test_every_row_has_every_column():
    client = StubClient()
    _, rows = run(client, ["Anything"])
    assert set(rows[0]) == set(OUTPUT_COLUMNS)


# --- the core invariant ----------------------------------------------------

def test_identity_is_withheld_unless_matched():
    """A company number may appear only for an asserted match.

    This is the finding that drove the four-outcome design: an earlier version
    emitted a note saying "verify this externally" alongside a populated
    company number, so the prose and the machine-readable fields disagreed.
    """
    client = StubClient(
        search={"ACER": [item("ACER LIMITED", "02322276"),
                         item("ACER U.K. LIMITED", "02252821")]},
        profiles={"02322276": profile("ACER LIMITED", sic=["68100"]),
                  "02252821": profile("ACER U.K. LIMITED", sic=["46510"])})
    _, rows = run(client, ["ACER LIMITED"])
    row = rows[0]
    assert row["outcome"] == "review_required"
    assert row["company_number"] == ""
    assert row["matched_company_name"] == ""
    assert row["blocking_reason"]
    assert row["candidates_considered"], "alternatives are still reported"


def test_matched_rows_do_carry_identity():
    client = StubClient(
        search={"A": [item("A-GAS (UK) LIMITED", "02752249")]},
        profiles={"02752249": profile("A-GAS (UK) LIMITED", sic=["39000", "46120"])})
    _, rows = run(client, ["A-GAS (UK)"])
    assert rows[0]["outcome"] == "matched"
    assert rows[0]["company_number"] == "02752249"


def test_sic_codes_are_described_in_the_output():
    client = StubClient(
        search={"A": [item("A-GAS (UK) LIMITED", "02752249")]},
        profiles={"02752249": profile("A-GAS (UK) LIMITED", sic=["39000"])})
    _, rows = run(client, ["A-GAS (UK)"])
    assert "Remediation" in rows[0]["sic_codes"], "a bare code is useless to a reviewer"


# --- failure is not a finding ----------------------------------------------

def test_search_failure_is_a_retrieval_error_not_an_empty_result():
    """An outage must not reach the reader as 'no company exists'."""
    _, rows = run(StubClient(search_fails=True), ["Arm Limited"])
    assert rows[0]["outcome"] == "retrieval_error"
    assert rows[0]["retrieval_status"] == "failed"
    assert "not a statement that no match exists" in rows[0]["notes"]


def test_successful_empty_search_is_no_match():
    _, rows = run(StubClient(), ["Nonexistent Xyzzy Co"])
    assert rows[0]["outcome"] == "no_match"
    assert rows[0]["retrieval_status"] == "ok"


def test_profile_failure_degrades_to_partial_not_lost():
    client = StubClient(search={"ARM": [item("ARM LIMITED", "02557590")]},
                        profile_fails=True)
    _, rows = run(client, ["Arm Limited"])
    assert rows[0]["retrieval_status"] == "partial"
    assert rows[0]["candidates_considered"], "the candidate survives without its profile"


def test_missing_profile_fields_fall_back_to_search_data():
    client = StubClient(search={"WIDGET": [item("WIDGET LIMITED", "12345678")]},
                        profiles={"12345678": {"company_name": "WIDGET LIMITED"}})
    results, rows = run(client, ["Widget Limited"])
    cand = results["Widget Limited"].candidates[0]
    assert cand.date_of_creation == "2000-01-01", "search value retained, not blanked"


# --- overlay ---------------------------------------------------------------

def _overlay(entries):
    path = Path(tempfile.mkdtemp()) / "manual_review.json"
    path.write_text(json.dumps(entries))
    return path


def test_overlay_promotes_and_records_the_override():
    client = StubClient(
        search={"ACER": [item("ACER LIMITED", "02322276"),
                         item("ACER U.K. LIMITED", "02252821")]},
        profiles={"02322276": profile("ACER LIMITED", sic=["68100"]),
                  "02252821": profile("ACER U.K. LIMITED", sic=["46510"])})
    results, rows = run(client, ["ACER LIMITED"])
    apply_overlay(rows, results, _overlay({
        "ACER LIMITED": {"decision": "matched", "company_number": "02252821",
                         "reviewer": "TB", "reviewed_on": "2026-08-18"}}), False)
    row = rows[0]
    assert row["outcome"] == "matched"
    assert row["company_number"] == "02252821"
    assert row["matched_company_name"] == "ACER U.K. LIMITED", "re-derived, not hand-typed"
    selected = next(c for c in results["ACER LIMITED"].candidates
                    if c.company_number == "02252821")
    assert row["match_score"] == f"{selected.score:.0f}", "score belongs to selected candidate"
    assert row["match_confidence"] == confidence_band(selected.score)
    assert row["blocking_reason"] == "", "rejected candidate's blocker must not survive"
    assert "AUTOMATED ASSESSMENT (before manual review)" in row["notes"]
    assert "are left blank" not in row["notes"], "final matched row must not contradict itself"
    assert "TB" in row["manually_reviewed"]
    assert "company_number" in row["fields_overridden"]


def test_overlay_refuses_company_number_not_among_candidates():
    client = StubClient(
        search={"ACER": [item("ACER LIMITED", "02322276")]},
        profiles={"02322276": profile("ACER LIMITED", sic=["68100"])})
    results, rows = run(client, ["ACER LIMITED"])
    original_outcome = rows[0]["outcome"]
    apply_overlay(rows, results, _overlay({
        "ACER LIMITED": {"decision": "matched", "company_number": "99999999"}
    }), False)
    assert rows[0]["outcome"] == original_outcome
    assert rows[0]["company_number"] == ""


def test_overlay_demotion_also_withholds_identity():
    """Demoting must clear the identity, or the invariant breaks in the one
    direction nobody checks: a 'review_required' row still carrying a company
    number is exactly the contradiction the four outcomes exist to prevent."""
    client = StubClient(
        search={"A": [item("A-GAS (UK) LIMITED", "02752249")]},
        profiles={"02752249": profile("A-GAS (UK) LIMITED", sic=["39000"])})
    results, rows = run(client, ["A-GAS (UK)"])
    assert rows[0]["outcome"] == "matched" and rows[0]["company_number"]
    apply_overlay(rows, results,
                  _overlay({"A-GAS (UK)": {"decision": "review_required"}}), False)
    assert rows[0]["outcome"] == "review_required"
    assert rows[0]["company_number"] == ""
    assert rows[0]["matched_company_name"] == ""
    assert "identity_withheld" in rows[0]["fields_overridden"]


def test_overlay_refuses_promotion_without_a_company_number():
    client = StubClient(search={"GSS": [item("GSS LIMITED", "00713802")]},
                        profiles={"00713802": profile("GSS LIMITED", sic=["68209"])})
    results, rows = run(client, ["GSS"])
    apply_overlay(rows, results, _overlay({"GSS": {"decision": "matched"}}), False)
    assert rows[0]["outcome"] != "matched"


def test_overlay_refuses_an_operating_location_without_a_source():
    client = StubClient()
    results, rows = run(client, ["Gas Sensing"])
    apply_overlay(rows, results,
                  _overlay({"Gas Sensing": {"likely_operating_location": "Cumbernauld"}}), False)
    assert rows[0]["likely_operating_location"] == ""


def test_overlay_accepts_a_sourced_operating_location():
    client = StubClient()
    results, rows = run(client, ["Gas Sensing"])
    apply_overlay(rows, results, _overlay({"Gas Sensing": {
        "likely_operating_location": "Cumbernauld, G68 9HQ",
        "operating_location_source": "https://example.com (accessed 2026-08-18)"}}), False)
    assert rows[0]["likely_operating_location"] == "Cumbernauld, G68 9HQ"
    assert rows[0]["operating_location_source"]


def test_overlay_ignores_an_invalid_decision():
    client = StubClient()
    results, rows = run(client, ["GSS"])
    apply_overlay(rows, results, _overlay({"GSS": {"decision": "definitely_yes"}}), False)
    assert rows[0]["outcome"] != "definitely_yes"


# --- cross-record checks ---------------------------------------------------

def test_duplicates_are_flagged_on_every_affected_row():
    rows = [{**{c: "" for c in OUTPUT_COLUMNS}, "original_supplied_name": n,
             "company_number": num, "notes": ""}
            for n, num in [("Gas Sensing", "SC284351"), ("GSS", "SC284351"),
                           ("Arm Limited", "02557590")]]
    flag_duplicates(rows)
    assert "Duplicate input" in rows[0]["notes"]
    assert "Duplicate input" in rows[1]["notes"]
    assert "Duplicate input" not in rows[2]["notes"]
    assert len(rows) == 3, "duplicates are reported, never removed"


def test_unmatched_rows_are_not_treated_as_duplicates():
    rows = [{**{c: "" for c in OUTPUT_COLUMNS}, "original_supplied_name": n,
             "company_number": "", "notes": ""} for n in ("A", "B")]
    flag_duplicates(rows)
    assert all("Duplicate" not in r["notes"] for r in rows)


# --- review queue ----------------------------------------------------------

def test_review_queue_lists_only_records_needing_a_decision():
    client = StubClient(
        search={"ACER": [item("ACER LIMITED", "02322276")],
                "A-GAS": [item("A-GAS (UK) LIMITED", "02752249")]},
        profiles={"02322276": profile("ACER LIMITED", sic=["68100"]),
                  "02752249": profile("A-GAS (UK) LIMITED", sic=["39000"])})
    results, rows = run(client, ["ACER LIMITED", "A-GAS (UK)"])
    out = Path(tempfile.mkdtemp()) / "review_queue.md"
    count = write_review_queue(rows, results, out)
    text = out.read_text()
    assert count == 1
    assert "ACER LIMITED" in text
    assert "## A-GAS (UK)" not in text, "a clean match does not need reviewing"
    assert "company-information.service.gov.uk" in text, "candidates are linked"


if __name__ == "__main__":
    tests = [(n, o) for n, o in sorted(globals().items())
             if n.startswith("test_") and callable(o)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FAIL  {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"  ERROR {name}: {exc.__class__.__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    raise SystemExit(1 if failures else 0)
