# 开发与部署

本页面向复现与维护。项目定位、Agent 架构与评测结果见 [项目首页](../README.md)。完整运行需要自行准备语料、向量索引、本地模型和模型 API 凭据；这些资源不随 Git 仓库完整分发。

### 环境要求

```bash
conda activate PowerScopeRAG
```

### 添加新文档

将原始文件（`.pdf` / `.docx` / `.txt` / `.md`）放入对应的 inbox 目录：

```
doc/inbox/regulations/   ← 行业标准、技术导则
doc/inbox/paper/         ← 学术论文
```

然后运行转换脚本，自动输出为 Markdown：

```bash
# 增量转换（跳过已转换的文件）
python pipeline/convert.py

# 强制重新转换全部
python pipeline/convert.py --force

# 转换单个文件
python pipeline/convert.py --file doc/inbox/regulations/GB50054.pdf
```

支持格式：`.pdf`（pymupdf4llm）、`.docx`（python-docx）、`.txt`（自动识别编号标题）、`.md`（直接复制）。

### 图片标准增量入库

`pdf.7z` 中的图片标准先按标准编号和年份与现有文档去重，同一编号有多份图片时保留页数最多的一份。首次创建清单：

```bash
python pipeline/filter_regulation_image_archive.py --dry-run
python pipeline/filter_regulation_image_archive.py
```

筛选后的原图保存在 `doc/inbox/regulations_images_unique/`，清单保存在 `data/regulation_image_dedup_report.json`。同一批次续跑时复用原清单，不要重新执行去重覆盖它。

```bash
# 可选：先对固定的五份标准做 OCR 抽检
python tests/ocr_image_quality_sample.py

# 校验全部原图是否齐全，不写入索引
python pipeline/ingest_image_regulations.py --dry-run

# 使用本地 GPU 向量化；中断后重复此命令即可续跑
POWERSCOPE_DEVICE=cuda HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
python pipeline/ingest_image_regulations.py --workers 6 --batch-docs 5
```

RapidOCR 逐页保存识别结果，清洗、切片后以独立子进程更新普通和结构化向量集合，两者成功后才提交 `data/chunks.jsonl`。索引子进程失败会重试，恢复时跳过已存在的切片；原图与未提交批次均保留。该流程不调用付费模型 API。

若已有集合在 `count()` 或 `get()` 时持续触发原生崩溃，需先备份并恢复该集合的底层索引，不能依靠重复启动导入任务修复。

进度记录位于 `data/regulation_image_import_report.json`。未排除来源时，`completed` 且 `already_indexed` 等于 `selected_standards` 表示整批完成；存在经过核查的无效来源时，应同时核对有效资料目标数与排除清单。`completed_with_skips` 表示仍有未处理成功的文档，不应报告为全部入库。

OCR 文本保留原图目录信息，但当前不重建表格行列；关键数值、单位和复杂表格仍需结合原图核对。原始资料、OCR 缓存、索引和报告均不上传 Git。

### 构建历史案例库

`doc/cases/raw/` 保存案例与停电事件的原始资料，不进入通用知识文档转换流程。其中 `配网故障分析.docx` 按三级原因编号拆成独立案例，`停电分析0609.xlsx` 保留为原始停电分析数据。每条结构化案例包含触发条件、观测现象、停电范围、最终原因、处置过程和核验状态。

```bash
# 1. 解析 DOCX；未核验案例不会进入评测集
python pipeline/case_ingest.py --export-eval

# 2. 构建独立案例向量集合 powerscoperag_cases
python pipeline/embed.py --cases --reset

# 3. 同时查看主知识库证据和相似案例
python pipeline/retrieve.py "高温期间配变过载保护跳闸" 5 "" with-cases
```

专家确认案例后，在 `data/cases.jsonl` 中将对应记录的 `verification_status` 设为 `已确认`，并将 `evaluation_eligible` 设为 `true`，再单独导出评测数据：

```bash
python pipeline/case_ingest.py --eval-only
```

评测输入 `diagnostic_input` 只包含事件条件、观测量和停电范围，不包含最终原因与处置结果。导出的每个样本还带有 `exclude_case_ids`，评测检索时必须排除当前案例，防止通过检索原案例直接得到答案。

### 重新构建知识库

```bash
# 0. 格式转换（有新文档时执行）
python pipeline/convert.py

# 1. 清洗文档
python pipeline/clean.py

# 2. 语义分块
python pipeline/chunk.py

# 3. 向量化并写入向量库
python pipeline/embed.py

# 重新索引（清空后重建）
python pipeline/embed.py --reset
```

### 标题与层级感知检索

