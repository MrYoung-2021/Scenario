## 题目

**受限环境下复杂专业方案生成与选择性修订方法研究**

---

## 研究背景

在国防训练与应急决策、网络安全演练以及企业与医学合规等高约束业务中，编写结构化的长文本方案与想定是开展后续工作的核心前提。在军事领域，《规划与命令生成条令》（FM 5-0）规定了由任务分析、行动方案拟制与批准直至命令生成的分阶段编制流程 [1]；现有研究指出，高层级作战规划高度依赖人工处理大量资料、耗时较长 [2]，而高质量训练想定与作战命令文书的制作同样是繁重且耗费资源的任务 [3]。类似的编制压力也广泛存在于相邻领域：网络安全桌面推演需要耗费大量人力与外部专家成本来设计逼真的演练想定 [4]；企业编制政策制度、项目建议书与尽职调查报告时，需人工综合多类内部规范与技术文档 [5]；临床试验领域不仅要依据冗长的试验方案编写合规的知情同意书 [6]，还要频繁应对方案修订——对 16 家药企与合同研究组织（CRO）950 份方案、2,188 次修订的统计显示，76% 的方案至少经历一次修订，平均每份修订 3.3 次，单次修订从发现需求到获批实施平均耗时 260 天 [7]。随着任务变化与外部规范更新愈加频繁，仅靠人工起草和反复核改难以兼顾效率与一致性。因此，借助大语言模型辅助生成与维护此类**复杂长文本方案文档**，具有明确的现实需求。

将大语言模型投入此类任务时，实际部署环境往往同时受制于**数据安全**、**算力资源**与**训练数据形态**三项条件。首先，内部任务书、演练资料、病历或业务草稿不得离开内网或离线环境，排除了仅通过外部接口调用的闭源前沿模型 [8, 9]。其次，数据不出域本身并不决定模型规模 [10]，但长文推理与并发请求会推高键值缓存（KV cache）的动态显存占用 [11]；在离线训练平台、边缘终端或既有机构服务器的硬件与响应时限下，系统往往只能稳定运行参数量较小的通用开源模型（如 7B–14B 级）[8, 9]。第三，领域单位通常掌握成文条令、操作手册与少量定稿，可用于查证具体规定，却缺少大规模记录“初始要求—取舍理由—确认意见—历次变更—局部修订结果”的过程监督数据，难以据此训练或后训练出胜任多阶段约束决策的专业领域大模型 [12]。面对低频或新增事实知识，参数微调成本高且容易增加幻觉 [13–15]，权重记忆也无法在规范换版后给出原文版本与精确位置溯源。

在这一条件下，检索增强生成（RAG）及复合推理系统为小参数通用模型提供了一条可验证的替代路径。在新增与低频长尾知识利用上，RAG 优于无监督微调及基于合成数据的微调 [14, 15]；配备外部检索库或结构化推理框架后，较小模型在特定任务上的正确性与证据质量可逼近甚至超过参数规模大得多的通用模型 [16–18]。然而，将本地小模型与通用 RAG 直接用于复杂长文本方案生成，仍涉及两项由任务与模型能力共同决定的刚性要求。一方面，外部资料只描述一般条件，**无法代替有权人员决定本次任务的欠定约束**；若模型在缺乏依据时自行作出选择，便会把无依据猜测混同为任务指令 [19, 20]，使后续修订失去受保护的约束基准（在长临床方案派生合规文书任务中，即便前沿模型也须配合检索增强与人工复核才能压低合规遗漏与事实错误 [6]）。因此，关键欠定约束与分歧点必须交由人工确认或裁决，并将人工介入收敛于信息欠定、规则冲突与依据缺失之处。另一方面，模型对长上下文的信息利用并不均匀 [21]，在单次长文生成中随并发指令数量增加会出现衰减与首因偏差（较轻量模型更易出现早期指数衰减）[22, 23]，且本地小模型的文本流畅度与引用合规相互解耦 [24]。按逻辑阶段拆分生成过程，并将规划与正文写作解耦 [25]，能够**降低单次推理的上下文噪声与并发约束密度**，将前序错误截断在当前阶段，并为后续变更分析提供可定位的中间状态。

围绕上述路径，要让参数量较小的通用模型在**证据支持、约束满足、跨章节一致性与变更修订准确性**等维度上缩小与较强通用模型或专业领域模型的差距，不能把全部负担压在单次模型推理上。将多源知识库与知识图谱引入复杂长文本方案文档全生命周期时，建库、检索与演化修订三个环节存在紧密耦合的技术难点：

