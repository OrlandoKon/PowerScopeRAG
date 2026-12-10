"""E4 inverted BM25 index and the D7 exact-input caches."""
from collections import defaultdict, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
import heapq
import inspect
import linecache
import threading
from time import perf_counter

import numpy as np

EMBED = 'embedding'
SPARSE = 'bm25'
CROSS = 'cross_encoder'
PARALLEL = 'parallel_dense_sparse'
FEATURES = (EMBED, SPARSE, CROSS, PARALLEL)
CURRENT = ContextVar('e4_retrieval', default=None)


@contextmanager
def measure(stats, stage):
    start = perf_counter()
    try:
        yield
    finally:
        stats[stage] += perf_counter() - start


class PostingOkapi:
    """Reuse the exact corpus statistics and adjusted IDF of rank-bm25."""

    def __init__(self, legacy, chunks):
        self.legacy = legacy
        self.lengths = np.asarray(legacy.doc_len)
        base = defaultdict(lambda: ([], []))
        for idx, terms in enumerate(legacy.doc_freqs):
            for term, tf in terms.items():
                ids, frequencies = base[term]
                ids.append(idx)
                frequencies.append(tf)
        self.postings = {term: (np.asarray(ids), np.asarray(tf)) for term, (ids, tf) in base.items()}
        self.by_type = defaultdict(list)
        self.by_source = defaultdict(list)
        self.chunk_lookup = {}
        for i, row in enumerate(chunks):
            self.by_type[row.get('doc_type')].append(i)
            source = str(row.get('source', ''))
            self.by_source[source].append(i)
            self.chunk_lookup[source, row.get('chunk_idx')] = i
        self.all_ids = np.arange(len(chunks))

    def scores(self, tokens, allowed, stats):
        # The vector remains complete inside its eligible scope, so unmatched
        # zeros still outrank negative matches and participate in stable ties.
        with measure(stats, 'posting_lookup'):
            postings = [
                (self.legacy.idf.get(term) or 0, self.postings[term])
                for term in tokens if term in self.postings
            ]
        with measure(stats, 'source_filter'):
            if allowed is None:
                slots = None
                allowed = self.all_ids
            else:
                allowed = np.asarray(allowed, dtype=np.int64)
                slots = np.full(len(self.all_ids), -1, dtype=np.int64)
                slots[allowed] = np.arange(len(allowed))
        with measure(stats, 'score_calculation'):
            score = np.zeros(len(allowed))
            model = self.legacy
            term_rows = 0
            for idf, (ids, tf) in postings:
                if slots is None:
                    active, out, counts = ids, ids, tf
                else:
                    positions = slots[ids]
                    keep = positions >= 0
                    active, out, counts = ids[keep], positions[keep], tf[keep]
                doc_len = self.lengths[active]
                term_rows += len(active)
                score[out] += idf * (counts * (model.k1 + 1)
                               / (counts + model.k1 * (1 - model.b + model.b * doc_len / model.avgdl)))
        stats['term_chunk_pairs'] += term_rows
        return score


def install_cached_runtime(module):
    """Retain D7 full-vector memoization while accelerating misses and access."""
    original_get = module._get_bm25
    indexes = {}
    chunk_indexes = {}

    class Model:
        def __init__(self, index):
            self.index = index

        def get_scores(self, tokens):
            return self.index.scores(tokens, None, defaultdict(float))

    def get_bm25(*args, **kwargs):
        original, chunks = original_get(*args, **kwargs)
        key = id(original)
        if key not in indexes:
            indexes[key] = Model(PostingOkapi(original, chunks))
            chunk_indexes[id(chunks)] = indexes[key].index
        return indexes[key], chunks

    def index_for(chunks):
        return chunk_indexes[id(chunks)]

    module._get_bm25 = get_bm25
    module._posting_index_for = index_for
    module._posting_heap = heapq

    source = inspect.getsource(module._bm25_search)
    start = source.index('    pairs = [')
    end = source.index('    hits = []', start)
    source = source[:start] + '''    idx = _posting_index_for(chunks)
    allowed = idx.all_ids if doc_type is None else idx.by_type[doc_type]
    pairs = _posting_heap.nsmallest(top_k, ((int(i), float(scores[i])) for i in allowed),
                                    key=lambda pair: (-pair[1], pair[0]))
''' + source[end:]
    execute_module_source(module, source, 'main_search')
    source = inspect.getsource(module._source_sparse_candidates)
    start = source.index('    chunk_lookup = {')
    end = source.index('    candidates = []', start)
    source = source[:start] + '''    idx = _posting_index_for(chunks)
    chunk_lookup = idx.chunk_lookup
    for source in source_set:
        grouped[source] = [(float(scores[i]), i) for i in idx.by_source[source]]

''' + source[end:]
    source = source.replace('sorted(grouped[source], reverse=True)[:per_source]',
                            '_posting_heap.nlargest(per_source, grouped[source])')
    execute_module_source(module, source, 'source_search')
    expansion = inspect.getsource(module._expand_document_candidates)
    original = 'query, sources, per_source=20, chunks_file=chunks_file,'
    if expansion.count(original) != 1:
        raise RuntimeError('The upstream sparse expansion call no longer matches the frozen E4 base')
    execute_module_source(module, expansion.replace(original, original.replace('20', '10')), 'sparse_quota')


