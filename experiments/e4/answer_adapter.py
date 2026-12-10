from contextvars import ContextVar

from . import answer_schema as old
from .validation import inspect_answer

LOCATIONS = ContextVar('e4_locations')
PROVENANCE = ContextVar('e4_provenance')
VALIDATION = ContextVar('e4_validation')


B_FINAL = """先按问题子项定位直接支持的原文。每个 answer_slots 条目包含 question_part、evidence_id、supporting_quote、status。
supporting_quote 必须逐字摘自对应证据，保留对象、工况、条件与限值。对表格结合行列标题，引用原文中的连续片段。
status 使用 supported 或 missing。缺证子项不能用无关材料替代。answer_slots 在 JSON 中先出现，接下来依据这些原文组织 coverage、claims、answer。
如给出 assessor_slots，把它们当作待核实的线索，尤其重新核实补查后的证据。不能把线索中的结论当作答案。
"""


def quote_slots(raw, evidence):
    by_id = {e['evidence_id']: e for e in evidence}
    accepted = []
    for slot in raw.get('answer_slots') or []:
        if not isinstance(slot, dict) or slot.get('status') != 'supported':
            continue
        key, quote = slot.get('evidence_id'), slot.get('supporting_quote')
        if not isinstance(key, str) or not isinstance(quote, str) or key not in by_id or not old.compact(quote):
            continue
        if old.compact(quote) in old.compact(by_id[key]['content']):
            accepted.append({k: slot[k] for k in ('question_part', 'evidence_id', 'supporting_quote', 'status') if k in slot})
    return accepted


class FinalWithSlots(old.FinalAnswer):
    answer_slots: list[dict] = []


class AnswerAdapter:
    FinalAnswer = FinalWithSlots

    def __init__(self, approach):
        self.approach = approach

    def __getattr__(self, name):
        if name in ('GATE', 'FINALIZE') and self.approach in ('B2', 'B3'):
            gate_scope = '\n联合答复时，answer_slots 放入 final 对象内部。\n' if name == 'GATE' else '\n'
            return getattr(old, name) + gate_scope + B_FINAL
        return getattr(old, name)

    def label(self, hits):
        data = old.label(hits)
        PROVENANCE.set({hit.get('evidence_id'): item['evidence_id']
                        for hit, item in zip(hits, data) if hit.get('evidence_id')})
        return data

    def payload(self, question, evidence, **metadata):
        if self.approach == 'B3' and 'conflicts' in metadata:
            translated = [{**slot, 'evidence_id': PROVENANCE.get().get(slot['evidence_id'], '')}
                          for slot in LOCATIONS.get()]
            metadata['assessor_slots'] = quote_slots({'answer_slots': translated}, evidence)
        return old.payload(question, evidence, **metadata)

    def validate(self, parsed, question, evidence):
        raw = parsed.model_dump()
        if self.approach == 'B1':
            del raw['answer_slots']
        info = inspect_answer(raw, question, evidence)
        if self.approach != 'B1':
            info['verified_quotes'] = quote_slots(raw, evidence)
        VALIDATION.set(info)
        ids = list(dict.fromkeys(key for item in info['claims'] for key in item['evidence_ids']))
        critical = [risk for risk in info['risks']
                    if risk in ('unknown_evidence', 'contradicted', 'invalid_schema', 'incomplete', 'no_claims',
                                'numeric_uncertain', 'quote_invalid', 'no_verified_quote')]
        return info['answer'], dict(issues=critical, cited_ids=ids,
                                    coverage=[part.model_dump() for part in parsed.coverage], **info)
