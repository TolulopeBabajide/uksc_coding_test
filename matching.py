"""
Name normalisation, candidate scoring, and the decision about what may be
asserted.

Everything here is a pure function: same input, same output, no network and no
file access. That is deliberate. The judgement calls in this file are the part
of the system most worth reviewing, so they are kept readable and testable
without an API key (see test_matching.py).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

# ---------------------------------------------------------------------------
# Legal forms
# ---------------------------------------------------------------------------

UK_LEGAL_SUFFIXES = {
    "LIMITED", "LTD", "PLC", "LLP", "LP", "CIC", "COMPANY", "CO",
}

# Non-UK legal forms. A supplied name carrying one of these cannot itself be on
# the UK register, so it names a foreign parent. That changes what a correct
# answer even is: the UK entity may trade under an entirely different name.
FOREIGN_LEGAL_SUFFIXES = {
    "INC", "INCORPORATED", "CORP", "CORPORATION", "LLC",
    "GMBH", "AG", "SA", "SAS", "SARL", "NV", "BV", "AB", "AS", "APS", "OY",
    "SPA", "SRL", "PTY", "PTE", "KK", "KGAA",
}

JURISDICTION_TOKENS = {
    "UK", "GB", "GREAT", "BRITAIN", "BRITISH", "ENGLAND", "SCOTLAND", "WALES",
}

# Company number prefixes for UK establishments of foreign companies. These are
# branch registrations rather than UK-incorporated entities: they carry no SIC
# codes and their registered address is a pointer to the parent's home registry
# ("Refer To Parent Registry"), so they are almost never the operating company
# anyone is looking for. Found in the live run, where MEDIATEK SWEDEN AB
# (FC031926) outranked MEDIATEK RESEARCH UK LIMITED despite holding no useful
# data at all.
BRANCH_NUMBER_PREFIXES = ("FC", "BR")

# Filed activities that make an exact name match implausible when the supplied
# name is a trading brand. Not evidence of what a company does (see README 3.3),
# used only to flag a likely false positive.
PROPERTY_AND_FINANCE_SIC = ("681", "682", "683", "702", "641", "642", "643", "649")
DORMANT_SIC = {"99999", "74990"}

# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------

HIGH_THRESHOLD = 88.0
MEDIUM_THRESHOLD = 70.0
FLOOR = 55.0            # below this, nothing is recorded at all
AMBIGUITY_MARGIN = 8.0  # gap to the runner-up below which two candidates tie
THIN_MARGIN = 15.0      # gap below which a short supplied name becomes blocking
SHORT_TOKEN_LENGTH = 4

# How far behind the leader a jurisdiction sibling may sit and still count as a
# credible alternative. Widening search recall surfaced ARM (U.K.) LIMITED
# (NI658006), a Northern Ireland company scoring far below ARM LIMITED, which
# blocked an otherwise clean match. A name-alike that is not a serious contender
# is noise, not ambiguity.
SIBLING_RELEVANCE_GAP = 25.0


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def fold_to_ascii(text: str) -> str:
    """Transliterate accented characters rather than deleting them.

    Decomposing to NFKD separates a base letter from its combining accent, so
    dropping the combining marks leaves the letter behind. Without this step a
    regex that strips non-ASCII turns "Societe" with an accent into "SOCI T",
    silently splitting one word into two and destroying the match.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def clean(text: str) -> str:
    """Uppercase, fold accents, replace punctuation with spaces, tidy runs.

    Punctuation becomes a space rather than being deleted, so "A-GAS"
    tokenises to {A, GAS} and can match "A GAS". Deleting the hyphen would give
    "AGAS", which matches nothing on the register.
    """
    text = fold_to_ascii(text).upper()
    text = re.sub(r"[^A-Z0-9]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    # Collapse runs of two or more single letters, so "U.K." becomes UK and
    # "A.R.M." becomes ARM. The run must be at least two letters long, which is
    # why "A-GAS" stays as "A GAS" rather than becoming "AGAS".
    return re.sub(r"\b(?:[A-Z]\s){1,}[A-Z]\b",
                  lambda m: m.group(0).replace(" ", ""), text)


def strip_legal_suffix(text: str) -> str:
    """Remove trailing legal forms so names compare on their distinctive part."""
    tokens = clean(text).split()
    while tokens and (tokens[-1] in UK_LEGAL_SUFFIXES or tokens[-1] in FOREIGN_LEGAL_SUFFIXES):
        tokens.pop()
    return " ".join(tokens)


def normalise(name: str) -> str:
    """The canonical form used for every comparison."""
    return strip_legal_suffix(name)


def tokens_of(name: str) -> set[str]:
    return set(normalise(name).split())


def core_tokens(name: str) -> set[str]:
    """Tokens excluding jurisdiction markers such as UK or GB."""
    return tokens_of(name) - JURISDICTION_TOKENS


def jurisdiction_count(name: str) -> int:
    return len(tokens_of(name) & JURISDICTION_TOKENS)


def detect_foreign_suffix(raw_name: str) -> str | None:
    tokens = clean(raw_name).split()
    return tokens[-1] if tokens and tokens[-1] in FOREIGN_LEGAL_SUFFIXES else None


def is_short_name(name: str) -> bool:
    """One short token, e.g. ARM, GSS, LS3, ACER.

    Named for what it measures rather than what it implies. An earlier version
    called this "acronym-like", which was inaccurate: ARM and ACER are short
    names, not acronyms, and the label produced misleading explanations.
    """
    tokens = normalise(name).split()
    return len(tokens) == 1 and len(tokens[0]) <= SHORT_TOKEN_LENGTH


# ---------------------------------------------------------------------------
# Query generation
# ---------------------------------------------------------------------------

def search_variants(raw_name: str) -> list[str]:
    """Search strings to try, most specific first.

    The endpoint is a relevance-ranked text search, not an exact lookup, so the
    phrasing of the query changes what comes back. Pooling a few deliberate
    variants materially improves recall, particularly the "<name> UK LIMITED"
    form under which foreign subsidiaries are commonly registered.
    """
    variants: list[str] = []

    def add(v: str) -> None:
        v = v.strip()
        if v and v not in variants:
            variants.append(v)

    add(raw_name)
    core = normalise(raw_name)
    add(core)
    if core:
        add(f"{core} UK")
        add(f"{core} UK LIMITED")
        add(f"{core} LIMITED")
    return variants


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

CH_URL = "https://find-and-update.company-information.service.gov.uk/company/"


@dataclass
class Candidate:
    company_name: str
    company_number: str
    company_status: str = ""
    date_of_creation: str = ""
    address_snippet: str = ""
    registered_office: str = ""
    sic_codes: list[str] = field(default_factory=list)
    previous_names: list[str] = field(default_factory=list)
    profile_fetched: bool = False
    # Best position this candidate reached in any Companies House search result.
    # Kept because the API ranks on signals we cannot see from the name alone,
    # notably former names. See rank_disagreement below.
    search_rank: int = 999
    score: float = 0.0
    score_reasons: list[str] = field(default_factory=list)
    matched_on: str = ""

    @property
    def url(self) -> str:
        return f"{CH_URL}{self.company_number}" if self.company_number else ""

    @property
    def is_branch_registration(self) -> bool:
        """A UK establishment of a foreign company rather than a UK entity."""
        return self.company_number.upper().startswith(BRANCH_NUMBER_PREFIXES)


@dataclass
class Caution:
    """A reason to hesitate. Blocking cautions prevent assertion of a match."""
    code: str
    message: str
    blocking: bool = True


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def _similarity(a: str, b: str) -> float:
    """Character-level similarity, 0 to 1, from the standard library.

    rapidfuzz would be faster and offers token_set_ratio directly. difflib
    keeps the dependency footprint at one package, and with eight records the
    performance difference is irrelevant.
    """
    return SequenceMatcher(None, a, b).ratio()


def score_candidate(supplied_name: str, cand: Candidate) -> Candidate:
    """Score a candidate 0 to 100, recording a reason for every component."""
    reasons: list[str] = []
    supplied_norm = normalise(supplied_name)
    cand_norm = normalise(cand.company_name)
    supplied_tokens = tokens_of(supplied_name)
    cand_tokens = tokens_of(cand.company_name)

    base = 0.0
    matched_on = "current name"

    if supplied_norm and supplied_norm == cand_norm:
        base = 100.0
        reasons.append("exact match on normalised current name")
    else:
        ratio = _similarity(supplied_norm, cand_norm)
        base = 55.0 * ratio
        reasons.append(f"string similarity {ratio:.2f} on current name")

        # Token containment catches a truncated input such as "Gas Sensing"
        # against "GAS SENSING SOLUTIONS LTD", where character similarity alone
        # is weak. Each extra word in the candidate is penalised, because the
        # more it adds the more likely it is a different, longer-named company.
        if supplied_tokens and supplied_tokens.issubset(cand_tokens):
            extra = len(cand_tokens - supplied_tokens)
            containment = max(0.0, 82.0 - 9.0 * extra)
            if containment > base:
                base = containment
                reasons.append(
                    f"every supplied word present, {extra} extra word(s) in candidate")

        if core_tokens(supplied_name) and core_tokens(supplied_name) == core_tokens(cand.company_name):
            base = max(base, 80.0)
            matched_on = "current name (jurisdiction variant)"
            reasons.append("identical apart from a UK/GB jurisdiction marker")

    # Previous names are real evidence but weaker: the company was called this
    # once, which may or may not be what the supplied record refers to.
    for prev in cand.previous_names:
        prev_norm = normalise(prev)
        if supplied_norm and supplied_norm == prev_norm:
            if 88.0 > base:
                base, matched_on = 88.0, f"previous name '{prev}'"
            reasons.append(f"exact match on previous name '{prev}'")
        elif _similarity(supplied_norm, prev_norm) > 0.92 and 80.0 > base:
            base, matched_on = 80.0, f"previous name '{prev}'"
            reasons.append(f"close match on previous name '{prev}'")

    score = base
    status = (cand.company_status or "").lower()
    if status == "active":
        score += 4
        reasons.append("active (+4)")
    elif status in {"dissolved", "liquidation", "receivership", "converted-closed"}:
        score -= 30
        reasons.append(f"status '{status}' (-30)")

    if len(supplied_tokens) <= 1 and len(cand_tokens) > 3:
        score -= 10
        reasons.append("short input matched to a much longer name (-10)")

    # A branch registration is a thin pointer record, not an operating company.
    # It holds no SIC codes and no real address, so even a good name match on
    # one is a worse answer than a weaker match on a UK-incorporated company.
    if cand.is_branch_registration:
        score -= 20
        reasons.append("UK establishment of a foreign company, not a UK-incorporated "
                       "entity (-20)")

    cand.score = max(0.0, min(100.0, score))
    cand.score_reasons = reasons
    cand.matched_on = matched_on
    return cand


RANK_DISAGREEMENT_TOP_N = 6      # search positions considered "highly ranked"
RANK_DISAGREEMENT_SCORE = 55.0   # our score below which the gap is notable


def rank_disagreement(cand: Candidate) -> bool:
    """Companies House ranked this highly; we scored it poorly. Investigate.

    The API matches on former names, so a company can be returned near the top
    of a search whose current name resembles the query not at all. Scoring by
    current name alone puts such a candidate last, which is precisely backwards:
    the disagreement between their ranking and ours is evidence that the match
    rests on something we cannot see without fetching the profile.

    Found in the live run. Searching "LS3 LIMITED" returned IBM LIMITED
    (01503908) in fourth place, because it was registered as LS3 LIMITED until
    2000. Our scorer put it last of thirteen at 4.0, so its profile was never
    fetched, so its former name was never read, so it could never earn the score
    a former-name match deserves. Chicken and egg: identifying a former-name
    match requires the profile, and deciding to fetch the profile required
    already knowing.
    """
    return cand.search_rank < RANK_DISAGREEMENT_TOP_N and cand.score < RANK_DISAGREEMENT_SCORE


def confidence_band(score: float) -> str:
    if score >= HIGH_THRESHOLD:
        return "high"
    if score >= MEDIUM_THRESHOLD:
        return "medium"
    if score >= FLOOR:
        return "low"
    return "none"


# ---------------------------------------------------------------------------
# Cautions
# ---------------------------------------------------------------------------

def collect_cautions(supplied_name: str, best: Candidate, ranked: list[Candidate]) -> list[Caution]:
    """Everything that argues against asserting this match."""
    cautions: list[Caution] = []
    margin = best.score - ranked[1].score if len(ranked) > 1 else 100.0

    foreign = detect_foreign_suffix(supplied_name)
    if foreign:
        cautions.append(Caution(
            "foreign_legal_form",
            f"The supplied name carries the non-UK legal form '{foreign}', so it names a "
            f"foreign parent rather than a UK-registered entity. Any UK match is a "
            f"subsidiary or affiliate and may trade under a different name."))

    # An exact name match whose only filed activity is property or dormancy is
    # the classic false positive for a well-known trading brand.
    exact = normalise(supplied_name) == normalise(best.company_name)
    if exact and best.sic_codes:
        if any(s.startswith(PROPERTY_AND_FINANCE_SIC) for s in best.sic_codes):
            cautions.append(Caution(
                "implausible_activity",
                f"The name matches exactly, but the only filed activity for "
                f"{best.company_number} is property or finance. Where the supplied name "
                f"is a trading brand this usually indicates an unrelated company that "
                f"happens to share the name."))
        elif all(s in DORMANT_SIC for s in best.sic_codes):
            cautions.append(Caution(
                "dormant_activity",
                f"The name matches exactly, but {best.company_number} files as "
                f"non-trading or dormant."))

    # A jurisdiction sibling only matters if it is MORE specific than what was
    # supplied. Supplied "ACER" with a sibling "ACER U.K." is the brand
    # collision worth flagging. Supplied "A-GAS (UK)" with a sibling "A-GAS" is
    # not: the supplied name already carries the marker, so the sibling is less
    # specific, not more.
    supplied_core = core_tokens(supplied_name)
    supplied_juris = jurisdiction_count(supplied_name)
    if exact and supplied_core:
        for sib in ranked[1:]:
            if best.score - sib.score > SIBLING_RELEVANCE_GAP:
                continue  # too far behind to be a credible alternative
            if (core_tokens(sib.company_name) == supplied_core
                    and jurisdiction_count(sib.company_name) > supplied_juris):
                cautions.append(Caution(
                    "jurisdiction_sibling",
                    f"An exact name match was found, but '{sib.company_name}' "
                    f"({sib.company_number}) is the same name with a UK jurisdiction "
                    f"marker. For a well-known brand the jurisdiction variant is often "
                    f"the intended entity and the exact match an unrelated company."))
                break

    if best.is_branch_registration:
        cautions.append(Caution(
            "branch_registration",
            f"{best.company_number} is a UK establishment of a foreign company rather "
            f"than a UK-incorporated entity. Such records carry no SIC codes and no real "
            f"registered address, so this identifies the parent's UK presence rather than "
            f"an operating company."))

    if margin < AMBIGUITY_MARGIN and len(ranked) > 1:
        cautions.append(Caution(
            "near_tie",
            f"'{ranked[1].company_name}' ({ranked[1].company_number}) scores "
            f"{ranked[1].score:.0f} against {best.score:.0f}. Too close to separate on "
            f"name evidence alone."))

    # A short supplied name is a note, not a blocker, unless the margin is also
    # thin. Blocking on length alone flagged ARM and ACER for the wrong reason,
    # and a rule that fires on everything tells the reader nothing.
    if is_short_name(supplied_name):
        cautions.append(Caution(
            "short_name",
            f"The supplied name is a single short token, so name evidence is weaker "
            f"than the score suggests: many unrelated companies share short names, and "
            f"an organisation may use one only as a trading brand.",
            blocking=margin < THIN_MARGIN))

    return cautions


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------

@dataclass
class Assessment:
    outcome: str                       # matched | review_required | no_match | retrieval_error
    match: Candidate | None
    confidence: str
    score: float
    candidates: list[Candidate]
    cautions: list[Caution]
    blocking_reason: str = ""
    notes: list[str] = field(default_factory=list)


def assess(supplied_name: str, scored: list[Candidate], retrieval_ok: bool = True) -> Assessment:
    """Decide what may be asserted for one input record.

    The governing rule from the brief is not to force a match. Identity fields
    are therefore populated in exactly one outcome, `matched`, and every other
    outcome still reports what was considered and why it was not enough.
    """
    if not retrieval_ok:
        return Assessment(
            outcome="retrieval_error", match=None, confidence="none", score=0.0,
            candidates=[], cautions=[],
            blocking_reason="Companies House lookup did not complete",
            notes=["The lookup failed, so nothing can be concluded about this record. "
                   "This is not a statement that no match exists. Re-run to retry."])

    if not scored:
        return Assessment(
            outcome="no_match", match=None, confidence="none", score=0.0,
            candidates=[], cautions=[],
            blocking_reason="no candidates returned",
            notes=["The search completed successfully and returned no candidates."])

    ranked = sorted(scored, key=lambda c: c.score, reverse=True)
    best = ranked[0]
    band = confidence_band(best.score)

    if best.score < FLOOR:
        return Assessment(
            outcome="no_match", match=None, confidence=band, score=best.score,
            candidates=ranked[:3], cautions=[],
            blocking_reason=f"best candidate scored {best.score:.0f}, below the {FLOOR:.0f} floor",
            notes=[f"Best candidate '{best.company_name}' ({best.company_number}) scored "
                   f"{best.score:.0f}. Recorded as no match rather than forcing one."])

    cautions = collect_cautions(supplied_name, best, ranked)
    blocking = [c for c in cautions if c.blocking]
    notes = [c.message for c in cautions]

    if band != "high":
        blocking.append(Caution("below_high", f"score {best.score:.0f} is below the "
                                              f"{HIGH_THRESHOLD:.0f} threshold for assertion"))

    if blocking:
        return Assessment(
            outcome="review_required", match=best, confidence=band, score=best.score,
            candidates=ranked[:5], cautions=cautions,
            blocking_reason="; ".join(c.code for c in blocking),
            notes=notes + [
                "Identity fields are left blank because the evidence does not support "
                "asserting this match. The candidate and its score are reported so that "
                "a reviewer can confirm or reject it."])

    return Assessment(
        outcome="matched", match=best, confidence=band, score=best.score,
        candidates=ranked[:5], cautions=cautions, blocking_reason="", notes=notes)
