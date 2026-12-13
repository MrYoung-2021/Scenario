# Scenario 三阶段递进创新点研究与实验准备说明书

> - **文档性质**：学位论文 / 学术论文研发与实验设计准备规范
> - **更新日期**：2026-11-28
> - **基准仓库状态**：统一知识库已发布版本 `rev_208952193cb14e18bd412e6c57d862a6`、四步可溯源想定工作流与异步知识沉淀链路已上线
> - **学术诚信与边界声明**：本文档严格区分 **（A）仓库已实现的工程底座与只读实测库存统计**、**（B）前期离线诊断/探针预实验现象** 与 **（C）拟新增的形式化算法及待执行的正式盲测实验**。未执行的正式对照实验在本文中仅定义评测协议、基线与指标，不预填未经盲测验证的结论。

---

## 目录

1. [总体定位、核心科学问题与三阶段闭环架构](#1-总体定位核心科学问题与三阶段闭环架构)
2. [项目真实数据资产与现有代码底座盘点](#2-项目真实数据资产与现有代码底座盘点)
3. [创新点一（建库层）：结构保持分块与主语约束—共识保留选择性混合分类方法（CP-DCH）](#3-创新点一建库层结构保持分块与主语约束共识保留选择性混合分类方法cp-dch)
4. [创新点二（检索层）：面向共享图谱的作用域安全纯度加权图传播与需求感知分级检索方法（SP-PPR）](#4-创新点二检索层面向共享图谱的作用域安全纯度加权图传播与需求感知分级检索方法sp-ppr)
5. [创新点三（使用与演化层）：基于四元证据—约束依赖图的分层核验、局部单调修复与闭环沉淀方法（EC-DVR）](#5-创新点三使用与演化层基于四元证据约束依赖图的分层核验局部单调修复与闭环沉淀方法ec-dvr)
6. [全链路递进验证、方法学防泄漏准则与审稿人高频质疑预案](#6-全链路递进验证方法学防泄漏准则与审稿人高频质疑预案)
7. [分阶段研发与实验推进路线图](#7-分阶段研发与实验推进路线图)
8. [核心参考文献库（已核验题录与引用角色）](#8-核心参考文献库已核验题录与引用角色)

---

## 1. 总体定位、核心科学问题与三阶段闭环架构

### 1.1 建议论文题目

* **硕士/博士学位论文（完整三点体系）**：
  - 主推题目：**《面向多阶段军事想定生成的领域知识作用域治理、受控图谱检索与跨阶段一致性修复方法研究》**
  - 备选题目：**《可溯源军事想定生成中的细粒度知识建库、安全图谱检索与依赖驱动演化方法研究》**
* **单篇期刊 / 会议小论文拆分建议**：
  - **小论文一（聚焦“建库 + 检索”，偏 IR / RAG 方向）**：*Scope-Safe Knowledge Governance and Purity-Weighted Graph Retrieval for Adversarial Domain RAG*（点一 `CP-DCH` + 点二 `SP-PPR`）
  - **小论文二（聚焦“检索 + 多步使用”，偏 NLP / Agent 方向）**：*Evidence-Constraint Dependency Verification and Minimal Monotonic Repair for Multi-Stage Scenario Generation*（点二 `SP-PPR` + 点三 `EC-DVR`）

### 1.2 全文统一核心科学矛盾（防止“工程模块流水账”的总纲）

军事想定智能生成不同于单轮开放域问答，它同时具备 **红蓝强对抗隔离要求**、**跨文献多实体协同推理需求** 与 **“背景 → 编成 → 任务 → 定稿”多阶段强约束状态依赖**。将“大模型 + 知识图谱 + 检索增强生成（GraphRAG）”落地于该场景时，全生命周期存在三重紧密耦合的科学矛盾：

1. **建库层的“共享建图 vs. 细粒度归属失真”矛盾**：多学科、红蓝分库（如项目早期的“旧七库”）导致跨领域实体割裂与高昂运维开销；合为单一统一库后，单篇文献内部常跨要素类别或引述敌方战法（实测占 15.49%）。若不调用昂贵对话大模型逐块精标，仅靠普通向量原型分类会发生 60.63% 的“敌我主宾反转”，而未校准的静态融合阈值又会引发“规则湮灭效应”。**若上游块级作用域标签失真，下游一切安全隔离都将沦为“脏标签上的伪隔离”。**
2. **检索层的“图谱多跳关联激活 vs. 跨阵营串扰与溯源丢失”矛盾**：统一图谱虽沉淀了丰富的实体与关系拓扑（本项目达 39,494 实体、72,792 边），但红蓝双方共享大量通用军事概念与枢纽节点（如“部队”“城市作战”“美国陆军”等）。直接执行原生图检索会产生约 37%–47% 的跨阵营/跨类别语料泄露，且合并后的节点摘要丢失了原文块定位，破坏流式引用契约；反之若退化为纯文本块向量检索，则使 917 MiB 实体与关系索引完全闲置，多实体协同查询召回严重受限。
3. **使用与演化层的“多步受控演进 vs. 伪引用及级联重写破坏”矛盾**：即便检索提供了零串扰的原文证据块，生成模型在长文本多步推演中仍可能产生“形式合法但语义不蕴含/阵营错配”的伪引用，或违背前序已确认设定（如任务步调度编成步不存在的装备）；同时，当上游步骤输入微调时，传统的整步失效重写（`STALE` 全量重生成）不仅浪费大量 Token，还会破坏用户已审阅满意的无关段落，且未经核验的生成内容若直接回流沉淀会污染快检索层。

### 1.3 三阶段螺旋闭环架构与接口契约

围绕 **“细粒度作用域契约（Scope Contract）与块级证据血缘（Provenance Lineage）”** 这一核心主线，三个创新点构成首尾咬合的闭环系统：

```mermaid
flowchart TD
    subgraph S1["创新点一：建库层（铸造作用域契约与溯源底座）"]
        A1["多源中英异构军事文献 (MD / PDF / DOCX)"] --> A2["结构保持预分块与跨阶段向量缓存 (heading_path 剥离 + 表头重复 + segments 定位)"]
        A2 --> A3["主语子句剥离所有权硬约束 + 共识保留选择性混合分类 (CP-DCH)"]
        A3 --> A4["不可变发布版本 (Revision)：冻结块级 (category, side) + 块/实体/关系二部图"]
    end

    subgraph S2["创新点二：检索层（受控图谱路由与分级供给）"]
        B1["当前步骤表单槽位 R_t + 前序已确认上下文锚点"] --> B2["审核状态 × 槽位覆盖 × 血缘去膨胀 自适应分级检索控制器"]
        B2 -- "Tier-1 Chroma 快检索满足" --> B4["零串扰可溯源证据包 E_q (c_sha256 快照 + 精确偏移 + 作用域元数据)"]
        B2 -- "槽位缺失 / 已审核命中不足" --> B3["边级来源守门子图动态投影 + 作用域纯度加权图传播 (SP-PPR / SG-CCR)"]
        A4 --> B3
        B3 --> B4
    end

    subgraph S3["创新点三：使用与演化层（依赖核验、局部修复与闭环反哺）"]
        C1["四步想定生成与修订流 (背景 → 编成 → 任务 → 定稿)"] --> C2["四元证据—约束依赖图 (ECCG)：硬约束 × 证据块 × 原子断言 × 段落区间"]
        B4 --> C1
        B4 --> C2
        C2 --> C3["分层神经—符号核验器 (L1 符号闭包/阵营硬检 + L2 蕴含核验)"]
        C3 -- "违约 / 上游参数微调" --> C4["最小受影响域定位 + 违约势严格下降单调局部修复 (EC-DVR)"]
        C4 -- "诊断为缺证型违约 (定向补检)" --> B2
        C3 -- "核验通过且用户确认" --> C5["带原始块血缘的异步蒸馏沉淀 (回写 Tier-1 Chroma 待审池)"]
    end

    C5 -. "人工审核批准后转化为 Tier-1 可靠命中（降低未来回退率）" .-> B2
```

### 1.4 全文统一数学符号表（贯通论文第 3–5 章）

为避免三个章节各自发明符号造成割裂，建议全篇统一采用以下形式化记号：

| 符号 | 含义说明 | 首次引入阶段 |
| :--- | :--- | :---: |
| $\mathcal{D}_{\text{raw}}$ | 原始多源异构中英文军事文献集合 | 点一（建库） |
| $c_i \in \mathcal{C}$ | 冻结后的最小不可变证据单元（文本块），含正文、精确偏移 `location.segments` 与哈希身份 | 点一（建库） |
| $\mathcal{Y}_{\text{cat}}, \mathcal{Y}_{\text{side}}$ | 要素类别空间 $\{\texttt{environment}, \texttt{formation}, \texttt{weapon}, \texttt{task}\}$ 与阵营空间 $\{\texttt{red}, \texttt{blue}, \texttt{shared}, \texttt{unknown}\}$ | 点一（建库） |
| $\sigma(c_i) = (\hat{y}_{\text{cat}}(c_i), \hat{y}_{\text{side}}(c_i))$ | 经 `CP-DCH` 与复核契约赋予文本块 $c_i$ 的冻结作用域标签对 | 点一（建库） |
| $\mathcal{G} = (\mathcal{V}_E \cup \mathcal{C}, \mathcal{E}_{EE} \cup \mathcal{E}_{EC})$ | 统一知识库异构图：$\mathcal{V}_E$ 为实体集，$\mathcal{E}_{EE}$ 为实体间关系边，$\mathcal{E}_{EC}$ 为实体—源文本块溯源二部边 | 点一 → 点二 |
| $\mathbf{v}(x) \in \mathbb{R}^d$ | 同一向量空间（如 `text-embedding-v4`, $d=1024$）下的 $L_2$ 归一化嵌入向量，$x \in \mathcal{C} \cup \mathcal{V}_E \cup \mathcal{E}_{EE}$ | 点一 → 点二 |
| $S_q = (c_q, s_q)$ | 查询请求的目标作用域约束（目标类别 $c_q$ 与目标阵营 $s_q$） | 点二（检索） |
| $\mathcal{C}_{\text{allowed}}(S_q)$ | 满足硬隔离契约的合法候选文本块子集 | 点二（检索） |
| $\rho(e \mid S_q), \phi(e \mid S_q)$ | 实体 $e$ 在目标作用域 $S_q$ 下的**作用域纯度**与**纯度—特异性综合权重** | 点二（检索） |
| $R_t = \{r_1, \dots, r_m\}$ | 想定步骤 $t \in \{\texttt{background}, \texttt{formation}, \texttt{task}, \texttt{final}\}$ 的必填事实需求槽位集合 | 点二 → 点三 |
| $\mathcal{P}_q = \{(c_k, \text{id}_k, \text{meta}_k)\}$ | 检索层输出的可溯源证据快照包，$\text{id}_k = \texttt{c\_<sha256>}$ | 点二 → 点三 |
| $\mathcal{G}_{\text{dep}} = (\mathcal{V}_H \cup \mathcal{V}_P \cup \mathcal{V}_A \cup \mathcal{V}_S, \mathcal{E}_{\text{dep}})$ | 四元证据—约束依赖图（`ECCG`）：硬约束 $\mathcal{V}_H$、证据快照 $\mathcal{V}_P$、原子断言 $\mathcal{V}_A$、正文段落区间 $\mathcal{V}_S$ | 点三（使用） |
| $\Phi(\mathcal{T}_t \mid \mathcal{G}_{\text{dep}})$ | 步骤正文 $\mathcal{T}_t$ 在依赖图上的加权违约势函数（用于单调修复门控） | 点三（使用） |

---

## 2. 项目真实数据资产与现有代码底座盘点

### 2.1 已发布统一知识库真实全量清单（只读核验事实）

当前仓库 `unified_knowledge` 目录下已发布不可变版本为 `rev_208952193cb14e18bd412e6c57d862a6`（导入批次 `imp_ca9371b1bfab4cdf9b78cb79cb621b4b`），包含 **11 部中英文真实军事文献**，向量模型为 `text-embedding-v4`（1024 维）：

* **文本块向量总数（`vdb_chunks.json`）**：**1,821 条**
* **图谱实体总数 / 实体向量数（`vdb_entities.json` & GraphML）**：**39,494 个**
* **图谱关系向量数（`vdb_relationships.json`） / GraphML 边数**：**72,787 条关系向量 / 72,792 条图边**

11 部源文献的精确构成如下表所示（可直接写入论文第 3/4 章“实验数据集构建”小节）：

| 序号 | 文献名称 | 语言 | 文档级缺省类别 | 文档级缺省阵营 | 冻结文本块数 | 典型异构/跨界特征说明 |
| :---: | :--- | :---: | :---: | :---: | :---: | :--- |
| 1 | `联合火力打击作战任务规划概论.md` | 中文 | `task` | `red` | 269 | 主体为红方任务规划，内含外军战法对比、武器参数及电磁气象章节 |
| 2 | `军事地理气象知识.md` | 中文 | `environment` | `shared` | 359 | 通用军事地理气象知识，含部分具体战例与机动通行兵力影响段落 |
| 3 | `中国军事装备百科.md` | 中文 | `weapon` | `red` | 27 | 红方主战装备技术战术参数与列装编配说明 |
| 4 | `WEAPON_SYSTEMS_HANDBOOK.md` | 英文 | `weapon` | `blue` | 256 | 美军武器系统手册，含装备参数及少量作战运用/项目协同描述 |
| 5 | `ARN34828-ADP_3-90-000-WEB-1.md` | 英文 | `task` | `blue` | 172 | 美军进攻与防御作战条令（ADP 3-90），穿插编成组织与地形条件章节 |
| 6 | `ARN42031-ATP_3-06.11-000-WEB-2.md` | 英文 | `task` | `blue` | 187 | 美军城市联合兵种作战技术条令，含建筑地形特征、分队编组与武器限制 |
| 7 | `ARN44767-FM_3-01-000-WEB-1.md` | 英文 | `task` | `blue` | 182 | 美军防空与导弹防御野战条令（FM 3-01），含防空建制隶属与交战规则 |
| 8 | `ARN44053-ATP_3-06-001-WEB-3.md` | 英文 | `task` | `blue` | 178 | 美军城市作战条令，含城市环境分类、威胁分析与多兵种协同行动 |
| 9 | `ARN44809-ATP_4-33-001-WEB-2.md` | 英文 | `task` | `blue` | 87 | 美军维修与装备保障条令，涉及保障编成与恢复流程 |
| 10 | `ARN34839-ATP_3-06.1-000-WEB-1.md` | 英文 | `task` | `blue` | 56 | 美军城市作战空地协同技术条令，涉及航空火力参数与目标指示 |
| 11 | `ARN44116-FM_3-05-000-WEB-1.md` | 英文 | `task` | `blue` | 48 | 美军特种作战条令（FM 3-05），涉及特种部队编组与任务样式 |
| **合计** | **11 部中英双语领域文献** | **中 3 / 英 8** | **覆盖 4 大类** | **red / blue / shared** | **1,821** | **天然构成跨语言、跨类别、强红蓝对抗的真实测试床** |

### 2.2 Tier-1 Chroma 沉淀库现状（只读核验事实）

在 `src/lw_db/chroma.sqlite3` 中，当前共有 **372 条持久化记录**（事实集合 `agent` 369 条 + 物理隔离的 `feedback` 集合 3 条）：
* **按来源通道划分**：统一库回退蒸馏沉淀（`unified`, `summarize` 模式）117 条；战法推荐直接沉淀（`tactic_recommendation`, `direct` 模式）57 条；红蓝目标推荐沉淀（`objective_recommendation`, `direct` 模式）38 条；存量种子与人工录入 160 条。
* **按审核状态划分**：事实集合中约 **94.3%（348/369）处于 `verified=False`**，仅少量种子条目处于已审核状态，真实反映了“自动沉淀快、人工审核慢”的生产冷启动与演化特征。

### 2.3 现有代码模块与三大创新点的精准衔接映射

| 阶段 | 关联核心源码文件 | 现有工程已实现能力（基线状态） | 待解决的学术短板与算法切入点 |
| :---: | :--- | :--- | :--- |
| **建库层** | [knowledge_chunk_service.py](file:///d:/Workspace/Scenario/src/services/knowledge_chunk_service.py)<br/>[knowledge_classification_service.py](file:///d:/Workspace/Scenario/src/services/knowledge_classification_service.py)<br/>[knowledge_embedding_cache.py](file:///d:/Workspace/Scenario/src/services/knowledge_embedding_cache.py)<br/>[knowledge_import.yml](file:///d:/Workspace/Scenario/src/config/knowledge_import.yml) | 结构感知预分块（`final-structure-v3`）、历史同界短块合并、主语子句剥离、双语原型嵌入缓存与 `ImportEmbeddingCache` 建图复用 | `HybridKnowledgeClassifier.fuse()` 使用未校准静态门限（`0.50 / 0.60`），当语义分低于门限时直接返回 `None` 抹除已命中的规则结论（**规则湮灭**）；缺乏统计风险可控的选择性拒识校准 |
| **检索层** | [unified_knowledge_store.py](file:///d:/Workspace/Scenario/src/services/unified_knowledge_store.py)<br/>[retrieval_service.py](file:///d:/Workspace/Scenario/src/services/retrieval_service.py)<br/>[rag.yml](file:///d:/Workspace/Scenario/src/config/rag.yml) | `TieredRetriever` 按固定阈值（`0.65`）与 `minimum_verified_hits=2` 分级回退；`_rank_chunks()` 仅对 `vdb_chunks.json` 做受控余弦排序 | **39,494 实体与 72,787 关系向量在检索时 100% 闲置**；未利用图拓扑解决多跳协同召回；分级回退未感知当前步骤必填槽位覆盖度，也未抑制同源派生条目的重复计数 |
| **使用层** | [scenario.py](file:///d:/Workspace/Scenario/src/schemas/scenario.py)<br/>[generation_service.py](file:///d:/Workspace/Scenario/src/services/generation_service.py)<br/>[scenario_generator.py](file:///d:/Workspace/Scenario/src/agents/scenario_generator.py)<br/>[citation_service.py](file:///d:/Workspace/Scenario/src/services/citation_service.py)<br/>[scenario_repository.py](file:///d:/Workspace/Scenario/src/repositories/scenario_repository.py)<br/>[knowledge_deposition_service.py](file:///d:/Workspace/Scenario/src/services/knowledge_deposition_service.py) | 四步前置确认状态机、任务概述原文证据预填、`CitationStream` 流式引用编号与快照持久化、异步有界队列沉淀 | `CitationStream` **只校验引用 ID 是否在候选集内，不核验原文语义蕴含与红蓝阵营对齐**；上游输入微调将下游整步标为 `STALE` 全量重写，无跨步实体闭包硬检与最小受影响段落局部单调修复 |

---

## 3. 创新点一（建库层）：结构保持分块与主语约束—共识保留选择性混合分类方法（`CP-DCH`）

### 3.1 问题定义与真实库痛点剖析

给定多源异构中英文军事文献集合 $\mathcal{D}_{\text{raw}}$ 及用户为每份文档配置的粗粒度缺省标签 $(y_{\text{cat}}^{\text{def}}, y_{\text{side}}^{\text{def}})$，建库层的目标是在**零对话大模型逐块调用（Zero Chat-LLM Ingestion Classification）**的低成本约束下，将文档切分为语义与结构完整的文本块 $c_i$，并为每块精准推断细粒度作用域 $\sigma(c_i) = (\hat{y}_{\text{cat}}, \hat{y}_{\text{side}})$，对低置信模糊块触发选择性拒识（回退人工预览或显式缺省契约）。

前期对仓库真实代码与 1,821 个文本块的诊断揭示了三大具体痛点：

1. **文档级粗粒度打标失真（15.49% 块级异构）**：军事条令与教材天然具有章节复合性，1,821 个文本块中有 282 块（类别异构 209 块、阵营异构 82 块，部分重叠）的真实细粒度归属不同于整篇文档默认值。
2. **敌我同句与外军引述引发的“阵营反转”（60.63% 向量误判风险）**：军事文本高频出现对抗性宾语或文献引述（如“红方防空营抗击美军巡航导弹突防”“据外军条令记载……”）。无句法主语约束的稠密向量相似度极易被高频实体词（如“美军”“巡航导弹”）主导，导致敌我阵营颠倒。
3. **跨长度非对称嵌入空间下的“规则湮灭效应（Rule Erasure）”**：
   查看 [knowledge_classification_service.py](file:///d:/Workspace/Scenario/src/services/knowledge_classification_service.py#L163-L177) 的现有融合代码：
   ```python
   override = bool(rule_label and rule_label != label)
   prefix = 'override_' if override else 'min_'
   accepted = (similarities[label] >= self.options[prefix + 'similarity'] ...)
   return label if accepted else None, ...
   ```
   由于待分类块上限达 1,200 tokens，而 [knowledge_import.yml](file:///d:/Workspace/Scenario/src/config/knowledge_import.yml#L62-L97) 中的双语原型仅为 15–25 词的短句，在 `text-embedding-v4` 空间中**长块对短原型的余弦相似度天然偏低且集中**（实测全库 $\mu = 0.4066, \sigma = 0.0812$；英文密集批次 $\mu = 0.3716, \sigma = 0.0529$）。静态配置的 `min_similarity = 0.50` 落在真实分布的 85%~99% 分位点以上！结果造成两类严重退化：
   - **同向湮灭**：规则已准确命中 `rule_label`，且语义最高分也指向同一 `label`，仅因原始余弦未达 `0.50` 就返回 `None`；
   - **异向湮灭**：规则已命中 `rule_label`，语义指向另一候选但未达到严格推翻门限 `override_similarity = 0.60`，函数未保留原 `rule_label`，而是直接返回 `None`！

### 3.2 核心方法原理与数学形式化

#### （1）结构感知分块与跨阶段向量零重算契约
1. **结构噪声剥离与层级上下文保留**：解析 Markdown / PDF / DOCX 时，剥离纯标题、目录页码与分隔符噪声，将多级章节路径 `heading_path` 作为结构化上下文元数据挂载至块，不混入正文避免稀释语义；表格块自动重复表头并记录 `header_start/end`；正文优先按完整段落打包，超长段落按完整句界切分（严禁字符级截断），并通过 `location.segments` 精确保存跨段/跨页原始字符偏移映射（见 [knowledge_chunk_service.py](file:///d:/Workspace/Scenario/src/services/knowledge_chunk_service.py#L23-L151)）。
2. **分类—建图跨阶段精确哈希向量复用**：在分类前冻结最终文本块正文及 SHA-256 摘要，分类阶段批量计算的文档块嵌入写入 `ImportEmbeddingCache`，后续 LightRAG 1.5.7 建图阶段通过显式 C 回调消费同一冻结块并 100% 命中本地向量缓存，彻底消除建库流水线中的重复 Embedding 开销。

#### （2）主语子句剥离与句首窗口所有权硬约束推理
针对阵营字段 $\mathcal{Y}_{\text{side}}$，设计句法感知的确定性所有权提取算子 $\Psi_{\text{own}}(c_i)$：
1. **引述句整句剔除**：正则匹配句首引述标记（`据/根据/依据...资料|文献|报道`、`according to`、`citing`），直接剔除引述他方观点的从句；
2. **对抗与引用宾语截断**：以对抗介词/动词及引号边界（`针对|对抗|应对|打击|敌方|引用|参照`、`against|adversary|enemy|target|counter|quoting|citing`）为右边界截断句子，仅保留核心主语子句片段集合 $\mathcal{F}_{\text{subj}}(c_i)$；
3. **句首偏移窗口与国家优先层级**：在正文模式下，仅当国家/军队归属词出现在主语片段首部窗口（起始字符偏移 $\text{offset} \le w_0, w_0 = 12$）时才计为有效主语证据，且遵循 **“明确国家归属（Country） $\succ$ 想定角色词（Role） $\succ$ 显式通用词（Shared）”** 的严格偏序：
   - 若检出多方国家/角色冲突（$|\mathcal{S}_{\text{evid}}| > 1$），强制判为 `unknown`（混合主体拒判）；
   - 若检出唯一明确国家归属或显式通用词（$\text{kind} \in \{\texttt{country}, \texttt{shared}\}$），施加**不可逆硬约束**——后续向量相似度仅提供置信诊断分，绝不允许推翻明确国家归属；无主体证据绝不默认归为 `shared`。

#### （3）共识保留与保形风险校准的双语多原型混合分类器（`CP-DCH`）
针对要素类别 $\mathcal{Y}_{\text{cat}}$（及角色级阵营辅助判别），为每个类别 $y \in \mathcal{Y}_{\text{cat}}$ 构建中英双语多原型集合 $P_y = \{\mathbf{p}_{y,1}, \dots, \mathbf{p}_{y,M}\}$（每类含中英文定义句与典型实例句）。

* **双语多原型 Top-$k$ 局部对齐得分**：避免中英文单原型平均导致的跨语言拉平，取待分类块向量 $\mathbf{v}(c_i)$ 与类别 $y$ 最相近的前 $k=2$ 个原型的均值：
  $$s_{\text{sem}}(c_i, y) = \frac{1}{k} \sum_{j=1}^{k} \operatorname{top}_j \bigl(\{\cos(\mathbf{v}(c_i), \mathbf{p}) \mid \mathbf{p} \in P_y\}\bigr)$$
* **规则—语义温度缩放融合**：设正文（或无冲突时的章节上下文）关键词规则得分为 $r(c_i, y)$，经归一化得到规则分布 $\tilde{P}_{\text{rule}}(y \mid c_i)$，与温度 $\tau$ 缩放后的语义分布线性融合：
  $$\tilde{P}_{\text{sem}}(y \mid c_i) = \frac{\exp(s_{\text{sem}}(c_i, y)/\tau)}{\sum_{y' \in \mathcal{Y}_{\text{cat}}} \exp(s_{\text{sem}}(c_i, y')/\tau)}, \qquad S(c_i, y) = \alpha \tilde{P}_{\text{rule}}(y \mid c_i) + (1-\alpha)\tilde{P}_{\text{sem}}(y \mid c_i)$$
  其中当规则全零（词汇稀疏盲区）时，自动令 $\tilde{P}_{\text{rule}} = \tilde{P}_{\text{sem}}$（即平滑退化为纯语义分布）。
* **三态共识保留门控与保形校准（Split Conformal Calibration）**：
  设规则独立判决结果为 $y_{\text{rule}} \in \mathcal{Y}_{\text{cat}} \cup \{\varnothing\}$，融合最高分候选为 $y^* = \arg\max_y S(c_i, y)$，次高分为 $y^{(2)}$，定义语义间隔 $\Delta s_{\text{sem}} = s_{\text{sem}}(c_i, y^*) - \max_{y \neq y^*} s_{\text{sem}}(c_i, y)$ 与融合间隔 $\Delta S = S(c_i, y^*) - S(c_i, y^{(2)})$。`CP-DCH` 的三态决策函数为：
  $$D_{\text{CP-DCH}}(c_i) = \begin{cases} y_{\text{rule}}, & \text{若 } y_{\text{rule}} \neq \varnothing \land y^* = y_{\text{rule}} \quad \text{（状态 1：规则—语义共识增强态）} \\[4pt] y^*, & \text{若 } y_{\text{rule}} \neq \varnothing \land y^* \neq y_{\text{rule}} \land \Omega_{\text{ov}}(c_i) = 1 \quad \text{（状态 2a：高置信语义纠偏态）} \\[4pt] y_{\text{rule}}, & \text{若 } y_{\text{rule}} \neq \varnothing \land y^* \neq y_{\text{rule}} \land \Omega_{\text{ov}}(c_i) = 0 \quad \text{（状态 2b：规则保护态，消除规则湮灭）} \\[4pt] y^*, & \text{若 } y_{\text{rule}} = \varnothing \land g(c_i) \ge \hat{\tau}_{1-\delta} \quad \text{（状态 3a：校准语义补盲态）} \\[4pt] \texttt{ABSTAIN}, & \text{其他情况（状态 3b：选择性拒识，交人工预览或文档缺省契约）} \end{cases}$$
  其中规则盲区置信评分函数定义为 $g(c_i) = S(c_i, y^*) + \beta \Delta s_{\text{sem}}$；校准阈值 $\hat{\tau}_{1-\delta}$ **绝不在测试集上手工试凑**，而是在独立校准集 $\mathcal{D}_{\text{cal}}$ 上基于 **选择性分类风险控制（Selective Risk Control / Split Conformal）** 自动求解，使得在用户给定的目标错误率上界 $\delta$（如 $\delta = 0.08$ 或 $0.10$）下，经验选择性风险满足有限样本高概率保证：
  $$\hat{\tau}_{1-\delta} = \inf \Bigl\{ \tau \in \mathbb{R} \;\Big|\; \frac{\sum_{c \in \mathcal{D}_{\text{cal}}^{(0)}} \mathbb{I}[g(c) \ge \tau \land y^*(c) \neq y_{\text{true}}(c)] + 1}{\max\bigl(1, \sum_{c \in \mathcal{D}_{\text{cal}}^{(0)}} \mathbb{I}[g(c) \ge \tau]\bigr)} \le \delta \Bigr\}$$

### 3.3 实验数据集构建与防泄漏划分协议

为确保论文评审无可挑剔，建立 **人工双盲金标准标注集 `MilChunk-1821`（或分层抽样精标核心集 `MilChunk-Gold-600` + 全库辅助集）**：
1. **标注规范**：每条样本严格遵循 [evaluate_knowledge_classification.py](file:///d:/Workspace/Scenario/scripts/evaluate_knowledge_classification.py#L58-L69) 的 JSONL 格式，包含 `content`、`location.heading_path`、`source_description`、真实块标签 `category` / `side` 及文档级默认标签 `default_category` / `default_side`。由两名熟悉军事想定规则的标注者独立标注，统计 **Cohen's $\kappa$ 一致性系数**（目标 $\kappa \ge 0.85$），分歧样本经仲裁确定。
2. **严格数据划分（严防超参数泄漏）**：
   - **校准/开发集（Calibration / Dev, 40%）**：按文档与类别分层抽样（优先按文档划分跨文档泛化子集 + 同文档跨章节子集），**仅在该子集上拟合温度 $\tau$、权重 $\alpha$ 及保形校准门限 $\hat{\tau}_{1-\delta}$**；
   - **盲测集（Held-out Test, 60%）**：参数冻结后一次性评测汇报全部指标。

### 3.4 对照基线（Baselines）

| 编号 | 基线方法 | 说明与对照目的 |
| :---: | :--- | :--- |
| **B1** | **Document-Default（整篇粗粒度继承）** | 所有块直接继承文档级 `(default_category, default_side)`，量化细粒度块分类的必要性 |
| **B2** | **Body-Rules-Only（纯正文关键词规则）** | 仅使用正文强/弱关键词投票与无主语剥离的阵营词匹配 |
| **B3** | **Struct-Rules（正文 + 章节树上下文 + 主语剥离规则）** | 对应项目 `classify_chunk()` 纯规则模式，检验结构上下文与主语约束的独立贡献 |
| **B4** | **Bilingual-Proto-Only（纯双语多原型向量，$\alpha=0$）** | 不含规则与主语硬约束的纯嵌入分类，暴露长块—短原型分布偏移与 60%+ 敌我阵营反转问题 |
| **B5** | **Uncalibrated-Hybrid（项目原静态门限混合基线）** | 对应改造前 `HybridKnowledgeClassifier`（`min_similarity=0.50`），复现并量化“规则湮灭效应” |
| **B6** | **Zero-Shot Mini-LLM（零样本对话小模型逐块分类）** | 调用 `mini_model` 按提示词逐块输出 JSON，作为**高成本对话模型参照系**（对比准确率、耗时与 API 成本） |
| **B7** | **CP-DCH（本文方法）** | 结构保持分块 + 主语子句硬约束 + 三态共识保留与保形风险校准混合分类 |

### 3.5 实验矩阵与核心评价指标

1. **核心评价指标**：
   - **自动覆盖率（Automatic Coverage $\uparrow$）**：非拒识样本占比 $\frac{1}{N}\sum \mathbb{I}[\hat{y} \neq \texttt{ABSTAIN}]$；
   - **选择性准确率（Selective Accuracy $\uparrow$）**：在自动接受样本上的分类准确率；
   - **端到端最终准确率 / 宏平均 F1（Final Acc / Macro-F1 $\uparrow$）**：自动接受样本取模型预测、拒识样本回退文档缺省（或模拟人工复核预算 $b\%$）时的整体表现；
   - **风险—覆盖率曲线下面积（AURC $\downarrow$）**：遍历拒识门限绘制 Selective Risk–Coverage 曲线，证明在任意人工复核比例下本文方法均具有更低错误率；
   - **跨阵营反转错误率（Cross-Side Flip Rate, CSFR $\downarrow$）**：真实为 `red` 误判为 `blue` 或反之的致命污染比例；
   - **建库效率指标**：待抽取块数缩减率、向量缓存命中率（`ImportEmbeddingCache`）、千块分类耗时与 LLM Token 消耗（本文为 **0 Chat Token**）。
2. **消融实验（Ablation Study）**：
   - `w/o Heading Context`（去除章节路径回退）
   - `w/o Subject-Clause Stripping`（去除引述句与对抗宾语剥离及句首窗口约束）
   - `w/o Top-2 Bilingual Pooling`（改为单原型或全原型均值）
   - `w/o Consensus-Preserving Gate`（退回静态门限抹除逻辑）
   - `w/o Conformal Calibration`（改为未校准经验固定阈值）

---

## 4. 创新点二（检索层）：面向共享图谱的作用域安全纯度加权图传播与需求感知分级检索方法（`SP-PPR`）

### 4.1 问题定义与真实图拓扑诊断

在创新点一构建的统一发布版本上，所有文本块 $c_i \in \mathcal{C}$ 均带有冻结作用域标签 $\sigma(c_i)$，但 LightRAG 抽取的实体集 $\mathcal{V}_E$（39,494 个）与关系边 $\mathcal{E}_{EE}$（72,792 条）构成一张**跨类别、跨阵营全局连通的共享异构图**。

对本库 `rev_208952193cb14e18bd412e6c57d862a6` 的真实拓扑分析表明：
* 全图共有 **8,083 个跨文本块共享实体**（具备跨块/跨文档多跳桥接潜力）；
* 但其中存在 **664~1,547 个红蓝跨阵营共享枢纽实体**（如 `美国陆军` 关联 155 块、`城市作战` 关联 147 块、`部队` 关联 119 块、`作战区域` 关联 105 块、`交战规则` 关联 81 块）和 **2,581 个跨要素类别实体**。
* 若在红方查询作用域（如 `(task, red)` 或 `(formation, red)`）下执行无约束一跳图扩展，原始实体邻域的**跨阵营泄露率高达 39.1%–47.2%**；而若像当前 [unified_knowledge_store.py](file:///d:/Workspace/Scenario/src/services/unified_knowledge_store.py#L280-L301) 那样仅查 `vdb_chunks.json`，则彻底丧失了实体与关系级细粒度匹配及多跳桥接能力。

同时，在 Tier-1（Chroma）与 Tier-2（统一库）的分级调度层，现有 [retrieval_service.py](file:///d:/Workspace/Scenario/src/services/retrieval_service.py#L140-L155) 仅依据 `len(verified) >= 2` 决定是否回退，存在两个盲区：**① 条数达标但要素槽位偏科**（例如背景步需要“地形特征 + 季节气象影响”，Chroma 返回 3 条全是地形，气象槽位为 0 却不触发回退）；**② 同源沉淀膨胀**（同一原始块蒸馏出的多条近似摘要重复占据候选位）。

### 4.2 核心方法原理与数学形式化（统一 `SG-CCR` 与 `SP-PPR`）

本创新点将 PART I 的一跳逆度数子图重排序（`SG-CCR`）与 PART II 的作用域安全纯度加权个性化 PageRank（`SP-PPR`）在统一代数框架下打通，并与阶段槽位自适应分级检索结合：

#### （1）零重建边级来源守门的作用域安全子图投影（Provenance-Gated Subgraph Projection）
给定查询 $q$、目标作用域 $S_q = (c_q, s_q)$，首先基于发布清单 `manifest.json` 定义合法候选块集合：
$$\mathcal{C}_{\text{allowed}}(S_q) = \bigl\{ c_i \in \mathcal{C} \;\big|\; \hat{y}_{\text{cat}}(c_i) = c_q \;\land\; \hat{y}_{\text{side}}(c_i) \in \mathcal{A}(s_q) \bigr\}$$
其中当 $s_q \in \{\texttt{red}, \texttt{blue}\}$ 时，$\mathcal{A}(s_q) = \{s_q, \texttt{shared}\}$；当 $s_q = \texttt{all}$ 时，$\mathcal{A}(\texttt{all}) = \{\texttt{red}, \texttt{blue}, \texttt{shared}\}$（严格排除 `unknown`）。

设每个实体 $e \in \mathcal{V}_E$ 溯源关联的源文本块集合为 $\mathcal{C}(e)$，每条关系边 $r = (u, v) \in \mathcal{E}_{EE}$ 溯源关联的源文本块集合为 $\mathcal{C}(r)$（直接取自版本目录的 `kv_store_entity_chunks.json` / `kv_store_relation_chunks.json` 或 GraphML `source_id` 字段，**无需重新建图**）。定义查询时动态激活的**安全投影子图** $\mathcal{G}^{(S_q)}$：
$$\mathcal{V}_E^{(S_q)} = \bigl\{ e \in \mathcal{V}_E \;\big|\; \mathcal{C}(e) \cap \mathcal{C}_{\text{allowed}}(S_q) \neq \varnothing \bigr\}, \qquad \mathcal{E}_{EE}^{(S_q)} = \bigl\{ r=(u,v) \in \mathcal{E}_{EE} \;\big|\; \mathcal{C}(r) \cap \mathcal{C}_{\text{allowed}}(S_q) \neq \varnothing \bigr\}$$
* **严格安全性定理（Zero-Leakage Guarantee）**：在 $\mathcal{G}^{(S_q)}$ 上进行任意步图传播，且仅从 $\mathcal{C}_{\text{allowed}}(S_q)$ 输出原始文本块（绝不输出 LightRAG 合并后的跨阵营节点摘要文本），则任意返回结果的跨阵营/跨类别直接泄露率在数学上恒等于 **0.00%**，同时阻断了经由纯敌方关系边建立的隐式拓扑跳板。

#### （2）作用域纯度与特异性加权的异构图传播（`SG-CCR` 一跳特例 $\rightarrow$ `SP-PPR` 多跳通式）
**零额外模型调用**：仅需对查询 $q$ 计算一次嵌入向量 $\mathbf{q} \in \mathbb{R}^d$，同时与预计算的归一化矩阵 `vdb_chunks`、`vdb_entities`、`vdb_relationships` 做矩阵内积，获取三模态原始相关度 $s_c(c_i) = [\cos(\mathbf{v}(c_i), \mathbf{q})]_+$、$s_e(e) = [\cos(\mathbf{v}(e), \mathbf{q})]_+$、$s_r(r) = [\cos(\mathbf{v}(r), \mathbf{q})]_+$。

为抑制跨阵营/跨类别混杂枢纽节点（如“部队”“美国陆军”）在随机游走中的噪声扩散，定义实体 $e$（关系 $r$ 同理）在目标作用域 $S_q$ 下的**作用域纯度（Scope Purity）** $\rho(e \mid S_q)$ 与**纯度—特异性综合权重** $\phi(e \mid S_q)$：
$$\rho(e \mid S_q) = \frac{|\mathcal{C}(e) \cap \mathcal{C}_{\text{allowed}}(S_q)|}{|\mathcal{C}(e)|} \in (0, 1], \qquad \phi(e \mid S_q) = \rho(e \mid S_q)^\gamma \cdot \frac{1}{\log_2\bigl(1 + |\mathcal{C}(e) \cap \mathcal{C}_{\text{allowed}}(S_q)|\bigr)}$$
* 当 $\gamma = 0$ 且不做实体间多跳游走、仅将 Top-$M$ 激活实体 $\mathcal{E}_q$ 与激活关系 $\mathcal{R}_q$ 直接向 $\mathcal{C}_{\text{allowed}}(S_q)$ 投射线性融合时，即退化为**超高速一跳解析形式（`SG-CCR`）**：
  $$S_{\text{SG-CCR}}(c_i \mid q, S_q) = \lambda_c \tilde{s}_c(c_i) + \lambda_e \widetilde{\sum_{e \in \mathcal{E}_q \cap \mathcal{E}(c_i)}} \frac{s_e(e)}{\log_2(1 + |\mathcal{C}(e)|)} + \lambda_r \widetilde{\sum_{r \in \mathcal{R}_q \cap \mathcal{R}(c_i)}} \frac{s_r(r)}{\log_2(1 + |\mathcal{C}(r)|)}$$
* 当启用多跳关联（$\gamma > 0$，默认 $\gamma \in [1, 2]$）时，构建安全异构二部—实体耦合图上的行归一化纯度加权转移矩阵 $\mathbf{P}^{(S_q)}$，并将三模态匹配分与**跨阶段只读锚点实体集 $\mathcal{A}_{\text{prior}}$**（如生成 `task` 步时，从已确认的 `background` 地形与 `formation` 装备中提取的实体锚点，允许它们作为游走起点利用跨类别共现，但最终读出严格锁在 $\mathcal{C}_{\text{allowed}}(S_q)$ 内）构造个性化重启分布 $\mathbf{p}_0$，执行 $T$ 步幂迭代（$T \le 15$，稀疏矩阵耗时 $< 30\text{ ms}$）求解平稳分布 $\boldsymbol{\pi}$：
  $$\boldsymbol{\pi}^{(k+1)} = (1 - \eta)\mathbf{p}_0 + \eta \bigl(\mathbf{P}^{(S_q)}\bigr)^\top \boldsymbol{\pi}^{(k)}, \qquad S_{\text{SP-PPR}}(c_i \mid q, S_q) = \lambda_c \tilde{s}_c(c_i) + (1 - \lambda_c)\tilde{\pi}(c_i), \quad \forall c_i \in \mathcal{C}_{\text{allowed}}(S_q)$$
  这一设计把 `SG-CCR`（零图遍历、纯矩阵投射）与 `SP-PPR`（纯度受控多跳随机游走 + 跨阶段锚点桥接）融为一体，既有极强理论美感，又天然形成内部递进消融！

#### （3）审核状态、血缘去膨胀与阶段槽位覆盖联合驱动的分级检索控制器
针对想定步骤 $t$ 的结构化输入 Schema（见 [scenario.py](file:///d:/Workspace/Scenario/src/schemas/scenario.py#L32-L208) 的 `BackgroundInput`、`FormationInput`、`TaskInput`），确定性提取当前步骤的必填事实槽位集合 $R_t = \{r_1, \dots, r_m\}$（例如编成步含红方主战装备参数槽、梯队编组槽，背景步含地理地形槽、季节气象影响槽）：
1. **同源血缘去膨胀（Lineage De-duplication）**：对 Tier-1 Chroma 召回的已审核条目，按其沉淀元数据中的原始块标识 `origin_chunk_id / source_id` 聚合——来自同一源文本块的多条派生摘要在计算有效独立证据数时最多计 1 次独立支撑，消除“同源自我佐证膨胀”。
2. **槽位覆盖充分性判定与缺项定向补检**：计算已审核 Tier-1 结果对槽位集合 $R_t$ 的加权覆盖率：
   $$\operatorname{Cov}(E_{\text{tier1}}, R_t) = \frac{\sum_{r_j \in R_t} w_j \cdot \mathbb{I}\bigl[\exists e \in E_{\text{tier1}}^{\text{verified}} : \operatorname{Supports}(e, r_j)\bigr]}{\sum_{r_j \in R_t} w_j}$$
   当有效已审核独立命中不足或存在未覆盖的关键槽位 $R_{\text{miss}} \subset R_t$ 时，**仅针对缺失槽位 $r \in R_{\text{miss}}$ 构造槽位定向子查询**调用 Tier-2 的 `SP-PPR` 检索，而非拿原始笼统查询盲目全量回退。

### 4.3 实验数据集构建方案（严防合成查询同义反复）

为全面、公正地验证检索性能，构建 **两套互补基准测试集**：

1. **领域真实检索基准集 `MilScenario-Retrieval-360`（主实验集）**：
   基于本库 11 部文献、8 个有效 `(category, side)` 切片分层构建 **360 条自然语言军事想定检索查询**，每条标注金标准支撑文本块集合 $G_q \subset \mathcal{C}_{\text{allowed}}(S_q)$ 及对应的要素槽位，细分为 4 类难度子集：
   - **Q-Type 1：单跳细粒度事实查询（90 条）**（如具体装备射程/载荷、特定条令术语定义，测试实体/关系精确匹配对长块向量语义稀释的补偿）；
   - **Q-Type 2：同作用域多实体/跨块协同查询（110 条）**（答案需关联同一作用域内 2 个以上实体或分散在相邻章节块中的战术配合关系，测试 `SG-CCR` 与 `SP-PPR` 多跳传播增益）；
   - **Q-Type 3：跨阶段锚点条件查询（80 条）**（给定前序已确认的地形气象或编成装备实体，检索匹配的 `task` 战法行动块，测试跨阶段只读锚点安全桥接）；
   - **Q-Type 4：红蓝强对抗与共享枢纽诱导查询（80 条）**（查询词故意包含红蓝双方均高频共现的枢纽概念如“城市防空”“反装甲火力协同”“交战规则”，专门压力测试跨阵营泄露率 `SCR`）。
   > **[!IMPORTANT]**
   > **方法学红线**：前期探针实验中的向量线性组合查询（如 $\mathbf{q} = \operatorname{norm}(\mathbf{v}_{e_1} + \mathbf{v}_{e_2})$）仅可作为附录或小节中的**“几何可控受控探针（Controlled Geometric Probe）”**，绝不能替代正式主表中的**自然语言查询集**，以彻底杜绝审稿人关于“用实体向量拼查询天然利好实体索引”的同义反复质疑。
2. **公开多跳 QA 多租户隔离泛化验证集（通用性补充实验，200 条）**：
   从公开多跳基准 **MuSiQue** 或 **2WikiMultiHopQA** 中抽取 200 条多跳问题，按支撑文档与干扰文档构造模拟双阵营标签（`tenant_A / tenant_B / shared`），验证 `SP-PPR` 在通用领域同样能实现零跨租户泄露下的多跳召回提升。

### 4.4 对照基线（Baselines）

| 编号 | 基线方法 | 说明与对照目的 |
| :---: | :--- | :--- |
| **R1** | **Unconstrained Dense RAG** | 不加作用域过滤的全库块向量余弦检索，展示无隔离时的原始串扰基线 |
| **R2** | **Scoped BM25 + Dense Hybrid (+ Reranker)** | 在合法块集合 $\mathcal{C}_{\text{allowed}}$ 内做词法 BM25 与稠密向量 RRF 融合（可选加轻量重排），排除“增益仅因纯稠密检索缺词法匹配”的质疑 |
| **R3** | **Scoped Dense Chunk-Only（项目当前 `UnifiedStore` 基线）** | 严格对应现有 [unified_knowledge_store.py](file:///d:/Workspace/Scenario/src/services/unified_knowledge_store.py#L280-L301) 的 `_rank_chunks()` |
| **R4** | **Native LightRAG（Dual-Level Global/Hybrid）** | 原生 LightRAG 双层图检索，验证共享图合并摘要与全局邻居扩展带来的高泄露率与块偏移丢失 |
| **R5** | **Post-Filter GraphRAG（先全局图检索再后置过滤）** | 先在全图执行图扩展/检索，最后剔除非法块——验证敌方枢纽节点占满 Top-$K$ 预算导致的“有效召回饥饿（Recall Starvation）” |
| **R6** | **Scoped Standard PPR（HippoRAG 2 作用域裁剪适配版）** | 在安全子图上运行标准无纯度加权二部图 PPR（即固定 $\gamma=0$、无关系路信号、无跨步锚点），精准剥离**作用域纯度加权 $\rho^\gamma$** 的核心学术贡献 |
| **R7** | **Fixed-Count Tiered（项目当前固定条数分级检索）** | 对应现有 `TieredRetriever`（`minimum_verified_hits=2`），用于分级路由对比 |
| **R8** | **SG-CCR（一跳特例） / SP-PPR + 槽位自适应分级（本文完整方法）** | 本文提出的一跳轻量版与多跳纯度加权完整版 |

### 4.5 核心评价指标与实验设计

* **排序与召回质量**：`Recall@1`、`Recall@3`、`Recall@5`、`Recall@10`、`MRR`、`nDCG@5`、`nDCG@10`。
* **隔离安全性指标**：**作用域污染率（Scope Contamination Rate, `SCR@k` $\downarrow$）**——返回结果或注入 Prompt 的上下文中包含非法阵营/非法类别信息（含混合污染摘要）的比例（本文严格为 **0.00%**）。
* **块级溯源完整性（Provenance Integrity Rate $\uparrow$）**：返回证据具备精确原文档名、块 ID 与字符/页码偏移 `location` 的比例（本文严格为 **100.00%**）。
* **分级调度与系统开销指标**：阶段必填槽位覆盖率（`Slot Coverage` $\uparrow$）、Tier-2 统一库回退率（在同等槽位覆盖率下越低越省时）、单次检索延迟（P50 / P95 毫秒数，拆分 Embedding 耗时与本地矩阵传播耗时）。

---

## 5. 创新点三（使用与演化层）：基于四元证据—约束依赖图的分层核验、局部单调修复与闭环沉淀方法（`EC-DVR`）

### 5.1 问题定义与多步想定工作流痛点

在“背景（`background`）→ 编成（`formation`）→ 任务（`task`）→ 定稿（`final`）”四步工作流中，每一步的正文生成与修订同时受三重边界约束：
1. **用户显式结构化输入与草稿保护设定**（如所选地域、季节气象、红蓝兵种梯队、武器清单、必选战役/战术战法与交战约束）；
2. **前序已确认步骤的正文与冻结事实设定**（`CONFIRMED_CONTEXT`）；
3. **创新点二提供的带作用域与稳定身份的外部知识证据快照包**（`[[cite:c_<sha256>]]`）。

当前系统存在三大亟待突破的瓶颈：
* **引用“有号无实”（形式校验 vs. 语义/阵营忠实度鸿沟）**：[citation_service.py](file:///d:/Workspace/Scenario/src/services/citation_service.py#L55-L124) 只检查 `c_<sha256>` 是否存在于当前请求的 `_available` 字典中，无法识别模型“张冠李戴”（所引原文并不支持该句战术参数）或在红方兵力运用句中误引蓝方继承上下文来源（当 `FINAL` 或跨步继承来源池含红蓝双方已确认来源时尤为突出！见 [scenario_generator.py](file:///d:/Workspace/Scenario/src/agents/scenario_generator.py#L98-L103)）。
* **级联修改“牵一发而毁全身”**：[scenario_repository.py](file:///d:/Workspace/Scenario/src/repositories/scenario_repository.py#L206-L216) 在上游步骤输入发生任何变更时，将下游全部已确认步骤粗粒度置为 `STALE`；修订模式 `revise_agent` 也要求重吐整步完整正文，不仅 Token 消耗高，还极易改坏未受影响的合格段落（非预期回归修改）。
* **闭环沉淀缺乏核验把关与血缘防膨胀**：未经忠实度核验的回退块或生成推荐若无差别进入快检索层，且不记录原始块血缘，会放大噪声与同源重复计数。

### 5.2 核心方法原理与数学形式化

#### （1）四元异构证据—约束依赖图（`ECCG`）构建
为当前想定场景动态维护一张显式的有向无环依赖图 $\mathcal{G}_{\text{dep}} = (\mathcal{V}, \mathcal{E}_{\text{dep}})$，包含四类异构节点：
1. **硬约束节点 $\mathcal{V}_H$**：由当前步及前序已确认步的 Pydantic 输入字段路径（如 `formation.red.weapons`、`background.season`、`task.constraints`）及前序已确认实体集合构成，具有最高不可违背优先级；
2. **外部证据节点 $\mathcal{V}_P$**：创新点二输出并被候选池收录的 `CitationSource` 快照（含正文、`id`、`category`、`side`、源块 `chunk_id`）；
3. **原子断言节点 $\mathcal{V}_A$**：从步骤生成正文各段落提取的最小可核验陈述句/子句，显式划分为三类认识论类型：
   - `Fact-Claim`（客观参数、条令原则、地理气象事实——**必须有 $\mathcal{V}_P$ 支撑且带有效引用标记**）；
   - `Constraint-Claim`（兵力编组、部署位置、阶段触发/终止条件——**必须与 $\mathcal{V}_H$ 一致且不超界**）；
   - `Assumption-Claim`（想定推演态势设定——**允许在无外部文献时合理推演，但严禁与 $\mathcal{V}_H \cup \mathcal{V}_P$ 矛盾，且严禁伪造引用标记**）；
4. **段落区间节点 $\mathcal{V}_S$**：对应 Markdown 正文的章节/自然段切分区间 $p_1, \dots, p_L$，是局部重写补丁的最小替换粒度。

依赖边区分 **合取前提（`AND-Edge`）**（如某战术协同断言同时依赖“红方某型防空导弹参数证据”与“编成步已列装该装备约束”，任一失效则断言失效）与 **析取替代支撑（`OR-Edge`）**（多条可互换证据支撑同一通用原则，仅当全部支撑失效时断言才标为失真）。

#### （2）“符号优先、神经补充”的分层核验器（Hierarchical Neuro-Symbolic Verifier）
为兼顾核验精度与线上低延迟/低成本，采用两级漏斗式诊断：
* **L1 确定性符号硬核验（0 LLM 开销，毫秒级拦截）**：
  1. **跨阶段兵力与装备闭包校验（Entity & Weapon Closure）**：解析 `task` / `final` 步正文出现的番号、梯队规模与武器型号，核对是否属于 `formation` 步已确认的红蓝编成清单（拦截“无中生有调兵/越级调装备”）；
  2. **引用语法与阵营作用域对齐校验（Citation Scope Alignment）**：检查每个引用锚点 `[n](#source-c_...)` 所在句的主体阵营（复用点一的 `side_details` 主语算子！）与所引 `CitationSource.metadata["side"]` 是否兼容——**严禁红方行动断言引用 `blue` 来源，严禁蓝方行动断言引用 `red` 来源**；
  3. **必填输入槽位显式落地校验（Input Slot Realization）**：核对用户显式勾选的地形、季节、装备、核心目标与交战约束是否在对应步骤正文中全部显式体现；
  4. **伪造引用与裸事实检查**：标记无效引用 `〔来源未核验〕` 及含精确技术数值却无引用支撑的裸 `Fact-Claim`。
* **L2 定向神经语义核验（仅针对通过 L1 的带引用 `Fact-Claim` 及跨步高敏断言对）**：
  调用轻量判别器（`mini_model` 结构化 NLI 提示词或本地轻量 NLI 模型如 MiniCheck），批量判定 $(\text{SourceContent}(v_p), \text{Claim}(v_a)) \mapsto \{\texttt{ENTAIL}, \texttt{NEUTRAL}, \texttt{CONTRADICT}\}$，以及当前步断言与前序已确认核心摘要是否发生语义冲突（如背景确认“暴雨低能见度”，任务步却写“晴朗高空目视侦察”）。

#### （3）最小受影响域定位与违约势单调下降局部修复（Minimal Monotonic Patch Repair）
无论是**初次生成后的核验不通过**，还是**用户微调上游参数（如仅将编成步红方某型火炮替换为远程火箭炮）触发的跨步同步**：
1. **最小失效闭包传播定位**：设发生变更的硬约束节点或未通过核验的节点集合为 $\Delta \mathcal{V}_0$，沿 `ECCG` 的有向边（区分 `AND / OR` 激活条件）正向传播，精确锁定受影响断言集 $\mathcal{V}_A^{\text{aff}}$ 及其所在的**最小受影响段落子集** $\mathcal{K} = \{p_r \in \mathcal{V}_S \mid \text{claims}(p_r) \cap \mathcal{V}_A^{\text{aff}} \neq \varnothing\}$，而其余段落 $\mathcal{V}_S \setminus \mathcal{K}$ 被锁定为**只读受保护区（Frozen Spans）**。
2. **故障分型路由（含反向回调创新点二补检）**：
   - 若违约原因为 `MISSING_EVIDENCE` 或 `UNSUPPORTED_FACT`（新换装的武器或新地形缺少参数/战法依据），**自动构造定向补检请求回调创新点二 `SP-PPR`**，将新召回证据快照注入候选池后再生成局部补丁；
   - 若违约原因为 `SCOPE_MISMATCH`、`ENTITY_OUT_OF_CLOSURE` 或 `CONSTRAINT_OMISSION`，直接携带结构化违约诊断单生成针对 $\mathcal{K}$ 的局部段落替换补丁。
3. **单调接受门控（Monotonic Acceptance Gate）**：
   定义文档状态 $\mathcal{T}$ 的加权违约势函数：
   $$\Phi(\mathcal{T}) = w_{\text{L1}} N_{\text{L1-viol}}(\mathcal{T}) + w_{\text{L2-contra}} N_{\text{contra}}(\mathcal{T}) + w_{\text{L2-unv}} N_{\text{unverified}}(\mathcal{T}), \qquad (w_{\text{L1}} \gg w_{\text{L2-contra}} > w_{\text{L2-unv}} > 0)$$
   对局部补丁合并后的候选新文本 $\mathcal{T}'$（其中 $\forall p \notin \mathcal{K}, \mathcal{T}'[p] \equiv \mathcal{T}[p]$ 字节级恒等），重新执行核验。**仅当 $\Phi(\mathcal{T}') < \Phi(\mathcal{T})$ 且未引入任何新增 L1 硬违约时接受补丁**（最多迭代 $B_{\text{max}} = 2$ 轮）；若达上限仍未满足，则保留已持久化的上一有效版本并向前端返回明确诊断提示，100% 契合项目“失败保留已有有效结果”的可靠性原则。

#### （4）核验门控的血缘保持异步知识沉淀闭环
改造 [knowledge_deposition_service.py](file:///d:/Workspace/Scenario/src/services/knowledge_deposition_service.py)：仅将**实际在核验通过的正文中被忠实引用的统一库证据块**（及用户采纳确认的战法/目标推荐）送入沉淀队列，并在 Chroma 元数据中显式写入 `origin_revision` 与 `origin_chunk_id`（精确关联创新点一的源块 ID），实现**“建库块身份 → 检索受控路由 → 生成忠实核验 → 沉淀血缘回流 Tier-1”**的完整数据闭环。

### 5.3 实验数据集构建方案（`MilScenario-Workflow` 基准集）

基于项目真实的 [elements_red.json](file:///d:/Workspace/Scenario/src/config/elements_red.json)、[elements_blue.json](file:///d:/Workspace/Scenario/src/config/elements_blue.json) 要素词表与 11 部领域文献，构建两套评测集：
1. **端到端多阶段想定生成基准（60 组完整四步想定任务）**：覆盖山地进攻、城市联合防空、岛屿/濒海联合火力打击、特种破袭、机动防御、后装保障等多样化规模与气象条件，评测四步全链路一次生成与核验修复质量。
2. **受控上游变更与错误注入修订基准（80 组扰动修复任务）**：在已确认的四步想定快照基础上，构造 4 类各 20 组的受控测试场景：
   - **M1 装备/兵力局部替换**（如修改 `formation.red.weapons` 中的 1 项主战武器，测试 `task` 与 `final` 步是否仅精准更新涉及该武器的协同段落并触发新武器补检）；
   - **M2 环境气象突变**（如将 `background` 的能见度/降水由晴朗改为强电磁干扰+暴雨，测试航空侦察与火力引导段落的一致性传播更新）；
   - **M3 交战规则与约束收紧**（如在 `task.constraints` 新增“严禁毁伤民用基础设施/限制重型面杀伤火炮”）；
   - **M4 负向控制组（纯措辞微调/无事实变更 + 人工注入伪引用/跨阵营引用样本）**：检验核验器的精确查准率，以及非受影响段落是否做到 **0% 误改**。

### 5.4 对照基线（Baselines）

| 编号 | 基线方法 | 说明与对照目的 |
| :---: | :--- | :--- |
| **G1** | **Vanilla Workflow（项目当前生成与 `STALE` 整步重写基线）** | 当前 `LangChainScenarioGenerator` + `CitationStream`（仅验 ID）+ 上游变更后整步重生成 |
| **G2** | **Prompt Self-Refine / Reflexion（同调用预算大模型自反思）** | 不建 `ECCG`、不做 L1 符号校验与局部锁定，直接让同一生成模型按相同最大轮数（$B_{\text{max}}=2$）自我检查重写整步，排除“增益仅因多调了两次模型” |
| **G3** | **Full-Step Rewrite + Neuro-Symbolic Verifier** | 使用本文完全相同的 L1+L2 核验诊断反馈，但每次重写整步全文而非锁定最小受影响段落 $\mathcal{K}$，隔离**局部最小域补丁机制**的贡献 |
| **G4** | **Paragraph-Graph Local Edit（LEDGER 思想适配基线）** | 仅建模文档段落间文本相似/引用依赖做局部编辑，不含硬约束层级、阵营作用域核验、单调接受门控与缺证回调补检 |
| **G5** | **EC-DVR w/o Retrieval Callback（无缺证回调补检）** | 遇到新装备/新约束缺外部依据时仅靠模型内部参数知识硬改，验证**点三反向回调点二闭环**的必要性 |
| **G6** | **EC-DVR（本文完整方法）** | `ECCG` 依赖图 + L1/L2 分层核验 + 缺证回调 `SP-PPR` + 单调接受最小局部修复 |

### 5.5 核心评价指标

* **事实与约束一致性指标**：
  - **全约束满足率（Constraint Satisfaction Rate, `CSR` $\uparrow$）**：步骤必选要素、编成装备闭包与交战约束全部满足的比例；
  - **跨阶段矛盾率（Cross-Stage Contradiction Rate, `CSCR` $\downarrow$）**：下游正文与已确认上游设定发生实体、环境或时间线冲突的比例；
* **可溯源引用质量指标（遵循 ALCE 国际评测标准）**：
  - **引用精确率 / 召回率 / F1（`Citation Precision / Recall / F1` $\uparrow$）**：所引 `c_<sha256>` 原文真实蕴含对应 `Fact-Claim` 的比例，以及所有客观事实断言具备真实蕴含引用的比例；
  - **引用阵营合规率（Citation Scope Compliance $\uparrow$）**：杜绝红方断言误引蓝方证据的比例；
* **修订稳定性与成本指标（点三最具辨识度的硬核指标）**：
  - **受影响段落定位 F1（`Impact Localization F1` $\uparrow$）**：对比人工标注的真实受影响段落集合；
  - **非受影响段落保持率（Unaffected Paragraph Retention, `UPR` $\uparrow$） / 误改率（`UER` $\downarrow$）**：无需修改的合格段落保持完好（字符编辑距离或语义等价）的比例（`EC-DVR` 对锁定区实现 **100% 保持 / 0% 误改**，而整步重写基线通常发生大面积漂移）；
  - **修订输出 Token 节省率（`Token Saving %` $\uparrow$）与端到端修复耗时**；
* **跨会话沉淀自演化指标**：连续模拟运行 $N$ 个想定会话（含模拟人工审核通过环节）过程中，Tier-1 已审核可靠命中率的增长曲线与 **Tier-2 统一库回退率的单调下降曲线**。

---

## 6. 全链路递进验证、方法学防泄漏准则与审稿人高频质疑预案

### 6.1 证明“三点有机递进而非拼凑”的全链路阶梯实验（End-to-End Staircase Matrix）

除各章独立实验外，在论文第 5 章末尾（或第 6 章综合验证）设计如下 **5 组端到端全链路阶梯对照表**，用同一批多步想定任务一次性证明三点之间的强因果增益：

| 系统配置组 | 建库分类底座（阶段 1） | 图谱与分级检索（阶段 2） | 生成核验与修复（阶段 3） | 核心观测科学结论 |
| :---: | :--- | :--- | :--- | :--- |
| **Sys-0（裸基线）** | 文档级默认粗标签 | 受控单路块检索（`UnifiedStore`） | 当前生成链 + 整步重写 | 暴露跨界块污染、多跳漏检、伪引用与级联重写破坏 |
| **Sys-1（+点一）** | **本文 `CP-DCH`** | 受控单路块检索（`UnifiedStore`） | 当前生成链 + 整步重写 | 衡量上游细粒度块作用域净化对下游零串扰与准确率的底座增益 |
| **Sys-2（+点一+原生图对照）** | **本文 `CP-DCH`** | 原生无隔离图扩展 | 当前生成链 + 整步重写 | 反面对照：证明即使块标签干净，共享图无纯度守门仍导致严重跨阵营泄密 |
| **Sys-3（+点一+点二）** | **本文 `CP-DCH`** | **本文 `SP-PPR` + 槽位分级** | 当前生成链 + 整步重写 | 衡量安全激活 3.9 万实体与 7.2 万关系后，事实覆盖率与引用候选质量的跃升 |
| **Sys-4（完整闭环：+点一+点二+点三）** | **本文 `CP-DCH`** | **本文 `SP-PPR` + 槽位分级** | **本文 `EC-DVR` + 血缘沉淀** | 全链路最优：同时达成 **0% 检索串扰、高引用忠实度、低跨步矛盾率与最小 Token 局部修复** |

### 6.2 四条必须严守的学术防雷准则（Threats to Validity 防护）

1. **严禁在同一数据集上调阈值再报准确率（防过拟合质疑）**：
   - 点一的 `CP-DCH` 门限、点二的融合权重 $(\lambda_c, \lambda_e, \lambda_r, \gamma)$ 必须在 **Dev / Calibration 子集** 上确定，并在论文中附超参数敏感性曲线（如 $\gamma \in \{0, 0.5, 1, 2, 3\}$，$\lambda_c \in [0.2, 0.8]$），证明方法在宽参数区间内稳定优于基线，而非靠精细调参刷分。
2. **严禁仅用嵌入向量加减合成查询充当主检索实验（防同义反复质疑）**：
   - 正式检索主表必须采用**自然语言查询集**（`MilScenario-Retrieval-360` + 公开多跳 QA 子集）；向量合成探针仅作为可控几何机理分析小节。
3. **严禁“同一大模型既当裁判又当运动员”（防 LLM-as-a-Judge 偏置质疑）**：
   - 点三中线上运行 L2 核验使用轻量模型或独立确定性 NLI 规则；而离线评测 `Citation Precision/Recall` 与 `CSCR` 时，必须采用**更强或异构的独立评测模型 + 至少 20%~30% 样本的人工双盲抽检核对**，并汇报自动评测器与人工标注的一致性（Cohen's $\kappa$ / Pearson $r$）。
4. **严格保护真实生产库与遵守数据隔离**：
   - 遵循仓库 `AGENTS.md` 规范：所有实验脚本只读读取 `unified_knowledge/versions/rev_208952193cb14e18bd412e6c57d862a6`（或在临时目录构造副本），SQLite 与 Chroma 写入实验一律指向 `$env:TEMP` 下的隔离临时实例，绝不污染用户生产数据库。

---

## 7. 分阶段研发与实验推进路线图

建议按**“先离线零成本出数据验证假设 → 再模块化无损合入主干代码 → 最后跑端到端生成大表”**的顺序推进：

| 阶段 | 核心任务与交付物 | 涉及新增/修改文件建议 | 预估周期与开销 |
| :---: | :--- | :--- | :--- |
| **Phase 1<br/>（建库层定稿）** | 1. 构建并双盲核验 `MilChunk` 标注集，划分 Calibration / Test<br/>2. 在 `HybridKnowledgeClassifier.fuse()` 实现三态共识保留与保形校准 `CP-DCH`<br/>3. 升级 [evaluate_knowledge_classification.py](file:///d:/Workspace/Scenario/scripts/evaluate_knowledge_classification.py) 输出消融表与 Risk–Coverage 曲线数据 | `src/services/knowledge_classification_service.py`<br/>`src/config/knowledge_import.yml`<br/>`scripts/evaluate_knowledge_classification.py`<br/>`tests/unit/test_knowledge_import_service.py` | **2–3 天**<br/>0 Chat Token（全复用本地嵌入缓存） |
| **Phase 2<br/>（检索层突破）** | 1. 编写离线图拓扑加载与 `SG-CCR` / `SP-PPR` 稀疏矩阵传播模块（按 `revision` 内存缓存）<br/>2. 构建 `MilScenario-Retrieval-360` 自然语言查询集与公开多跳多租户子集，跑完 R1–R8 主表与参数敏感性实验<br/>3. 在 `TieredRetriever` 增加血缘去膨胀与阶段槽位覆盖控制器，通过配置开关无损接入生产代码 | `src/services/unified_knowledge_store.py`<br/>`src/services/scoped_graph_ranker.py`（新增）<br/>`src/services/retrieval_service.py`<br/>`src/config/rag.yml`<br/>`scripts/evaluate_scoped_retrieval.py`（新增） | **4–5 天**<br/>仅数百条查询 Embedding 开销，矩阵迭代毫秒级 |
| **Phase 3<br/>（使用与闭环层）** | 1. 实现 `ECCG` 依赖图构建器、L1 符号硬核验器与 L2 定向蕴含核验器<br/>2. 实现最小受影响段落定位、缺证回调补检与违约势单调接受局部补丁控制器<br/>3. 补齐沉淀元数据中的 `origin_chunk_id` 血缘追踪，构建 `MilScenario-Workflow` 跑完 G1–G6 与全链路 Sys-0~Sys-4 实验 | `src/services/dependency_verification_service.py`（新增）<br/>`src/services/generation_service.py`<br/>`src/services/citation_service.py`<br/>`src/services/knowledge_deposition_service.py`<br/>`scripts/evaluate_scenario_consistency.py`（新增） | **6–8 天**<br/>中等 Chat / Mini 模型调用开销（L1 优先大幅省费） |
| **Phase 4<br/>（回归与图表整理）** | 1. 运行全量 `pytest`、`compileall`、前端契约测试确保零回归破坏<br/>2. 导出全部实验原始 JSON/CSV 账本与绘制论文级矢量图（消融柱状图、Risk-Coverage 曲线、检索延迟散点图、回退率下降曲线） | `tests/unit/`、`tests/integration/`、论文图表脚本 | **2 天** |

---

## 8. 核心参考文献库（已核验题录与引用角色）

以下文献均经核实作者、标题、发表载体与年份，可直接作为学位论文综述（第 1–2 章）与各创新章（第 3–5 章）的权威对照锚点：

### A. 结构上下文分块、不确定性校准与选择性文本分类（支撑创新点一）

1. **Late Chunking** — Michael Günther, Isabelle Mohr, Daniel J. Williams, Bo Wang, Han Xiao. *Late Chunking: Contextual Chunk Embeddings Using Long-Context Embedding Models*. arXiv:2409.04701, 2024.
   - **引用角色**：论证传统孤立切块导致跨段落指代与章节语境丢失的问题，对比说明本文保留 `heading_path` 结构上下文与同界段落打包的设计动机。
2. **Contextual Retrieval** — Anthropic Research. *Introducing Contextual Retrieval*. Technical Report, 2024.
   - **引用角色**：对比建库阶段逐块调用 LLM 生成上下文摘要的高昂成本，凸显本文“结构元数据剥离 + 零对话模型混合分类 + 100% 向量缓存复用”的低成本工程与算法优势。
3. **Selective Classification for Deep Neural Networks** — Yonatan Geifman, Ran El-Yaniv. *Selective Classification for Deep Neural Networks*. Advances in Neural Information Processing Systems (NeurIPS), arXiv:1705.08500, 2017.
   - **引用角色**：选择性分类（Learning with a Reject Option）与风险—覆盖率曲线（Risk-Coverage Curve / AURC）的经典理论基础，支撑本文 `CP-DCH` 的拒识评价体系。
4. **Gentle Introduction to Conformal Prediction** — Anastasios N. Angelopoulos, Stephen Bates. *Conformal Prediction: A Gentle Introduction*. Foundations and Trends in Machine Learning, 16(4): 494–591, 2023.
   - **引用角色**：支撑本文利用独立校准集自动确定规则盲区补盲阈值 $\hat{\tau}_{1-\delta}$ 的分布无关统计风险上界理论。
5. **Conformal Language Modeling** — Victor Quach, Adam Fisch, Tal Schuster, Adam Yala, Jae Ho Sohn, Tommi S. Jaakkola, Regina Barzilay. *Conformal Language Modeling*. International Conference on Learning Representations (ICLR), arXiv:2306.10193, 2024.
   - **引用角色**：证明未校准的模型对数几率/余弦Softmax得分不等于真实正确概率，支撑本文对长块—短原型相似度偏移进行分布校准的必要性。

### B. 图检索增强生成（GraphRAG）、自适应路由与可溯源隔离（支撑创新点二）

6. **LightRAG** — Zirui Guo, Lianghao Xia, Yanhua Yu, Tu Ao, Chao Huang. *LightRAG: Simple and Fast Retrieval-Augmented Generation*. Findings of the Association for Computational Linguistics: EMNLP 2025 (arXiv:2410.05779, 2024).
   - **引用角色**：本项目底层图索引架构直接基线；指出其在单租户开放域高效，但在红蓝共享图谱中合并实体描述会导致跨阵营串扰与块级引用偏移丢失。
7. **HippoRAG** — Bernal Jiménez Gutiérrez, Yiheng Shu, Yu Gu, Michihiro Yasunaga, Yu Su. *HippoRAG: Neurobiologically Inspired Long-Term Memory for Large Language Models*. Advances in Neural Information Processing Systems (NeurIPS), arXiv:2405.14831, 2024.
   - **引用角色**：利用知识图谱上个性化 PageRank（PPR）与节点特异性（Node Specificity）实现单步多跳检索的代表作，作为本文图传播机制的重要理论参照。
8. **HippoRAG 2** — Bernal Jiménez Gutiérrez, Yiheng Shu, Weijian Qi, Sizhe Zhou, Yu Su. *From RAG to Memory: Non-Parametric Continual Learning for Large Language Models*. International Conference on Machine Learning (ICML), arXiv:2502.14802, 2025.
   - **引用角色**：引入 Passage–Entity 二部图稠密—稀疏融合游走的最强相近基线（对应基线 `R6`）；本文在其基础上原创性提出**边级来源守门投影**与**作用域纯度重加权 $\rho(e \mid S_q)^\gamma$**，解决对抗性多阵营枢纽节点泄密问题。
9. **GraphRAG** — Darren Edge, Ha Trinh, Newman Cheng, Joshua Bradley, Alex Chao, Apurva Mody, Steven Truitt, Jonathan Larson. *From Local to Global: A Graph RAG Approach to Query-Focused Summarization*. arXiv:2404.16130, 2024.
   - **引用角色**：对比社区摘要（Community Summaries）在多租户/多阵营场景下的权限继承困境（摘要混入受限源文档即造成泄露），论证本文“图仅做受控结构路由、证据 100% 落回原始文本块”的设计优越性。
10. **GraphRAGProv** — Wadie El Amrani, Luis Galárraga. *GraphRAG Meets How-Provenance*. arXiv preprint, October 2026.
    - **引用角色**：2026 年最新图检索溯源研究，支撑本文在图传播过程中维护从实体/关系边到原始文本块区间（`source_id` & `location.segments`）严格派生血缘的学术前沿性。
11. **Adaptive-RAG** — Soyeong Jeong, Jinheon Baek, Sukmin Cho, Sung Ju Hwang, Jong C. Park. *Adaptive-RAG: Learning to Adapt Retrieval-Augmented Large Language Models through Question Complexity*. Proceedings of NAACL 2024 (arXiv:2403.14403).
    - **引用角色**：按复杂度自适应路由检索策略的代表作；对比说明本文不仅看查询复杂度，更结合**审核状态、来源独立性与阶段必填要素槽位覆盖度**进行缺项定向回退。
12. **A2RAG** — Jia-Te Liu, Ze-Bin Chen, Zheng-Yi Yang, et al. *A2RAG: Adaptive Agentic Graph Retrieval for Cost-Aware and Reliable Reasoning*. ICDEW 2026.
    - **引用角色**：2026 年证据充分性驱动的成本感知图检索框架，支撑本文 Tier-1 Chroma 到 Tier-2 `SP-PPR` 的按需充分性控制器设计。
13. **CRAG** — Shi-Qi Yan, Jia-Chen Gu, Yun Zhu, Zhen-Hua Ling. *Corrective Retrieval Augmented Generation*. arXiv:2401.15884, 2024.
    - **引用角色**：支撑检索结果质量评估与低置信回退纠偏机制的相关工作综述。

### C. 引用忠实度核验、依赖图局部文档编辑与受控自我修复（支撑创新点三）

14. **LEDGER** — Mike Hang Wang, Utkarsh Garg, Reza Davari, Huitian Jiao, Hao Cheng, Baolin Peng, Si-Qing Chen, Tao Ge. *LEDGER: Scaling Agentic Document Editing with Dependency-aware Graph Retrieval*. Findings of the Association for Computational Linguistics: ACL 2026.
    - **引用角色**：2026 年顶会最直接相关工作（对应基线 `G4`），证明依赖图局部编辑相比全篇重写可大幅提升一致性并节省 Token；本文将其从纯文本段落依赖拓展至**“多步硬约束 × 作用域外部证据 × 原子断言 × 段落区间”的四元异构依赖图（`ECCG`）**。
15. **ALCE** — Tianyu Gao, Howard Yen, Jiatong Yu, Danqi Chen. *Enabling Large Language Models to Generate Text with Citations*. Proceedings of EMNLP 2023 (arXiv:2305.14627).
    - **引用角色**：可溯源引用生成的国际标准评测协议，直接定义本文点三实验的 `Citation Precision`、`Citation Recall` 与 `Citation F1` 指标。
16. **Cited but Not Verified** — Hailey Onweller, Elias Lumer, Austin Huber, Pia Ramchandani, Vamse Kumar Subbiah, Corey Feld. *Cited but Not Verified: Parsing and Evaluating Source Attribution in LLM Deep Research Agents*. arXiv preprint, May 2026.
    - **引用角色**：2026 年最新实证研究，揭示 Agent 系统普遍存在“形式带引用编号但原文并不支撑断言”的伪归因现象，直接佐证本文从 `CitationStream` 形式校验升级到分层语义/阵营核验的紧迫性。
17. **MiniCheck** — Liyan Tang, Philippe Laban, Greg Durrett. *MiniCheck: Efficient Fact-Checking of LLMs on Grounding Documents*. Proceedings of EMNLP 2024 (arXiv:2404.10774).
    - **引用角色**：高效句子级文档蕴含事实核查方法，支撑本文 L2 定向神经语义蕴含核验器的低成本实现路线。
18. **Self-RAG** — Akari Asai, Zeqiu Wu, Yizhong Wang, Avirup Sil, Hannaneh Hajishirzi. *Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection*. International Conference on Learning Representations (ICLR), arXiv:2310.11511, 2024.
    - **引用角色**：生成—反思—补检闭环的经典文献，对比说明本文无需重训基座大模型，而是通过神经—符号核验与缺证回调实现零训练成本受控闭环。
19. **Reflexion / Self-Refine** — Noah Shinn et al., *Reflexion: Language Agents with Verbal Reinforcement Learning* (NeurIPS 2023, arXiv:2303.11366); Aman Madaan et al., *Self-Refine: Iterative Refinement with Self-Feedback* (NeurIPS 2023, arXiv:2303.17651).
    - **引用角色**：作为基线 `G2` 的理论来源，对比纯大模型无外部确定性锚点的自由反思易产生“越改越偏”和无关段落误改，凸显本文**L1 符号硬校验 + 违约势严格下降单调门控**的理论必要性。
20. **ReAct** — Shunyu Yao, Jeffrey Zhao, Dian Yu, Nan Du, Izhak Shafran, Karthik Narasimhan, Yuan Cao. *ReAct: Synergizing Reasoning and Acting in Language Models*. International Conference on Learning Representations (ICLR), arXiv:2210.03629, 2023.
    - **引用角色**：作为本项目现有分步工具调用 Agent 的基础范式说明（明确将其归为系统工程基座而非本文主张的算法创新点）。
