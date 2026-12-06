"""Evidence-labelled final answer used by both adaptive paths."""

from decimal import Decimal
import json
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field


class Part(BaseModel):
    question_part: str = Field(min_length=1)
    status: Literal['answered', 'partial', 'missing']
    evidence_ids: list[str]


class Claim(BaseModel):
    claim: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)


class FinalAnswer(BaseModel):
    answer: str
    coverage: list[Part] = Field(min_length=1)
    claims: list[Claim]


OUTPUT = """最终答复必须是JSON，字段为 answer（字符串）、coverage（数组）、claims（数组）。
coverage用 { "question_part":"原题中的子项", "status":"answered|partial|missing", "evidence_ids":["E1"] }，按题目顺序覆盖每个子项。missing 的证据编号为空。若输入给出明确子项，逐一原样使用，不能合并。
claims 用 { "claim":"answer中的完整原句，含适用条件和单位，不加证据标记", "evidence_ids":["E1"] }。每个可核验结论均须列出，claims 按 answer 的句子顺序逐句复制。如果一个结论需要共享前提或整组数值，保留在同一条中。不要改写或拆散原句。编号只能来自所给原文。answer本身不用插入编号。
直接作答。依据规范时保留原文的应、宜、可、不得及适用对象、版本、条件和例外。数值限值逐一核对量纲、比较符和上下限；不要把不同电压等级、设备或工况的值套用到本题。以表格作答时保留表头对应的对象和单位，可用分条表达。
不要把论文、案例、建议写成强制规定。没有直接依据的子项明确说明缺了什么。有充分依据的子项照常作答。只输出最终答复和对应结构，不输出推导或自检过程。"""

FINALIZE = '你是低压配电知识库问答助手，只根据给出的原文证据回答。\n' + OUTPUT
GATE = """你是低压配电知识库问答助手。只有单一意图，且证据直接覆盖所有条件、对象、数值，没有冲突或缺项时，decision 才为 answer，并输出 final 对象。给出最多5个直接支持结论的 E 编号，填入 assessment.answer_evidence_ids。
如果证据不足或存在冲突，decision 为 follow_up，final 为 null。assessment 给出 sufficient=false、reason、missing_data、conflicts、answer_evidence_ids、follow_up_tasks。补查任务最多4项，工具 search_knowledge 或 search_document，每项包含 task_id、goal、query、tool、lane（all、professional 或 regulation）；search_document 的 source 严格复制已有来源名。仅缺少现场业务数据时写入 missing_data，不发起无效补查。
只输出一个JSON对象 { "decision":"answer|follow_up", "assessment":{...}, "final":{...}或null }。final遵循下面的要求。\n""" + OUTPUT

PART_MARK = re.compile(r'[①②③④⑤⑥]|[（(][1-9][）)]|\n\s*[1-9][.、]')
MULTIPLE = re.compile(r'[；;]|？\s*\S|\?\s*\S|分别|对比|比较|以及|并(?:说明|给出|计算|指出|分析)|有哪些.+(?:如何|是什么)')
CASES = re.compile(r'案例|工单|历史事件')
NUMERIC = re.compile(r'多少|多久|多长|多大|周期|限值|阈值|容差|误差|上下限|不超过|数值|表[\s\dA-Z一二三四]|计算', re.I)
UNIT = (r'%|‰|Ω|(?:kv|mv|v|ma|ka|a|mva|kva|va|mw|kw|w|khz|hz|mω|kω|'
        r'kvar|var|mm2|mm|cm|km|m|ms|s|min|h|db|mpa|kpa|pa|°c)(?![a-z])|℃|'
        r'天|小时|秒|分钟|年|个月|米|千米|毫米|千伏|伏|安培|千安|摄氏度|赫兹|次|倍')
QUANTITY = re.compile(rf'(?<![A-Za-z0-9.])(?P<number>[+−-]?\d+(?:\.\d+)?)\s*(?P<unit>{UNIT})', re.I)
STANDARD = re.compile(r'(?:GB\s*/?\s*T?|(?:DL|NB|JB)\s*/?\s*T|IEC|Q\s*/?\s*GDW|DB\s*\d+\s*/?\s*T)\s*\d+(?:\.\d+)?(?:\s*[-—–]\s*\d{4})?', re.I)
EVIDENCE_ID = re.compile(r'(?<![a-zA-Z0-9])E\d+(?![a-zA-Z0-9])')
UNIT_ALIAS = {'千米': 'km', '千伏': 'kv', '伏': 'v', '米': 'm', '毫米': 'mm', '赫兹': 'hz',
              '安培': 'a', '千安': 'ka', '摄氏度': '°c', '秒': 's', '分钟': 'min', '小时': 'h'}
NO_EVIDENCE = '当前检索到的资料不足以核实该问题的结论。'


def question_parts(question):
    if len(PART_MARK.findall(question)) >= 2:
        return [part.strip(' ；;') for part in PART_MARK.split(question)[1:] if part.strip(' ；;')]
    parts = [part.strip() for part in re.split(r'[；;]|(?<=[？?])', question) if part.strip()]
    return parts if len(parts) > 1 else []


def label(hits):
    return [dict(evidence_id=f'E{index}', source=hit['source'], section=hit.get('section'),
                 content=hit['content'])
            for index, hit in enumerate(hits, 1)]


