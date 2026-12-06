"""Canonical quantities for evidence validation. Ambiguity stays explicit."""

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
import re
import unicodedata


class Status(str, Enum):
    SUPPORTED = 'SUPPORTED'
    CONTRADICTED = 'CONTRADICTED'
    UNCERTAIN = 'UNCERTAIN'


UNITS = {}
for base, variants in {
    'V': {'v': 1, 'kv': 1000, 'mv': '.001', '伏': 1, '千伏': 1000},
    'A': {'a': 1, 'ka': 1000, 'ma': '.001', '安培': 1, '千安': 1000},
    'ratio': {'%': '.01', '‰': '.001'}, 'C': {'°c': 1, '℃': 1, '摄氏度': 1},
    'Hz': {'hz': 1, 'khz': 1000, '赫兹': 1}, 'Ω': {'ω': 1, 'mω': '.001', 'kω': 1000},
    'm': {'m': 1, 'mm': '.001', 'cm': '.01', 'km': 1000, '米': 1, '毫米': '.001', '千米': 1000},
    's': {'s': 1, 'ms': '.001', 'min': 60, 'h': 3600, '秒': 1, '分钟': 60, '小时': 3600, '天': 86400},
    'W': {'w': 1, 'kw': 1000, 'mw': 1000000}, 'VA': {'va': 1, 'kva': 1000, 'mva': 1000000},
    'var': {'var': 1, 'kvar': 1000}, 'Pa': {'pa': 1, 'kpa': 1000, 'mpa': 1000000},
    'mm2': {'mm2': 1, 'mm^2': 1}, 'dB': {'db': 1}, '年': {'年': 1}, '次': {'次': 1}, '倍': {'倍': 1},
}.items():
    UNITS.update({u: (base, Decimal(multiplier)) for u, multiplier in variants.items()})

UNIT = '|'.join(map(re.escape, sorted(UNITS, key=len, reverse=True))) + r'(?![a-zA-Z0-9])'
NUMBER = r'[+\-]?\d+(?:\.\d+)?(?:\s*(?:[eE]\s*[+-]?\d+|[×x]\s*10\s*\^\s*[+-]?\d+))?'
REL = r'不大于|不高于|不超过|不小于|不低于|小于|低于|至少|至多|大于|高于|超过|<=|>=|≤|≥|<|>'
PREFIX = r'(?<![a-zA-Z0-9.])'
RANGE = re.compile(rf'{PREFIX}(?P<a>{NUMBER})\s*(?P<ua>{UNIT})?\s*(?:~|至|到|-)\s*(?P<b>{NUMBER})\s*(?P<ub>{UNIT})?', re.I)
SCALAR = re.compile(rf'(?:(?P<relation>{REL})\s*)?{PREFIX}(?P<pm>±)?\s*(?P<value>{NUMBER})\s*(?P<unit>{UNIT})?', re.I)
SUPERSCRIPT = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺', '0123456789-+')
COMPARISON = {'不大于': 'le', '不高于': 'le', '不超过': 'le', '至多': 'le', '<=': 'le', '≤': 'le',
              '不小于': 'ge', '不低于': 'ge', '至少': 'ge', '>=': 'ge', '≥': 'ge',
              '小于': 'lt', '低于': 'lt', '<': 'lt', '大于': 'gt', '高于': 'gt', '超过': 'gt', '>': 'gt'}


@dataclass(frozen=True)
class Quantity:
    kind: str
    dimension: str
    values: tuple[Decimal, ...]


def normalize(text):
    text = re.sub(r'(?<=10)([⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+)', lambda m: '^' + m[1].translate(SUPERSCRIPT), text)
    text = unicodedata.normalize('NFKC', text).translate(str.maketrans('−‐‑–—〜~', '-----~~'))
    text = re.sub(r'[\u200b\ufeff]', '', text)
    return re.sub(r'(?<=\d)\s*\.\s*(?=\d)', '.', text)


def number(text):
    compact = re.sub(r'\s+', '', text).lower()
    parts = re.split(r'[×x]10\^', compact, maxsplit=1)
    value = Decimal(parts[0])
    return value.scaleb(int(parts[1])) if len(parts) == 2 else value


def quantities(text, header_unit=None):
    text = normalize(text)
    results, spans = [], []
    for match in RANGE.finditer(text):
        ua, ub = match['ua'], match['ub']
        unit1, unit2 = ua or ub or header_unit, ub or ua or header_unit
        if not unit1 and not re.search(r'[×x]10|[eE][+-]?\d+', match.group()):
            continue
        dim1, mult1 = UNITS[(unit1 or '%').lower()] if unit1 else ('scalar', Decimal(1))
        dim2, mult2 = UNITS[(unit2 or '%').lower()] if unit2 else ('scalar', Decimal(1))
        if dim1 != dim2:
            continue
        results.append(Quantity('range', dim1, (number(match['a']) * mult1, number(match['b']) * mult2)))
        spans.append(match.span())
    for match in SCALAR.finditer(text):
        if any(match.start() < stop and start < match.end() for start, stop in spans):
            continue
        unit = match['unit'] or header_unit
        val = match['value']
        if not unit and not re.search(r'[×x]|[eE]', val):
            continue
        dim, mult = UNITS[unit.lower()] if unit else ('scalar', Decimal(1))
        kind = 'symmetric' if match['pm'] else COMPARISON.get(match['relation'], 'value')
        results.append(Quantity(kind, dim, (number(val) * mult,)))
    return results


def table_quantities(text):
    header = None
    previous = None
    for line in text.splitlines():
        if line.count('|') < 2:
            header = previous = None
            continue
        cells = line.strip().strip('|').split('|')
        if previous is not None and all(re.fullmatch(r'\s*:?-{3,}:?\s*', cell) for cell in cells):
            header = previous
        elif header:
            for title, cell in zip(header, cells):
                cleaned = re.sub(r'<br\s*/?>', ' ', normalize(title), flags=re.I)
                unit = re.search(rf'(?<![A-Za-z0-9])(?:{UNIT})', cleaned, re.I)
                if unit:
                    yield from quantities(re.sub(r'<br\s*/?>', ' 、 ', cell, flags=re.I), unit.group())
        previous = cells


def matches(quantity, candidates):
    if quantity in candidates:
        return True
    if quantity.kind == 'value':
        return any(c.kind == 'range' and c.dimension == quantity.dimension and quantity.values[0] in c.values
                   for c in candidates)
    if quantity.kind == 'symmetric':
        val = abs(quantity.values[0])
        return Quantity('range', quantity.dimension, (-val, val)) in candidates
    return False


def evaluate(claim, excerpt, question='', direct_quote=False):
    supplied = set(quantities(question))
    expected = [q for q in quantities(claim) if q not in supplied]
    observed = set(quantities(excerpt)) | set(table_quantities(excerpt))
    if not expected:
        return Status.UNCERTAIN if not direct_quote else Status.SUPPORTED
    missing = [q for q in expected if not matches(q, observed)]
    if not missing:
        return Status.SUPPORTED
    # Only an explicitly aligned quote with a single competing bound
    # proves a contradiction. Full chunks may contain several contexts.
    if direct_quote and len(expected) == 1 and len(observed) == 1:
        item, other = missing[0], next(iter(observed))
        if item.kind == other.kind and item.dimension == other.dimension and item.kind in {'lt','le','gt','ge','range','symmetric'}:
            return Status.CONTRADICTED
    return Status.UNCERTAIN
