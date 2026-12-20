# 面向多阶段方案文档的块级知识分类、约束子图检索与依赖感知选择性修订研究

## 一、题目

**面向多阶段方案文档的块级知识分类、约束子图检索与依赖感知选择性修订研究**

---

## 二、研究背景

在临床医疗、法律合规与软件工程等高约束任务中，方案文档通常按固定阶段顺序编制，并随需求或依据变化经历多轮演进。例如，临床诊疗与试验方案依次确认患者基线与入排标准、用药干预方案、随访处置与知情同意书；跨法域合规意见书依次确认业务边界与适用法域、义务条款映射、风险评估与整改措施；大型软件发布方案依次确认支持版本范围、依赖组件配置与升级回滚步骤。本文所称的**多阶段方案文档**即指此类文档，其具备三项共同结构特征：前序阶段包含经人工确认的硬约束，正文推导依赖带有主题类别、适用主体和时效条件的外部参考资料，后续章节复用前文结论并结合外部依据推出新安排。

面向此类知识密集型任务，检索增强生成（Retrieval-Augmented Generation, RAG）[1] 及其图谱扩展（GraphRAG）[2–5] 为结合外部非参数知识库生成长文本提供了基础框架。但高约束多阶段方案文档不仅要求文本流畅，还同时交织了**可归因文本生成**（要求每条陈述能被所引外部源文本在语义上蕴含）[6–7]、**数据溯源**（区分原文出处的“位置溯源”与推导依据的“原因溯源”）[8]、**上下文间知识冲突** [9] 以及软件工程中的**需求跟踪与变更影响分析** [10–12]。将大语言模型与多源知识图谱直接引入该类文档的全生命周期时，建库、检索与演化修订三个环节存在紧密耦合的技术难点：

1. **建库阶段的粒度失真与主体归属错判**。按主题类别和适用主体物理分库会割裂跨领域实体关联并抬高维护开销；合并为单一知识库后，单篇长文档往往横跨多个主题，且高频出现对他方规范、禁忌人群或对比方案的引述（例如临床指南对比不同年龄段或合并症人群标准、法域合规手册引述对比他国条款）。在不逐块调用高成本对话模型的前提下，直接继承文档级默认标签会掩盖块级差异；仅用常规稠密向量匹配短类别原型，既容易受对比客体词主导而发生主客体归属反转，又会因长文本块与短原型的余弦相似度整体偏低而导致固定融合阈值失效。
2. **检索阶段的跨源图谱串扰与位置溯源丢失**。多源文档合并构建的知识图谱虽然保留了实体与关系拓扑，但不同类别与适用主体共享大量高频通用概念节点（如医疗指南中的常见病症名、法律合规库中的“个人数据”与“违约责任”）。无约束的原生图检索容易经由这些共享枢纽混入异主体或异法域语料，引发上下文间知识冲突，且图谱节点或社区合并摘要会丢失原文块偏移，破坏位置溯源；反之，若退回纯文本块向量检索，实体与关系索引完全闲置，制约了多实体协同和跨阶段条件查询的召回能力。
3. **演化阶段的伪归因与变更后差异化修订缺失**。现有引用校验大多只检查引用编号是否存在于候选集合，未区分“编号有效、历史可溯、现行适用、语义蕴含”四项独立条件，仍会产生内容不符或主体错配的伪归因。更突出的是，当上游已确认要求变化或外部资料更新版本时（如新版临床指南调整特定肾功能人群给药上限、法规修订生效、软件支持版本范围升级），同一条外部依据在文档不同语境位置的处理方式并不相同：历史回顾须保留当时依据，结论未变的现行陈述只需替换引文，受影响的派生推论必须改写正文，依据缺失或冲突时则应交由人工裁决。按来源批量替换会误改无关内容，按字面搜索会漏掉无显式引文的隐式推论，整段重写又容易在无关区域引入回归改动。