def execute_module_source(module, source, part):
    filename = f'<R6 {part}>'
    linecache.cache[filename] = (len(source), None, source.splitlines(keepends=True), filename)
    exec(compile(source, filename, 'exec'), vars(module))


class Bounded(OrderedDict):
    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def __setitem__(self, key, value):
        super().__setitem__(key,value)
        self.move_to_end(key)
        if len(self) > self.limit:
            self.popitem(last=False)


@dataclass
class Context:
    features: tuple
    embeddings: dict = field(default_factory=dict)
    sparse: dict = field(default_factory=dict)
    cross: dict = field(default_factory=dict)
    counts: dict = field(default_factory=lambda: dict(embedding=0, bm25=0, cross_encoder=0,
                                                      predict_calls=0, batches=0, batched_requests=0))
    scores: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


class RetrievalEngine:
    def __init__(self, module, tools):
        self.module, self.tools = module, tools
        self.dense_pool = ThreadPoolExecutor(max_workers=4)
        self.embed_lock = threading.Lock()
        self.cross_lock = threading.Lock()
        self.original_predict = module._get_reranker().predict
        self.caches = [Bounded(size) for size in (2048, 256, 12000)]
        self.install()

    def locked_predict(self, pairs):
        with self.cross_lock:
            return self.original_predict(pairs)

    @contextmanager
    def question(self):
        context = Context(FEATURES, *self.caches)
        token = CURRENT.set(context)
        try:
            yield
        finally:
            CURRENT.reset(token)

    def close(self):
        self.dense_pool.shutdown()

    def install(self):
        module = self.module
        embed = module._get_embedding_function()
        get_bm25 = module._get_bm25
        reranker = module._get_reranker()

        def embedding(values):
            ctx = CURRENT.get()
            if ctx is None:
                return embed(values)
            # Keep the original embedding batch for all cache misses.
            with self.embed_lock:
                pos = [i for i, q in enumerate(values) if EMBED not in ctx.features or q not in ctx.embeddings]
                if EMBED not in ctx.features:
                    ctx.counts[EMBED] += len(values)
                    return embed(values)
                if pos:
                    output = embed([values[i] for i in pos])
                    ctx.counts[EMBED] += len(pos)
                    ctx.embeddings.update({values[i]: vector for i, vector in zip(pos, output)})
                return [ctx.embeddings[q] for q in values]

        class BM25:
            def __init__(self, model, key):
                self.model, self.key = model, key

            def get_scores(self, tokens):
                ctx = CURRENT.get()
                if ctx is None:
                    return self.model.get_scores(tokens)
                key = (self.key, tuple(tokens))
                if SPARSE not in ctx.features:
                    with ctx.lock:
                        ctx.counts[SPARSE] += 1
                    return self.model.get_scores(tokens)
                with ctx.lock:
                    if key not in ctx.sparse:
                        ctx.counts[SPARSE] += 1
                        ctx.sparse[key] = self.model.get_scores(tokens)
                    return ctx.sparse[key]

        def bm25(*args, **kwargs):
            model, docs = get_bm25(*args, **kwargs)
            return BM25(model, id(model)), docs

        def predict(pairs):
            ctx = CURRENT.get()
            if ctx is None:
                return self.locked_predict(pairs)
            pairs = [tuple(pair) for pair in pairs]
            with ctx.lock:
                found = {pair: ctx.cross[pair] for pair in pairs if pair in ctx.cross}
            missing = [pair for pair in pairs if pair not in found]
            if missing:
                with ctx.lock:
                    ctx.counts[CROSS] += len(missing)
                    ctx.counts['predict_calls'] += 1
                inferred = self.locked_predict(missing)
                found.update(zip(missing, inferred))
                if CROSS in ctx.features:
                    with ctx.lock:
                        ctx.cross.update(zip(missing, inferred))
            scores = [found[pair] for pair in pairs]
            with ctx.lock:
                ctx.scores.update({key: float(value) for key, value in zip(pairs, scores)})
            return scores

        def both(query, k, doc_type, collection_name, chunks_file, structured):
            ctx = CURRENT.get()
            kwargs = dict(chunks_file=chunks_file, structured=structured)
            args = (query, k, doc_type)
            if ctx is not None and PARALLEL in ctx.features:
                future = self.dense_pool.submit(copy_context().run, module._dense_search, *args,
                                                collection_name=collection_name)
                sparse = module._bm25_search(*args, **kwargs)
                return future.result(), sparse
            return (module._dense_search(*args, collection_name=collection_name),
                    module._bm25_search(*args, **kwargs))

        source = inspect.getsource(module.retrieve)
        start = source.index('    dense_hits  = _dense_search')
        end = source.index('    fused = _rrf_fuse', start)
        source = (source[:start] + '    dense_hits, sparse_hits = _retrieval_pair(\n'
                  '        query, fetch_k, doc_type, collection_name, chunks_file, use_structured)\n' + source[end:])
        module._get_embedding_function = lambda: embedding
        module._get_bm25 = bm25
        reranker.predict = predict
        module._retrieval_pair = both
        exec(compile(source, inspect.getsourcefile(module.retrieve), 'exec'), vars(module))
        self.tools.retrieve = module.retrieve
