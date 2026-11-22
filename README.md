# Scenario

军事想定工作区：按背景、编成、任务和定稿四步生成、确认并恢复想定。

新版创建流程在四步工作区前提供独立的“任务概述”入口。用户可以先用自然语言描述任务，由服务端提取有原文依据的信息并预填背景、编成和任务草稿；未提及的必填项仍需手工补充。概述分析不会生成正文、确认步骤或调用知识检索，也可以选择“暂不分析，直接填写”。旧项目和旧的 `{title}` 创建请求继续沿用原入口。

## 快速开始

要求 Windows PowerShell、Conda 和 Python 3.11/3.12。

```powershell
conda create --prefix .\.venv python=3.12 pip -y
conda activate .\.venv
python -m pip install -r requirements.txt
```

模型、LightRAG 和可选地址 Provider 只从服务端环境变量读取密钥：

```powershell
$env:DASHSCOPE_API_KEY = "<your-key>"
# 使用 OpenAI 官方服务时，另行配置对应密钥：
# $env:OPENAI_API_KEY = "<your-openai-key>"
```

所有模型统一在 `src/config/models.yml` 中定义：`chat_model` 用于正文、LightRAG 检索/建图和离线中文化，`mini_model` 用于概述分析、推荐、地点总结、知识沉淀及反馈总结，`embedding_model` 用于 Chroma 和全部 LightRAG 向量化：

```yaml
chat_model:
  model_name: kimi-k3
  base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
  api_key_env: DASHSCOPE_API_KEY

mini_model:
  model_name: kimi-k3
  base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
  api_key_env: DASHSCOPE_API_KEY

embedding_model:
  model_name: text-embedding-v4
  base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
  api_key_env: DASHSCOPE_API_KEY
  dimensions: 1024
  max_token_size: 2048
```

三个模型统一使用 OpenAI 兼容接口，不再配置 `backend`。`api_key_env` 只保存密钥环境变量名称，各角色可以使用不同变量。`base_url` 可省略，或填 `null`、空字符串、纯空格，均沿用 SDK 默认地址/环境配置；非空时必须为 HTTP/HTTPS 地址。连接百炼时使用 `/compatible-mode/v1` 地址；OpenAI 官方服务可使用 `base_url: null`、`api_key_env: OPENAI_API_KEY`。配置和密钥修改后重启生效。

模型按角色按需初始化并缓存，密钥分别读取各自的环境变量。`src/config/rag.yml` 仅管理检索、沉淀和去重参数，不包含模型定义或引用。LightRAG、统一资料导入和离线中文化直接使用 `models.yml` 的 `chat_model`、`embedding_model`，两者可使用不同地址和密钥；向量维度与单次 token 上限分别由 `dimensions`、`max_token_size` 指定。统一资料导入允许更换向量模型、地址、维度或 token 上限后继续原批次：模型或维度变化时，在工作副本重算文本块、实体和关系向量；仅改地址或 token 上限时复用已有向量。地址迁移按同名同版本模型处理，若实际模型或版本不同，应使用不同模型名触发重算。旧七库及 Chroma 不随此操作迁移，仍须另建索引或校验兼容性。

不调用生成接口时，健康检查、工作流页面和知识库管理不需要有效模型密钥。

任务概述分析复用同一模型配置，仅在调用分析接口时要求模型可用。其超时、输入长度、温度、结构修复次数和提示词版本位于 `src/config/mission_brief.yml`；提取提示词位于 `src/prompts/mission_brief_prompt.txt`。模型不可用或分析失败时，项目和手工填写流程仍可使用。

## 任务概述与草稿

新版前端创建项目时发送 `start_with_brief=true`，并使用下列服务端持久化接口：

- `GET/PUT /api/scenarios/{id}/mission-brief`：读取或保存概述及跳过状态。
- `POST /api/scenarios/{id}/mission-brief/analyze`：分析已保存版本，只返回结构化结果。
- `POST /api/scenarios/{id}/mission-brief/apply`：按版本检查和字段来源规则，原子应用到三个步骤草稿。
- `GET/PUT /api/scenarios/{id}/steps/{step}/draft`：读取或保存背景、编成、任务的部分草稿。