增强索引将文档标题、作者、文档类型和 H1/H2/H3 章节路径与正文共同用于向量化、BM25 和交叉编码精排。层级模式进一步聚合文档与章节得分，并根据文档置信度自适应选择 2 至 4 个同源互补片段，同时过滤近重复内容。API 默认使用 `hybrid+rerank+hierarchical`；可通过 `POWERSCOPE_RETRIEVAL_MODE=hybrid+rerank` 回滚，原索引和行为保持不变。

```bash
# 构建独立增强索引，不覆盖现有基线 collection
python pipeline/embed.py --structured --reset

# 仅验证标题与结构参与检索
python tests/eval.py --mode hybrid+rerank+structured --top-k 5

# 叠加文档/章节聚合与自适应证据选择
python tests/eval.py --mode hybrid+rerank+hierarchical --top-k 5
```

### Doc2Query 扩展索引（可选）

Doc2Query 用于离线生成“每个 chunk 可能回答的问题”，缓解用户查询与标准条文/论文陈述句之间的表达差异。生成阶段会做基础质量过滤，并可通过全库检索回测过滤泛化、重复或指向性不强的问题。

```bash
# 1. 生成候选问题 + 标准答案，并做全库回测过滤（默认使用 hybrid 快速回测）
python pipeline/doc2query.py --resume

# 调试时可先只跑少量 chunk
python pipeline/doc2query.py --limit 20 --resume

# 如需更严格但更慢的回测，可抽样使用 rerank
python pipeline/doc2query.py --limit 20 --resume --force --backcheck-mode hybrid+rerank

# 2. 构建 doc2query 专用向量索引
python pipeline/embed.py --doc2query --reset

# 3. 使用扩展索引评测
python tests/eval.py --mode hybrid+rerank+doc2query --top-k 5
```

输出文件：

| 文件 | 说明 |
|------|------|
| `data/doc2query.jsonl` | 每个 chunk 的生成问题、标准答案、过滤原因和回测结果 |
| `data/chunks_doc2query.jsonl` | 带 `indexed_content` 的扩展 chunks，用于构建 doc2query 索引 |

### 检索质量评测

先确认数据、索引和本地模型已准备好。普通检索评测不调用生成模型；Agent 取证、生成与 RAGAS 评审会产生模型 API 费用，启动前应确认授权。参考答案生成方式与结果口径见 [评测说明](EVALUATION.md)。

```bash
# 评测全部 200 题
python tests/eval.py

# 只测指定题目
python tests/eval.py --ids Q01 Q06 Q07

# 调整检索数量
python tests/eval.py --top-k 10
```

评测报告保存在 `tests/reports/report_YYYYMMDD_HHMMSS.md`。

### 本地启动 API

```bash
uvicorn api:app --host "::" --port 8000
```

### 命令行检索测试

```bash
python pipeline/retrieve.py "供电电压偏差限值" 5
python pipeline/retrieve.py "台区低电压原因" 5 journal
```

---

## 服务管理

服务由 systemd 管理，开机自启，崩溃自动重启。

本机服务的向量化和精排模型绑定 RTX A2000。GPU 绑定保存在本机的 `/etc/systemd/system/powerscoperag.service.d/gpu.conf`，不需要修改检索代码。其他机器可通过 systemd override 设置 `CUDA_VISIBLE_DEVICES` 为目标 GPU 的 UUID，并设置 `POWERSCOPE_DEVICE=cuda`；UUID 可用以下命令查询：

```bash
nvidia-smi --query-gpu=index,name,uuid --format=csv
```

设备隔离后，该卡在服务进程内通常显示为 `cuda:0`，不代表使用物理 GPU 0。命令行导入任务需要单独设置相同的 `CUDA_VISIBLE_DEVICES`，不会自动继承服务的 override。

```bash
# 查看状态
systemctl status powerscoperag

# 查看实时日志
journalctl -u powerscoperag -f

# 重启服务
systemctl restart powerscoperag

# 停止服务
systemctl stop powerscoperag
```

### 密钥管理

模型 Key 仅通过本机环境变量或受限的环境文件配置，不提交 `.env`、`key.md`、私钥或密钥备份。排查服务配置时不要直接输出完整的环境变量，以免密钥进入终端和工具历史。

删除仓库文件或添加 `.gitignore` 不会清除 Git 历史中的密钥；已提交过的 Key 应先在提供方撤销，再单独安排历史清理。

## Agentic RAG 端到端评测

```bash
# 单元测试，不启动新的付费问答评测
python -m unittest discover -s tests -p 'test_*.py'

# 本地服务已启动且明确允许模型费用时执行
python tests/agentic_unified_eval.py --phase end-to-end --limit 10
```

需要全量评测时去掉 `--limit 10`。该入口包含规划、工具检索、答案生成与 RAGAS 评分，不应将评审耗时当作用户问答时延。缓存可用于断点续跑，但跨版本结果应检查模型、提示词、代码指纹与数据快照。
