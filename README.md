# 配电网运维 Agentic RAG 知识库

**PowerScopeRAG** 是面向雄安新区 400V 低压配电网运维与停电原因研判的 Agentic RAG 项目。系统由 LLM 规划取证任务，按需调用知识检索、文档定向检索、案例检索与数值计算工具，再根据证据缺口决定是否继续补查。

它既可以直接回答专业问题，也可以作为停电原因分析多智能体系统的**知识与证据引擎**，返回可引用的依据、缺失信息和执行轨迹。

**484 份知识文档 · 38,422 个切片 · 34 条结构化案例 · 200 题端到端评测**

[评测结果与口径](res/EVALUATION.md) · [开发与部署](res/DEVELOPMENT.md) · [多智能体系统接入](res/Agentic_RAG多智能体系统接入配置.md)

## 解决什么问题

配电网运维问题通常同时涉及标准条款、设备适用条件、故障机理和历史案例。找到同主题资料，并不意味着已经取得足够的判断依据：

- **多条件问题容易漏证据**：一次检索难以同时覆盖规范、机理、案例和数值判断。
- **同主题文档竞争**：语义相近的论文和条款可能挤占真正能够回答问题的片段。
- **模型容易混用条件与数值**：配变整体负载率、单相电流和电缆载流量属于不同判断对象。
- **命中资料不等于答对问题**：需要同时评估来源命中、证据质量和最终回答。

项目围绕这些问题，完成了文档处理、检索增强、Agent 编排、答案校验与评测闭环。

## Agentic RAG 设计

采用**单个编排 Agent + 四类受控工具**。Agent 负责规划与证据判断，工具负责检索和计算。证据不足时，围绕缺口生成定向补查任务；证据充分或达到执行边界时返回结果。执行状态与终止条件由程序显式管理。

**Agent 的决策边界：** 首轮最多生成 4 个任务；默认允许 1 轮补查，可配置为 0–2 轮。普通问答优先调用一次成熟检索工具，多来源任务才拆解；已经执行过的查询和已经取得的证据会去重。缺少现场量测等业务数据时，返回缺失项，不用反复检索代替数据采集。

### 四类工具

| 工具 | 作用 | 关键约束 |
|---|---|---|
| `search_knowledge` | 混合检索标准规程、专业资料或全部知识 | 保留原问题中的设备、现象与条件，按任务选择知识通道 |
| `search_document` | 在已知来源内部查找章节与互补片段 | 首轮来源须由用户明确给出；补查来源须来自已有证据 |
| `search_cases` | 查找历史故障现象与处置案例 | 显式需要案例时调用；区分案例类比与当前事件事实 |
| `calculate` | 计算大小关系、比例和超限幅度 | 使用已知数值与确定性计算，不依赖 LLM 心算 |

工具实现见 [agentic/tools.py](agentic/tools.py)，规划与参数结构见 [agentic/planner.py](agentic/planner.py)、[agentic/schemas.py](agentic/schemas.py)。

### 一个取证任务

以 [Agent 专项测试集](tests/agentic_eval_cases.json) 的 A001 为例：

> 某 400V 台区配变负载率 70%，低压总开关过流动作。题目给定最大相电流 492.5A、电缆允许持续载流量 378A，请查找过载判断依据、相关机理和相似历史案例，并计算超限幅度。

这个任务同时需要知识、案例与计算工具。系统应分别查找规范和机理证据、检索相似案例，并由计算工具得出实际电流约为允许值的 **130.29%**、超出约 **30.29%**。这些数值使用题目给定条件计算，不能迁移为其他电缆的通用阈值。

是否还需在某篇文档内补查，由取得的证据决定；若缺少当前事件的关键量测或现场信息，返回缺失项，而不是直接沿用历史案例原因。

## 关键实现

### 1. 以任务规划驱动工具调用

规划器输出结构化任务，包含目标、查询、知识通道、来源和计算参数。执行器维护任务、证据、评估与轨迹状态；每轮根据证据充分性决定结束或补查。成熟的混合检索器作为 Agent 工具按需调用，避免在 Agent 外部重复执行固定的首轮检索。

实现入口：[agentic/orchestrator.py](agentic/orchestrator.py)。

### 2. 标题与结构感知的混合检索

以 BGE 稠密向量与 BM25 召回候选，通过 RRF 融合，再使用 Cross-Encoder 精排。文档标题、作者、类型及 H1/H2/H3 章节参与索引和排序；在文档、章节层面聚合证据，结合置信度自适应选择同源互补片段，并过滤近重复内容。

实现入口：[pipeline/index_text.py](pipeline/index_text.py)、[pipeline/retrieve.py](pipeline/retrieve.py)。

### 3. 证据驱动的补查与执行校验

LLM 判断证据是否充分，程序进一步核对证据类型、来源、引用编号、案例核验状态和计算工具执行情况。已经找到正确文档但证据不完整时，在该来源内补查；区分“缺少知识依据”和“缺少业务数据”，避免无效循环。

