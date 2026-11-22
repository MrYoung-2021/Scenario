# Scenario 运行手册

## 环境要求

- Windows PowerShell
- Conda
- Python 3.11 或 3.12；当前开发环境使用 Python 3.12

在仓库根目录创建并激活隔离环境：

```powershell
conda create --prefix .\.venv python=3.12 pip -y
conda activate .\.venv
python -m pip install -r requirements.txt
```

## 配置

模型与 LightRAG 使用服务端环境变量。不要把密钥写入配置文件或提交到仓库。

```powershell
$env:DASHSCOPE_API_KEY = "<your-key>"
# 使用 OpenAI 官方服务时，另行配置对应密钥：
# $env:OPENAI_API_KEY = "<your-openai-key>"
```

### 统一模型配置

`src/config/models.yml` 定义所有模型，修改后重启服务生效。正文背景、编成、任务、定稿、修订、旧聊天、LightRAG 建图及离线中文化使用 `chat_model`；概述分析、推荐、地点总结、知识沉淀及反馈总结使用 `mini_model`；Chroma、统一库检索、统一导入和中文化的向量化使用 `embedding_model`。每个角色包含：

| 字段 | 约定 |
| --- | --- |
| `model_name` | 必填，服务端支持的非空模型名称 |
| `api_key_env` | 必填，保存该服务密钥的环境变量名称；只读取指定变量，无跨密钥回退 |
| `base_url` | 可选；省略、`null`、`""`、纯空格均不向 SDK 传入地址覆盖；非空为 HTTP/HTTPS 地址 |
| `dimensions` | 仅向量模型，正整数，默认 1024；必须匹配已建索引 |
| `max_token_size` | 仅向量模型，正整数，默认 2048，供 LightRAG 分块和中文化检查使用 |

全部模型统一使用 OpenAI 兼容接口，无需 `backend` 字段。默认配置保留 `kimi-k3` 模型名：`chat_model`、`mini_model` 均使用百炼 OpenAI 兼容地址并读取 `DASHSCOPE_API_KEY`。模型名称须与所选服务支持范围一致。

例如，将辅助模型改为另一家 OpenAI 兼容服务：

```yaml
mini_model:
  model_name: your-model-name
  base_url: https://your-provider.example/v1
  api_key_env: OTHER_PROVIDER_API_KEY
```

```powershell
$env:OTHER_PROVIDER_API_KEY = "<your-provider-key>"
```

三个角色分别配置模型名、OpenAI 兼容地址和密钥环境变量名称。百炼地址为 `https://dashscope.aliyuncs.com/compatible-mode/v1`，不再使用 DashScope 原生 SDK。工厂只创建 `ChatOpenAI` 和 `OpenAIEmbeddings`；LightRAG 沿用其原生 OpenAI 回调，不再维护供应商分支或旧模型别名。

空地址表示沿用 SDK 默认配置：可能读取 `OPENAI_API_BASE`（LangChain）或 `OPENAI_BASE_URL`（SDK），未设置时使用 OpenAI 官方地址。需要固定目标时填写明确的 `base_url`。不要在地址中嵌入认证凭据。自定义 `api_key_env` 对应的密钥值也纳入应用日志脱敏。

配置加载时校验字段和地址格式；密钥在首次使用对应模型时检查。缺少密钥不会初始化或禁用另一个角色，初始化失败可在补齐环境变量后重试；成功初始化的模型会缓存，配置或密钥修改后应重启服务。模型记录使用实际角色配置的 `model_name`。

`embedding_model` 默认使用 `text-embedding-v4`、百炼兼容地址、`DASHSCOPE_API_KEY`、1024 维及 2048 token，向量化支持异步调用。

`src/config/rag.yml` 仅保留检索、沉淀和去重参数，不定义或引用模型。旧的 `chat_model_name`、`mini_model_name`、`embedding_model_name`、`base_url` 已移除，运行时代码直接读取 `models.yml`。图谱语言及类型指引 `lightrag_language`、`lightrag_entity_types_zh` 已移至 `knowledge_import.yml`，统一导入和只读展示继续共用。

统一导入的模型配置快照记录不含密钥的有效地址、模型名和向量维度，并保留固定为 OpenAI 的协议标记，以核对历史结果。更换抽取模型名称或其 OpenAI 兼容服务地址仍可复用已有检查点，抽取协议及契约继续校验。向量模型、向量服务地址、维度或 token 上限变化不再阻止续传：模型身份或维度变化时在工作副本重算全部三类向量，仅改地址或 token 上限则复用旧向量。原件、分类及完整抽取结果继续复用，旧库及历史快照保留。地址变化按同名同版本模型处理，管理员需确保新服务提供相同模型；实际模型或版本不同应使用不同模型名触发重算。该迁移只适用于统一资料导入，不迁移旧七库、Chroma 或离线中文化工具自身的断点。

从双 SDK 配置迁移时，删除三个角色中的 `backend` 字段，并将原生地址改为服务商的 OpenAI 兼容地址。默认配置已完成迁移。历史 DashScope 原生抽取检查点保留原协议信息，不能当作 OpenAI 抽取结果直接续接，可使用“用当前规则重新分析”；已发布统一库的旧向量可在后续导入的独立工作副本中统一重算，不能混写不同配置的向量。

### 场景与概述配置

默认 SQLite 文件为 `src/lw_db/chat_history.db`。开发和测试时可通过服务端环境变量指向数据库副本：

```powershell
$env:SCENARIO_DB_PATH = "$env:TEMP\scenario-development.db"
```

不调用生成接口时，健康检查和现有页面无需有效模型密钥。

任务概述分析复用现有模型工厂，并只在分析请求到来时初始化模型。配置文件为 `src/config/mission_brief.yml`：

- `max_input_characters`：概述去除首尾空白后的最大长度，默认 2,000。
- `timeout_seconds`：一次分析及最多一次结构修复共用的总超时，默认 60 秒。
- `temperature`：模型支持时使用的温度，默认 0。
- `max_repair_attempts`：结构化输出修复次数上限，默认 1。
- `prompt_version`：参与分析请求幂等指纹并记录到分析历史的提示词版本。

提示词由 `src/config/prompts.yml` 的 `mission_brief_prompt_path` 指向。缺少模型密钥时只有概述分析返回 `BRIEF_ANALYSIS_UNAVAILABLE`；用户可选择“暂不分析，直接填写”，项目创建、健康检查和原有四步流程不受影响。分析链不调用 Chroma、LightRAG、地址服务、推荐接口或知识沉淀。

## 正文引用与来源检查

四步正文与修订使用 `prompts.yml` 的 `citation_prompt_path`。模型以 `[[cite:来源ID]]` 标注来源，生成服务验证后转换为带编号的 Markdown 锚点。引用编号只在当前版本内有效；修订和定稿先将上游引用还原为稳定 ID，再按新正文出现顺序编号。引用规则只对四步流程生效，旧 `/api/chat` 保留文本流兼容行为。

NDJSON `source.source` 包含 `id`、`content`、`backend`、`category`、`source`、`source_id`、`score`、`verified`、`metadata`；候选阶段 `citation_number` 为空。`done.sources` 是实际引用的最终列表，含从 1 开始的编号；相同 request_id 重放返回已保存版本的来源。当前场景 `current_sources` 和版本 `sources` 直接读取快照，不重新查询知识库。

检查页面时使用临时 SQLite、来源及模型替身，依次验证：流式正文编号与文末块一致、重复引用同号、不同步骤同号不串来源、修订和定稿继承来源、刷新恢复、抽屉全文/元数据、Escape 返回焦点，以及窄屏全宽显示。正文继续经过 DOMPurify，来源全文和元数据按文本展示。无效标识显示“〔来源未核验〕”；没有有效引用或旧记录缺少完整来源时页面给出说明，不阻止生成完成。

来源快照沿用 `scenario_step_versions.sources_json`，不新增迁移，不回填历史或追查上传原文。缺失文件名、定位等信息显示“未提供”；审核状态是生成时的状态，分类确认不等于事实审核。知识库后续变化不改写已保存的引用，因此 SQLite 备份同时包含完整来源文本，存储占用会随引用版本增加。只保存正文实际引用的块，失败或取消沿用原有事务恢复规则，不覆盖已有正文及来源。

## 日志配置与排查

`src/config/logging.yml` 通过 `LoggingConfig`（`src/schemas/logging_config.py`）校验配置并控制 `ScenarioAgent` 应用日志，包含目录、文件名、级别、控制台开关、输出格式（`format: text | jsonl`）、轮转大小、保留数及按模块覆盖级别 `module_levels`。默认相对目录 `logs` 固定以仓库根目录为基准，与启动 cwd 无关；当前文件为 `scenario_agent.log`，达到 10 MiB 时轮转为 `.log.1` 至 `.log.5`。这是轮转触发阈值，单条超大异常可能超过阈值。旧的 `scenario_agent_时间戳.log` 不参与轮转或自动删除。