草稿与正式输入、正文版本分层保存。自动预填字段保留原文证据；用户手填、明确清空和旧项目输入默认受保护。页面会防抖保存草稿，但只有“保存输入”通过完整校验后才更新正式输入并触发现有的确认失效规则。存在未提交草稿时，服务端拒绝生成、修订、确认和定稿，避免旧正文与当前输入不一致。

## 数据库迁移

默认数据库为 `src/lw_db/chat_history.db`。开发和测试请始终使用副本：

```powershell
$env:SCENARIO_DB_PATH = "$env:TEMP\scenario-development.db"
Copy-Item .\src\lw_db\chat_history.db "$env:TEMP\scenario-development.db"
python .\scripts\validate_migration.py "$env:TEMP\scenario-development.db"
```

迁移会创建或升级场景工作流表，包括概述、分析记录和部分草稿表，并将旧 `conversations`、`task_configs` 中可用的背景、编成、任务文本复制为版本 1。旧表和消息不会删除，迁移标记保证重复运行不会产生重复场景或版本。真实数据库操作前先停止服务并保留带时间戳备份，详见 [docs/RUNBOOK.md](docs/RUNBOOK.md)。

## 正文引用与来源文本块

背景、编成、任务、定稿及其修订支持正文引用编号。点击编号或正文下方的“参考文本块”，可在右侧抽屉查看完整文本及生成时记录的文件名、定位、发布版本、块 ID、原始来源 ID、相关度、审核状态和其他已有元数据。移动端使用全宽面板；Escape 或关闭按钮返回正文。

引用来自实际提供给 Agent 的检索文本或已确认版本来源。原文块、沉淀摘要和经验反馈分别标明类型；缺失字段显示“未提供”，不会反向补造原始出处。引用校验确认来源属于可用集合，不代表自动完成事实或语义核验。正文中的无效引用显示“〔来源未核验〕”，正文继续保留；没有有效引用时页面明确说明。仅实际引用的文本块进入文末列表和当前版本来源。

来源全文和元数据随正文保存在原有 `sources_json` 中，无新增数据库迁移。刷新、修订和定稿均沿用版本快照，后续知识修改、删除或统一库版本清理不改变历史快照；旧版本未记录完整来源的情况会明确显示。快照会增加场景 SQLite 的体积，包含在原有数据库备份中。此功能不增加推荐结果、旧聊天接口的引用展示，也不提供上传原文追查或历史来源回填。

独立引用提示词为 `src/prompts/citation_prompt.txt`。知识工具在供模型读取的结果中添加 `citation_id`，并以结构化工具产物传递完整来源；模型使用 `[[cite:来源ID]]`，服务端按首次出现顺序转为 `[1](#source-来源ID)` 等 Markdown 链接。NDJSON `source` 事件携带候选来源，`done.sources` 返回实际引用且带 `citation_number` 的最终快照；场景 `current_sources` 和版本接口使用相同结构。客户端应以 `done.sources` 或持久化版本为准，不将全部候选当作实际引用。

## 分级知识检索

`src/config/rag.yml` 的 `retrieval` 配置控制普通 Chroma 优先检索：

- `score_threshold`：普通结果最低相关度。
- `standard_top_k`：普通库候选数量。
- `lightrag_top_k`：回退统一库时返回的文本块数量，沿用原配置键。
- `minimum_verified_hits`：无需回退所需的已审核命中数。

普通结果包含类别、层级、阵营、来源、来源 ID、审核状态和内容哈希。低分、空结果或已审核命中不足时，从 `SCENARIO_UNIFIED_RAG_ROOT` 的当前已发布统一库检索文本块向量。背景、编成、武器、任务分别按类别筛选，战法映射到 task；红/蓝查询包含本方和 shared，跨阵营查询包含红、蓝和 shared，unknown 不进入 Agent 上下文。每次查询固定一个 revision，后续发布或回退在下一次查询生效。

