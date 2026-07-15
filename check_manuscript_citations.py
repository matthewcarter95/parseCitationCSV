#!/usr/bin/env python3
"""
Scan manuscript for APA-style in-text citations and check each against a
bibliography CSV.  Writes two output files:

  manuscript_citation_report.txt       — human-readable report
  manuscript_citations_unmatched.csv   — machine-readable rows

Handles:
  Parenthetical  (Author, Year)
                 (A & B, Year)
                 (A et al., Year)
                 (A, B, & C, Year)          ← APA6 full list
                 (A, Year; B, Year2; …)     ← semicolon-separated block
  Narrative      Author (Year)
                 Author & Author (Year)
                 Author et al. (Year)
  Prefixed       (see Author, Year)  /  (e.g., Author, Year)

Usage:
    python check_manuscript_citations.py <bibliography.csv> <manuscript.txt>
"""

import csv
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path


# ---------------------------------------------------------------------------
# Shared helpers (copied so this script is self-contained)
# ---------------------------------------------------------------------------

def _is_initial_token(token: str) -> bool:
    token = token.strip()
    if not token:
        return False
    if '.' not in token:
        return bool(re.match(r'^[A-Z]$', token))
    if len(token) > 15:
        return False
    return bool(re.match(r'^[A-Z][A-Za-z]?\.(?:[-\s][A-Z][A-Za-z]?\.)*$', token))


def _extract_year(text: str) -> str | None:
    m = re.search(r'\((\d{4}[a-z]?)\)', text)
    return m.group(1) if m else None


def _extract_last_names(text: str, year: str | None) -> list[str]:
    if not year:
        return []
    year_m = re.search(r'\(' + re.escape(year) + r'\)', text)
    if not year_m:
        return []
    author_text = text[:year_m.start()].strip()
    if not author_text:
        return []
    author_text = re.sub(r',\s*&\s*', ', ', author_text)
    author_text = re.sub(r'\s+&\s+', ', ', author_text)
    last_names: list[str] = []
    for tok in (t.strip() for t in author_text.split(', ')):
        if not tok or _is_initial_token(tok):
            continue
        clean = tok.rstrip('.,;').strip()
        if clean:
            last_names.append(clean)
    return last_names


# ---------------------------------------------------------------------------
# Build bibliography lookup
# ---------------------------------------------------------------------------

def build_bibliography_lookup(csv_path: Path) -> dict[tuple[str, str], list[str]]:
    """
    Returns {(normalised_first_author, year): [full_reference, …]}.
    Normalised = lowercase + stripped.
    """
    lookup: dict[tuple[str, str], list[str]] = defaultdict(list)
    with open(csv_path, newline='', encoding='utf-8') as fh:
        for row in csv.reader(fh):
            if not row:
                continue
            ref = row[0].strip()
            if not ref:
                continue
            year = _extract_year(ref)
            names = _extract_last_names(ref, year)
            if names and year:
                key = (names[0].lower().strip(), year)
                lookup[key].append(ref)
    return lookup


# ---------------------------------------------------------------------------
# Manuscript citation extraction
# ---------------------------------------------------------------------------

_CONNECTIVES = re.compile(
    r'^(?:see\s+also|also\s+see|see|cf\.|e\.g\.,?|i\.e\.,?|also|for\s+example,?|'
    r'but\s+see|as\s+in|cited\s+in|reviewed\s+in|as\s+cited\s+in)\s+',
    re.IGNORECASE,
)

_ZW_RE = re.compile(r'[​‌‍﻿]')

# Year: exactly 4 digits optionally followed by one lowercase letter
_YEAR_RE = re.compile(r'\b(\d{4}[a-z]?)\b')


def _first_author_from_author_string(text: str) -> str | None:
    """
    Given the author portion of a citation (everything before the year),
    return just the first author's last name.

    Examples:
        'Dunlosky, Serra, & Baker'  → 'Dunlosky'
        'Flavell'                   → 'Flavell'
        'van de Pol et al.'         → 'van de Pol'
        'see Smith & Jones'         → 'Smith'
        'Educational Testing Svc'   → 'Educational Testing Svc'
    """
    text = text.strip().rstrip(',').strip()
    # Strip connective prefix
    text = _CONNECTIVES.sub('', text).strip()
    if not text:
        return None

    # Match everything up to the first inter-author separator.
    # Separators: ' et al.', ' & A...', ' and A...', ', A...' (comma + capital → new author)
    # Uses non-greedy so we stop at the earliest separator.
    m = re.match(
        r'^(.*?)(?:\s+et\s+al\.|\s*&\s*[A-Z]|\s+and\s+[A-Z]|,\s+[A-Z]|$)',
        text,
        re.DOTALL,
    )
    if m:
        candidate = m.group(1).strip().rstrip(',').strip()
        if candidate:
            return candidate

    return text or None


