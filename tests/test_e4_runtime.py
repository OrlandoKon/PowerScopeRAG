import types
import unittest
from unittest.mock import Mock, patch

import numpy as np
from rank_bm25 import BM25Okapi

from experiments.e4.retrieval import PostingOkapi, install_cached_runtime


class E4RetrievalTest(unittest.TestCase):
    def test_postings_match_bm25_with_duplicate_terms_and_ties(self):
        model = BM25Okapi([['common', 'rare'], ['common'], ['other'], ['common']])
        chunks = [{'source': 'fixture', 'chunk_idx': i} for i in range(4)]
        postings = PostingOkapi(model, chunks)
        from collections import defaultdict

        for tokens in (['rare', 'rare', 'common', 'missing'], ['common'], ['missing'], []):
            with self.subTest(tokens=tokens):
                np.testing.assert_array_equal(
                    model.get_scores(tokens), postings.scores(tokens, None, defaultdict(float))
                )

    def test_top10_is_specific_to_sparse_document_expansion(self):
        from pipeline import retrieve

        # Use a separate module namespace to keep the stock retrieval unchanged.
        fixture = types.ModuleType('e4_frozen_fixture')
        vars(fixture).update(vars(retrieve))
        install_cached_runtime(fixture)
        sparse = Mock(return_value=[])
        dense = Mock(return_value=[])
        with patch.dict(vars(fixture), {
            '_query_author_sources': Mock(return_value=['fixture']),
            '_source_sparse_candidates': sparse,
            '_source_dense_candidates': dense,
        }):
            fixture._expand_document_candidates('示例', [])
        self.assertEqual(sparse.call_args.kwargs['per_source'], 10)
        self.assertEqual(dense.call_args.kwargs['per_source'], 20)
        self.assertIsNot(fixture._expand_document_candidates, retrieve._expand_document_candidates)


if __name__ == '__main__':
    unittest.main()
