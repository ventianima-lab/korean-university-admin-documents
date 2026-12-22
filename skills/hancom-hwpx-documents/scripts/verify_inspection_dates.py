#!/usr/bin/env python3
"""Check four linked dates per goods inspection table, in section/table order."""
import argparse
from datetime import date
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from verify_hwpx_dates import HP, paragraph_text

LABELS = {
    '납품년월일': 0, '납품연월일': 0, '납품일자': 0, '납품일': 0,
    '납품기한': 1,
    '검수년월일': 2, '검수연월일': 2, '검수일자': 2, '검수일': 2,
}
ROLES = ('납품 연월일', '납품 기한', '검수 연월일', '하단 검수 확인일')


def normalized(text):
    text = re.sub(r'\s+', '', text)
    match = (re.fullmatch(r'(\d{4})년(\d{1,2})월(\d{1,2})일\.?', text)
             or re.fullmatch(r'(\d{4})[./-](\d{1,2})[./-](\d{1,2})\.?', text))
    if match:
        try:
            return date(*map(int, match.groups()))
        except ValueError:
            pass
    return None


def fields(table):
    values = [[] for _ in ROLES]
    for row in table.findall(HP+'tr'):
        cells = []
        for cell in row.findall(HP+'tc'):
            paragraphs = cell.findall(HP+'subList/'+HP+'p')
            lines = [re.sub(r'\s+', '', paragraph_text(p)) for p in paragraphs]
            cells.append(''.join(lines))
            # Only the confirmation statement owns this date. Ignore nested signer tables.
            for i, line in enumerate(lines):
                if re.fullmatch(r'상기와같이검수하였음[.]?', line):
                    # A borderless, single-row date table may precede a separate signer grid.
                    parts = list(lines[i+1:])
                    for following in paragraphs[i+1:]:
                        for nested in following.findall(HP+'run/'+HP+'tbl'):
                            rows = nested.findall(HP+'tr')
                            if len(rows) != 1:
                                continue
                            fields_in_row = rows[0].findall(HP+'tc')
                            if len(fields_in_row) != 3:
                                continue
                            tokens = [''.join(paragraph_text(p) for p in field.findall(
                                HP+'subList/'+HP+'p')).strip() for field in fields_in_row]
                            if all(re.fullmatch(r'[0-9년월일. /-]*', t) for t in tokens):
                                parts.extend(tokens)
                    values[3].append(''.join(parts))
        for i, label in enumerate(cells):
            role = LABELS.get(label.rstrip(':：'))
            if role is not None:
                values[role].append(cells[i+1] if i+1 < len(cells) else '')
    return values


def check_filled_records(path):
    # Structural checks also run on blank masters. Only check populated records.
    with ZipFile(path) as package:
        for part in package.namelist():
            if not re.fullmatch(r'Contents/section\d+\.xml', part):
                continue
            for index, table in enumerate(ET.fromstring(package.read(part)).iter(HP+'tbl')):
                values = fields(table)
                if not values[3] or sum(map(bool, values[:3])) < 2:
                    continue
                if not any(len(re.findall(r'\d+', v)) >= 2 for group in values for v in group):
                    continue
                dates = [normalized(group[0]) if len(group) == 1 else None for group in values]
                if None in dates or len(set(dates)) != 1:
                    raise ValueError(f'{part} table={index}: four inspection dates must be complete and equal')


def verify(path, expected):
    if not expected:
        raise ValueError('Provide the independently confirmed date for each record')
    targets = [date.fromisoformat(d) for d in expected]
    records = []
    with ZipFile(path) as package:
        parts = sorted((n for n in package.namelist() if re.fullmatch(
            r'Contents/section\d+\.xml', n)), key=lambda n: int(re.search(r'\d+', n)[0]))
        for part in parts:
            for index, table in enumerate(ET.fromstring(package.read(part)).iter(HP+'tbl')):
                values = fields(table)
                if any(values):
                    records.append((part, index, values))
    if len(records) != len(targets):
        raise ValueError(f'Expected {len(targets)} inspection records, found {len(records)}')
    issues = []
    for (part, index, values), target in zip(records, targets):
        for role, entries in zip(ROLES, values):
            if len(entries) != 1 or normalized(entries[0]) != target:
                issues.append(f'{part} table={index} {role}')
    if issues:
        raise ValueError('Missing, ambiguous, invalid or mismatched dates: ' + ', '.join(issues))
    return {'status': 'PASS', 'records': len(records), 'fields_checked': 4*len(records)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('dates', nargs='+', help='One YYYY-MM-DD per record, in document order')
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.file, args.dates)))
    except (OSError, ValueError, BadZipFile, ET.ParseError) as exc:
        print(json.dumps({'status': 'VERIFICATION_FAILED', 'reason': str(exc)}, ensure_ascii=False))
        raise SystemExit(1)