def _extract_parenth_citations(text: str) -> list[dict]:
    """
    Find all (...) blocks that contain at least one ', Year' pattern and
    parse them into individual (first_author, year) citation records.
    """
    results = []
    # Only match blocks that contain a comma immediately before a 4-digit year
    block_re = re.compile(r'\(([^()]*,\s*\d{4}[a-z]?[^()]*)\)', re.DOTALL)

    for bm in block_re.finditer(text):
        block_raw = bm.group(0)
        block_inner = bm.group(1)

        # Split multi-citation blocks on semicolons
        for part in block_inner.split(';'):
            part = part.strip()
            yr_m = _YEAR_RE.search(part)
            if not yr_m:
                continue
            year = yr_m.group(1)

            author_text = part[:yr_m.start()].strip().rstrip(',').strip()
            if not author_text:
                continue  # bare (Year) with no author

            first_author = _first_author_from_author_string(author_text)
            if not first_author:
                continue

            results.append({
                'first_author': first_author,
                'year': year,
                'raw_part': part.strip(),
                'full_block': block_raw,
                'form': 'parenthetical',
            })

    return results


def _extract_narrative_citations(text: str) -> list[dict]:
    """
    Find narrative-form citations: Author (Year), A & B (Year), A et al. (Year).
    Only matches uppercase-starting author names (standard narrative form).
    """
    results = []

    # Author name: one or more capitalised words (possibly hyphenated/particle)
    # followed optionally by et al. / & B / and B
    # then exactly (Year)
    # NB: keep character classes simple — no fancy quotes, hyphen at end of class.
    _N = r'[A-Za-z][A-Za-z-]*'          # name segment (word, possibly hyphenated)
    _A = rf'{_N}(?:[- ]{_N})*'          # one author last name (may be multi-word)
    narrative_re = re.compile(
        r'(?<!\()'                              # not immediately after '('
        rf'({_A}'                               # first author
        r'(?:'
            r'\s+et\s+al\.'                    # et al.
            rf'|\s*&\s*{_N}'                   # & Second
            rf'|\s+and\s+{_N}'                 # and Second
            rf'|(?:,\s+{_A})*'                 # , C, D  (APA6 full list)
            rf'(?:,\s+&\s+{_A})?'              # , & E
        r')?)'
        r'\s+\((\d{4}[a-z]?)\)',               # (Year)
        re.UNICODE,
    )

    for m in narrative_re.finditer(text):
        full_match = m.group(0)
        author_text = m.group(1)
        year = m.group(2)

        first_author = _first_author_from_author_string(author_text)
        if not first_author:
            continue

        results.append({
            'first_author': first_author,
            'year': year,
            'raw_part': full_match.strip(),
            'full_block': full_match.strip(),
            'form': 'narrative',
        })

    return results


def extract_all_citations(manuscript_text: str) -> list[dict]:
    """Extract every in-text citation from *manuscript_text*."""
    text = _ZW_RE.sub('', manuscript_text)
    citations = _extract_parenth_citations(text)
    citations += _extract_narrative_citations(text)
    return citations


# ---------------------------------------------------------------------------
# Matching logic
# ---------------------------------------------------------------------------

