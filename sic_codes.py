"""
SIC code descriptions.

A five-digit code tells a reviewer nothing at a glance. Its description often
settles the question outright: the most common decision on this list is "the
name matches but the filed activity is wrong for this organisation", and that
is immediate from "buying and selling of own real estate" and impossible from
68100.

This is a subset of the UK SIC 2007 condensed list covering the codes likely to
appear for semiconductor-adjacent companies, plus the property, finance and
dormancy codes that indicate a false positive. Unknown codes are returned
unchanged rather than guessed at, so the output never invents a description.

Source: ONS UK SIC 2007 condensed list, published by Companies House at
https://resources.companieshouse.gov.uk/sic/
"""

from __future__ import annotations

SIC_DESCRIPTIONS: dict[str, str] = {
    # Manufacturing: electronics and semiconductors
    "26110": "Manufacture of electronic components",
    "26120": "Manufacture of loaded electronic boards",
    "26200": "Manufacture of computers and peripheral equipment",
    "26301": "Manufacture of telegraph and telephone apparatus and equipment",
    "26309": "Manufacture of communication equipment (other)",
    "26400": "Manufacture of consumer electronics",
    "26511": "Manufacture of electronic measuring, testing etc. equipment, not for industrial process control",
    "26512": "Manufacture of electronic industrial process control equipment",
    "26701": "Manufacture of optical precision instruments",
    "26800": "Manufacture of magnetic and optical media",
    "27900": "Manufacture of other electrical equipment",
    "32990": "Other manufacturing n.e.c.",

    # Chemicals and gases
    "20110": "Manufacture of industrial gases",
    "20130": "Manufacture of other inorganic basic chemicals",
    "20590": "Manufacture of other chemical products n.e.c.",
    "21100": "Manufacture of basic pharmaceutical products",

    # R&D, engineering, IT
    "62012": "Business and domestic software development",
    "62020": "Information technology consultancy activities",
    "62090": "Other information technology and computer service activities",
    "71121": "Engineering design activities for industrial process and production",
    "71122": "Engineering related scientific and technical consulting activities",
    "71129": "Other engineering activities",
    "72110": "Research and experimental development on biotechnology",
    "72190": "Other research and experimental development on natural sciences and engineering",

    # Wholesale and distribution
    "46510": "Wholesale of computers, computer peripheral equipment and software",
    "46520": "Wholesale of electronic and telecommunications equipment and parts",
    "46690": "Wholesale of other machinery and equipment",
    "46120": "Agents involved in the sale of fuels, ores, metals and industrial chemicals",

    # Waste and remediation
    "39000": "Remediation activities and other waste management services",

    # Construction
    "41100": "Development of building projects",
    "43390": "Other building completion and finishing",

    # Property and finance: implausible for a trading brand, hence flagged
    "68100": "Buying and selling of own real estate",
    "68209": "Other letting and operating of own or leased real estate",
    "68201": "Renting and operating of Housing Association real estate",
    "68310": "Real estate agencies",
    "64209": "Activities of other holding companies n.e.c.",
    "64999": "Financial intermediation not elsewhere classified",
    "70100": "Activities of head offices",
    "70229": "Management consultancy activities (other than financial management)",

    # Generic and residual
    "74909": "Other professional, scientific and technical activities n.e.c.",
    "74990": "Non-trading company",
    "82990": "Other business support service activities n.e.c.",
    "96090": "Other service activities n.e.c.",
    "99999": "Dormant company",
    "61200": "Wireless telecommunications activities",
    "61900": "Other telecommunications activities",
}


def describe(code: str) -> str:
    """Return 'code - description', or the bare code if it is not in the subset."""
    code = (code or "").strip()
    description = SIC_DESCRIPTIONS.get(code)
    return f"{code} - {description}" if description else code


def describe_all(codes: list[str]) -> list[str]:
    return [describe(c) for c in codes or []]
