"""Inspect V2.1 responses and keep uncertainty distinct from contradictions."""

from types import FunctionType

from . import numeric
from . import answer_schema as old


def legacy_quantity(text):
    return set(numeric.quantities(text))


def in_evidence(value, text):
    return numeric.matches(value, set(numeric.quantities(text)) | set(numeric.table_quantities(text)))


numeric_only = FunctionType(old.validate.__code__, dict(
    vars(old), quantities=legacy_quantity, quantity_in_evidence=in_evidence),
    name='validate_numeric_only')


def parse_answer(raw):
    try:
        return old.FinalAnswer.model_validate(raw)
    except ValueError:
        return None


def inspect_answer(raw, question, evidence):
    by_id = {item['evidence_id']: item for item in evidence}
    answer = raw.get('answer', '')
    answer = answer.strip() if isinstance(answer, str) else ''
    parsed = parse_answer(raw)
    if parsed is None:
        return dict(answer=answer or old.NO_EVIDENCE, score=100, risks=['invalid_schema'],
                    claims=[], rejected=[])
    located = {}
    bad_quote = False
    for slot in raw.get('answer_slots') or []:
        if not isinstance(slot, dict):
            bad_quote = True
            continue
        quote = slot.get('supporting_quote')
        key = slot.get('evidence_id')
        if not isinstance(key, str) or not isinstance(quote, str) or key not in by_id:
            if slot.get('status') == 'supported':
                bad_quote = True
            continue
        if not old.compact(quote) or old.compact(quote) not in old.compact(by_id[key]['content']):
            bad_quote = True
            continue
        located.setdefault(key, []).append(quote)
    results, rejected, risks = [], [], set()
    for claim in parsed.claims:
        source_ids = claim.evidence_ids
        valid_ids = [key for key in source_ids if key in by_id]
        excerpts = '\n'.join(by_id[key]['content'] for key in valid_ids)
        quotes = [quote for key in valid_ids for quote in located.get(key, [])]
        raw_status = numeric.evaluate(claim.claim, excerpts, question)
        quote_status = [numeric.evaluate(claim.claim, q, question, direct_quote=True) for q in quotes]
        if len(quotes) == 1 and quote_status == [numeric.Status.CONTRADICTED]:
            raw_status = numeric.Status.CONTRADICTED
        if set(source_ids) - set(valid_ids):
            risks.add('unknown_evidence')
        if raw_status == numeric.Status.CONTRADICTED:
            risks.add('contradicted')
            rejected.append(claim.claim)
        elif numeric.quantities(claim.claim) and raw_status == numeric.Status.UNCERTAIN:
            risks.add('numeric_uncertain')
        results.append(dict(claim=claim.claim, evidence_ids=valid_ids, status=raw_status.value))
    explicit = old.question_parts(question)
    covered = {old.compact(p.question_part) for p in parsed.coverage if p.status == 'answered' and p.evidence_ids}
    if any(p.status != 'answered' for p in parsed.coverage) or any(old.compact(p) not in covered for p in explicit):
        risks.add('incomplete')
    if bad_quote:
        risks.add('quote_invalid')
    if 'answer_slots' in raw and not located and parsed.claims:
        risks.add('no_verified_quote')
    if not parsed.claims:
        risks.add('no_claims')
    if set(old.EVIDENCE_ID.findall(answer)) - set(by_id):
        risks.add('unknown_evidence')
        answer = old.EVIDENCE_ID.sub(lambda m: m[0] if m[0] in by_id else '', answer)
    if rejected:
        kept = [x['claim'] for x in results if x['status'] != numeric.Status.CONTRADICTED.value]
        answer = '\n'.join([*kept, '部分结论与对应证据不一致，相关细节暂未确认。'])
    weights = dict(contradicted=100, unknown_evidence=60, numeric_uncertain=40, incomplete=38,
                   quote_invalid=45, no_verified_quote=30, no_claims=44)
    return dict(answer=answer or old.NO_EVIDENCE, score=sum(weights[key] for key in risks),
                risks=sorted(risks), claims=results, rejected=rejected)
