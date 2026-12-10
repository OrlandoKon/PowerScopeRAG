# E4 Agentic RAG

E4 是 PowerScopeRAG 的全库检索优化版本。这里记录原版 E0 到 E4 的流程变化，以及 1,319 道冻结题上的测试结果。

## 相对原版的改动

| 阶段 | 原版 E0 | E4 |
|---|---|---|
| 证据评估与作答 | 规划、检索和证据评估后，依次生成草稿、复核并校验证据 | 沿用 E3 的结构化作答路径。证据充足时合并证据判断和作答，通过本地校验后直接使用结果。有明确风险时再调用模型核验 |
| 首轮检索 | 运行原版混合检索与精排 | 保留 Dense 与 BM25 并行检索和 FP32 精排，沿用 D7 精确输入缓存。BM25 改用倒排索引，来源查找使用预建索引，Top-K 使用部分排序 |
| 文档扩展与二次精排 | 运行原有的文档扩展与精排 | 每个来源最多保留 10 个 Sparse 扩展候选，减少送入二次精排的候选。主混合检索、Dense 扩展和精确来源查找沿用既有限额 |

## 与原版 E0 对照

E0 是原始 Agentic 工作流，包含草稿、复核和证据校验。两次全量运行使用同一冻结题集。耗时和 Token 取按题号配对的 1,314 道成功题，E0 一侧排除了 API 失败后生成降级答案的记录。五项评分配对覆盖 1,319 道题，E0 归档包含原有的补齐评分。实验采用不同的运行时段，API 等待也受服务负载与前缀缓存影响。

| 指标 | 原版 E0 | E4 | 差值 |
|---|---:|---:|---:|
| 端到端均值，秒/题 | 9.806 | 6.247 | −3.559（−36.3%） |
| 端到端 P95，秒 | 16.197 | 10.869 | −5.328 |
| 本地处理，秒/题 | 4.212 | 2.385 | −1.827 |
| API 等待，秒/题 | 5.510 | 3.768 | −1.743 |
| 首轮检索，秒/题 | 3.977 | 2.186 | −1.791 |
| LLM 调用/题 | 5.091 | 2.995 | −2.096 |
| 输入 Token/题 | 10,360.5 | 6,423.3 | −3,937.2（−38.0%） |
| 输出 Token/题 | 557.8 | 707.5 | +149.7（+26.8%） |

端到端均值配对差的 95% 自助法区间为 [−3.821, −3.328] 秒。首轮检索计入本地处理，阶段耗时采用各自的计时口径。

| RAGAS 指标 | 原版 E0 | E4 | E4 − E0 | 95% 配对区间 |
|---|---:|---:|---:|---:|
| 答案正确性 | 0.83752 | 0.83266 | −0.00487 | [−0.01503, +0.00478] |
| 忠实度 | 0.94106 | 0.93647 | −0.00459 | [−0.01627, +0.00660] |
| 答案相关性 | 0.81644 | 0.82996 | +0.01352 | [+0.00506, +0.02191] |
| 上下文精确率 | 0.93647 | 0.89925 | −0.03722 | [−0.04686, −0.02820] |
| 上下文召回率 | 0.94246 | 0.95683 | +0.01437 | [+0.00645, +0.02252] |

## 历史 200 题来源检索对照

| 指标 | 原版 E0 | E4 |
|---|---:|---:|
| Hit@1 | 100%（200/200） | 100%（200/200） |
| Hit@3 | 100%（200/200） | 100%（200/200） |
| Hit@5 | 100%（200/200） | 100%（200/200） |
| MRR | 1.0000 | 1.0000 |

使用[历史 200 题的标准来源标签](../../tests/test_cases_with_ref.json)，依照[原脚本的匹配规则](../../tests/eval.py)，对 E0 与 E4 归档的最终作答证据列表计算指标。保留证据原顺序，按条目计排名，来源名称须与标签完全相同。Hit@K 表示前 K 个证据条目中至少有一个来源命中的题目比例，MRR 是首个命中排名的倒数的平均值。

E0 的 Q099 使用成功补跑的记录，其余 199 题和 E4 的全部 200 题使用各自的全量运行记录。两版在这批题上的首条证据均命中标注来源。这一结果衡量历史题的来源排序，正文中的上下文精确率与召回率衡量 1,319 题的证据内容质量。

[下载 200 题逐题排名与证据条数](source_retrieval_200.csv)

## 全量 1,319 题来源检索对照

| 指标 | 原版 E0 | E4 | E4 − E0 |
|---|---:|---:|---:|
| Hit@1 | 95.98%（1,266/1,319） | 94.31%（1,244/1,319） | -1.67 个百分点 |
| Hit@3 | 96.82%（1,277/1,319） | 96.66%（1,275/1,319） | -0.15 个百分点 |
| Hit@5 | 97.19%（1,282/1,319） | 97.12%（1,281/1,319） | -0.08 个百分点 |
| MRR | 0.9637 | 0.9552 | -0.0085 |

覆盖冻结题集的历史 200 题与新增 1,119 题，逐题使用各自的 `expected_sources`。两版均有 1,319 道可配对的成功记录。E0 的 Q099、Q11473、Q11495 使用成功补跑的记录。沿用上节的最终作答证据排序口径，逐条计算首个命中，整条列表没有命中时该题的倒数排名记为 0。

E4 首位命中少了 22 题，差距在前 3 位缩小到 2 题，前 5 位缩小到 1 题。

[下载 1,319 题逐题排名、证据条数与运行来源](source_retrieval_1319.csv)

## 结论

- 对比原版 E0，E4 平均每题少用约 2.10 次 LLM 调用，输入 Token 减少 38.0%，端到端均值从 9.806 秒降至 6.247 秒。输出 Token 增加 26.8%。两轮处于不同运行时段，API 等待差异也会影响端到端耗时。
- 答案相关性和上下文召回率上升，上下文精确率下降。答案正确性与忠实度的配对区间跨 0，现有结果尚不足以判定这两项的变化方向。
- 对比 E3，首次全量 E4 的本地处理时间从 3.574 降至 2.337 秒/题，主要改善出现在 BM25 和二次精排。后续 E6 进一步缩短了 Chroma 查询，同场测试的端到端均值接近 E4，且忠实度、上下文召回率未达到预设非劣效门槛，因此保留 E4 作为后续实验基线。

[E3、E6 完整对照与 E4 复测](BENCHMARK.md)

## 运行 E4

Run from the repository root with the normal PowerScopeRAG dependencies, a configured `DEEPSEEK_API_KEY`, and a matching corpus and structured Chroma index.

```sh
python -m experiments.e4 "配电变压器的额定电压要求是什么？" \
  --chunks data/chunks.jsonl --vectorstore data/vectorstore_v2
```

For benchmark reproduction, pass the original question ID with `--question-id` and use the same corpus, models and index. The reference experiment used Chroma 1.5.9, rank-bm25 0.2.2, sentence-transformers 6.3.0, and transformers 5.20.2. Use `--embedding-model` and `--reranker-model` for local model directories. The CLI is an opt-in experimental entry point. Evaluation datasets, indexes, server-specific paths and the evaluation billing harness are maintained separately. Running a question submits normal paid DeepSeek requests.

Use `--questions-jsonl` in place of the positional question to process ordered rows containing `id` and `question`. The process emits a JSONL result for each row and retains its D7 caches across questions.

The frozen upstream base is `d8854ba7dbf081a3715052247cc4c55f087ae597`. The E4 implementation was added in `f679acc46d0ab7b869023e531e93a32438dada9a`.
