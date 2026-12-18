"""Checks the model's explanation. Figures come only from the calculation, so the model may write none.

The figures are stated by `ToolResult.summary`, built from named metrics. The model only adds 1 or 2
sentences around it (definition, services covered, caveats). The checker stops invented numbers and
claims; it is a short list of pattern rules, not a proof that every qualitative statement is supported.

Rules (any match rejects the explanation):
1. Figures: digits, and number words (one..ninety, hundred, thousand, million, billion, dozen, half,
   third, quarter, twice, doubled, tripled, percent). These restate figures without digits.
2. Trends: verbs that say a quantity changed (increased, decreased, grew, declined, rose, fell,
   dropped, jumped, surged, plunged, soared).
3. Rankings: superlatives and share claims (highest, lowest, largest, smallest, biggest, fewest,
   majority, minority, outnumber, dominate, and "most"/"least" except in "at most", "at least",
   "most recent").
4. Causes: causal connectives (because, due to, driven by, caused by, ...). Causes are left to the
   deterministic summary, like figures.
5. Comparisons between the result's own values: a comparative word (more, less, higher, larger,
   better, best, than, exceeds, ...) in a sentence that also names something the result lists: an
   airport in scope or a short text cell of a result table (airport code, airport name, delay cause).

Ordinary words such as "up", "down", "more", "than", "previous", "prior", "growth" or "last year" are
not rejected on their own: they appear in definitions ("previous year's data is used for growth",
"larger airlines than the regional carriers"). Combined with a figure they are caught by rule 1.
"""
from __future__ import annotations

import re

from airport_intel.domain.answer import Table, ToolResult

DIGITS = re.compile(r"[-−+]?\d[\d,.]*\s*%?")
NUMBER_WORDS = re.compile(r"""\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve
    |thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen
    |twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?
    |dozens?|half|halves|thirds?|quarters?|twice|percent|per\s+cent)\b
    |\b(?:doubl|tripl)(?:e|ed|es|ing)\b(?!-)""", re.X | re.I)
TRENDS = re.compile(r"""\b(?:increas(?:e|ed|es|ing)|decreas(?:e|ed|es|ing)|grew|grows?|growing
    |declin(?:e|ed|es|ing)|rises?|rose|risen|rising|fell|drop(?:s|ped|ping)?|jump(?:s|ed|ing)?
    |surg(?:e|ed|es|ing)|plung(?:e|ed|es|ing)|soar(?:s|ed|ing)?)\b""", re.X | re.I)
RANKINGS = re.compile(r"""\b(?:highest|lowest|largest|smallest|biggest|fewest|majority|minority
    |outnumber\w*|dominat\w*)\b
    |(?<!\bat\s)\b(?:most|least)\b(?!\s+recent)""", re.X | re.I)
CAUSES = re.compile(r"""\b(?:because|due\s+to|driven\s+by|caused\s+by|owing\s+to|as\s+a\s+result\s+of
    |thanks\s+to|attributed\s+to|explained\s+by|led\s+to|leads?\s+to|results?\s+from|resulted\s+from
    |stems?\s+from|contribut(?:es|ed|ing)\s+to)\b""", re.X | re.I)
COMPARATIVES = re.compile(r"""\b(?:more|less|fewer|higher|lower|larger|smaller|bigger|greater|better
    |worse|best|worst|than|exceed\w*|ahead|behind|outperform\w*|outpac\w*|trail\w*)\b""", re.X | re.I)
SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\n+")


def _text_cells(table: Table) -> set[str]:
    """Short text cells (codes, names, causes): the things a comparison could rank."""
    keys = {c.key for c in table.columns if c.kind == "text"}
    return {v.strip() for row in table.rows for k, v in row.items()
            if k in keys and isinstance(v, str) and 2 <= len(v.strip()) and len(v.split()) <= 5}


def _entities(result: ToolResult) -> list[re.Pattern]:
    names = set(result.scope.airports) | _text_cells(result.table)
    for section in result.sections:
        names |= _text_cells(section.table)
    # Case-sensitive, whole words: "ANC" or "Weather", not "carriers" for a "Carrier" cell.
    return [re.compile(rf"(?<!\w){re.escape(n)}(?!\w)") for n in sorted(names)]


def unsupported_claims(text: str, result: ToolResult) -> list[str]:
    """Parts of the explanation that state or compare quantities, trends, rankings or causes."""
    bad = [m[0].strip() for m in DIGITS.finditer(text)]
    for pattern in (NUMBER_WORDS, TRENDS, RANKINGS, CAUSES):
        bad += [m[0] for m in pattern.finditer(text)]
    entities = _entities(result)
    for sentence in SENTENCE_END.split(text):
        named = [m[0] for e in entities for m in e.finditer(sentence)]
        if named:
            bad += [f"{m[0]} ({', '.join(dict.fromkeys(named))})" for m in COMPARATIVES.finditer(sentence)]
    return bad