环境变量覆盖示例：

```powershell
$env:SCENARIO_LOG_DIR = Join-Path $env:TEMP ('scenario-logs-' + [guid]::NewGuid().ToString('N'))
$env:SCENARIO_LOG_LEVEL = 'DEBUG'
# 可选：切换为单行 JSONL 输出（text | jsonl）
# $env:SCENARIO_LOG_FORMAT = 'jsonl'
# 可选：指向一份包含全部字段的本地配置
# $env:SCENARIO_LOG_CONFIG = 'D:\LocalConfig\logging.yml'
```

支持 DEBUG、INFO、WARNING、ERROR、CRITICAL；轮转大小和保留数必须为正整数，`console` 为布尔值，`format` 支持 `text` 或 `jsonl`，`module_levels` 支持为子模块（如 `services.retrieval_service`）或第三方 logger（如 `httpx`）指定级别。环境变量覆盖配置中的目录/级别/格式，修改后重启生效。应用启动在 `lifespan` 中显式调用 `configure_logging()` 完成初始化、关闭时刷新缓冲；业务模块通过 `get_logger(__name__)` 获取层次化子 logger（`ScenarioAgent.<module>`），导入模块本身不会提前创建目录或锁定日志文件。无参 `get_logger()` 与 `get_log_file()` 继续兼容旧调用。应用日志不再传播到 root，避免根日志处理器重复输出；既有第三方处理器不会被移除。

消息、异常链、缓存异常文本、堆栈、URL 查询参数（`?key=` / `&key=`）及结构化事件字段中的 API key、token、password、secret、Authorization/Bearer/Basic 凭据均进行模式脱敏，并替换 `DASHSCOPE_API_KEY`、`OPENAI_API_KEY`、`LOCATION_API_KEY`、`DEEPSEEK_API_KEY` 及 `models.yml` 中配置环境变量的明文值（跳过长度不足 6 的极短值）。过滤器仅挂在处理器层并通过状态校验避免多处理器重复扫描。异常类型和调用栈保留。知识写入、检索与地址查询不再记录业务正文或查询片段，保留类别、长度、数量与耗时。此配置仅覆盖本应用 logger；Uvicorn、LightRAG 及其他 SDK 的独立 logger 和直接 print 输出由各自配置管理，不能假设它们已经经过本过滤器。

HTTP 请求通过纯 ASGI `RequestContextMiddleware` 统一分配或复用合法的 `X-Request-ID` 响应头，并在上下文（`ContextVar`）中自动向 `log_event`、步骤生成、概述分析、战法推荐及异步 `DepositionJob` 透传 `request_id`、`scenario_id`、`step`、`import_id` 等关联字段；未捕获 500 异常由中间件脱敏记录堆栈并返回包含 `request_id` 的通用错误 JSON。日志格式包含时间、logger 名称、级别及源码模块/行号。生成失败的 `event=generation_failed`、概述分析失败的 `event=mission_brief_analysis_failed` 与异常堆栈写在同一条记录中。后台知识沉淀对 60 秒窗口内重复出现的同类型同摘要异常执行堆栈折叠（首次输出完整堆栈，窗口内后续记录 `traceback_suppressed=true` 与 `suppressed_count`），避免高频故障刷爆日志。`log_event` 对含空格、换行或引号的字段使用 JSON 字符串转义，简单字段仍为 `key=value`。

轮转适用于当前单进程部署。同一文件不能由多个进程各自轮转；若部署多个实例，分别配置目录/文件名并使用外部采集。应用使用同步标准日志处理器，本次未引入异步日志队列。验证日志时将 `SCENARIO_LOG_DIR` 指向临时目录，数据库和知识库仍需另行隔离。轮转文件已加入 Git 忽略规则，历史日志不要随代码提交。

## 数据库备份

数据库默认为 `src/lw_db/chat_history.db`。迁移或手工维护前，先停止服务，再创建带时间戳的副本：

```powershell
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item -LiteralPath .\src\lw_db\chat_history.db -Destination ".\src\lw_db\chat_history.$timestamp.backup.db"
```

备份文件可能包含用户输入和模型输出，不应提交到 Git。恢复时先停止服务，并保留当前数据库作为另一份备份。

在迁移真实数据库前，先复制数据库并对副本执行验证：

```powershell
Copy-Item -LiteralPath .\src\lw_db\chat_history.db -Destination $env:TEMP\scenario-migration-test.db
$env:PYTHONPATH = "src"
python .\scripts\validate_migration.py $env:TEMP\scenario-migration-test.db
```

迁移是可重复执行的。首次运行会把旧 `conversations` 和 `task_configs` 中的背景、编成、任务文本复制到场景工作流的版本 1，并写入 `legacy_session_migrations` 标记；原有会话、消息和任务配置保留不动。版本 6 新增 `scenario_briefs`、`scenario_brief_analyses` 和 `scenario_input_drafts`，不改写旧步骤输入或历史版本。再次运行只检查已存在的迁移标记，不会创建重复场景、概述、草稿或版本。验证脚本应始终指向副本，不要直接指向生产或用户数据库。

概述分析开始和完成之间不持有数据库事务。服务启动迁移时会把异常退出遗留的 `running` 分析标记为中断失败，客户端可用新的 `request_id` 重试；相同请求 ID 仍按原状态重放。概述、分析记录和草稿随项目删除在同一事务内显式清理。

迁移日志会记录每个版本的执行前后表数量。生成日志使用 `event=generation_completed`、`event=generation_failed` 等结构化事件，并包含 `scenario_id`、`step`、`request_id` 和 `duration_ms`。分级检索使用 `event=rag_retrieval` 记录普通候选数、已审核命中数、回退数和回退率；日志处理器会移除 API key、token、bearer 和 password 值。

知识沉淀由 `config/rag.yml` 中的 `knowledge_deposition` 配置控制。LightRAG 回退内容进入有界进程内队列，由固定数量消费者异步总结并写入 Chroma；队列满、模型失败或写入失败只记录 `knowledge_deposition_*` 事件，不影响检索和生成。自动写入条目默认为 `verified=false`，需在知识库管理页人工批准。应用关闭时最多等待 `shutdown_timeout_seconds` 秒清空队列，超时任务会被取消；进程异常退出时未执行任务允许丢失，重复召回由内容哈希去重。

## 启动与检查

从仓库根目录启动服务：

```powershell
conda activate .\.venv
python -m uvicorn main:app --app-dir src --host 127.0.0.1 --port 8000
```

访问：

- 页面：`http://127.0.0.1:8000/static/new_new.html`
- 健康检查：`http://127.0.0.1:8000/api/health`

页面创建新项目后应先显示“任务概述”。检查概述功能时使用临时 `SCENARIO_DB_PATH`，并隔离或替换模型、地址、推荐和检索依赖；该环境变量只隔离 SQLite，不会隔离 Chroma 或 LightRAG。建议至少验证：首次分析自动预填、缺项定位、草稿刷新恢复、重新分析保护手改/清空、分析失败后跳过、地址候选不被自动选择，以及异步推荐返回后不覆盖当前编辑。

本机使用 Conda `test` 环境执行回归验证：

```powershell
conda run -n test python -m pytest -q
conda run -n test python -m compileall -q src
conda run -n test python -m pip check
```

自动化测试采用最小核心回归集，同一行为优先由 API 流程覆盖；单元测试保留工作流状态、并发、幂等、迁移回滚、草稿防覆盖、检索隔离及发布恢复等关键保障。配置组合仅保留不同业务分支的代表输入，不再穷举辅助缓存、日志配置或历史检查点变体。`test_migrations.py` 集中验证持久化，`test_application.py` 验证生命周期，`test_frontend_contract.py` 验证静态入口、安全渲染并调用 Node.js 交互测试。缺少 Node.js 时交互项会跳过；静态契约检查不能替代浏览器验收。依赖未变化时无需额外执行 `pip check`。

### 后端装配与资源排障

启动命令仍使用 `main:app`。入口只调用 `application.create_app()`；路由注册、统一工作流异常处理、静态文件挂载和资源生命周期集中在 `src/application.py`。旧 `/api/chat`、会话查询与装备管理接口位于 `src/api/legacy_routes.py`，路径、请求体及 NDJSON 响应保持兼容。

生成代码按职责拆为 `agents/scenario_generator.py`（四步模型适配）、`agents/legacy_chat.py`（旧聊天缓存与反馈）和 `agents/runtime.py`（Agent 工厂与消息调用）。旧聊天仍返回 `thinking/content`，阶段提示直接发送；中断修订会回收尚未完成的反馈总结任务。无调用的 `/api/test` 模拟流已删除，请使用隔离服务及测试替身验证流式交互。完整模块说明见 [后端结构说明](BACKEND.md)。

