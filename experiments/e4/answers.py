"""E4 Agentic planner, evidence gate and finalizer."""
from contextvars import ContextVar
import json
import time

from pydantic import ValidationError

from .answer_adapter import AnswerAdapter, LOCATIONS, quote_slots
from .transport import MEMO, PHASE, TRACE, standard_ids, tracked

RESULT = ContextVar('e4_retrieval_result')
final = AnswerAdapter('B3')


def assess_with_slots(query, tasks, evidence):
    from agentic import llm, planner

    prompt = planner._FOLLOW_UP_PROMPT
    prompt += ('\n额外输出 answer_slots 数组，每项包含 question_part、evidence_id、'
               'supporting_quote（对应编号的逐字原文）和 status（supported 或 missing）。'
               '优先定位能直接回答问题的引文并保留适用条件，缺证时留空。')
    raw = llm.complete_json(prompt, planner.assessment_payload(query, tasks, evidence))
    LOCATIONS.set(quote_slots(raw, evidence))
    return {key: value for key, value in raw.items() if key != 'answer_slots'}


def timed(stage, start, **fields):
    TRACE.get().append(dict(stage=stage, seconds=time.perf_counter() - start, shared=False, **fields))


def make_answer_runner(budget, allowed):
    import api
    from agentic import llm, planner
    from agentic.evidence_rules import build_coverage
    from .orchestration import run_agentic_retrieval
    from agentic.schemas import Evidence, EvidenceAssessment, RetrievalPlan, RetrievalTask
    from agentic.tools import execute_retrieval_task
    from pipeline import generate
    assert api.ENABLE_ANSWER_ANCHOR and not api.ENABLE_ANSWER_SLOT_GUIDANCE
    tracked(llm._get_client(), budget)
    tracked(generate._get_client(), budget)

    def executor(task, knowledge_top_k, case_top_k):
        if task.tool == 'search_cases' or task.lane == 'cases':
            return []
        start = time.perf_counter()
        memo = MEMO.get()
        key = task.model_dump_json(exclude={'goal', 'task_id'}), knowledge_top_k, case_top_k
        shared = memo.enabled and key in memo.tools
        if shared:
            hits, seconds = memo.tools[key]
        else:
            hits = execute_retrieval_task(task, knowledge_top_k, case_top_k)
            assert all(hit['source'] in allowed or hit.get('evidence_type') == 'calculation' for hit in hits)
            seconds = time.perf_counter() - start
            if memo.enabled:
                memo.tools[key] = hits, seconds
        TRACE.get().append(dict(stage='retrieve', seconds=seconds, shared=shared, tool=task.tool, lane=task.lane))
        return [dict(hit) for hit in hits]

    def assemble(question, result):
        hits = api.assemble_planned_answer_context(question, result, 5)
        return api.refine_answer_context(question, hits, allow_search=False)

    def include_follow_up(hits, retrieval):
        follow_up_ids = {key for step in retrieval.trace if step.round > 1 for key in step.evidence_ids}
        result = list(hits)
        for e in retrieval.evidence:
            if e.evidence_id not in follow_up_ids:
                continue
            if any(hit['source'] == e.source and e.content in hit['content'] for hit in result):
                continue
            result.append(e.model_dump())
        return result

    def structured(system, user):
        stage = PHASE.get()
        kwargs = dict(model='deepseek-flash', temperature=0, max_tokens=4608,
                      extra_body={'thinking': {'type': 'disabled'}}, response_format={'type': 'json_object'},
                      messages=[{'role': 'system', 'content': system}, {'role': 'user', 'content': user}])
        memo = MEMO.get()
        key = json.dumps(kwargs, ensure_ascii=False, sort_keys=True)
        shared = memo.enabled and key in memo.responses
        if shared:
            response, event = memo.responses[key]
        else:
            began = time.perf_counter()
            response = budget.completion('adaptive_' + stage, kwargs)
            event = dict(seconds=time.perf_counter() - began, usage=response.usage.model_dump())
            if memo.enabled:
                memo.responses[key] = response, event
        TRACE.get().append(dict(event, stage=stage, shared=shared))
        if response.choices[0].finish_reason != 'stop':
            raise ValueError('Incomplete structured output')
        return llm._parse_json_object(response.choices[0].message.content or '')

    def matrix(query, tasks, evidence):
        return build_coverage(query, [RetrievalTask.model_validate(t) for t in tasks],
                              [Evidence.model_validate(e) for e in evidence])

    def preliminary(query, tasks, evidence):
        if (len(tasks) != 1 or tasks[0]['tool'] not in ('search_knowledge', 'search_document')
                or final.MULTIPLE.search(query) or final.CASES.search(query)
                or final.NUMERIC.search(query) or final.question_parts(query)
                or any(not requirement.satisfied for requirement in matrix(query, tasks, evidence))):
            return []
        standards = set(standard_ids(query))
        if standards and not standards.intersection(key for e in evidence for key in standard_ids(e['source'])):
            return []
        trace = [dict(task=tasks[0], evidence_ids=[e['evidence_id'] for e in evidence])]
        return assemble(query, dict(evidence=evidence, trace=trace, answer_evidence_ids=[]))

    def candidate_assessment(raw, evidence):
        raw = planner._normalize_tasks(raw)
        known = {e['evidence_id'] for e in evidence}
        valid_tasks = []
        for task in raw.get('follow_up_tasks') or []:
            try:
                valid_tasks.append(RetrievalTask.model_validate(task))
            except ValidationError:
                continue
        raw['follow_up_tasks'] = valid_tasks[:4]
        raw['answer_evidence_ids'] = [e for e in (raw.get('answer_evidence_ids') or [])
                                      if isinstance(e, str) and e in known][:5]
        return EvidenceAssessment.model_validate(raw)

    def invalid_response(exc):
        return isinstance(exc, (TypeError, ValueError, AttributeError)) or str(exc) in {
            'Agent model returned invalid JSON', 'Agent model must return a JSON object'}

    def run(question):
        arm = 'v2'
        start = time.perf_counter()
        TRACE.set([])
        PHASE.set('plan')
        plan_fallback = False
        try:
            plan = planner.plan_retrieval(question)
        except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
            if arm != 'v2' or not invalid_response(exc):
                raise
            plan = RetrievalPlan(tasks=[RetrievalTask(task_id='T1', goal='检索直接证据',
                                                     query=question[:500], tool='search_knowledge')])
            plan_fallback = True
        assessment_count = 0
        initial_assessment = None
        gate_final, gate_hits = None, []
        gate_status = 'ineligible'
        second_matrix = []

        def assess(query, tasks, evidence):
            nonlocal assessment_count, initial_assessment, gate_final, gate_hits, gate_status, second_matrix
            assessment_count += 1
            if arm != 'v2':
                PHASE.set('assess')
                return planner.assess_evidence(query, tasks, evidence)
            began = time.perf_counter()
            if assessment_count > 1:
                second_matrix = [item.model_dump() for item in matrix(query, tasks, evidence)]
                known = list(dict.fromkeys([*initial_assessment.answer_evidence_ids,
                             *(key for item in second_matrix if item['satisfied'] for key in item['evidence_ids'])]))
                updated = initial_assessment.model_copy(update={
                    'sufficient': bool(known) and bool(second_matrix) and all(x['satisfied'] for x in second_matrix)
                                  and not initial_assessment.conflicts and not initial_assessment.missing_data,
                    'reason': '补查后按证据矩阵复核：' + '、'.join(known),
                    'answer_evidence_ids': known[:5], 'follow_up_tasks': []})
                timed('coverage_check', began)
                return updated
            gate_hits = preliminary(query, tasks, evidence)
            if plan_fallback:
                gate_hits = []
            timed('gate_precheck', began)
            try:
                if gate_hits:
                    PHASE.set('gate_finalizer')
                    raw = structured(final.GATE, final.payload(query, final.label(gate_hits)))
                    assessment = raw.get('assessment') or {}
                    gate_status = 'follow_up'
                    if raw.get('decision') == 'answer':
                        gate_final = final.FinalAnswer.model_validate(raw.get('final'))
                        gate_status = 'candidate'
                    # Map answer-context labels back to retrieval labels for the original orchestrator.
                    ids = []
                    retrieval_ids = {e['evidence_id'] for e in evidence}
                    for index, hit in enumerate(gate_hits, 1):
                        if f'E{index}' not in (assessment.get('answer_evidence_ids') or []):
                            continue
                        original_id = hit.get('evidence_id')
                        if original_id in retrieval_ids:
                            ids.append(original_id)
                        else:
                            ids.extend(e['evidence_id'] for e in evidence if e['source'] == hit['source']
                                       and e.get('chunk_idx') is not None and e['chunk_idx'] == hit.get('chunk_idx'))
                    assessment['answer_evidence_ids'] = list(dict.fromkeys(ids))[:5]
                    assessment['sufficient'] = (gate_final is not None and bool(ids)
                                                and assessment.get('sufficient', True) is True)
                    assessment['reason'] = '证据检查：' + '、'.join(ids)
                else:
                    PHASE.set('assess')
                    assessment = assess_with_slots(query, tasks, evidence)
                initial_assessment = candidate_assessment(assessment, evidence)
            except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
                if not invalid_response(exc):
                    raise
                gate_final = None
                gate_status = 'invalid_gate' if gate_hits else 'invalid_assessment'
                initial_assessment = EvidenceAssessment(sufficient=False, reason='模型结构校验未通过')
            return initial_assessment

        retrieval = run_agentic_retrieval(question, knowledge_top_k=5, case_top_k=3,
                                          max_follow_up_rounds=1, include_trace=True,
                                          planner=lambda _: plan, assessor=assess, executor=executor)
        began = time.perf_counter()
        result = retrieval.model_dump()
        RESULT.set(result)
        hits = assemble(question, result)
        if arm == 'v2' and retrieval.rounds_completed > 1:
            hits = include_follow_up(hits, retrieval)
        assert all(h['source'] in allowed or h['source'] == '确定性数值计算' for h in hits)
        timed('assemble', began)
        validation = None
        used_gate = False
        evidence = []
        if arm == 'original':
            PHASE.set('draft')
            answer = generate.rag_answer(question, hits, answer_slots=[])
            if hits:
                PHASE.set('review')
                answer = generate.review_answer(question, hits, answer, answer_slots=[])
                PHASE.set('anchor')
                answer = generate.anchor_answer(question, hits, answer)
        else:
            if (gate_final is not None and retrieval.sufficient and retrieval.rounds_completed == 1
                    and not (retrieval.missing_data or retrieval.conflicts or retrieval.validation_issues)):
                began = time.perf_counter()
                answer, validation = final.validate(gate_final, question, final.label(gate_hits))
                used_gate = (not validation['issues'] and bool(validation['cited_ids'])
                             and all(part.status == 'answered' for part in gate_final.coverage))
                timed('validate_gate', began)
                if used_gate:
                    hits = gate_hits
            evidence = final.label(hits)
            if not used_gate:
                if gate_status == 'candidate':
                    gate_status = 'gate_failed_validation_or_retrieval'
                PHASE.set('finalizer')
                try:
                    metadata = dict(conflicts=retrieval.conflicts, missing_data=retrieval.missing_data)
                    if second_matrix:
                        metadata['first_assessment'] = dict(
                            sufficient=initial_assessment.sufficient,
                            reason=final.EVIDENCE_ID.sub('原检索片段', initial_assessment.reason),
                            conflicts=initial_assessment.conflicts, missing_data=initial_assessment.missing_data)
                        metadata['coverage_after_follow_up'] = [
                            {k: v for k, v in item.items() if k != 'evidence_ids'} for item in second_matrix]
                    raw = structured(final.FINALIZE, final.payload(question, evidence, **metadata))
                    parsed = final.FinalAnswer.model_validate(raw)
                    began = time.perf_counter()
                    answer, validation = final.validate(parsed, question, evidence)
                    timed('validate_final', began)
                except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
                    if not invalid_response(exc):
                        raise
                    answer = final.NO_EVIDENCE
                    validation = dict(issues=['invalid_final_json'], cited_ids=[], valid_claims=[], coverage=[])
        events = TRACE.get()
        assert arm != 'v2' or sum('usage' in e for e in events) <= 3
        return dict(answer=answer, sources=hits, events=events, seconds=time.perf_counter() - start,
                    rounds=retrieval.rounds_completed, sufficient=retrieval.sufficient, plan_fallback=plan_fallback,
                    assessment_count=assessment_count, retrieval_task_count=len(retrieval.trace),
                    gate='used' if used_gate else gate_status, validation=validation,
                    evidence_ref=[{k: v for k, v in e.items() if k != 'content'} for e in evidence],
                    initial_assessment=initial_assessment.model_dump() if initial_assessment else None,
                    after_follow_up_coverage=second_matrix)

    return run