本文讨论的主题类别与适用主体均属于检索和推理中的语义适用条件，不等同于系统的用户访问控制权限。针对上述三项耦合难点，本文以建库冻结的块级属性标签与原文块位置记录作为跨阶段接口，依次在建库分类、图谱检索与变更修订三个层面建立对应方法。

---

## 三、研究点一（建库层）：结构感知分块与块级混合知识分类

建库层面向多源异构长文档入库场景，输入为原始文档及粗粒度的文档级默认类别与默认适用主体，运行约束是不调用对话大模型逐块标注。研究目标是将文档切分为保留原文位置溯源的文本块，在块级准确推断主题类别与适用主体，并在低置信或冲突情形下执行拒识，控制入库错标向检索层传导。

**结构感知分块与嵌入缓存复用**。解析文档时剔除目录、页码和纯分隔符等版面噪声，依据显式文档排版结构切分文本块：表格块自动重复表头，正文优先按完整段落或完整句切分，将多级章节标题作为独立结构元数据挂载而不直接拼入正文，并记录跨段、跨页的精确字符偏移以支撑后续位置溯源。分类前冻结文本块正文与哈希标识；分类阶段批量计算的块嵌入按内容哈希缓存，供后续知识图谱构建阶段直接复用，减少重复向量计算。

**基于句法规则的引述剥离与主语归属判定**。针对适用主体标签，为消除他方引述从句与对比客体词对稠密向量的误导，采用确定性句法规则提取真实归属主语：先剔除句首明确标示为他方引述的从句（如“据海外判例记载”“参考某学会指南”），再在对比、对抗或对象指向类边界词之前截断客体部分，仅在核心主语片段的句首窗口内匹配归属词。判定遵循“明确实体归属优先于抽象角色词，抽象角色词优先于显式通用标识”的顺序：检出多主体冲突时直接拒判为未定状态；检出唯一明确实体归属或显式通用标识时施加硬约束，后续向量相似度仅作辅助参考，不能推翻该判定；缺乏主体证据时不默认归为通用。

**多原型独立语义共识与带拒识混合分类**。针对主题类别标签，借鉴多原型分类思想 [13–14]，为每个类别构建包含多条定义句与典型例句的多语言原型集合，取文本块与类内最相近的若干原型的余弦相似度均值，得到完全不混入规则票的独立语义预测。同时计算正文及无冲突章节标题的关键词规则预测，并结合温度缩放 [15] 与规则—语义融合，按规则预测与独立语义预测是否一致将样本路由至五种决策状态：二者一致且置信达标时直接接受（共识态）；二者冲突且语义满足高置信条件时以语义纠偏；冲突但未达纠偏条件而规则置信达标时保留规则；规则未命中而语义置信达标时由语义补盲；其余情况一律拒识，按配置回退至文档缺省并记录来源，或转入人工复核队列。针对长文本块与短原型间的相似度分布偏移，所有接受分支的阈值在独立校准集上统一标定，依托经典带拒识分类的风险—覆盖率权衡 [16–18] 拆分评估自动接受、缺省回退与人工复核三层结果；当独立文档簇规模充足时，可进一步引入有限样本统计风险控制协议（如 Learn then Test [19]）约束自动接受错误率。由于同一源文档内相邻文本块存在题材与术语相关性，校准与评估均以文档簇而非单个文本块为独立统计单元。

---

## 四、研究点二（检索层）：面向多源知识图谱的约束子图投影与纯度加权多跳检索

多源文档合并构建的知识图谱在底层表现为**文本块—实体图**（对应文献中的 Passage–Entity Graph [5]），同时包含文本块节点、实体节点、实体—实体关系边与实体—文本块关联边。虽然建库阶段为文本块冻结了类别与适用主体标签，但抽取出的实体与关系边仍跨类别、跨主体全局连通。检索层接收查询文本、目标属性约束（目标类别与允许的适用主体集合）以及前序已确认阶段的只读实体上下文，目标是在不重建分片图谱的前提下，保证输出证据的标签合规与原文块位置溯源，同时利用图拓扑提升多实体协同与跨阶段条件查询的召回。

