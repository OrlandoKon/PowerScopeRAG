"""Use the same round execution order as the E4 benchmark."""
import inspect

from agentic import orchestrator


def _build_round_runner():
    original = orchestrator.run_agentic_retrieval
    source = inspect.getsource(original)
    before = ('        for task in round_tasks:\n'
              '            hits = executor(task, knowledge_top_k, case_top_k)')
    after = ('        round_hits = [executor(task, knowledge_top_k, case_top_k) for task in round_tasks]\n'
             '        for task, hits in zip(round_tasks, round_hits):')
    if source.count(before) != 1:
        raise RuntimeError('The upstream orchestrator no longer matches the frozen E4 base')
    scope = dict(vars(orchestrator))
    exec(compile(source.replace(before, after), '<E4 serial round>', 'exec'), scope)
    return scope['run_agentic_retrieval']


run_agentic_retrieval = _build_round_runner()
