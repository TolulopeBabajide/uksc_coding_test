"""
Tests for the matching rules.

No API key, no network: matching.py is pure. Each test encodes a decision made
about a specific case in the supplied list, so if a rule is later changed the
reason it existed is still visible.

    python test_matching.py     or     python -m pytest test_matching.py -v
"""

from matching import (
    Candidate,
    assess,
    clean,
    collect_cautions,
    confidence_band,
    core_tokens,
    detect_foreign_suffix,
    fold_to_ascii,
    is_short_name,
    jurisdiction_count,
    normalise,
    score_candidate,
    search_variants,
)


def C(name, number, status="active", sic=None, prev=None):
    return Candidate(company_name=name, company_number=number, company_status=status,
                     sic_codes=sic or [], previous_names=prev or [])


def scored(supplied, *cands):
    for c in cands:
        score_candidate(supplied, c)
    return sorted(cands, key=lambda c: c.score, reverse=True)


# --- normalisation ---------------------------------------------------------

def test_accents_are_transliterated_not_deleted():
    # Deleting non-ASCII turns "Societe" into "SOCI T", splitting one word into
    # two and destroying the match. Folding keeps the base letters.
    assert fold_to_ascii("Société") == "Societe"
    assert clean("Société Générale") == "SOCIETE GENERALE"


def test_legal_suffix_stripped():
    assert normalise("Arm Limited") == "ARM"
    assert normalise("Air Liquide Ltd") == "AIR LIQUIDE"
    assert normalise("Example Holdings Co Ltd") == "EXAMPLE HOLDINGS"


def test_punctuation_becomes_space_not_nothing():
    # A-GAS must tokenise to A + GAS; deleting the hyphen would give AGAS.
    assert clean("A-GAS (UK)") == "A GAS UK"


def test_dotted_initials_collapse():
    assert core_tokens("ACER U.K. LIMITED") == {"ACER"}
    assert jurisdiction_count("ACER U.K. LIMITED") == 1


def test_short_name_detection():
    assert is_short_name("Arm Limited")
    assert is_short_name("GSS")
    assert not is_short_name("Gas Sensing")


def test_foreign_suffix_detection():
    assert detect_foreign_suffix("Mediatek Inc") == "INC"
    assert detect_foreign_suffix("Arm Limited") is None
    assert detect_foreign_suffix("A-GAS (UK)") is None


def test_variants_include_uk_subsidiary_form():
    assert any(v.endswith("UK LIMITED") for v in search_variants("Mediatek Inc"))
    assert len(search_variants("Arm Limited")) == len(set(search_variants("Arm Limited")))


# --- scoring ---------------------------------------------------------------

def test_exact_match_scores_top():
    c = C("ARM LIMITED", "02557590")
    score_candidate("Arm Limited", c)
    assert c.score >= 95


def test_token_containment_catches_truncated_input():
    c = C("GAS SENSING SOLUTIONS LTD.", "SC284351")
    score_candidate("Gas Sensing", c)
    assert c.score >= 70


def test_more_extra_words_scores_lower():
    close = C("GAS SENSING SOLUTIONS LTD", "A")
    far = C("GAS SENSING AND ANALYSIS GROUP HOLDINGS LTD", "B")
    score_candidate("Gas Sensing", close)
    score_candidate("Gas Sensing", far)
    assert close.score > far.score


def test_dissolved_is_penalised():
    live, dead = C("LS3 LIMITED", "A"), C("LS3 LIMITED", "B", status="dissolved")
    score_candidate("LS3 LIMITED", live)
    score_candidate("LS3 LIMITED", dead)
    assert live.score - dead.score >= 30


def test_previous_name_match_is_recorded():
    c = C("IBM LIMITED", "01503908", prev=["LS3 LIMITED"])
    score_candidate("LS3 LIMITED", c)
    assert "previous name" in c.matched_on


# --- cautions --------------------------------------------------------------

def test_property_activity_on_exact_match_blocks():
    # The ACER and GSS trap: name-identical, active, and a property company.
    ranked = scored("GSS", C("GSS LIMITED", "00713802", sic=["68209"]))
    cautions = collect_cautions("GSS", ranked[0], ranked)
    assert any(c.code == "implausible_activity" and c.blocking for c in cautions)


def test_more_specific_jurisdiction_sibling_blocks():
    ranked = scored("ACER LIMITED",
                    C("ACER LIMITED", "02322276", sic=["68100"]),
                    C("ACER U.K. LIMITED", "02252821", sic=["46510"]))
    codes = {c.code for c in collect_cautions("ACER LIMITED", ranked[0], ranked)}
    assert "jurisdiction_sibling" in codes