Chroma 实例统一由 `services/retrieval_registry.py` 按需创建，管理、检索和沉淀共享事实知识集合，反馈使用独立集合。注入测试替身时应替换该注册表的存储工厂或调用方依赖，避免因只替换旧路由内存储而打开真实知识目录。`config/db.yml` 只保留当前使用的集合名称、持久化目录和文本分块阈值；旧文档导入配置键已移除。Chroma 既有分块及 ID 算法保持原样。

生命周期逐项登记清理操作，后续初始化失败或单项关闭失败不会跳过其余资源。SQLite 建表/迁移失败会关闭刚创建的连接；统一资料导入初始化失败会释放独立账本连接和写者锁。关闭后的会话单例会清除，下次启动重新建连。

知识管理列表、新增与审核通过有界线程池执行；同一应用的新增请求串行检查内容哈希并写入，避免并发新增绕过去重。审核按物理存储去重访问，普通库不会因多个类别重复更新同一条目。

沉淀消费者数量可以大于队列容量；关闭先按原配置等待队列处理，超时后取消消费者并丢弃剩余内存任务。已进入同步线程的存储写入不能被强制中断。内存去重只覆盖排队及处理中的任务，完成或失败后释放记录；后续重试仍由持久化内容哈希去重。

完整应用集成测试可注入 `create_app(lifespan=...)`，以临时 SQLite 和服务替身验证装配。默认生命周期仍启动原有 Chroma 沉淀服务，工厂不会自动隔离知识库；不要用默认生命周期替代本手册的隔离验证脚本。

## 知识图谱只读操作

页面仍为 `/static/new_new.html`，第三个导航按钮进入图谱。默认 `unified`，只注册统一源，默认 source_id 为 `unified`。配置 `SCENARIO_UNIFIED_RAG_ROOT` 后读取当前发布版本，旧七库不再默认注册。后台独立读取持久化 GraphML/Nano 文件，不实例化 LightRAG，不运行模型、embedding、检索、初始化存储或知识沉淀，不挂载知识目录，也不写 SQLite 表。

### 接入统一文件库

1. 准备由外部重建任务交付的一个目录，包含 `graph_chunk_entity_relation.graphml` 和三个 `vdb_{chunks,entities,relationships}.json`。本功能不负责重建、融合、迁移或导入。
2. 复制 `src/config/knowledge_graph.yml` 到管理员本地配置，设置 `mode: unified`、`default_source_id: unified`、`unified_source.provider: file`、`unified_source.working_dir` 为该目录。相对路径固定以仓库根目录为基准，与启动 cwd 无关；支持本地绝对路径。仅 unified_source 注册生效，legacy_sources 不被读取或累计。
3. 在 Conda test 环境启动前设置配置路径；SQLite 仍指向新建临时文件或开发副本：

```powershell
$env:SCENARIO_KNOWLEDGE_GRAPH_CONFIG = 'D:\LocalConfig\knowledge_graph.yml'
$env:SCENARIO_DB_PATH = Join-Path $env:TEMP ('scenario-development-' + [guid]::NewGuid().ToString('N') + '.db')
conda run -n test python -m uvicorn main:app --app-dir src --host 127.0.0.1 --port 8000
```

4. 检查 `GET /api/knowledge-graph/sources` 只包含一个源，再检查 `/stats?source_id=unified` 和 `/graph?source_id=unified`。源的 ready 仅表示基本文件检查，不代表解析完整性。配置更改通过重启生效；刷新按钮/`refresh=true` 读取当前持久化快照。目录为空配置返回 unconfigured，不创建空库、不回退旧库；格式损坏不伪造空图。

上述静态文件配置只切换可视化。Agent 使用 `SCENARIO_UNIFIED_RAG_ROOT` 中的已发布版本，普通 Chroma 优先和有界自动沉淀继续保留，旧七库已退出运行检索。主应用生命周期仍可能初始化普通 RAG；`SCENARIO_DB_PATH` 只隔离 SQLite。开发浏览器验证应使用下方独立合成服务，不能把该环境变量当作所有知识存储的隔离开关。

### 元数据交接

Nano JSON 顶层必须是对象，`data` 是数组；每条记录有唯一非空字符串 `__id__`。合法空数组计 0；重复 ID、无 ID、未知结构计为损坏，不静默去重。`matrix`、embedding、KV/文档和普通 Chroma 均不计数。向量总数是三类存储记录之和，不代表事实去重数，也不假设图节点数等于实体向量数。

外部静态统一库的 v1 文件契约在每条向量记录顶层持久化 `metadata_version: 1`、`scopes: [red_task, blue_task]` 等字段。合法 scope 为 environment、red/blue_formation、red/blue_weapon、red/blue_task 的七个组合，不接受 category/side 数组的笛卡尔积推断。缺失、非法或版本不符的分类元数据记作未分类；完全缺失为 unsupported，部分覆盖为 partial。每类向量独立声明能力，OR 筛选一条记录只计一次；主卡片始终包含未分类记录。legacy 可按配置 scope 为整个目录附加只读解释，不写回文件。下述新导入版本使用库级 `category_side_v2` 声明，仅文本块保存 category/side，不沿用实体/关系 scopes 冗余标签。

对于已有 v1 外部文件，提供方需要验证相应向量字段真实持久化；仅在请求中提供字段不足以证明可用。新导入采用文本块双字段及原生实体/关系来源跟踪，并在发布前对账。内部 `source_id` 是 chunk 引用，不得用业务文档 ID 覆盖；业务来源与内容哈希有独立映射。缺失审核状态不自动继承已审核。本浏览功能不推断或补写分类，也不实现 scope 子图过滤。

### API、资源与异常

所有 API 均使用普通 JSON：

概览、邻域和关系详情的 `label` 优先使用 GraphML 中去除首尾空白的 `keywords`，缺失或空白时回退到外部图谱的 `relation_type`，最后为“关联”；标签最多200字符。LightRAG 原生关系不要求 `relation_type`。详情仍保留原有 `keywords` 和 `description` 字段及长度上限，不修改知识库文件。部署代码后重启服务，并点击图谱刷新，无需重新导入或生成已有图谱。

| GET 路径 | 参数与行为 |
| --- | --- |
| `/api/knowledge-graph/sources` | mode/default_source_id/sources；后端名称不含连接信息。首次分类能力保守声明，统计读取后返回实际能力 |
| `/api/knowledge-graph/stats` | source_id；可重复 scope；refresh；完整统计、独立组件版本/读取时间、classification 覆盖、filtered_vectors |
| `/api/knowledge-graph/nodes` | source_id、q（trim 后 1–100 字符）、limit（默认20，最大100）、cursor；全源名称 casefold 子串搜索 |
| `/api/knowledge-graph/graph` | source_id、center_id、depth（1–2）、max_nodes（默认200，最大500）、max_edges（默认400，最大1000）、refresh |
| `/api/knowledge-graph/nodes/{id}`、`/edges/{id}` | source_id；白名单详情；描述最多4000字符并标记截断；不返回向量、原文或 file_path |

概览按度数降序/稳定 ID 排序；邻域按无向可达性（有向图同时查看入边和出边）BFS 保留中心、近邻，同层按 ID 排序。边保留原方向与独立多重边 ID；无向端点先排序，多重边需要原生 GraphML edge ID，缺失原生标识导致歧义时拒绝读取。节点 ID 由源 ID 和原生 GraphML node ID 生成，不能跨源复用；旧七库与未来重建库 ID 不保证一致。搜索游标绑定源、规范化查询与图版本，刷新改变图版本后需重新搜索。

源缓存最多2个；图结构和三类向量统计分别缓存、分别读取，图展示、搜索和详情只等图结构。线程和在途读取最多2个，不另设无界等待队列；同源、同版本、同组的并发请求共用任务，超时请求不会无限提交线程。配置仅1个读取槽位时，统计接口顺序读取两组。每个文件默认最大1024 MiB（`knowledge_graph.yml` 的 `limits.max_file_bytes`，Schema 硬上限同为1024 MiB），向量文件通过 `ijson` 逐条校验计数，不构建完整 JSON 对象或解码矩阵；JSON 解析器仍需临时容纳单个长字符串，因此峰值内存仍与最大 token（例如 Base64 matrix）有关。解析后只保留图白名单属性、索引和分类组合计数。每组读取预算默认60秒（`limits.read_timeout_seconds`，上限60秒）。线程超时不等于停止解析，槽位保留到实际结束，关闭等待在途只读任务完成后释放；本版本不承诺可强制中断操作系统卡住的文件读取。客户端只能降低限量，配置也有硬上限。

已发布版本不可变，成功快照按 revision 复用，不因30秒 TTL 重读大文件；每次请求仍核对 current.json，版本变化时失效两组缓存，旧版本在途读取不能覆盖新缓存。manifest 只在 revision 切换时校验。部分失败的组仍按 TTL 重试。外部静态目录按默认30秒 TTL 核对文件身份；手动刷新也会核对，身份未变化则复用解析结果，变化的组件重新读取。不要原地修改已发布目录；发布或回退通过指针完成。