**基于块级标签的动态约束子图投影**。查询时先按建库冻结的标签筛出满足目标属性约束的合法文本块集合，再读取实体和关系关联的源文本块列表，仅保留至少关联一个合法块的实体与关系边，动态投影出合法子图。图谱拓扑只用于计算扩展与排序信号，最终返回结果严格取自合法原始文本块及其原文字符偏移，不输出跨主体合并后的节点或社区摘要。该机制保证返回文本块的标签合规与位置溯源 [8] 完整，并阻断仅由域外文本建立的关系跳板；需说明的是，其真实语义隔离上限仍取决于上游块级分类质量，上游错标仍会传导至下游检索结果。

**基于条件纯度与节点特异性的受控图排序与多跳传播**。检索时仅对查询计算一次嵌入向量，与预计算的文本块、实体、关系三组向量分别求内积，不引入额外对话模型调用。为抑制跨类别、跨主体高频共享枢纽节点带来的噪声扩散，借鉴信息检索中的纯度与节点特异性思想 [4]，本文定义实体或关系在目标约束子集下的**条件纯度**（域内关联块数占全库总关联块数的比例），并与域内逆对数度数相乘作为综合权重。基于该权重设计两类递进打分算子以检验图传播相对受控混合检索的边际收益：一类将激活实体与关系沿域内关联边一次性线性投射回合法块（一跳融合）；另一类在合法子图上构造加权转移矩阵，执行个性化 PageRank（PPR）[4–5, 20] 多跳游走，并将前序已确认阶段提取的只读实体（如软件方案已确认的目标运行环境版本、临床方案已确认的患者合并症）纳入重启种子分布以利用跨类共现，最终读出仍严格限定在合法块集合内。由于条件纯度分母包含全库关联数，域外文档增删可能影响域内排序，框架同步保留仅依赖域内度数的对照变体，用于权衡降噪收益与外部扰动敏感性。

在两级检索系统集成中，该约束子图检索器作为快检索验证层之外的深层补检通道，可结合按“（来源标识，必填信息槽位）”联合去重后的上下文充分性与子主题覆盖判定 [21–22] 按需触发，并承接研究点三的缺证定向回调补检。

---

## 五、研究点三（演化修订层）：面向约束与证据变更的双路依赖传播与选择性修订

多阶段方案文档的每一步正文同时受三类边界约束：用户当前及前序已确认的结构化硬约束、前序已确认正文、带版本与适用条件的外部证据快照。当已确认要求变化或外部参考资料更新时（例如新版临床指南针对轻度肾损人群下调某药日上限、正常人群保持不变且孕妇剂量待补充，或软件架构师升级已确认的目标运行环境版本），同一外部依据在文档不同语境位置往往需要截然不同的处理。本层目标是在严禁篡改用户已确认要求的前提下，沿显式依赖准确识别受影响断言位置，执行最小充分修订，并防止局部改写伤及无关段落或丢失必答事实。

**基于原子事实分解与双路溯源的依赖图建模**。通过原子事实分解 [23] 将文档切分为按位置定位的最小可核验断言（同一句同时含客观事实与派生推论时拆开定位），标明其语境角色（历史记录、现行事实、派生结论、合理假设），并与受保护的用户硬约束、外部证据快照及自然段落区间共同构成显式依赖图。参照数据溯源 [8] 与真值维护系统（TMS）[24] 思想，将依赖边显式拆为两条解耦路径：对应位置溯源（Where-Provenance）的**引文沿用边**，记录断言直接引用或继承前文的证据来源；对应原因溯源（Why-Provenance）的**结论推导边**，记录结论所依赖的硬约束、事实前提和前序结论，并区分合取联合支撑（AND）与可替代支撑（OR）。