1. **建库阶段的块级归属失真与标注成本约束。** 按主题类别和适用主体物理分库会割裂跨领域实体关联并增加维护负担；合并入库后，单篇长文档往往横跨多个主题，且在阐述甲主体规定时高频引述乙主体条款或对比对象。直接沿用文档级默认标签会把引述对象错归为适用主体；在不逐块调用高成本对话模型的前提下，仅用稠密向量匹配短类别原型又容易受对比客体词干扰，并因长文本块与短原型间的相似度分布偏移导致固定融合阈值失灵。建库层错标会直接污染小模型本就脆弱的检索上下文。
2. **检索阶段的跨源混排失衡、图谱串扰与溯源丢失。** 多源异构知识库采用单一全局相似度排序时，容易被部分优势来源挤占上下文，导致草稿要素缺失 [5]。图检索增强生成可沿实体关系召回分散的多跳证据 [26]，但多源合并图谱中不同类别与适用主体共享大量高频概念节点，无约束图扩展容易经由这些枢纽混入异主体或异类别语料；同时，普通图检索存在引用边扁平化、检索扩展碎片化问题，节点合并摘要会丢失原文块偏移并破坏逐条规则归因 [27]。若退回纯文本块向量检索，实体与关系索引又完全闲置，制约多实体协同与跨阶段条件查询的召回。分级检索若仅按命中条数判定充分性，还会受到同源改述重复计数的干扰，掩盖必填信息槽位的覆盖缺口。
3. **演化阶段的伪归因与变更影响判定失准。** 现有引用校验大多只核对引用编号是否存在于候选集合，忽略了引文在语义上是否蕴含相应陈述 [28]，也未将“编号有效、历史可溯、现行适用、语义支持”四项独立条件分开判定，产生事后拼贴式的伪归因 [27]。当已确认要求调整或外部资料换版时，持续演进的文档不能仅靠整篇重生成或无解释编辑 [29]：同一条外部依据在文档不同位置的处理方式并不相同，历史回顾须保留当时依据，结论未变的现行陈述仅需替换引文，受影响的派生推论必须改写正文，依据缺失或冲突时则须交由人工裁决 [30–32]。按来源批量替换会误改无关段落，按字面搜索会漏掉无显式引文的隐式推论，整步重写则会迫使小模型重新承担全文约束并引入回归改动。

针对上述三项耦合难点，本文以建库冻结的文本块属性标签和原文偏移记录为跨阶段接口，依次研究面向长文档的句法主语约束与文本块混合分类、面向多源知识图谱的约束子图投影与纯度加权多跳检索、以及面向约束与证据变更的双路依赖传播与选择性修订。前两项方法在不依赖大规模领域微调的前提下，为本地小模型提供适用且可溯源的原文证据；第三项方法结合受保护的已确认要求与外部证据快照，将引用核验、依赖追踪和局部改写约束为可验证的最小充分操作，在受限部署条件下检验其对关键错误、无关误改与人工复核成本的影响。

---



## **第一段引用来源（仅用于需求与代价论证）**

