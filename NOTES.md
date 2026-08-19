# Notes: assumptions, limitations, and AI tool usage

Companion to `README.md`. The README explains how to run the solution and how
matching works; this file records the result, the main assumptions and
limitations, possible improvements, and the tools used.

---

## 1. Results

| Supplied name | Outcome | Entity | Basis |
|---|---|---|---|
| ACER LIMITED | `matched` | ACER U.K. LIMITED (02252821) | Reviewed using filed activity and name history |
| A-GAS (UK) | `matched` | A-GAS (UK) LIMITED (02752249) | Automated exact match |
| Air Liquide Ltd | `matched` | AIR LIQUIDE UK LIMITED (00232592) | Reviewed using filed activity and name history |
| Arm Limited | `matched` | ARM LIMITED (02557590) | Automated exact match |
| Gas Sensing | `matched` | GAS SENSING SOLUTIONS LTD. (SC284351) | Reviewed as a truncated name |
| GSS | `review_required` | Identity withheld | Exact-name candidate rejected as implausible; trading-brand relationship is not established by Companies House |
| LS3 LIMITED | `review_required` | Identity withheld | Strong former-name lead, but no active company currently uses this exact name |
| Mediatek Inc | `review_required` | Identity withheld | Foreign parent; the available UK candidates cannot be separated reliably |

Five records are matched and three deliberately remain unresolved. An unresolved
record is a valid result where the available evidence does not justify asserting
a UK legal identity. Each input and the candidates considered remain visible in
the output.

---

## 2. Interpretation and assumptions

**This is entity resolution rather than exact lookup.** The supplied strings may
be legal names, trading brands, abbreviations, former names or foreign parents.
An exact string match is therefore evidence, not proof.

**Every input record is preserved.** Records are never removed because they fail
to match. If two inputs resolve to the same company, both remain in the output
and the potential duplicate is reported.

**A company number is asserted only for a matched outcome.** A
`review_required`, `no_match` or `retrieval_error` row keeps its candidate and
reasoning fields but leaves the legal-identity fields blank. This prevents a
consumer from treating an uncertain candidate as a confirmed entity while
ignoring the accompanying note.

**Sources have different authority.** Companies House is treated as the source
for registered identity, company status and filed information. Filed SIC codes
can flag an implausible candidate but do not prove what an organisation currently
does. Registered office and likely operating location are kept separate because
they frequently differ; an operating location is added only through documented
review using a named public source.

**A foreign legal form changes the question.** A supplied name ending in a form
such as `Inc` is likely to refer to a foreign parent rather than a UK-incorporated
entity. A UK subsidiary or affiliate may have a different name, so name
similarity alone may not identify it.

**Human review is explicit.** Review decisions live in
`input/manual_review.json`. The final output records the reviewer, date and
fields changed. When review selects a different candidate, its identity, score,
confidence and decision fields are updated together; the earlier automated
assessment remains labelled in the notes as pre-review evidence.

---

## 3. Known limitations

**Trading brands are not recorded as legal names.** Companies House does not
establish that `GSS` is used by Gas Sensing Solutions Ltd. External evidence may
support that hypothesis, but the register alone cannot prove it, so the identity
is withheld.

**Former-name matching requires additional retrieval.** Companies House can rank
a result because of a former name even when that former name is absent from the
search-result payload. Candidate enrichment therefore considers both the local
name score and Companies House search rank. This makes the IBM LIMITED / former
LS3 LIMITED relationship discoverable, while still leaving the final
interpretation for review.

**Foreign-parent resolution exceeds name similarity.** A relevant UK entity may
share no words with its foreign parent. Ownership or persons-with-significant-
control data might corroborate such a relationship, but it may be indirect or
incomplete and was outside the chosen scope. No personal data from those
endpoints is collected or included.

**Confidence thresholds are judgement-based.** The thresholds of 88, 70 and 55
were reasoned from the supplied cases rather than calibrated against labelled
ground truth. The score measures name agreement; separate blocking rules decide
whether that evidence is sufficient to assert identity.

**Search recall depends on query phrasing and result limits.** Several deliberate
variants are pooled, but a company whose registered and former names share no
tokens with the supplied name may remain undiscovered.

**There is no target-sector classifier.** Filed activity is used only to flag
obviously implausible exact-name candidates, such as property or dormant
companies. Candidates are not positively scored for semiconductor-sector
relevance because the brief does not define a target-sector taxonomy.

**The fuzzy comparison is deliberately lightweight.** `difflib` is adequate for
eight records and keeps the dependency footprint small. At greater scale, a
library such as `rapidfuzz` would provide stronger token-based comparison and
better performance.

---

## 4. What I would do next

- Validate the confidence policy against a labelled set of organisation pairs.
- Add an optional, configurable target-sector model rather than embedding a
  semiconductor assumption in general matching rules.
- Evaluate ownership data for foreign-parent relationships, with an explicit
  privacy and data-minimisation policy.
- Add further corroborating sources for trading brands and operating locations.
- Persist reviewed decisions with a last-confirmed timestamp and audit history.
- Add structured monitoring for retrieval failures and unresolved-record trends.

At larger scale, the resolved Companies House entity would become a canonical
identity with a stable internal identifier. Other attributes should be stored
with their source, timestamp and verification status, because legal identity,
operating location, current capabilities and sector classification have
different authorities.

---

## 5. AI and development tools used

Claude (Anthropic), through the Claude desktop application, was used as an
AI-assisted research, drafting and review tool. It helped with Companies House
API research, exploring ambiguity in the supplied names, drafting and reviewing
code and tests, and improving the documentation.

I validated relevant API claims against Companies House documentation, ran and
inspected the pipeline, reviewed the entity decisions and sources, and remained
responsible for the architecture, matching policy, privacy boundaries, final
code and submitted output. AI suggestions were not treated as evidence of a
company relationship or accepted without review.

No credentials were shared with an AI tool. The API key is read from the
`COMPANIES_HOUSE_API_KEY` environment variable at runtime and is not stored in
the code, cache or output.

Other tools used: Python 3, `requests`, git, and the
[Companies House developer documentation](https://developer-specs.company-information.service.gov.uk/).
