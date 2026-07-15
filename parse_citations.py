#!/usr/bin/env python3
"""
Parse a citation CSV (one full APA reference per row), generate APA7 in-text
citation for each row, search a manuscript for each citation, and output two
CSVs: citations_present.csv and citations_missing.csv.

Usage:
    python parse_citations.py <citations.csv> <manuscript.txt>
"""

import csv
import re
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def extract_year(text: str) -> str | None:
    """Return the publication year (e.g. '2003a') or None if not found."""
    m = re.search(r'\((\d{4}[a-z]?)\)', text)
    return m.group(1) if m else None


def is_initial_token(token: str) -> bool:
    """
    Return True if *token* looks like one or more author initials.
    Handles: 'A.', 'J. P.', 'A. B. H.', 'A.-G.', bare 'A' (no period).
    """
    token = token.strip()
    if not token:
        return False
    if '.' not in token:
        # bare single uppercase letter counts as initial
        return bool(re.match(r'^[A-Z]$', token))
    if len(token) > 15:
        return False
    # one capital (+ optional letter) + period, optionally repeated with hyphen/space
    return bool(re.match(r'^[A-Z][A-Za-z]?\.(?:[-\s][A-Z][A-Za-z]?\.)*$', token))


def extract_last_names(text: str, year: str | None) -> list[str]:
    """
    Extract author last names from an APA reference string.

    Handles:
    - Hyphenated names: Bollich-Ziegler
    - Particle names:   van de Pol, De Bruin, de Grip
    - Institutional:    Educational Testing Services
    - Bare-initial:     T, C.-P. (graceful degradation)
    """
    if not year:
        return []

    year_m = re.search(r'\(' + re.escape(year) + r'\)', text)
    if not year_m:
        return []

    author_text = text[:year_m.start()].strip()
    if not author_text:
        return []

    # Normalise: replace ", & " (comma + ampersand) with just ", " to avoid
    # doubling the comma separator, then handle any remaining bare " & ".
    author_text = re.sub(r',\s*&\s*', ', ', author_text)
    author_text = re.sub(r'\s+&\s+', ', ', author_text)  # bare & without preceding comma

    tokens = [t.strip() for t in author_text.split(', ')]

    last_names: list[str] = []
    for tok in tokens:
        if not tok:
            continue
        if is_initial_token(tok):
            continue
        clean = tok.rstrip('.,;').strip()
        if clean:
            last_names.append(clean)

    return last_names


def generate_apa7_intext(last_names: list[str], year: str | None) -> str:
    """Return the APA7 parenthetical in-text citation string."""
    yr = year or 'n.d.'
    if not last_names:
        return f"(Unknown, {yr})"
    n = len(last_names)
    if n == 1:
        return f"({last_names[0]}, {yr})"
    if n == 2:
        return f"({last_names[0]} & {last_names[1]}, {yr})"
    return f"({last_names[0]} et al., {yr})"


# ---------------------------------------------------------------------------
# Manuscript search
# ---------------------------------------------------------------------------

def find_in_manuscript(
    manuscript: str,
    last_names: list[str],
    year: str | None,
) -> tuple[bool, str]:
    """
    Search *manuscript* for the citation.

    Checks APA7 et al. form AND APA6 full-author form so the script works
    regardless of which style the manuscript uses.  Returns (found, context).
    """
    if not last_names or not year:
        return False, ""

    # Strip zero-width / invisible Unicode characters before searching
    text = re.sub(r'[​‌‍﻿]', '', manuscript)

    yr = re.escape(year)
    first = re.escape(last_names[0])
    n = len(last_names)
    patterns: list[str] = []

    if n == 1:
        patterns += [
            rf'\b{first},\s*{yr}\b',           # parenthetical: Author, Year
            rf'\b{first}\s+\({yr}\)',           # narrative:    Author (Year)
        ]
    elif n == 2:
        second = re.escape(last_names[1])
        patterns += [
            rf'\b{first}\s*&\s*{second},\s*{yr}\b',     # (A & B, Year)
            rf'\b{first}\s+and\s+{second},\s*{yr}\b',   # (A and B, Year)
            rf'\b{first}\s*&\s*{second}\s+\({yr}\)',     # narrative A & B (Year)
            rf'\b{first},\s*{yr}\b',                     # fallback: just A, Year
        ]
    else:
        # APA7 et al. forms
        patterns += [
            rf'\b{first}\s+et\s+al\.,?\s*{yr}\b',
            rf'\b{first}\s+et\s+al\.\s+\({yr}\)',
        ]
        # APA6 full-author forms (up to 4 authors spelled out)
        if n >= 3:
            second = re.escape(last_names[1])
            third  = re.escape(last_names[2])
            patterns += [
                rf'\b{first},\s+{second},?\s+&\s+{third},?\s*{yr}\b',
                rf'\b{first},\s+{second},\s+&\s+{third}\s+\({yr}\)',
            ]
        if n >= 4:
            fourth = re.escape(last_names[3])
            patterns += [
                rf'\b{first},\s+{second},\s+{third},?\s+&\s+{fourth},?\s*{yr}\b',
            ]
        # Last-resort: first author + year proximity
        patterns.append(rf'\b{first},?\s*{yr}\b')

    for pat in patterns:
        try:
            m = re.search(pat, text, re.IGNORECASE)
        except re.error:
            continue
        if m:
            lo = max(0, m.start() - 30)
            hi = min(len(text), m.end() + 30)
            snippet = text[lo:hi].replace('\n', ' ').strip()
            return True, snippet

    return False, ""


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: python parse_citations.py <citations.csv> <manuscript.txt>",
              file=sys.stderr)
        sys.exit(1)

    csv_path = Path(sys.argv[1])
    ms_path  = Path(sys.argv[2])

    if not csv_path.exists():
        print(f"Error: {csv_path} not found", file=sys.stderr); sys.exit(1)
    if not ms_path.exists():
        print(f"Error: {ms_path} not found", file=sys.stderr); sys.exit(1)

    manuscript = ms_path.read_text(encoding='utf-8')

    present_rows: list[dict] = []
    missing_rows: list[dict] = []

    with open(csv_path, newline='', encoding='utf-8') as fh:
        reader = csv.reader(fh)
        for row in reader:
            if not row:
                continue
            reference = row[0].strip()
            if not reference:
                continue

            year       = extract_year(reference)
            names      = extract_last_names(reference, year)
            apa7       = generate_apa7_intext(names, year)
            found, ctx = find_in_manuscript(manuscript, names, year)

            base: dict = {
                'reference':      reference,
                'apa7_intext':    apa7,
                'authors_parsed': ' | '.join(names),
                'year':           year or '',
            }

            if found:
                present_rows.append({**base, 'matched_context': ctx})
            else:
                missing_rows.append(base)

    out_dir      = csv_path.parent
    present_path = out_dir / 'citations_present.csv'
    missing_path = out_dir / 'citations_missing.csv'

    present_fields = ['reference', 'apa7_intext', 'authors_parsed', 'year', 'matched_context']
    missing_fields = ['reference', 'apa7_intext', 'authors_parsed', 'year']

    with open(present_path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=present_fields)
        w.writeheader()
        w.writerows(present_rows)

    with open(missing_path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=missing_fields)
        w.writeheader()
        w.writerows(missing_rows)

    total = len(present_rows) + len(missing_rows)
    print(f"Processed {total} references")
    print(f"  Present in manuscript : {len(present_rows)}")
    print(f"  Missing from manuscript: {len(missing_rows)}")
    print(f"  → {present_path}")
    print(f"  → {missing_path}")


if __name__ == '__main__':
    main()