- **`[1]` U.S. Army (2024)** — *FM 5-0: Planning and Orders Production*（2024 年 11 月版，替代 2022 年 5 月版）。确立军事规划分阶段生成方案与命令的标准流程。
- **`[2]` Goecks & Waytowich (2024)** — *COA-GPT*. *ICMCIS 2024*（IEEE，[DOI](https://doi.org/10.1109/ICMCIS61231.2024.10540749)，[arXiv:2402.01786](https://arxiv.org/abs/2402.01786)）。指出传统军事决策流程数据密集、高度依赖人工且耗时。同时将 FM 5-0 条令引入行动方案拟制，并支持按指挥员反馈迭代修正。
- **`[3]` Hans et al. (2025)** — *Towards AI-Assisted Generation of Military Training Scenarios*. arXiv 预印本（[2511.07690](https://arxiv.org/abs/2511.07690)）。指出复杂、可适应的军事训练想定与作战命令编制传统上繁重且耗费资源。
- **`[4]` Hays & White (2024)** — *Using LLMs for Tabletop Exercises within the Security Domain*. arXiv 预印本（[2403.01626](https://arxiv.org/abs/2403.01626)）。指出安全桌面推演依赖高成本、重人力的专家设计想定。
- **`[5]` Dhulipala et al. (2026)** — *W-RAG*. arXiv 预印本（[2608.22081](https://arxiv.org/abs/2608.22081)）。支撑企业多源异构规范文档（政策、法规、技术文档、部门指南）综合起草的现实需求。*(此处仅引其任务背景，不提前展开其检索方法。)*
- **`[6]` Wang et al. (2025)** — *InformGen / InformBench*. *JAMIA*（[DOI](https://doi.org/10.1093/jamia/ocaf174)，[arXiv:2504.00934](https://arxiv.org/abs/2504.00934)）。支撑依据长篇临床试验方案编写合规衍生文书（知情同意书）的现实需求。*(同上，仅引任务背景。)*
- **`[7]` Getz et al. (2024)** — *New Benchmarks on Protocol Amendment Practices, Trends and their Impact on Clinical Trial Performance*. *Therapeutic Innovation & Regulatory Science*, 58(3): 539–548（[DOI](https://doi.org/10.1007/s43441-024-00622-9)）。以 950 份方案、2,188 次修订的实证数据量化高频修订与漫长实施周期（76%、均次 3.3、平均 260 天）。



## 参考文献

1. Headquarters, Department of the Army. *FM 5-0: Planning and Orders Production* (November 2024 edition; supersedes May 2022 edition). U.S. Army Doctrine Publication, 2024.
2. Goecks V G, Waytowich N R. COA-GPT: Generative Pre-trained Transformers for Accelerated Course of Action Development in Military Operations. *International Conference on Military Communication and Information Systems (ICMCIS)*, IEEE, 2024. DOI: [10.1109/ICMCIS61231.2024.10540749](https://doi.org/10.1109/ICMCIS61231.2024.10540749)（[arXiv:2402.01786](https://arxiv.org/abs/2402.01786)）.
3. Hans S, Ustun V, Core M, Nye B, Sterrett J, Green M. Towards AI-Assisted Generation of Military Training Scenarios. *arXiv preprint* [arXiv:2511.07690](https://arxiv.org/abs/2511.07690), 2025.
4. Hays S, White J. Using LLMs for Tabletop Exercises within the Security Domain. *arXiv preprint* [arXiv:2403.01626](https://arxiv.org/abs/2403.01626), 2024.
5. Dhulipala H, Ombase R, Wang M, Nguyen T N. W-RAG: Source-Aware Retrieval for Enterprise Document Generation from Heterogeneous Knowledge Bases. *arXiv preprint* [arXiv:2608.22081](https://arxiv.org/abs/2608.22081), 2026.
6. Wang Z, Gao J, Danek B, Theodorou B, Shaik R, Thati S, Won S, Sun J. InformGen: An AI Copilot for Accurate and Compliant Clinical Research Consent Document Generation. *Journal of the American Medical Informatics Association (JAMIA)*, 2025. DOI: [10.1093/jamia/ocaf174](https://doi.org/10.1093/jamia/ocaf174)（[arXiv:2504.00934](https://arxiv.org/abs/2504.00934)）.
7. Getz K A, Smith Z, Botto E, Murphy E, Dauchy A. New Benchmarks on Protocol Amendment Practices, Trends and their Impact on Clinical Trial Performance. *Therapeutic Innovation & Regulatory Science*, 2024, 58(3): 539–548. DOI: [10.1007/s43441-024-00622-9](https://doi.org/10.1007/s43441-024-00622-9).
8. Dantas J P A. Offline Language-Based Support System for Tactical Decision-Making in Air Combat Operations. *LatinX in AI Workshop at NeurIPS* / *arXiv preprint* [arXiv:2610.35635](https://arxiv.org/abs/2610.35635), 2026.
9. Heilmeyer F, Böhringer D, Reinhard T, Arens S, Lyssenko L, Haverkamp C. Viability of Open Large Language Models for Clinical Documentation in German Health Care: Real-World Model Evaluation Study. *JMIR Medical Informatics*, 2024, 12: e59617. DOI: [10.2196/59617](https://doi.org/10.2196/59617).
10. Woźnicki P, Laqua C, Fiku I, et al. Automatic structuring of radiology reports with on-premise open-source large language models. *European Radiology*, 2025, 35(4): 2018–2029. DOI: [10.1007/s00330-024-11074-y](https://doi.org/10.1007/s00330-024-11074-y).
11. Kwon W, Li Z, Zhuang S, et al. Efficient Memory Management for Large Language Model Serving with PagedAttention. *Proceedings of the 29th Symposium on Operating Systems Principles (SOSP)*, 2023: 611–626. DOI: [10.1145/3600006.3613165](https://doi.org/10.1145/3600006.3613165).
12. Ruiz D C, Sell J. Fine-Tuning and Evaluating Open-Source Large Language Models for the Army Domain. *arXiv preprint* [arXiv:2410.20297](https://arxiv.org/abs/2410.20297), 2024.
13. Gekhman Z, Yona G, Aharoni R, et al. Does Fine-Tuning LLMs on New Knowledge Encourage Hallucinations? *Proceedings of EMNLP*, 2024: 7765–7784. DOI: [10.18653/v1/2024.emnlp-main.444](https://doi.org/10.18653/v1/2024.emnlp-main.444).
14. Ovadia O, Brief M, Mishaeli M, Elisha O. Fine-Tuning or Retrieval? Comparing Knowledge Injection in LLMs. *Proceedings of EMNLP*, 2024: 237–250. DOI: [10.18653/v1/2024.emnlp-main.15](https://doi.org/10.18653/v1/2024.emnlp-main.15).
15. Soudani H, Kanoulas E, Hasibi F. Fine Tuning vs. Retrieval Augmented Generation for Less Popular Knowledge. *arXiv preprint* [arXiv:2403.01432](https://arxiv.org/abs/2403.01432), 2024.
16. Asai A, He J, Shao R, et al. Synthesizing scientific literature with retrieval-augmented language models. *Nature*, 2026, 650(8103): 857–863. DOI: [10.1038/s41586-025-10072-4](https://doi.org/10.1038/s41586-025-10072-4).
17. Aghaei A, Li L, Yang S, Wang S, Wang Y. Better Reasoning, Not Just Bigger Models: A Structure-Grounded Framework for Efficient and Reliable Inference. *arXiv preprint* [arXiv:2610.30611](https://arxiv.org/abs/2610.30611), 2026.
18. Belcak P, Heinrich G, Diao S, et al. Small Language Models are the Future of Agentic AI. *arXiv preprint* [arXiv:2506.02153](https://arxiv.org/abs/2506.02153), 2025.
19. Zhang X, Deng Y, Ren Z, Ng S K, Chua T S. Ask-before-Plan: Proactive Language Agents for Real-World Planning. *Findings of the Association for Computational Linguistics: EMNLP*, 2024（[arXiv:2406.12639](https://arxiv.org/abs/2406.12639)）.
20. Suri M, Mathur P, Lipka N, Dernoncourt F, Rossi R A, Manocha D. Structured Uncertainty-guided Clarification for LLM Agents. *Findings of the Association for Computational Linguistics: ACL*, 2026（[arXiv:2511.08798](https://arxiv.org/abs/2511.08798)）.
21. Liu et al. Lost in the Middle: How Language Models Use Long Contexts. *Transactions of the Association for Computational Linguistics (TACL)*, 2024, 12: 157–173.
22. Jaroslawicz D, Whiting B, Shah P, Maamari K. How Many Instructions Can LLMs Follow at Once? *arXiv preprint* [arXiv:2507.11538](https://arxiv.org/abs/2507.11538), 2025.
23. Liu X, Dong P, Hu X, Chu X. LongGenBench: Long-context Generation Benchmark. *Findings of the Association for Computational Linguistics: EMNLP*, 2024（[arXiv:2410.04199](https://arxiv.org/abs/2410.04199)）.
24. Awasthi B Y, Khaparde A. Benchmarking Small Language Models for Legal Retrieval-Augmented Generation: Structural Validity, Citation Compliance, and Inference Efficiency. *arXiv preprint* [arXiv:2612.01130](https://arxiv.org/abs/2612.01130), 2026.
25. Song Y. A Multi-Framework Comparison of Outline Stages in Long-Form Generation with LLMs. *arXiv preprint* [arXiv:2608.26177](https://arxiv.org/abs/2608.26177), 2026.
26. Jiménez Gutiérrez B, Shu Y, Gu Y, Yasunaga M, Su Y. HippoRAG: Neurobiologically Inspired Long-Term Memory for Large Language Models. *Advances in Neural Information Processing Systems (NeurIPS)*, 2024, 37（[arXiv:2405.14831](https://arxiv.org/abs/2405.14831)）.
27. Ju Y J, Lee S W. Citation-Closure Retrieval and Per-Rule Attribution for Real-World Regulatory Compliance Question Answering. *Proceedings of EMNLP*, 2026（[arXiv:2605.29742](https://arxiv.org/abs/2605.29742)）.
28. Gao T, Yen H, Yu J, Chen D. Enabling Large Language Models to Generate Text with Citations. *Proceedings of EMNLP*, 2023: 6465–6488. DOI: [10.18653/v1/2023.emnlp-main.398](https://doi.org/10.18653/v1/2023.emnlp-main.398).
29. Martin A, Van Durme B. Knowledge Pull Requests for Continual Document Authoring. *arXiv preprint* [arXiv:2609.26634](https://arxiv.org/abs/2609.26634), 2026.
30. Wang M H, Garg U, Davari R, et al. LEDGER: Scaling Agentic Document Editing with Dependency-aware Graph Retrieval. *Findings of the Association for Computational Linguistics: ACL*, 2026: 10614–10644. DOI: [10.18653/v1/2026.findings-acl.515](https://doi.org/10.18653/v1/2026.findings-acl.515).
31. Hayashi H, Venkit P N, Choubey P K, Wu C S. Redesigning and Auditing Deep Research Writing for Faithful Reports. *arXiv preprint* [arXiv:2608.28643](https://arxiv.org/abs/2608.28643), 2026.
32. Retinraj P D. When Facts Change, Which Decisions Break? Dependency-Aware Context Graphs for Agents. *arXiv preprint* [arXiv:2611.19859](https://arxiv.org/abs/2611.19859), 2026.