若出现 `GRAPH_READ_TIMEOUT` / HTTP504，先检查冷读取是否仍在进行、当前发布版本的图谱及三个向量文件大小，并确认实际生效的读取预算。无缓存超时不表示节点/关系为零，日志的 nodes=0/edges=0 可能只是错误响应不带图数据。后台任务完成后可刷新重试；已有快照的读取超时会保留旧值并标记 stale。升级本实现后需在 Conda test 环境安装新增的 `ijson>=3.4,<4` 依赖并重启服务，不能只刷新浏览器。

读取前后比较文件身份、大小、纳秒修改/创建时间，变化时最多重试一次。`consistency=per_component_snapshot` 表示逐文件稳定快照，不是跨文件事务。某组件更新失败时保留其上一有效值和原读取时间，`stale=true`，新成功组件可更新；无旧值时该项及依赖它的 total 为 null。部分成功 HTTP200；全不可用无缓存503；读取超时无缓存504。合法空图为200和空数组。

服务错误为 `error.code/message/request_id`：源不存在 GRAPH_SOURCE_NOT_FOUND（404），未配置 GRAPH_SOURCE_UNCONFIGURED（503），后端未实现 GRAPH_BACKEND_UNSUPPORTED（503），不可读 GRAPH_SOURCE_UNAVAILABLE（503），损坏 GRAPH_DATA_INVALID（503），正在更新 GRAPH_SOURCE_UPDATING（503），超时 GRAPH_READ_TIMEOUT（504），资源超限 GRAPH_RESOURCE_LIMIT（503），分类不支持 GRAPH_FILTER_UNSUPPORTED（422），元素不存在 GRAPH_ELEMENT_NOT_FOUND（404），游标过期 CURSOR_EXPIRED（409）；其他非法查询422。FastAPI 字段校验保留 detail 结构。前端显示中文错误并提供刷新/重新搜索；一类数据失败不阻止另一类数据呈现。

### 验证与扩展

```powershell
conda run -n test python scripts/check_knowledge_graph.py
conda run -n test python scripts/check_knowledge_graph.py --serve
# 另一个终端可启动七个独立合成源
conda run -n test python scripts/check_knowledge_graph.py --serve --legacy --port 8766
```

默认浏览器验证地址 `http://127.0.0.1:8765/static/new_new.html`。脚本仅写入新建的系统临时目录，提供真实图谱读取及原页面初始化用空数据替身；不导入 main，不接触用户 Chroma/LightRAG/SQLite。终端 Ctrl+C 停止；临时目录留存供复查，不会清理用户知识库。测试基于合成来源，不复制业务正文。

`rag/knowledge_graph_provider.py` 是只读适配协议：`describe()` 提供无连接信息的能力；`read(component)` 返回归一化 value/source_revision；`close()` 释放资源。同步文件读取统一在有界线程执行，服务负责异步 API、缓存、筛选和查询。远程数据库产品确定后须新增对应 Provider、显式注册工厂、环境变量凭据配置、权限/故障/集成测试，并验证真实向量记录和元数据口径；当前没有 Neo4j、Milvus、PostgreSQL 等远程实现，不支持的 provider 明确拒绝，不能当作 file。上限与详细实测限制见 `docs/KNOWLEDGE_GRAPH_VALIDATION.md`。

## 统一资料导入运维

### 启用与隔离

本机统一库目录为 `D:\Workspace\Scenario\unified_knowledge`，与旧七库同级，已通过用户级环境变量 `SCENARIO_UNIFIED_RAG_ROOT` 持久化配置。该目录由 Git 忽略。配置后需重新打开终端或 IDE 并重启服务；已有 PowerShell 窗口可在启动服务前执行 `$env:SCENARIO_UNIFIED_RAG_ROOT = [Environment]::GetEnvironmentVariable('SCENARIO_UNIFIED_RAG_ROOT', 'User')`。Agent 的背景、编成、任务、战法推荐及旧聊天工具均经统一检索注册表读取当前发布版本，不再连接七个历史目录；不会自动迁移旧库资料。

### Agent 检索与七库封存

`services/retrieval_registry.py` 保留 Chroma 优先，已审核命中不足才调用 `services/unified_retrieval_service.py`。统一检索复用资料导入的受限文本块向量查询，类别为 environment/formation/weapon/task，战法归入 task；红蓝查询仅返回本方及 shared，跨阵营查询排除 unknown。每条结果保留 revision、chunk_id、原文件、import_id、定位、内容哈希，默认未审核。shared 沉淀到 Chroma 时阵营为 all，不能改成本次查询方。反馈集合继续独立，只查 Chroma。

查询仅要求 embedding_model 可用，不要求建图 chat_model 的密钥。文件读取和向量排序在线程中执行，embedding 异步调用。每次查询先固定 current.json 指向的 revision，查询期间发布或回退不会混入其他版本。查询不取得写者锁、不启动导入 worker、不写版本文件；只使用发布版本的文本块，不对共享图执行无法保证分类隔离的无过滤检索。

缺少根目录或发布版本时返回 `UNIFIED_STORE_UNCONFIGURED`；向量模型或维度不匹配返回 `EMBEDDING_CONFIGURATION_MISMATCH`。不会尝试旧七库。可先检查 `GET /api/knowledge-imports/capabilities` 的 current_revision，再检查图谱 sources 默认是否只有 unified，最后用资料检索测试接口检查分类、阵营和来源。新发布和离线 rollback 修改同一指针，后续 Agent 查询随之切换；已沉淀到 Chroma 的条目保留原来源身份，回退不会自动撤销或删除这些条目。

七个历史目录原地保留，默认 Agent 不读写，图谱不默认展示。封存是运行链路隔离，不修改文件权限，不搬迁或重建数据；历史只读查阅必须显式配置 legacy 图谱模式。详见 [旧七库封存说明](LEGACY_KNOWLEDGE_ARCHIVE.md)。若服务仍在运行，先正常停止再重启加载本次代码和默认配置。

本机使用 Conda `test`，开发固定 `lightrag-hku==1.5.7`。只有显式设置 `SCENARIO_UNIFIED_RAG_ROOT` 才启用新导入；相对路径相对于仓库根目录。该目录必须独立于旧七库和 `src/lw_db`。`SCENARIO_DB_PATH` 只隔离场景 SQLite，不能隔离主应用原有 Chroma/LightRAG 生命周期。开发与页面验收使用以下独立合成服务，禁止以普通 main 启动代替完整隔离：

```powershell
conda run --no-capture-output -n test python scripts/check_knowledge_import.py --port 8767
# http://127.0.0.1:8767/static/new_new.html
```

脚本生成系统临时目录，使用真实 1.5.7 文件存储和模型/embedding 替身，打印资料路径供浏览器上传；不加载 main、不连接真实七库。Ctrl+C 停止，测试目录留存复查。管理员实际启用时先停止服务，备份已有统一根目录，再设置独立根目录及服务端模型密钥。生产默认图谱仅展示统一源；生产检索为 Chroma 优先、统一库回退，自动沉淀继续保留。

根目录结构：`imports.db` 为独立批次账本；`uploads/imp_*` 保存原件；`staging/rev_*` 保存工作副本、原生任务/缓存；`versions/rev_*` 是完整不可变快照，含三类向量、GraphML、原生 KV、来源清单和文件摘要；`current.json` 是原子发布指针。持久化块只新增标量 category/side；实体/关系保留原生 chunk 来源，不存分类并集。不要人工修改版本文件或只替换某个向量文件。

### 上传、复核与受限检索

页面“知识图谱 → 导入资料”上传后停在待配置。逐文件选择 auto（规则与语义联合分类）或 manual（整份指定），两种模式都必须同时指定一个 category（environment/formation/weapon/task）与一个 side（red/blue/shared/unknown）；缺失、null、数组和 all 均拒绝，开始接口返回422。auto 将这两个字段作为逐字段回退的缺省值，manual 将其应用到所有块。可先用 `src/prompts/knowledge_classification_prompt.txt` 将整份文档交给网页端 AI，取得唯一 category/side，再填写文件缺省值。上传、解析和分块不调用模型；自动分类只调用 embedding，不初始化对话模型，向量失败时降级规则；建图需抽取与 embedding 模型。可以预览全部块、筛选问题块、修改分类、排除块/文件，混合 PDF 必须明确接受可提取页面才能继续。所有正文通过安全文本节点显示。

导入历史及同文件候选显示上传时间和批次短编号；点击后，详情顶部的“当前批次”同步变化，即使文件名、状态及版本相同也可区分。可通过“返回导入记录”返回列表。离线重置后，浏览器记住的批次若已不存在，会清除该选择并提示重新上传，不再反复恢复失效记录。