def payload(question, evidence, **metadata):
    return json.dumps(dict(question=question, explicit_parts=question_parts(question),
                           evidence=evidence, **metadata), ensure_ascii=False)


def compact(value):
    return re.sub(r'[\s*_\x60]', '', unicodedata.normalize('NFKC', value)).casefold()


def standards(value):
    normalized = unicodedata.normalize('NFKC', value)
    return {re.sub(r'[-—–/]', '', compact(m.group())) for m in STANDARD.finditer(normalized)}


def quantities(value):
    value = unicodedata.normalize('NFKC', value).replace('−', '-')
    pairs = set()
    for item in QUANTITY.finditer(value):
        unit = item['unit'].lower()
        # A dash joining two numbers marks a range, not a minus sign.
        number = item['number']
        if number.startswith('-') and item.start() and value[item.start() - 1].isdigit():
            number = number[1:]
        pairs.add((Decimal(number), UNIT_ALIAS.get(unit, unit)))
    return pairs


def quantity_in_evidence(pair, text):
    if pair in quantities(text):
        return True
    number, unit = pair
    # Markdown tables may store the unit only in the header. Only inspect
    # columns whose header carries that unit.
    unit_re = re.compile(rf'(?<![a-z]){re.escape(unit)}(?![a-z])', re.I)
    equivalent_units = [name for name, target in UNIT_ALIAS.items() if target == unit]
    previous, header = None, None
    for line in unicodedata.normalize('NFKC', text).splitlines():
        if line.count('|') < 2:
            previous, header = None, None
            continue
        cells = [re.sub(r'<br\s*/?>', ' ', cell.strip(), flags=re.I)
                 for cell in line.strip().strip('|').split('|')]
        if previous and all(re.fullmatch(r':?-{3,}:?', cell) for cell in cells):
            header = previous
        previous = cells
        if not header:
            continue
        for title, cell in zip(header, cells):
            if not (unit_re.search(title) or any(name in title for name in equivalent_units)):
                continue
            values = re.findall(r'(?<![\d.])[+−-]?\d+(?:\.\d+)?', cell)
            if number in {Decimal(value.replace('−', '-')) for value in values}:
                return True
    return False


def validate(final, question, evidence):
    by_id = {item['evidence_id']: item for item in evidence}
    ids = set(by_id)
    answer = final.answer.strip()
    explicit = question_parts(question)
    bad_parts = [part.question_part for part in final.coverage if
                 ((part.status == 'missing') != (not part.evidence_ids))]
    missing_parts = [part for part in explicit
                     if not any(compact(part) == compact(item.question_part) for item in final.coverage)]
    unknown_ids = (set(EVIDENCE_ID.findall(answer))
                   | {key for item in [*final.claims, *final.coverage] for key in item.evidence_ids}
                   | {key for claim in final.claims for key in EVIDENCE_ID.findall(claim.claim)}) - ids
    valid_claims, invalid_claims, issues = [], [], []
    question_numbers = quantities(question)
    question_standards = standards(question)
    for claim in final.claims:
        citations = [by_id[key] for key in claim.evidence_ids if key in by_id]
        text = '\n'.join(item['source'] + '\n' + item['content'] for item in citations)
        source_standards = standards(text) | question_standards
        missing_numbers = {pair for pair in quantities(claim.claim) - question_numbers
                           if not quantity_in_evidence(pair, text)}
        missing_standards = standards(claim.claim) - source_standards
        inline_ids = set(EVIDENCE_ID.findall(claim.claim))
        if not citations or (set(claim.evidence_ids) | inline_ids) - ids or missing_numbers or missing_standards:
            invalid_claims.append(claim.claim)
            continue
        valid_claims.append(claim)
    if unknown_ids:
        issues.append('unknown_evidence_ids')
    if bad_parts or missing_parts:
        issues.append('coverage_shape')
    if invalid_claims:
        issues.append('claim_source_or_numeric_mismatch')
    if any(part.status != 'missing' for part in final.coverage) and not valid_claims:
        issues.append('answer_without_verified_claims')
    if quantities(answer) - question_numbers - set().union(*(quantities(c.claim) for c in final.claims)):
        issues.append('unmapped_answer_quantity')
    rephrased = any(compact(claim.claim).strip('。.!！') not in compact(answer) for claim in valid_claims)
    if issues or rephrased or not valid_claims:
        # Render the validated citation-bearing statements if the free-text
        # answer and claims diverge; paraphrasing is not lack of evidence.
        lines = [claim.claim for claim in valid_claims]
        if issues or not lines or any(p.status != 'answered' for p in final.coverage):
            lines.append(NO_EVIDENCE if not lines else '其余所问内容缺少足够直接的证据。')
        answer = '\n'.join(lines)
    cited = list(dict.fromkeys(key for claim in valid_claims for key in claim.evidence_ids))
    return answer, dict(issues=issues, unknown_ids=sorted(unknown_ids), invalid_claims=invalid_claims,
                        rendered_from_claims=rephrased or bool(issues),
                        valid_claims=[claim.model_dump() for claim in valid_claims],
                        cited_ids=cited, coverage=[part.model_dump() for part in final.coverage],
                        missing_explicit_parts=missing_parts)