**双入口变更检测、双路传播与两级核验判定**。变更检测分别比对新旧结构化要求差异与外部证据的内容、适用条件及替代关系差异（仅更换版本号不直接等同于事实更新）。传播按边类型分流：若仅原引文失效而事实值未变，只沿引文沿用边检查后续引文位置，不强制改写依赖该事实值的下游结论；若事实值、适用条件或已确认要求变更，则沿结论推导边追溯所有下游结论（包括未带显式引用标记的隐式推论），遇独立且仍有效的 OR 替代支撑即终止传播；若上游前提处于未决态且无替代支撑，下游结论联动标为未决。对传播命中的候选断言执行两级核验，将“编号有效、历史可溯、现行适用、语义支持”分开判定：第一级为零模型开销的确定性规则与引用完整性校验 [25]，拦截跨阶段实体或资源集合不一致、引用版本与时效失效、主体属性错配及必填要求遗漏；第二级调用轻量自然语言推理（NLI）事实验证器 [26–27]，按支持、矛盾、证据不足三类语义判定适用证据与前提能否共同蕴含完整陈述，严守“证据不足不等于已证伪”的边界。

**四动作选择性修订与局部补丁验收**。结合双路传播路径、断言语境与两级核验结果，参照选择性修订与保真编辑脉络 [28–30]，对每个受影响断言位置独立选择四种最小充分动作之一：

* **`KEEP`（原样保留）**：内容与当前要求相容且原有支持仍有效（包括引用当时依据的历史病程或历史交易回顾），正文与引文均不修改；
* **`RECITE`（仅换引文）**：正文陈述仍成立，原引文失效但存在等价的现行适用支持，只替换引文，正文逐字保持；
* **`REVISE`（局部修订）**：旧正文与新要求或现行适用证据冲突，且更正内容明确、无需代替用户作新决策，修改对应陈述与引文并复查下游推论；
* **`REVIEW`（人工裁决）**：适用时效不明、关键前提缺失、有效证据相互冲突，或修正必须改动受保护的用户要求，输出差异与待核说明交由人工处理，不强行改写。

若核验诊断为证据缺失，仅针对缺证断言回调研究点二在限定属性约束内定向补检。对判定为 `RECITE` 或 `REVISE` 的目标区间生成局部补丁后重新执行两级核验；补丁必须同时满足三项验收条件方可接受：加权违约得分严格下降、零新增第一级规则违约、必答事实召回率不降级，以此防止通过删去必答信息或争议句来压低违约数。超过重试上限仍未通过时，保留上一已持久化有效版本并返回结构化诊断单。作为工程闭环扩展，仅将核验通过且经人工显式确认的正文中实际忠实引用的证据，附带原始版本与块标识异步写入待审快检索池（经人工批准后再计入可靠命中），未决项与未确认草稿不进入该链路。

---

## 六、核心参考文献