配置见 `src/config/knowledge_import.yml`：PDF 512 MiB、Markdown 32 MiB、DOCX 64 MiB、20 文件/1 GiB 每批；1500 页/文件、5000 页/批；500 万字符/文件、2000 万/批；10000 块/文件、30000 块/批。索引每文件默认1024 MiB 的读取预算独立于上传预算，`index_file_bytes` 应与图谱 `limits.max_file_bytes` 保持一致。解析进程有 2 GiB、每结构单元 60 秒、每文件 30 分钟预算，可终止并回收。最终分块目标和上限均为 1200 tokens（模型输入预算更小时取更小值）；表格按行组重复表头后才进入复核，过宽表头/单行明确失败。PDF 不做 OCR；图片不下载、不读本地路径、不识图，只保留说明；DOCX 不伪造页码。位置是页码或解析结构及规范化文本偏移，表格另存重复表头/行范围映射；跨段落/页合并的块以 `location.segments` 保存各原始位置。分类不增加重叠或再次细分正文，混合块使用文件缺省值，必要时在预览中人工改分类。

标题不再复制进待分类正文，只作为 `heading_path` 上下文；纯标题、明确页码标记、目录页码条目、纯分隔符和无说明的图片占位自动过滤，并记录 `NON_SEMANTIC_CONTENT_SKIPPED` 数量，不请求人工确认。不能仅凭文本短就丢弃，短事实、数值、公式、表格及有意义的图片说明保留。同章节相邻 DOCX 段落可合并，表格和新章节是边界；PDF 软换页可合并并保留各页位置。正文先按完整段落打包，超出目标的段落按完整句子打包；单换行视为可能的排版折行，句号/问号/叹号及其后的引号留在前句。单个完整句子超过有效单块上限（默认1200 tokens） 会明确报 `DOCUMENT_LIMIT_EXCEEDED`，需整理缺失标点/段落或拆分该长句，不会退化到截断词语和汉字。

规则配置在 `classification_rules`，新分类版本为 `rules-prototypes-v2`。类别强关键词各计3分、弱关键词各计1分，每个词在同一块内只计一次；规则候选最高分须达到 `category_min_score`（默认3），且领先次高分至少 `category_min_margin`（默认2）。证据不足时按最近章节到父章节、来源说明补足。保留英文词边界、复数词表、大小写、空白/连字符及撇号兼容。联合模式进一步比较原型向量，较强语义证据可覆盖规则类别；不满足门槛时使用文件缺省值。配置修改后重启，新规则通过重新分析应用到新批次。

英文阵营词包括 China/Chinese/PLA/People's Liberation Army、United States/U.S./USA、United Kingdom、France、Japan 等国名或所属表述，以及 red forces/blue forces；英文语言本身不构成 blue 证据。英文句号后继续识别新句主体，并保留 U.S. 等大写缩写；against、target、counter 等对手片段以及 according to、citing、referencing 等引用片段不作为所属依据。side-independent、applicable to all sides 等明确标记可判 shared。未覆盖词形或国家继续使用文件缺省值，可扩展 YAML 词表后重新分析未发布批次；不会自动改写已发布分类。

阵营规则优先使用正文句首附近的明确国家/所属主体，剔除“针对/对抗/应对/打击”等对手部分和引用/参考部分；国家词表优先于红/蓝角色词表。无正文主体时按最近章节到父章节、来源说明补足。中国及中国军队主体归 red，已识别的其他国家或外国主体归 blue；词表未覆盖的国家不猜测，使用缺省阵营。明确“通用/不限阵营”等标记归 shared，仅缺少国名不等于通用；红蓝混合且无法确定单一主体使用缺省阵营，不自动判 shared。category 和 side 独立回退，不会因一个字段不确定而覆盖另一个已确定字段。分块保存 `defaulted_fields` 和可读原因；使用用户缺省值的块视为分类已确认，包括用户显式选择的 unknown，但不等于事实已审核。混合资料建议勾选“全部先预览”。all 只允许查询，null 只允许未处理草稿。解析后以规范化正文哈希提示不同文件的相同正文，不据此删除来源；非精确近似文本不自动合并。

解析、分块、分类规则配置和分类实现哈希，以及抽取 Schema/实现哈希与模型签名参与恢复校验；网页端 AI 提示词不参与后端分类或恢复校验。规则或抽取契约变更后，保有原件的未发布、已停止批次可点“用当前规则重新分析”：核验原件 SHA，复制到独立新批次，沿用文件配置；旧自动模式缺省值为空时必须补齐后才能开始。点击“开始导入”执行解析、最终分块和规则/向量联合分类，确认分类后建图；正文向量从分类缓存复用。新批次不复制旧分块或分类；旧批次及人工修改保留。相同规则下，“继续自动处理”可复用解析、已完成分类和人工修改。已冻结/已发布版本不会被原地改写。

复核列表默认筛选真正需要人工复核的块；若仅有尚未分类的块，会显示“尚未自动分类”并建议恢复自动处理。保存仅提交勾选确认或调整过的块，避免把整页未处理块误标为已复核。列表取完整正文并标注字符数，长块在正文框内滚动。接口默认保留 500 字符 `summary`，同时返回 `summary_truncated`、`content_characters`、`review_state`；传 `include_content=true` 或 `chunk_id` 获取完整 `content`。`problems=true` 仅匹配已分类但待复核的块；`review_state` 支持 needs_review/awaiting_classification/accepted/excluded，`review_summary` 分别计数。

开始请求示例（逐文件配置，不是批次全局设置）：`{"expected_version":1,"preview_before_build":true,"documents":[{"document_id":"doc_...","classification_mode":"auto","category":"formation","side":"red"}]}`。分类不再使用 `model_timeout`、`model_retries`、`classification_json_mode` 或分类模型提示词；`classification_concurrency` 仍限制有界预取，结果按原文顺序保存。旧分类错误仅作为历史记录保留，不会因网页端 AI 响应异常阻断后端规则分类。

HTTP 前缀 `/api/knowledge-imports`：`POST /` multipart 上传（必须 Idempotency-Key）；`GET /` 历史（limit/cursor/status）；`GET /capabilities` 限额；`GET /{id}` 状态；`GET /{id}/chunks` 分页预览；`POST /{id}/start` 完整逐文件配置；`PATCH /{id}/chunks` 复核；`POST /{id}/continue` 确认；`POST /{id}/retry` 恢复；`POST /{id}/cancel` 取消；`POST /{id}/rebuild` 在新基线上重放冻结块。写命令带 expected_version，冲突409、队列满429，上传原件保留。仅同源写入，不配置宽泛 CORS。

`POST /{id}/reanalyze` 带 expected_version、request_id，创建独立待配置批次，返回201；同 request_id 重试返回同一新批次。`POST /{id}/clear-cache` 带 expected_version，删除未发布批次的原件、分块、分类/人工复核记录及其 staging 工作副本，保留状态 cleared 的轻量历史。页面会明确确认删除范围；运行中、已发布或被任一已发布版本引用的批次不能清理。清理前校验所有目标的绝对路径并持久化 cleanup_pending；文件被占用等中断后禁止续接，允许重新清理。它不删除 versions/current.json，不替代下述离线版本维护。清理后重复上传不再提示此批次；历史中仍可查看摘要。仅更新规则可直接重新分析，无需先清理。

`POST /probe` 接收 query、category、side、include_shared、top_k、可选 revision。先筛选所有合法块候选再排序，red/blue 可显式包含 shared，unknown 仅显式选择；不使用全局图描述或实体摘要生成受限答案。探针只读不可变版本，不初始化 LightRAG。图谱统计按 category/side 精确筛选块，不默认包含 shared；实体、关系和整图始终全库计数。旧 v1 scopes 与新 category_side_v2 依据库级声明分别解释。

### 导入日志排查

开始接口返回 HTTP 202 只表示已入队；后台失败保存在批次状态，随后查询状态仍是 HTTP 200。Uvicorn 的 HTTP 访问日志不能替代任务日志。早期实现捕获分类/批次异常后只保存错误，没有调用应用 logger，因此页面能显示失败而控制台和日志没有异常记录。

导入服务现在复用 `ScenarioAgent` 日志配置，默认控制台及 `logs/scenario_agent.log` 同时输出：