结果保留发布版本、块 ID、原文件名、导入 ID、定位和内容哈希，分类确认不等于事实审核。统一库回退结果异步进入有界沉淀队列，总结、去重后写入 Chroma，默认 `verified=false`；队列或模型失败不会影响当前检索。查询只读取已发布文件，不初始化 LightRAG 存储或写入版本目录；不使用未发布工作副本，也不运行共享图的无分类检索。向量模型或维度与发布版本不一致时明确报错。未配置或尚无发布版本时，不会回退旧七库。

沉淀由 `src/config/rag.yml` 的 `knowledge_deposition` 控制。回退内容按原类别和阵营进入 Chroma 对应集合，shared 沉淀为 all；战法推荐和红蓝目标推荐以结构化结果直接进入战法库或任务流程库。自动沉淀内容仍需人工批准后才计入可靠命中数，反馈知识库不参与自动沉淀。

旧七个 LightRAG 目录已原地封存，默认 Agent 和图谱不再接入，数据不搬迁、不删除，也不自动合并到统一库。封存范围和历史只读查阅方式见 [旧七库封存说明](docs/LEGACY_KNOWLEDGE_ARCHIVE.md)。已有 Chroma 知识及独立反馈集合继续保留。

知识库管理页支持查看来源、层级、审核状态和批准条目。反馈内容独立写入 `feedback` 集合，不与事实知识混存。

## 启动与检查

```powershell
conda activate .\.venv
python -m uvicorn main:app --app-dir src --host 127.0.0.1 --port 8000
```