1. Lewis P, Perez E, Piktus A, et al. Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks. *Advances in Neural Information Processing Systems (NeurIPS)*, 2020.
2. Edge D, Trinh H, Cheng N, et al. From Local to Global: A Graph RAG Approach to Query-Focused Summarization. *arXiv:2404.16130*, 2024.
3. Guo Z, Xia L, Yu Y, et al. LightRAG: Simple and Fast Retrieval-Augmented Generation. *Findings of the Association for Computational Linguistics: EMNLP*, 2025.
4. Gutiérrez B J, Shu Y, Gu Y, et al. HippoRAG: Neurobiologically Inspired Long-Term Memory for Large Language Models. *Advances in Neural Information Processing Systems (NeurIPS)*, 2024.
5. Gutiérrez B J, Shu Y, Qi W, et al. From RAG to Memory: Non-Parametric Continual Learning for Large Language Models. *International Conference on Machine Learning (ICML)*, 2025.
6. Rashkin H, Nikolaev V, Lamm M, et al. Measuring Attribution in Natural Language Generation Models. *Computational Linguistics*, 2023, 49(4): 777–840.
7. Gao T, Yen H, Yu J, Chen D. Enabling Large Language Models to Generate Text with Citations. *Proceedings of EMNLP*, 2023.
8. Buneman P, Khanna S, Tan W C. Why and Where: A Characterization of Data Provenance. *Proceedings of the 8th International Conference on Database Theory (ICDT)*, 2001.
9. Xu R, Qi Z, Guo Z, et al. Knowledge Conflicts for LLMs: A Survey. *Proceedings of EMNLP*, 2024: 8541–8565.
10. Gotel O C Z, Finkelstein A C W. An Analysis of the Requirements Traceability Problem. *Proceedings of IEEE International Conference on Requirements Engineering*, 1994.
11. Bohner S A, Arnold R S. *Software Change Impact Analysis*. IEEE Computer Society Press, 1996.
12. 李引, 李娟, 李明树. 动态需求跟踪方法及跟踪精度问题研究. *软件学报*, 2009, 20(2): 177–192.
13. Snell J, Swersky K, Zemel R. Prototypical Networks for Few-Shot Learning. *Advances in Neural Information Processing Systems (NeurIPS)*, 2017.
14. Allen K R, Shelhamer E, Shin H, Tenenbaum J B. Infinite Mixture Prototypes for Few-Shot Learning. *International Conference on Machine Learning (ICML)*, 2019.
15. Guo C, Pleiss G, Sun Y, Weinberger K Q. On Calibration of Modern Neural Networks. *International Conference on Machine Learning (ICML)*, 2017.
16. Chow C K. On Optimum Recognition Error and Reject Tradeoff. *IEEE Transactions on Information Theory*, 1970, 16(1): 41–46.
17. El-Yaniv R, Wiener Y. On the Foundations of Noise-Free Selective Classification. *Journal of Machine Learning Research (JMLR)*, 2010, 11: 1605–1641.
18. Geifman Y, El-Yaniv R. Selective Classification for Deep Neural Networks. *Advances in Neural Information Processing Systems (NeurIPS)*, 2017.
19. Angelopoulos A N, Bates S, Candès E J, et al. Learn then Test: Calibrating Predictive Algorithms to Achieve Risk Control. *arXiv:2110.01052*, 2021.
20. Haveliwala T H. Topic-Sensitive PageRank: A Context-Sensitive Ranking Algorithm for Web Search. *IEEE Transactions on Knowledge and Data Engineering (TKDE)*, 2003, 15(4): 784–796 (originally in *WWW*, 2002).
21. Clarke C L A, Kolla M, Cormack G V, et al. Novelty and Diversity in Information Retrieval Evaluation. *Proceedings of ACM SIGIR*, 2008.
22. Joren H, et al. Sufficient Context: A New Lens on Retrieval-Augmented Generation Systems. *International Conference on Learning Representations (ICLR)*, 2025.
23. Min S, Krishna K, Lyu X, et al. FActScore: Fine-grained Atomic Evaluation of Factual Precision in Long Form Text Generation. *Proceedings of EMNLP*, 2023.
24. Doyle J. A Truth Maintenance System. *Artificial Intelligence*, 1979, 12(3): 231–272.
25. Date C J. Referential Integrity. *Proceedings of the 7th International Conference on Very Large Data Bases (VLDB)*, 1981.
26. Thorne J, Vlachos A, Christodoulopoulos C, Mittal A. FEVER: a Large-scale Dataset for Fact Extraction and VERification. *Proceedings of NAACL-HLT*, 2018: 809–819.
27. Tang L, Laban P, Durrett G. MiniCheck: Efficient Fact-Checking of LLMs on Grounding Documents. *Proceedings of EMNLP*, 2024.
28. Fermé E L, Hansson S O. Selective Revision. *Studia Logica*, 1999, 63(3): 331–342.
29. Gao L, Dai Z, Pasupat P, et al. RARR: Researching and Revising What Language Models Say, Using Language Models. *Proceedings of ACL*, 2023.
30. Petroni F, Broscheit S, Piktus A, et al. Improving Wikipedia Verifiability with AI. *Nature Machine Intelligence*, 2023, 5: 1142–1148.