- `knowledge_import_started`、`knowledge_import_stage`、`knowledge_import_needs_review`、`knowledge_import_completed`：开始、阶段、等待复核及完成。
- `knowledge_import_content_filtered`：自动过滤的结构项数量，不记录资料正文。
- `knowledge_import_chunk_resume`：块级恢复计数，包含 revision、document_id、total_chunks、completed_chunks、pending_chunks；completed_chunks 表示已完成抽取并复用结果，pending_chunks 才会进入本次模型抽取。
- LightRAG 控制台和原生状态历史显示整份文档的累计抽取进度：例如已完成 67/269 块，恢复时显示 `Chunk 67 of 269 resumed ...`，后续从 `Chunk 68 of 269 extracted ...` 继续。计数按结果检查点成功落盘的顺序递增，不等于块 ID 的序号；并发文档独立计数，失败或未保存的截断结果不增加完成数。到达 269/269 只表示块抽取完成，后续图谱合并及发布仍需成功。
- `knowledge_import_reanalysis_created`、`knowledge_import_cache_cleared`：重新分析的新旧批次关联及未发布资料清理完成。
- `knowledge_import_split_rejected`（WARNING）：无效切分转复核，包含块字符数及有界整数偏移，不记录原文或模型分类理由。
- `knowledge_import_document_failed`、`knowledge_import_failed`（ERROR）：文件/批次失败，包含 `import_id`、`attempt`、阶段、错误码、耗时，以及适用的 `document_id`、`chunk_id` 和脱敏异常堆栈。取消单独记 INFO；重启中断和发布后异常对账成功记 WARNING。
- `knowledge_import_request_failed`：接口捕获的业务错误，日志 `request_id` 与响应中的相同；4xx 记 WARNING，5xx 记 ERROR 并保留堆栈。`knowledge_import_worker_failed` 记录后台循环自身的未处理异常。

按批次 ID 搜索即可串联阶段与失败；接口即时拒绝则按响应的请求 ID 查询。日志目录/级别覆盖、轮转及凭据脱敏规则见前文“日志配置与排查”。不要通过增加模型原始响应或资料正文日志来排查偏移。

### 最终分块与向量复用

新分块版本为 `final-structure-v3`，`chunk_tokens` 和 `chunk_max_tokens` 均为1200，零重叠；实际预算取配置和向量模型输入上限中的较小值。原1000限制属于应用适配层，现已取消；冻结块入口只核对模型 token 预算，不按当前分块参数重切旧块。Markdown 同一级章节的相邻正文在分类前打包，表格和一级章节变化是边界；DOCX/PDF 沿用结构感知打包。保留完整段落/句子和来源偏移，不补齐、不截断。`chunk_packing.enabled` 默认 false，分类后不再合并，向量计算后正文和块 ID 保持固定。

`classification_semantic` 为四个类别及 red/blue/shared 分别配置等量双语原型，不为 unknown 建原型。每类取最高两个余弦相似度的均值，温度0.1的 softmax 转为相对语义分，与归一化规则分按0.7/0.3融合；无规则证据时使用语义分。默认接受门槛依次为相似度0.50、相似度领先0.05、融合分0.55、融合分领先0.10；覆盖已有规则候选时提高为0.60、0.10、0.65、0.20。阵营向量使用排除对手/引用后的主体片段；明确国家归属与通用标记不被相似度推翻，混合主体或缺少主体证据仍回退。类别/阵营独立决策，文件缺省值不参与打分。这些是初始配置，分数不是经过校准的正确概率；真实准确率需独立人工标注样本验证。

分类阶段分批计算最终正文向量，缓存于 `uploads/<import_id>/embedding_cache`；静态原型缓存于 `classification_prototypes`。缓存只保存输入哈希、模型空间签名及向量，不保存密钥或原文。建图回调按精确输入复用正文向量，实体、关系和阵营主体专用文本仍有独立输入；不使用平均向量替代正文向量。缓存验证数量、维度、有限非零值及输入身份，损坏时重算；同名同版本模型地址或 token 上限迁移沿用现有模型身份规则。缓存随批次清理，静态原型不进入知识索引。

已冻结批次继续使用原分块、分类、人工修改和抽取检查点，预处理配置升级不触发重新分类；旧未冻结批次采用新规则须“用当前规则重新分析”。未冻结且已完成部分自动分类时，更换向量模型身份或维度会拒绝续接，防止混合不同分类空间；已冻结后的索引模型替换仍走原有向量迁移。已发布版本不改写。原型或融合参数变化属于分类契约变化。

详情保留旧批次的 `chunk_packing` 统计及本次 `build_metrics`。新增 `embedding_cache_hits` 和 `embedding_texts_submitted` 表示建图期间缓存命中及新提交的不同输入数，包含实体/关系，不能据此认定正文重复计算。分类预览返回可选 `category_score`、`side_score` 和 `classification_evidence`，逐字段解释规则、相似度、领先差距、约束与覆盖原因；旧 `confidence` 仅兼容旧分类器，联合模式不再用一个总分同时回退两个字段。人工修改会清除过时分数。向量降级日志为 `knowledge_import_classification_degraded`。每次建图快照仍保存至 `scenario_build_metrics.json`；LLM 用量只累计供应商报告值，不估算 embedding 或实际账单。

浏览器验证使用 `conda run --no-capture-output -n test python scripts/check_knowledge_import.py --semantic --port 8767`，只创建临时目录、合成资料及向量/对话模型替身，启动后自动准备一个待预览批次。不要用主应用或真实统一库做开发验证。

离线评估使用 `conda run --no-capture-output -n test python scripts/evaluate_knowledge_classification.py 标注.jsonl`，默认只评估规则；显式添加 `--semantic` 才调用配置的向量服务并比较规则、向量、融合结果，会产生向量调用费用。每行显式提供 `content/category/side/default_category/default_side`，可附 `location/source_description`。标准答案须人工核验，不能直接使用自动 `reviewed=true` 或缺省值冒充。输出逐字段的自动覆盖率、自动结果准确率、回退率和应用缺省后的准确率，语义与融合共用临时向量缓存。可用 `--output 报告.json` 保存结果；不读写真实知识库。

以下命令仅保留为旧版分类后合并的历史效果对照，不代表新导入流程：

以下脚本只读指定 manifest，不初始化真实库或写入已有发布版本，报告和可选的建库对照均写入系统临时目录：

```powershell
# 将 rev_实际版本 替换为 staging 或 versions 中实际存在的版本目录。
conda run --no-capture-output -n test python scripts/check_chunk_packing.py --manifest .\unified_knowledge\staging\rev_实际版本\manifest.json

# 会调用当前模型、消耗额度；最多取同一可合并组中的 4 个原块。
# 优化前后使用相同模型、提示词、一次补充抽取和各自独立缓存，每侧限时 180 秒。
conda run --no-capture-output -n test python scripts/check_chunk_packing.py --manifest .\unified_knowledge\staging\rev_实际版本\manifest.json --live --sample-chunks 4
```

脚本输出 `report.json` 的绝对路径；真实对照还保留 `sample.json` 和 before/after 两份图谱及检查点。对照失败时退出码为 1，报告保留错误类型和已返回的用量，不继续自动换模型或重试。`quality_review` 列出实体及关系的交集与差集，名称差异不能直接视为事实丢失，应对照原文与两份 GraphML 的描述人工检查。只有代表性样本的关键实体、关系和来源核对通过后，再考虑扩大新批次导入；不以更少节点作为优化成功标准。并发提高及关闭补充抽取须另行评估。

### 恢复、发布与回退

若在 `validating` 阶段报 `GRAPH_RESOURCE_LIMIT`，先检查 staging 对应 revision 下四个索引文件的大小；预算按单文件判断，关系/实体向量 JSON 也受限，不能只检查 GraphML。错误信息包含超限文件名、实际字节数和预算。资源检查在完整索引校验前执行，超限不切换发布指针，原工作副本保留。确认内存容量后，同步调整 `knowledge_import.yml` 的 `index_file_bytes` 和 `knowledge_graph.yml` 的 `limits.max_file_bytes`（最大1024 MiB），重启服务，再从原任务点“继续自动处理”；单独提高导入预算可能导致发布后图谱仍无法读取。预算变化不会使处理快照失效，无需重新上传或重新分析；原生任务已完成时复用已有建图结果，继续校验及发布。若单个文件仍超过1024 MiB，应另行评估存储/读取方案，避免直接取消资源保护。

单根目录只有一个写者（跨进程锁），不以多 Uvicorn worker 运行导入服务。状态按 queued → parsing → chunking → classifying → needs_review/ready_to_build → building → validating → publishing → succeeded 推进。取消/失败保留有效检查点；重启将未完成任务标为可恢复失败，不自动续跑。界面刷新和切页可恢复原任务。重传相同字节（包括改名）显示 SHA 候选；选择候选转向原任务，不新建同一次索引操作。成功任务重复 retry 不写索引。

恢复会核对原件摘要、配置/回调版本、冻结正文、块序和分类。缺失或损坏返回 RESUME_UNAVAILABLE；旧工作副本基线落后返回明确原因，界面提供“基于最新版本重建”，保留原解析/人工分类/冻结块，用新 revision 重放索引，不能覆盖期间新发布资料。抽取契约/回调变化需要新建任务；更换抽取 LLM 名称或其 OpenAI 兼容服务地址，以及向量模型、向量服务地址、维度或 token 上限，允许续接。已发布相同文件改用其他分类返回冲突；本期不提供在线原地改分类。