- 页面：[http://127.0.0.1:8000/static/new_new.html](http://127.0.0.1:8000/static/new_new.html)
- 健康检查：[http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)

旧 `/api/chat` 接口仍保留以兼容已有调用，并标记为弃用；新页面使用 `/api/scenarios` 工作流接口。

## 后端结构与生命周期

`src/main.py` 保留 Uvicorn 入口，`src/application.py` 统一装配路由、异常处理、静态资源和生命周期。旧会话及装备接口位于 `src/api/legacy_routes.py`；知识管理路由只负责 HTTP 适配，去重、元数据和审核规则位于 `src/services/knowledge_service.py`。

生成模型适配位于 `src/agents/scenario_generator.py`，旧聊天适配位于 `src/agents/legacy_chat.py`；两者通过 `src/agents/runtime.py` 共用按需创建的 Agent 和消息流。知识管理、检索与沉淀通过 `retrieval_registry.get_store()` 共用 Chroma 实例，反馈集合独立。提示词统一使用 `load_prompt(name)` 按 `prompts.yml` 读取。

已移除无调用的旧 LangGraph 流程、同步会话存储、百科采集脚本、旧七库读写封装、未使用的 Chroma 文档导入/无分类查询方法和 `/api/test` 模拟流接口；旧七库数据及历史图谱只读查看保留。`/api/chat` 继续兼容 `thinking/content` NDJSON，阶段提示直接发送，不再添加人为逐字延迟。模块职责和阅读顺序见 [后端结构说明](docs/BACKEND.md)。

导入入口不会创建 Agent、模型或打开知识存储；实际启动仍会运行原有沉淀服务，开发隔离要求见运行手册。启动失败或某项资源关闭失败时，其余已获得的资源仍会清理。知识管理中的同步存储调用通过有界线程池执行，同一应用中的新增请求串行完成去重检查与写入。

测试完整应用可调用 `application.create_app(lifespan=...)`，注入使用临时数据库和服务替身的生命周期；该工厂本身不会隔离默认 Chroma、LightRAG 或进程级检索单例。

## 测试

```powershell
conda run -n test python -m pytest -q
conda run -n test python -m compileall -q src
conda run -n test python -m pip check
```

测试采用最小核心回归集：保留四步生成与定稿、版本冲突与失效、生成幂等及中断恢复、草稿防覆盖、迁移与事务回滚、检索与审核隔离、资料解析及安全发布。相同行为优先由 API 流程覆盖，单元测试补足并发、数据保护和失败恢复。删除辅助缓存、日志配置、文案/样式和历史检查点变体测试，参数化只保留不同业务分支的代表输入。

前端必要检查集中在 `test_frontend_contract.py`，验证本地资源、关键入口和 Markdown 清洗，并自动调用 `tests/frontend/knowledge_import.test.cjs` 的交互测试。交互测试需要 Node.js；未安装时 pytest 会明确跳过该项。布局与完整页面操作仍需浏览器检查。

测试不调用真实地址服务、模型或 LightRAG 网络接口；相关依赖均通过替身或临时数据库验证。生成和检索日志包含 `scenario_id`、`step`、`request_id`、耗时、普通命中数和 LightRAG 回退率，日志处理器会脱敏 API key、token 和 bearer 值。

应用日志配置位于 `src/config/logging.yml`：默认写入仓库根目录的 `logs/scenario_agent.log`，达到 10 MiB 时轮转，最多保留 5 个轮转文件。可用 `SCENARIO_LOG_DIR`、`SCENARIO_LOG_LEVEL` 覆盖目录和级别，或用 `SCENARIO_LOG_CONFIG` 指向完整配置。正文、异常链及堆栈中的凭据统一脱敏，知识写入/查询只记录类别、长度与数量；原有按时间命名的日志保留。配置修改后重启生效，详见 [日志配置与排查](docs/RUNBOOK.md#日志配置与排查)。

## 知识图谱（只读）

顶部“知识图谱”与工作区、知识库管理同级，首次进入才读取当前源。默认仅展示统一库的当前发布版本；图来自 GraphML，向量记录总数来自同源 `vdb_chunks.json`、`vdb_entities.json`、`vdb_relationships.json` 的合法 `data` 记录之和，独立展示文本块向量、实体向量、关系向量及完整图节点/关系数。缺失组件显示未知，不能将普通 Chroma 列表长度作为这些统计。

接口前缀 `/api/knowledge-graph`，支持源能力、统计、完整源名称搜索、有界概览/1–2 跳邻域及节点/关系详情；均为 GET，不要求模型密钥。页面使用本地 Cytoscape.js 3.30.4，许可证随资源保存。切换页面保留工作区状态；scope 选择仅筛选向量统计，不裁剪共享图。

关系标签优先使用 LightRAG 原生 `keywords`；关键词缺失或仅含空白时，兼容外部图谱的 `relation_type`，均不可用才显示“关联”。标签最多200字符，详情保留关键词和关系描述。已有图谱无需重新生成，重启服务后点击图谱刷新即可读取新标签。

`src/config/knowledge_graph.yml` 仅控制可视化，默认 `mode: unified`。生产图谱与 Agent 通过 `SCENARIO_UNIFIED_RAG_ROOT` 读取同一发布指针。管理员也可通过本地配置的 `unified_source.working_dir` 查阅静态文件库，但此设置不会改变 Agent 检索目录。未配置目录不会创建库或回退七库。详细契约见 [运行手册](docs/RUNBOOK.md#知识图谱只读操作)及 [原只读图谱验收记录](docs/KNOWLEDGE_GRAPH_VALIDATION.md)。

图结构与向量统计分别读取、缓存；图展示、搜索及详情不等待向量统计。向量 JSON 使用 `ijson` 逐条校验计数，不解码矩阵；冷读取预算默认60秒。已发布版本按 revision 复用缓存，发布或回退后自动失效；外部静态目录按30秒 TTL 检查，文件身份未变化则复用解析结果。手动刷新会核对文件变化，不必重新解析未变化的大文件。

## 统一 LightRAG 资料导入

开发依赖固定 `lightrag-hku==1.5.7`，本机使用 Conda `test`。图谱页新增“导入资料”和“导入记录”。支持 Markdown、文字层 PDF、DOCX；先上传，再逐文件选择规则与语义联合分类或整份指定分类。两种模式均必须指定一个 `category`（environment/formation/weapon/task）和一个 `side`（red/blue/shared/unknown）。规则模式逐块判断，无法确定的字段分别使用该文件的缺省值；整份指定模式所有块继承所选分类。部分 PDF 提取或“全部先预览”会暂停复核。分类确认不等于事实审核。

网页端 AI 的整份文档提示词见 [knowledge_classification_prompt.txt](src/prompts/knowledge_classification_prompt.txt)。将提示词与文档一起交给网页端 AI，得到只含两个单值字符串的 JSON，例如 `{"category":"formation","side":"red"}`，再填入导入页的缺省类别和阵营。自动分类结合规则与 embedding 原型，不调用对话模型；向量服务不可用时降级规则分类。建图的实体/关系抽取仍需对话模型。

规则分类支持中文、英文及中英混合内容，包括常见英文类别词、复数、国家名称及 red/blue forces；英文短语忽略大小写，允许空白、换行或连字符分隔。英文资料不会仅因语言被归为 blue，仍按明确主体判断阵营；规则证据不足时由语义相似度补充，最终无法确定的字段分别使用文件缺省值。词表与门槛在 `src/config/knowledge_import.yml` 的 `classification_rules` 中配置，调整后重启生效；未发布的旧批次可用“用当前规则重新分析”应用新规则，已发布版本保持原样。

服务端必须显式设置 `SCENARIO_UNIFIED_RAG_ROOT`，未配置时导入不可用。它与 `SCENARIO_DB_PATH` 分别隔离知识导入库与场景库。开发请使用新临时目录；**主应用启动仍有原有 Chroma 生命周期，单设这两个变量不能隔离旧检索链**。浏览器开发验证使用独立脚本：

```powershell
conda run -n test python scripts/check_knowledge_import.py
# http://127.0.0.1:8767/static/new_new.html
```

该脚本不导入 main、不打开旧七库或用户 SQLite，使用临时目录、模拟模型及真实 LightRAG 文件存储。独立容量验证：`conda run -n test python scripts/check_import_capacity.py`。

新库只在文本块保存两个单值分类 `category/side`；共享图保留来源块引用。确认后的块通过显式 C 回调原样消费，普通 `ainsert` 和弃用自定义块入口均不用于正式导入。整个批次在工作副本构建和校验，成功后原子更新完整版本指针。发布后图谱和 Agent 后续检索使用新版本；在途查询继续使用原版本。

实体/关系抽取、提示词、解析、补充抽取、图合并和缓存使用 LightRAG 1.5.7 原生流程，语言及类型指引通过原生 `addon_params` 配置。应用仅通过 C 回调消费已确认的冻结块，并在文本块及块向量中保存 `category/side`；不覆盖抽取响应格式、不追加端点校验或改写模型返回的实体名称。模型回调原样转发参数和响应，仅记录调用次数。批次检查点、来源对账、工作副本及原子发布机制保留。

抽取模式和补充抽取次数采用 LightRAG 原生默认值及其环境设置（默认文本模式、最多一次补充抽取；`ENTITY_EXTRACTION_USE_JSON`、`MAX_GLEANING` 可由管理员配置）。模型配置统一使用 `src/config/models.yml`，不再要求支持项目自定义的严格 JSON Schema。关系端点缺少独立实体记录时交由原生合并处理，可能生成 `UNKNOWN` 类型的端点节点；同名实体也按原生规则合并。已有发布图谱不会自动重算，真实模型输出质量仍需检查。

`src/config/knowledge_import.yml` 的 `lightrag_language: Chinese` 覆盖实体名称、实体类型、实体描述、关系两端名称、关系关键词/展示标签、关系描述及合并摘要。统一导入与旧七库共用此设置；默认中文，显式传给原生 `addon_params.language`，优先于 `SUMMARY_LANGUAGE`。中文模式额外通过原生 `entity_types_guidance` 注入 `src/prompts/knowledge_graph_language_prompt.txt`，类型值来自 `lightrag_entity_types_zh` 配置；文本/JSON模式的首次及补充抽取均生效。图谱显示对原生 `UNKNOWN` 等英文类型采用同一配置映射，已有展示译名优先。切换English时使用原生类型指引和原类型显示。

修改后重启服务，只影响后续抽取和总结，不强制检查模型必须返回中文。专有名称、型号、缩写、数字、ID、来源引用及结构键保留其必要原值；中文配置不改写这些技术标识。输出语言及完整类型指引保存为统一导入的 `extraction_language/extraction_language_options` 快照，语言、类型映射、提示词变化或旧批次缺少新指引时不能复用旧抽取检查点，应使用“用当前规则重新分析”，保留原批次。已发布的英文图谱不会自动翻译，追加资料也不会重算全部历史节点。

已有发布统一库可使用 `scripts/localize_unified_knowledge.py` 离线中文化：停止应用及独立读写任务，显式设置统一根目录后运行 `conda run --no-capture-output -n test python scripts/localize_unified_knowledge.py --publish`。工具先核验并完整备份根目录，再在独立副本翻译节点/关系描述及关系关键词，同步重算实体/关系向量和 Nano 检索矩阵，最后原子发布新版本。原文、块向量、实体名称、来源、历史英文版本和原始模型缓存保留。失败后用输出的新版本 ID 加 `--resume rev_完整ID --publish` 续接。详细备份、恢复限制及回退见运行手册的“已发布图谱离线中文化”。

名称与类型的展示汉化使用同一工具的 `--display-only --publish`，适用于已完成描述汉化的版本。它补充 GraphML 的 `display_label/entity_type_label`，画布、图例、搜索列表和详情统一显示中文；搜索同时支持中文展示名和原英文名。原生实体名称、类型、ID、关系端点和全部向量保持不变，纯型号/缩写（含版本号）允许保留原样。后续新增实体需按需要再次补译展示字段。

抽取契约已切换为 `lightrag-native-1.5.7-v1`；重启服务后，对旧失败批次使用“用当前规则重新分析”创建新批次，保留原件和旧检查点。历史严格 Schema 配置/校验模块留作旧实现记录，当前导入不加载。

失败/取消任务可从历史直接恢复，重传同字节文件也可找回原批次。配置不兼容、检查点丢失或期间已有新版本发布时明确拒绝续接。接口、配额、运维和实际覆盖范围见 [运行手册](docs/RUNBOOK.md#统一资料导入运维)及 [统一导入验证记录](docs/UNIFIED_IMPORT_VALIDATION.md)。

新批次保存处理配置快照，调整容量、队列、超时、并发或保留天数不再使检查点失效；解析、分块、分类、抽取协议及契约仍须兼容。更换抽取 LLM 名称或其 OpenAI 兼容服务地址，以及更换向量模型、向量地址、维度或 token 上限，在分类已冻结后可继续原批次，复用原件、分类、冻结块和已完成抽取；未冻结且已完成部分语义分类时，向量空间变化需重新分析。向量模型身份和维度一致时复用旧向量，仅改地址或 token 上限不触发重算；模型、维度或其他影响向量空间的参数变化，或旧向量身份无法确认时，在工作副本重算三类向量，包括从基线继承的历史记录。同维度换模型仍会重算。完成的向量文件按摘要记录进度，中断后可恢复；迁移中仅改地址或 token 上限也保留已完成文件，继续处理其余文件。全部完成并验证后原子发布，旧发布版本及原处理快照保持不变。若指针切换前已生成不可变候选，仅在向量空间变化时复制为新 revision 重算；只改地址或 token 上限可直接沿用原候选。实际正文超出模型输入上限仍会失败并保留检查点，不截断正文。图谱清理和合并仍由 LightRAG 原生恢复流程完成。历史工作副本可复用已链接的原生完整抽取缓存；旧重试已删除关联时，通过原生提示词及历史消息的完整缓存命中恢复完成块，不调用模型、不改写原缓存模型身份。只有初次响应、补充抽取失败或输出截断的块不标为完成。仅保存旧全配置哈希的历史批次继续严格校验，无法核实其他处理规则一致时使用“用当前规则重新分析”，保留原批次。

标题只保留为章节上下文，纯标题、明确页码、目录页码条目和分隔符自动过滤，不进入人工复核；短事实、表格和公式仍保留。正文优先按完整段落打包，超长段落按完整句子切分，句末标点留在前句，不使用逐字符截断。规则分类使用可配置的类别关键词、明确主体与章节/来源上下文，中国主体为 red，已识别的外国主体为 blue，明确通用标记为 shared；缺少国名不会直接判为 shared，混合主体或证据不足使用缺省阵营。

分类不再请求模型细分，保留现有正文分块、哈希与定位，混合块使用缺省值；建议混合资料全部先预览。规则参数位于 `src/config/knowledge_import.yml` 的 `classification_rules`。规则升级后，旧失败批次可点“用当前规则重新分析”，复用原件创建新批次；旧自动模式缺少分类设置时须补齐缺省值，再点“开始导入”。旧块及人工修改保留。相同规则下点“继续自动处理”才会复用已完成的检查点。重复上传提示仅用于查看历史，当前上传不会复用历史分块。

新批次在分类前完成最终分块，目标和上限均为 1200 token；向量模型输入上限更小时取更小值。Markdown 同一一级章节内相邻正文先打包，表格和一级章节变化作为边界，保留完整段落/句子及 `location.segments` 来源定位。分类后不再合并或改写正文，`chunk_packing` 默认关闭，仅兼容历史批次。采用新分块规则须创建重新分析批次，旧块、人工修改和发布版本保留。

`classification_semantic` 配置双语多原型及融合门槛。每类取最高两个原型余弦相似度的均值，再与规则证据按 0.7/0.3 融合；覆盖原规则结论须满足更高门槛。类别、阵营独立回退；明确国家归属、通用标记及混合主体拒判仍约束阵营，不能仅凭相似度创造所属。预览显示规则、相似度、领先差距及得分；这些得分不是经过校准的正确概率，初始门槛仍须用人工标注样本验证。

最终正文向量在分类时按批计算，保存到该批次上传目录的 `embedding_cache`，LightRAG 原生向量回调读取同一精确输入的缓存；人工改分类不重算正文向量。原型向量另存统一根目录 `classification_prototypes`，不进入知识索引。缓存校验模型身份、维度、正文哈希及数值；换模型或正文变化时重算。清理批次缓存同时清理正文向量缓存。尚未冻结的部分分类不允许混用新旧向量空间；已冻结分类保留，后续索引迁移继续按原有机制执行。

导入详情显示历史批次的合并统计、本次建图回调数、抽取复用、向量缓存命中/新提交输入数、耗时和供应商报告的 LLM token。向量输入数包含实体和关系，不代表正文被重复计算。供应商未完整返回用量时显示未知，部分已报告用量只用于诊断；这些统计不包括 embedding token，也不等同于供应商账单。历史合并效果对照见运行手册的“最终分块与向量复用”。

单个 GraphML 或向量 JSON 的默认读取预算为1024 MiB，导入配置 `index_file_bytes` 与图谱配置 `limits.max_file_bytes` 保持一致。`validating` 阶段超限会保留工作副本并提示具体文件及大小；调整预算并重启后可从原任务继续，无需重新上传或重新分析，操作见运行手册的“恢复、发布与回退”。

分块列表完整显示正文、规则判断原因及使用的缺省字段，并区分“尚未自动分类”和“需要人工复核”。缺省值由用户明确指定，因此使用缺省值的块可直接进入构建；仍可勾选“全部先预览”后人工调整。后台阶段和失败日志写入 `logs/scenario_agent.log`（可通过日志配置覆盖），按 `import_id` 关联，文件/块失败另带 `document_id`、`chunk_id` 和异常堆栈。

“清理此批次导入资料”可删除已停止且未发布批次的原件、分块、分类和人工复核记录，保留历史摘要，并移除其重复上传提示。清理后需重新上传；仅为应用新规则无需先清理。已发布知识及被发布版本引用的批次受保护。