def test_less_specific_sibling_does_not_block():
    # Supplied "A-GAS (UK)" already carries the marker, so a sibling without one
    # is less specific, not more. Flagging it would hold back a clean match.
    ranked = scored("A-GAS (UK)",
                    C("A-GAS (UK) LIMITED", "02752249", sic=["39000"]),
                    C("A-GAS LIMITED", "02795349", sic=["46120"]))
    codes = {c.code for c in collect_cautions("A-GAS (UK)", ranked[0], ranked)}
    assert "jurisdiction_sibling" not in codes


def test_branch_registration_is_penalised_and_flagged():
    """Found in the live run: MEDIATEK SWEDEN AB (FC031926) outranked the actual
    UK company. An FC/BR record holds no SIC codes and no real address, so a
    good name match on one is worse than a weaker match on a UK entity."""
    branch = C("MEDIATEK SWEDEN AB", "FC031926")
    uk = C("MEDIATEK RESEARCH UK LIMITED", "11747119", sic=["61200"])
    score_candidate("Mediatek Inc", branch)
    score_candidate("Mediatek Inc", uk)
    assert branch.is_branch_registration and not uk.is_branch_registration
    assert uk.score > branch.score, "the UK entity must outrank the branch record"
    codes = {c.code for c in collect_cautions("Mediatek Inc", branch, [branch, uk])}
    assert "branch_registration" in codes


def test_short_name_alone_is_a_note_not_a_blocker():
    # ARM and ACER are short names, not acronyms. Blocking on length alone
    # flagged everything and therefore told the reader nothing.
    ranked = scored("Arm Limited",
                    C("ARM LIMITED", "02557590", sic=["82990"]),
                    C("ARM ACCOUNTANCY LIMITED", "09424476", sic=["69201"]))
    short = [c for c in collect_cautions("Arm Limited", ranked[0], ranked)
             if c.code == "short_name"]
    assert short and not short[0].blocking


def test_short_name_blocks_when_the_margin_is_thin():
    # Scores are set directly so the rule is tested at its boundary rather than
    # depending on the scorer happening to produce a particular gap.
    best, runner = C("GSS LIMITED", "A"), C("GSS SOLUTIONS LIMITED", "B")
    best.score, runner.score = 100.0, 90.0  # margin 10, inside THIN_MARGIN
    short = [c for c in collect_cautions("GSS", best, [best, runner])
             if c.code == "short_name"]
    assert short and short[0].blocking


def test_short_name_does_not_block_on_a_comfortable_margin():
    best, runner = C("GSS LIMITED", "A"), C("GSS ACCESS LIMITED", "B")
    best.score, runner.score = 100.0, 77.0  # margin 23, outside THIN_MARGIN
    short = [c for c in collect_cautions("GSS", best, [best, runner])
             if c.code == "short_name"]
    assert short and not short[0].blocking


# --- outcomes --------------------------------------------------------------

def test_clean_match_is_asserted():
    r = assess("A-GAS (UK)", scored("A-GAS (UK)",
                                    C("A-GAS (UK) LIMITED", "02752249", sic=["39000", "46120"]),
                                    C("A-GAS LIMITED", "02795349", sic=["46120"])))
    assert r.outcome == "matched"
    assert r.match.company_number == "02752249"


def test_foreign_parent_is_never_asserted():
    r = assess("Mediatek Inc", scored("Mediatek Inc", C("MEDIATEK SWEDEN AB", "FC031926")))
    assert r.outcome == "review_required"
    assert "foreign_legal_form" in r.blocking_reason


def test_review_required_keeps_candidates_but_withholds_identity():
    """The core invariant: uncertainty must not be published as identity."""
    r = assess("ACER LIMITED", scored("ACER LIMITED",
                                      C("ACER LIMITED", "02322276", sic=["68100"]),
                                      C("ACER U.K. LIMITED", "02252821", sic=["46510"])))
    assert r.outcome == "review_required"
    assert r.match is not None, "the best candidate is still reported"
    assert r.candidates, "alternatives are still reported"
    assert r.blocking_reason, "a specific reason is always given"


def test_weak_candidate_is_no_match():
    r = assess("LS3 LIMITED", scored("LS3 LIMITED", C("COMPLETELY UNRELATED TRADING LTD", "X")))
    assert r.outcome == "no_match"
    assert r.match is None


def test_empty_search_is_no_match_not_an_error():
    r = assess("Nonexistent Co", [])
    assert r.outcome == "no_match"
    assert "returned no candidates" in " ".join(r.notes)


def test_failed_retrieval_is_not_a_finding_about_the_data():
    # An outage must never reach the reader as "no company exists".
    r = assess("Anything", [], retrieval_ok=False)
    assert r.outcome == "retrieval_error"
    assert "not a statement that no match exists" in " ".join(r.notes)


def test_confidence_bands_are_ordered():
    assert confidence_band(95) == "high"
    assert confidence_band(75) == "medium"
    assert confidence_band(60) == "low"
    assert confidence_band(20) == "none"


if __name__ == "__main__":
    import sys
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
    sys.exit(1 if failures else 0)