新上传、重新分析及开始导入时保存独立的处理配置快照。兼容性哈希排除上传/解析容量、队列深度、分类并发、解析超时/内存、索引文件预算和保留策略；这些运行参数仍在对应执行阶段约束资源，不改写批次原有保留截止时间。向量模型身份或维度变化交由工作副本向量迁移处理，向量地址和 token 上限变化可直接复用已有向量；解析/分块版本及参数、自动分类规则与实现、抽取结构/回调实现及协议仍严格核对，未知新增配置默认参与兼容性校验。指定分类批次继续忽略自动分类规则变化。快照不出现在前端响应中，新批次的不兼容提示区分解析/分块、分类和抽取变化。

模型额度耗尽、暂时不可用后，可修复供应商配置或更换 `models.yml` 的 `chat_model.model_name`、`chat_model.base_url`（OpenAI 兼容地址）、`embedding_model.model_name/base_url/dimensions/max_token_size` 及密钥环境变量名称，重启服务，再从原记录点“继续自动处理”。已冻结的批次允许上述模型变化；未冻结且已完成部分语义分类时，向量空间变化需重新分析；未知配置差异继续拒绝。原处理快照、配置哈希和冻结块保持原值，不需要重新上传或重新分类。未完成块使用当前抽取模型，已完成块继续复用；新调用保留真实模型缓存身份，不把旧响应写入新模型缓存。403 `AllocationQuota.FreeTierOnly` 表示免费额度耗尽且供应商限制仅使用免费额度；续传修复不会解除供应商的额度限制。

向量空间按模型名、维度、协议及其他影响向量的参数判断，不包含 `base_url` 和 `max_token_size`。仅改地址或 token 上限不触发重算，已有向量文件及其配置记录保留，后续调用使用当前配置；查询也采用相同的向量空间判断。模型名变化即使维度相同仍需重算，旧向量身份无法确认时同样重算。在打开原生存储前，对工作副本中的 `vdb_chunks.json`、`vdb_entities.json`、`vdb_relationships.json` 全量重算，保留记录 ID、正文、来源与分类，同时更新压缩向量、检索矩阵和维度；包含从当前发布版本继承的历史向量。

`scenario_vector_migration.json` 保存目标配置和已完成文件摘要，失败或取消后重试会复用已完整写入的向量文件；尚未完成的文件重新计算。迁移中仅改地址或 token 上限不会丢弃已完成文件的进度；模型或维度再次改变则重新计算，保留中断标记直至同一向量空间的全部文件完成，不能混合发布。全部完成后才更新工作副本 manifest 并清除迁移标记，随后执行原生恢复和发布验证。重算会产生新的 embedding 调用；正文实际超过模型输入上限、返回维度/数值无效、模型或磁盘写入失败时，保留检查点及旧发布指针，不截断原文。

指针切换前已生成不可变候选时，向量空间变化才会复制候选到新的 staging revision，保留旧候选和抽取检查点，再完成重算及发布；仅改地址或 token 上限沿用原候选及 revision。普通未发布工作副本沿用原 revision。查询 probe 要求当前向量模型身份和维度与选中的发布版本一致，仅地址或 token 上限不同可直接查询；模型或维度不同则完成续传后查询新版本，旧版本需使用原模型和维度。

历史批次若只有旧全配置哈希，缺少原始配置快照，只有与当前旧算法摘要完全一致时才允许续接；不能凭当前配置重写历史摘要或跳过兼容性校验。抽取流程切换（例如自定义严格 Schema 回退到原生抽取）属于实际契约变化，不能直接续接旧工作副本；使用“用当前规则重新分析”创建独立批次，原件和旧检查点保留。配置不兼容与基线落后同时发生时，优先拒绝不兼容，“基于最新版本重建”不能绕过此限制。

正式索引使用显式 C/custom 消费冻结块，禁止普通 insert/ainsert、弃用 ainsert_custom_chunks 或缺失回调时默认切分。原生 FAILED 文档通过正式 retry mailbox 恢复。每块在原生初次抽取、补充抽取和解析全部成功后，原子写入 staging/revision 下的 `scenario_chunk_progress/`；下次恢复核对正文、来源、块序、分类、定位及结果摘要，跳过完成块。原生文本块/块向量删除及 upsert 只排除已核实内容不变的行；缺少的向量仍会补写。图谱、实体/关系向量的失败清理、来源对账和合并保留原生行为，因此合并失败时仍可能重放图谱合并，不能把块级完成等同于图谱已发布。

旧工作副本没有上述结果文件时，先用原生 `llm_cache_list` 恢复完整结果。关联已被旧重试删除时，在副本当前缓存中检查初次提示词、系统提示词、初次响应及补充抽取历史的完整命中；模型回调替身禁止外部调用，只对完整命中的块生成完成检查点，并恢复原缓存引用。没有完整缓存的块继续处理，单个初次响应不算完成。只允许已知同一原生抽取契约的旧适配器摘要升级；未知代码或旧严格 Schema 仍不能绕过兼容性校验。保留历史配置摘要。

`scenario_attempt_metrics.json` 除回调次数、模型回调次数和原生重试请求外，还记录 `chunk_vectors_reused`、`chunk_vectors_submitted`、`text_chunks_reused`、`chunk_extractions_reused`、`chunk_extractions_completed` 和 `legacy_extraction_reused`。结合 `knowledge_import_chunk_resume` 排查是否重做；原生 C 回调再次消费完整冻结清单、原生图谱恢复日志从第一个实体开始，都不能单独证明完成块重新抽取/嵌入。模型供应商实际计费不能仅由这些数字推断。

### LightRAG 原生抽取

统一库使用固定的 LightRAG 1.5.7，`src/config/knowledge_import.yml` 的 extraction_version 为 `lightrag-native-1.5.7-v1`。实体/关系抽取、提示词、解析、补充抽取、合并、缓存均由原生流程处理；应用回调只计数并原样转发模型参数及响应，不覆盖 response_format，不追加实体/端点/自关联校验，也不附加“类型+描述哈希”的实体名称。移除了强制 JSON 模式和 `entity_extract_max_gleaning=0`。

模式及补充抽取采用原生默认和环境配置：默认文本分隔符模式、最多一次补充抽取，管理员可通过 LightRAG 的 `ENTITY_EXTRACTION_USE_JSON`、`MAX_GLEANING` 配置。JSON 模式使用原生 `json_object` 请求和解析，不要求自定义严格 JSON Schema 支持。模型名、SDK、地址及向量维度统一由 `src/config/models.yml` 提供，密钥继续仅在服务端环境中配置。

抽取输出语言由 `src/config/knowledge_import.yml` 的 `lightrag_language` 指定，默认 `Chinese`。统一导入及旧七库共用 `src/rag/knowledge_graph_language.py`，显式设置原生 `addon_params.language`，优先于 `SUMMARY_LANGUAGE`，无需额外环境变量。中文模式同时设置原生 `entity_types_guidance`：通过 `src/config/prompts.yml` 的 `knowledge_graph_language_prompt_path` 加载 `src/prompts/knowledge_graph_language_prompt.txt`，类型值使用 `knowledge_import.yml` 的 `lightrag_entity_types_zh`。配置覆盖实体名称、类型、描述、关系起止名称、关键词/展示标签、关系描述；首次及补充抽取的文本、JSON两种模式均收到同一指引，原生实体/关系合并摘要沿用中文语言配置。

`lightrag_entity_types_zh` 包含人物、生物、组织、地点、事件、概念、方法、内容、数据、人工制品、自然物体、其他和未知，共13种类型。可调整中文值，不改英文映射键。模型被要求输出中文类型；原生自动补充的 `UNKNOWN` 或模型仍返回的已知英文类型，在只读展示时按相同配置映射为中文，显式展示译名优先，原生图和向量不因展示映射而改写。设置 `lightrag_language: English` 时不注入中文类型指引，回退使用原类型显示。

更改后重启服务。统一导入将实际语言及完整类型指引保存为 `extraction_language/extraction_language_options` 处理快照；语言、映射值、提示词或共享语言实现变化，以及旧快照缺少新指引时，拒绝复用旧抽取检查点。使用“用当前规则重新分析”创建新批次，保留旧原件及检查点。仅更换抽取模型时仍按原有兼容规则处理，不借机复用不同语言指引的结果。已发布版本保持原样，追加资料也不重算历史节点；已有英文内容仍使用下述离线中文化工具。

这里配置的是输出要求，不增加“必须全中文才发布”的检查。专有名称、型号、缩写、数字和参数允许保留必要原文；ID、来源引用、文件定位、category/side元数据值、JSON键名、entity/relation记录标记和分隔符保持原生契约。

关系引用没有独立实体记录时，交由原生图合并处理，原生可能使用关系说明创建 `UNKNOWN` 类型节点；同名实体按原生规则合并。应用不再在缓存/原生解析之前以 ENTITY_DISAMBIGUATION_REQUIRED 或 EXTRACTION_OUTPUT_INVALID 阻止整份资料。该行为与直接使用同版本 LightRAG 一致，并不证明模型的事实和引用正确；检查结果图谱及来源。原生补充抽取可能增加模型调用次数，实际费用按供应商计费。