def match_citations_to_bibliography(
    citations: list[dict],
    lookup: dict[tuple[str, str], list[str]],
) -> tuple[list[dict], list[dict]]:
    """
    Partition citations into matched and unmatched.
    Returns (matched, unmatched) — each a list of grouped-citation dicts.

    Grouping: unique (first_author, year) pairs, with all raw occurrences
    collected under each key.
    """
    # Group raw citations by (first_author_lower, year)
    groups: dict[tuple[str, str], dict] = {}

    for cite in citations:
        fa = cite['first_author'].lower().strip()
        yr = cite['year']
        key = (fa, yr)

        if key not in groups:
            groups[key] = {
                'first_author': cite['first_author'],  # original-case first seen
                'year': yr,
                'key': key,
                'occurrences': [],
                'in_bibliography': False,
                'bib_refs': [],
            }

        # Avoid duplicate raw_part entries
        if cite['raw_part'] not in (o['raw_part'] for o in groups[key]['occurrences']):
            groups[key]['occurrences'].append({
                'raw_part': cite['raw_part'],
                'form': cite['form'],
                'full_block': cite['full_block'],
            })

    # Check each group against bibliography
    matched = []
    unmatched = []
    for key, group in groups.items():
        bib = lookup.get(key, [])
        if bib:
            group['in_bibliography'] = True
            group['bib_refs'] = bib
            matched.append(group)
        else:
            unmatched.append(group)

    # Sort unmatched alphabetically for readability
    unmatched.sort(key=lambda g: (g['first_author'].lower(), g['year']))
    matched.sort(key=lambda g: (g['first_author'].lower(), g['year']))

    return matched, unmatched


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def write_report(
    report_path: Path,
    matched: list[dict],
    unmatched: list[dict],
    csv_path: Path,
    ms_path: Path,
) -> None:
    total = len(matched) + len(unmatched)
    today = date.today().isoformat()

    lines = [
        "MANUSCRIPT CITATION AUDIT REPORT",
        "=" * 60,
        f"Date:          {today}",
        f"Manuscript:    {ms_path.name}",
        f"Bibliography:  {csv_path.name}",
        "",
        "SUMMARY",
        "-" * 40,
        f"Unique in-text citations found:   {total}",
        f"Matched to bibliography:          {len(matched)}",
        f"NOT in bibliography:              {len(unmatched)}",
        "",
    ]

    if not unmatched:
        lines += [
            "All citations found in the manuscript are present in the bibliography.",
            "",
        ]
    else:
        lines += [
            "CITATIONS MISSING FROM BIBLIOGRAPHY",
            "-" * 60,
            "The following in-text citations appear in the manuscript but have",
            "no matching entry in the bibliography (matched on first-author last",
            "name + year).",
            "",
        ]
        for i, group in enumerate(unmatched, 1):
            lines.append(f"{i:3d}.  {group['first_author']} ({group['year']})")
            for occ in group['occurrences']:
                form_label = f"[{occ['form']}]"
                lines.append(f"       {form_label:<16s}  {occ['raw_part']}")
            lines.append("")

    lines += [
        "",
        "CITATIONS FOUND IN BIBLIOGRAPHY",
        "-" * 60,
    ]
    for group in matched:
        lines.append(f"  ✓  {group['first_author']} ({group['year']})")
        for ref in group['bib_refs']:
            truncated = ref[:100] + ('…' if len(ref) > 100 else '')
            lines.append(f"       → {truncated}")
    lines.append("")

    report_path.write_text('\n'.join(lines), encoding='utf-8')


def write_unmatched_csv(csv_out_path: Path, unmatched: list[dict]) -> None:
    fieldnames = ['first_author', 'year', 'occurrences', 'raw_forms']
    with open(csv_out_path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for group in unmatched:
            forms = ' | '.join(f"{o['raw_part']} [{o['form']}]"
                               for o in group['occurrences'])
            w.writerow({
                'first_author': group['first_author'],
                'year': group['year'],
                'occurrences': len(group['occurrences']),
                'raw_forms': forms,
            })


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: python check_manuscript_citations.py <bibliography.csv> <manuscript.txt>",
              file=sys.stderr)
        sys.exit(1)

    csv_path = Path(sys.argv[1])
    ms_path  = Path(sys.argv[2])

    if not csv_path.exists():
        print(f"Error: {csv_path} not found", file=sys.stderr); sys.exit(1)
    if not ms_path.exists():
        print(f"Error: {ms_path} not found", file=sys.stderr); sys.exit(1)

    manuscript_text = ms_path.read_text(encoding='utf-8')

    print("Building bibliography lookup…")
    lookup = build_bibliography_lookup(csv_path)
    print(f"  {len(lookup)} unique (first-author, year) keys in bibliography")

    print("Extracting citations from manuscript…")
    citations = extract_all_citations(manuscript_text)
    print(f"  {len(citations)} citation instances extracted")

    matched, unmatched = match_citations_to_bibliography(citations, lookup)

    out_dir = csv_path.parent
    report_path  = out_dir / 'manuscript_citation_report.txt'
    csv_out_path = out_dir / 'manuscript_citations_unmatched.csv'

    write_report(report_path, matched, unmatched, csv_path, ms_path)
    write_unmatched_csv(csv_out_path, unmatched)

    print(f"\nResults: {len(matched)} matched, {len(unmatched)} unmatched")
    print(f"  → {report_path}")
    print(f"  → {csv_out_path}")


if __name__ == '__main__':
    main()
