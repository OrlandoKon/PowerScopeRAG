"""Run the frozen E4 path against an existing PowerScopeRAG index."""

import argparse
import hashlib
import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class DeepSeekTransport:
    def __init__(self, api_key):
        self.api_key = api_key

    def completion(self, _stage, options):
        from openai.types.chat import ChatCompletion

        payload = dict(options)
        payload.update(payload.pop('extra_body', {}) or {})
        for key in ('timeout', 'extra_headers', 'extra_query'):
            payload.pop(key, None)
        if payload.get('stream') or payload.get('model') != 'deepseek-flash':
            raise ValueError('E4 requires non-streaming deepseek-flash requests')
        payload['thinking'] = {'type': 'disabled'}
        payload.setdefault('temperature', 0)
        payload.setdefault('max_tokens', 4096)
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        request = Request('https://api.deepseek.com/chat/completions', data=data,
                          headers={'Authorization': f'Bearer {self.api_key}',
                                   'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=180) as response:
                return ChatCompletion.model_validate(json.load(response))
        except HTTPError as exc:
            raise RuntimeError(f'DeepSeek HTTP {exc.code}') from None


def run(args, questions):
    import config
    from . import answer_schema
    from .answer_adapter import LOCATIONS, PROVENANCE, VALIDATION
    from .answers import RESULT, make_answer_runner
    from .retrieval import RetrievalEngine, install_cached_runtime
    from .transport import MEMO, PHASE, Memo

    if not config.DEEPSEEK_API_KEY:
        raise RuntimeError('Set DEEPSEEK_API_KEY before running E4')
    config.DEEPSEEK_MODEL = 'deepseek-flash'
    config.ENABLE_ANSWER_ANCHOR = True
    config.ENABLE_ANSWER_SLOT_GUIDANCE = False
    config.DEFAULT_RETRIEVAL_MODE = 'hybrid+rerank+hierarchical'
    config.STRUCTURED_COLLECTION_NAME = args.collection
    config.ACTIVE_COLLECTION_NAME = args.collection
    if args.chunks:
        config.CHUNKS_FILE = args.chunks
    if args.vectorstore:
        config.VECTORSTORE_DIR = args.vectorstore
    if args.embedding_model:
        config.EMBED_MODEL = args.embedding_model
    if args.reranker_model:
        config.RERANK_MODEL = args.reranker_model

    import torch
    from agentic import tools
    from pipeline import generate, retrieve

    torch.set_num_threads(4)
    with config.CHUNKS_FILE.open(encoding='utf-8') as chunks:
        allowed = {json.loads(line)['source'] for line in chunks if line.strip()}
    install_cached_runtime(retrieve)
    engine = RetrievalEngine(retrieve, tools)
    try:
        answer = make_answer_runner(DeepSeekTransport(config.DEEPSEEK_API_KEY), allowed)
        for qid, question in questions:
            MEMO.set(Memo(False))
            LOCATIONS.set([])
            PROVENANCE.set({})
            VALIDATION.set(None)
            RESULT.set(None)
            started = time.perf_counter()
            with engine.question():
                result = answer(question)
                info = VALIDATION.get() or {}
                seen = RESULT.get() or {}
                risk = info.get('score', 100) + 22 * bool(seen.get('conflicts')) + 14 * (result['rounds'] > 1)
                risk += 15 * (not result['sufficient'])
                if len({hit['source'] for hit in result['sources']}) > 1 and answer_schema.MULTIPLE.search(question):
                    risk += 7
                tie = int(hashlib.sha256(qid.encode()).hexdigest()[:4], 16) % 100
                review = risk > 47 or (risk == 47 and tie < 50)
                if review and result['sources']:
                    PHASE.set('v21_required_or_risk_anchor')
                    result['answer'] = generate.anchor_answer(question, result['sources'], result['answer'])
                result.update(validation_v21=info, risk_score=risk,
                              anchor_used=review and bool(result['sources']), seconds=time.perf_counter()-started)
            yield dict(id=qid, **result)
    finally:
        engine.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('question', nargs='?')
    parser.add_argument('--question-id', help='Original evaluation ID for the deterministic anchor tie-break')
    parser.add_argument('--questions-jsonl', type=Path, help='Ordered JSONL rows with id and question')
    parser.add_argument('--chunks', type=Path, help='Corpus JSONL matching the Chroma index')
    parser.add_argument('--vectorstore', type=Path, help='Existing Chroma index directory')
    parser.add_argument('--collection', default='powerscoperag_structured_v4')
    parser.add_argument('--embedding-model', help='Override the model path for an offline checkout')
    parser.add_argument('--reranker-model', help='Override the model path for an offline checkout')
    args = parser.parse_args()
    if (args.question is None) == (args.questions_jsonl is None):
        parser.error('Supply a single question or --questions-jsonl')
    if args.questions_jsonl:
        if args.question_id:
            parser.error('JSONL question IDs come from each row')
        with args.questions_jsonl.open(encoding='utf-8') as stream:
            requests = [(str(row['id']), row['question']) for line in stream if line.strip()
                        for row in [json.loads(line)]]
    else:
        requests = [(args.question_id or args.question, args.question)]
    for result in run(args, requests):
        indent = None if args.questions_jsonl else 2
        print(json.dumps(result, ensure_ascii=False, indent=indent), flush=True)


if __name__ == '__main__':
    main()