保留自定义 C 冻结块入口、category/side 元数据、稳定来源标识和发布对账。最小文档 ingress 用于保留同正文不同来源的 occurrence，随后抽取、合并和失败重试通过原生 pipeline/mailbox。LLM 模型标识使用实际配置模型名，缓存参数和响应内容不作应用改写。`scenario_attempt_metrics.json` 继续记录 frozen_callback_calls、llm_callback_calls、native_failed_retry 及重试请求，不再生成自定义结构校验错误指标。

恢复兼容性记录原生抽取模式、补充抽取及记录数量的有效默认值、模型签名和适配实现摘要；无关历史 Schema 文件修改不再影响恢复。变更抽取环境设置后重启服务。旧严格 Schema 或名称改写下的未完成批次需“用当前规则重新分析”，不能改写历史摘要强制续接。已发布资料保持原图谱；在当前基线上追加资料不会自动重抽或改名历史节点，历史节点可能与新增原生节点并存。

发布先完整复制当前快照、追加新来源、关闭原生存储并逐项对账，再写文件摘要及 manifest，最后一次原子替换 current.json。失败前后旧版本保持可读。发布指针已切换但响应丢失时，启动及错误处理按指针对账为成功。新库图谱缓存随 revision 失效。

维护前停止应用，确保无活跃读取/导入。备份整个统一根目录（包含账本、原件、工作副本、全部版本和指针）；恢复也整目录恢复，不能混用时间点。回退只改统一库指针，重启后图谱和 Agent 统一库查询均使用回退版本；不会改写已有 Chroma 沉淀：

```powershell
$env:SCENARIO_UNIFIED_RAG_ROOT = 'D:\Data\ScenarioUnified' # 管理员明确选择的独立目录
conda run -n test python scripts/unified_import_maintenance.py rollback rev_实际完整版本ID
conda run -n test python scripts/unified_import_maintenance.py cleanup
```

工具持有同一写者锁，且不启动任务 worker；回退前验证完整索引。cleanup 清理已过期、非运行、未被已发布来源引用的草稿/失败/取消检查点（默认7/30天），核对绝对路径并保留轻量历史。随后按 published_versions_retained（默认3，至少3）保留最近完整版本、当前版本、上一基线和仍用于恢复的版本，其余离线清理。必须先停止主应用及独立图谱读者，在线发布从不删除版本，因此在途读取不会失去文件。已发布原件默认保留。应监控磁盘并离线备份，不把临时目录或旧七库当作可清理缓存。

若被反向代理提前拒绝上传，应用收不到请求：核对代理请求体预算，区分代理413与应用 FILE_TOO_LARGE。磁盘不足、解析预算、索引读取预算分别诊断，不能通过截断正文绕过。验收实测与尚未覆盖的故障组合见 `docs/UNIFIED_IMPORT_VALIDATION.md`。

### 已发布图谱离线中文化

停止应用、导入任务及独立图谱读者后执行。工具只持有原 `.writer.lock`，不会启动 worker、迁移或改写导入账本。默认完整备份到统一根目录同级 `Scenario-backups/unified-时间戳`，逐文件校验；可用 `--backup-directory` 指定根目录外的全新目录。备份包含账本、上传原件、工作副本、所有版本及指针，排除运行锁文件。不得将备份提交到 Git。恢复时先停止服务并另行保留现状，再整根目录恢复，禁止混用时间点。

```powershell
$env:PYTHONUTF8 = '1'
$env:SCENARIO_UNIFIED_RAG_ROOT = 'D:\Workspace\Scenario\unified_knowledge'
conda run --no-capture-output -n test python scripts/localize_unified_knowledge.py --publish
# 中断/模型暂时不可用后，使用首次输出的中文化版本ID：
conda run --no-capture-output -n test python scripts/localize_unified_knowledge.py --resume rev_完整中文化版本ID --publish
```

不带 `--publish` 会完成翻译与完整校验，但保持旧指针。默认并发4、每批最多32字段且约10000字符，可用 `--concurrency`（1–8）及 `--batch-size`（1–64）调整。翻译提示词在 `src/prompts/knowledge_localization_prompt.txt`。调用现有 `index_models` 服务端配置；原模型/地址由 manifest 或账本配置快照证明兼容，不能仅凭维度相同换模型。没有密钥、供应商失败、字段/数字验证失败时保留旧指针和断点，修复后续接；提示词版本、embedding 配置或基线变化禁止续接。

原描述汉化保留英文实体名称和原生类型。若页面仍显示 `Plan Formulation`、`method` 等，使用独立的展示汉化模式（同样须先停止应用及独立读写任务）：

```powershell
conda run --no-capture-output -n test python scripts/localize_unified_knowledge.py --display-only --publish
# 续接展示汉化时仍需指定 --display-only，不能混用描述汉化断点。
conda run --no-capture-output -n test python scripts/localize_unified_knowledge.py --display-only --resume rev_完整展示版本ID --publish
```

展示提示词为 `src/prompts/knowledge_display_localization_prompt.txt`，以已有描述辅助名称消歧，固定翻译原生类型。可沿用 `--translation-model`、`--disable-thinking` 和 `--reasoning-effort low|high|max` 选择同供应商翻译模型及其支持的生成参数。新增节点属性 `display_label/entity_type_label` 仅用于展示；API 的 `label/entity_type` 优先读取这些属性，空白值回退原字段，节点详情保留 `original_label`。画布、图例、搜索、节点/关系详情均使用中文展示名，原英文名仍可搜索。纯型号和缩写（含版本号）可以保持原样；普通英文名称及 `UNKNOWN` 不允许原样充当完成译文。无通行中文译名的软件名称可括注已有描述支持的中文类型。多个原生实体即使译成同名中文也保留独立 ID。

展示模式保留已有 `localization` 保护元数据，新增独立 `display_localization.version=scenario-graph-display-zh-v1`。除 GraphML 与 manifest 外，所有发布文件（包括全部向量、原文和缓存）逐字节不变；不请求 embedding、不改变检索名称或端点。完整备份、断点、不可变版本发布与回退机制与描述模式相同。追加导入后新实体可能尚无展示译名，需再次检查和补译；历史摘要不代表新实体已翻译。

当前翻译LLM不可用时，可加 `--translation-model 管理员指定的同供应商模型名`，只覆盖工具进程的聊天模型；不修改 `models.yml`、服务地址或embedding模型。已保存译文继续保留其真实模型来源，manifest列出实际产生译文的全部模型。截断JSON会在同一有界工作者中缩小批量重新调用，不将部分响应写入有效结果。401/403立即停止，避免对权限或额度限制重复重试。

支持 `enable_thinking=false` 的模型可加 `--disable-thinking`，例如管理员指定的 `qwen3.8-27b`。参数仅影响本次翻译调用，不修改应用抽取配置；字段断点记录实际生成参数。不要对不支持该参数的模型强制使用。

`localizations/rev_*/` 保存副本、去重字段翻译及 embedding 断点，不作为原生模型缓存。只翻译节点 `description`、关系 `description/keywords`，保留 `<SEP>`、数字、名称、ID、端点、方向、权重、来源及所有其他元数据。原件、269等实际数量的原文块、块向量、历史模型缓存及 `scenario_chunk_progress` 均保持原字节；实体/关系向量 `content` 与图逐项对应，同时更新 Float16/zlib/Base64 压缩向量和归一化 Float32 检索矩阵。超出 embedding token 上限时失败，不截断后发布。

验证涵盖原文 fingerprint、图结构/来源、全部向量记录ID及元数据、模型/维度、压缩向量与矩阵、原生状态对账，以及递归文件 SHA256（包括检查点）。全部通过后在独立中文化工作目录复制发布候选，重命名为不可变版本，原子替换 `current.json`。候选复制中断后保留不完整副本并重新复制。保留原 import_id 及来源身份，增加 `localization.version= scenario-graph-zh-v1` 等派生版本元数据；原导入批次及其处理快照不改写。指针切换前失败可重试，候选已进入 versions 时会核验后完成切换。旧版本仍可用 `unified_import_maintenance.py rollback rev_旧ID` 回退。

原始英文缓存和检查点作为历史证据保留，不能机械翻译后冒充模型原响应。中文化 manifest 标记历史 `protected_documents`，后续追加版本继承此标记；已处理历史文档可正常读取、新文档可首次追加，但禁止重抽历史文档或执行会用历史英文缓存重建的原生失败清理。此类重试返回 `LOCALIZED_REPLAY_UNSUPPORTED`，需要在最新中文基线上“用当前规则重新分析”创建独立新批次，保留失败副本；不能在原失败副本上强行恢复。这样牺牲此类原生失败恢复的复用，避免中文描述被悄然还原为英文。

验证测试始终隔离继承的真实统一根目录，同时设置临时 `SCENARIO_DB_PATH` 与 `SCENARIO_LOG_DIR`，并使用模型替身。中文化工具无需启动 main，也不接触旧七库、Chroma 或用户场景数据库。
