# E4 Agentic RAG

E4 keeps the E3 structured answering path, D7 exact-input caches, FP32 reranking and parallel Dense/BM25 retrieval. It adds the inverted BM25 scorer, source lookup tables, partial sorting and a per-source Sparse Top10 quota in document expansion. Main hybrid retrieval, Dense expansion, and exact-source search keep their existing limits.

Run from the repository root with the normal PowerScopeRAG dependencies, a configured `DEEPSEEK_API_KEY`, and a matching corpus and structured Chroma index.

```sh
python -m experiments.e4 "配电变压器的额定电压要求是什么？" \
  --chunks data/chunks.jsonl --vectorstore data/vectorstore_v2
```

For benchmark reproduction, pass the original question ID with `--question-id` and use the same corpus, models and index. The reference experiment used Chroma 1.5.9, rank-bm25 0.2.2, sentence-transformers 6.3.0, and transformers 5.20.2. Use `--embedding-model` and `--reranker-model` for local model directories. The CLI is an opt-in experimental entry point. The published branch carries code only. Evaluation datasets, indexes, server-specific paths and the evaluation billing harness are separate. Running a question submits normal paid DeepSeek requests.

Use `--questions-jsonl` in place of the positional question to process ordered rows containing `id` and `question`. The process emits a JSONL result for each row and retains its D7 caches across questions.

The frozen upstream base is `d8854ba7dbf081a3715052247cc4c55f087ae597`. In the 1,319-question paired confirmation, E4 averaged 6.250 seconds per question. E6 main Dense batching averaged 6.259 seconds and missed the preset faithfulness and context recall non-inferiority bounds. E4 retains its original serial task orchestration and non-streaming transport.