实现入口：[agentic/evidence_rules.py](agentic/evidence_rules.py)。

### 4. 证据锚定的答案校订

生成答案后，基于同一组证据核对问题对象、适用条件、数值和单位，补齐直接证据支持的子问题，删去无关背景与重复解释。校订作用于答案层，不修改检索排序。

实现入口：[agentic/assembly.py](agentic/assembly.py)、[pipeline/generate.py](pipeline/generate.py)。

### 5. 从来源命中走向端到端评测

建立 200 题问答集，用 Hit@K、MRR 检查来源命中，用 RAGAS 五项指标检查证据与答案质量；另有 30 题 Agent 专项测试，覆盖多源取证、定向检索、计算、证据不足和冲突场景。评测使用逐题缓存和代码指纹，支持中断续跑与结果追踪。

实现入口：[tests/agentic_unified_eval.py](tests/agentic_unified_eval.py)、[tests/agentic_eval.py](tests/agentic_eval.py)。

## 评测结果

基于 **200 题电力领域问答集**，对 Agentic RAG 的检索、取证和答案生成进行端到端评测，生成模型为 `deepseek-flash`。

| 评测维度 | 指标 | 结果 |
|---|---|---:|
| 来源命中 | Hit@1 / Hit@3 / Hit@5 | **100% / 100% / 100%** |
| 来源排序 | MRR | **1.0000** |
| 答案有据可依 | 忠实度 Faithfulness | **96.04%** |
| 证据精确性 | 上下文精确率 Context Precision | **93.13%** |
| 证据完整性 | 上下文召回率 Context Recall | **97.58%** |
| 回答切题程度 | 答案相关性 Answer Relevancy | **83.02%** |
| 参考答案一致性 | 答案正确性 Answer Correctness | **82.40%** |

评测基于固定题集，Hit@K 按**来源文件**判定命中。完整实验口径与参考答案来源见 [评测说明](res/EVALUATION.md)，结果见 [机器可读摘要](res/evaluation_snapshot.json)。

项目还进行了单轮 RAG、商业知识库与 Agentic RAG 的对照实验，并验证过 Doc2Query 扩展。相关性扩展未带来预期提升后，优化重点转向同主题来源竞争、证据选择与回答质量，而非继续堆叠查询改写。

## 知识库规模

知识库覆盖标准规范、专业论文与历史案例，规模如下。

| 资料类型 | 文档数 | 切片数 |
|---|---:|---:|
| 标准规范 | 457 | 37,361 |
| 期刊论文 | 23 | 412 |
| 学位论文 | 4 | 649 |
| **合计** | **484** | **38,422** |

另建独立案例库，包含 **34 条结构化案例**，保留故障现象、处置过程、最终原因和来源信息。

文档管线支持 PDF / DOCX / Markdown，采用类型规则清洗、章节优先与递归长度切分；扫描资料使用 OCR，并保留原始来源。完整原始 PDF、图片与向量索引不随代码仓库分发。

## 接入方式

统一业务接口为 `POST /rag`，支持两种输出：

- **取证模式**：返回 `evidence`、`sufficient`、`coverage`、`missing_data`、`conflicts` 与可选执行轨迹，供其他 Agent 使用。
- **问答模式**：设置 `generate_answer: true`，额外返回答案与引用来源。

以下是本地部署后的取证请求示例：

```bash
curl -X POST http://localhost:8000/rag \
  -H "Content-Type: application/json" \
  -d '{
    "query": "某400V台区低压总开关过流动作，请查找判断依据和相似历史案例。",
    "max_follow_up_rounds": 1,
    "knowledge_top_k": 4,
    "case_top_k": 3,
    "include_trace": true,
    "generate_answer": false
  }'
```

Agent 的规划和证据评估仍需调用模型，取证模式不等于免费调用。只使用本地检索时，可调用 `POST /retrieve`。完整字段与调用示例见 [接入文档](res/Agentic_RAG多智能体系统接入配置.md)。

## 技术栈与代码导航

| 层次 | 技术与代码 |
|---|---|
| Agent 编排 | Python、Pydantic、结构化 LLM 输出；[agentic/](agentic/) |
| 检索与存储 | BGE、BM25、RRF、Cross-Encoder、ChromaDB；[pipeline/retrieve.py](pipeline/retrieve.py) |
| 文档处理 | PyMuPDF4LLM、RapidOCR、python-docx、LangChain 文本切分；[pipeline/](pipeline/) |
| 答案生成 | DeepSeek、证据核验与校订；[pipeline/generate.py](pipeline/generate.py) |
| 服务接口 | FastAPI；[api.py](api.py) |
| 评测与测试 | Hit@K / MRR、RAGAS、工具与证据规则测试；[tests/](tests/) |

本地运行、数据准备、索引构建与服务管理详见 [开发与部署文档](res/DEVELOPMENT.md)。
