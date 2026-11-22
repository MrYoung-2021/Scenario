## Python环境
本机下使用conda的test环境

## 适用范围与协作原则

- 本文件适用于整个仓库。修改前先阅读相关代码、测试，以及 `README.md` 和 `docs/RUNBOOK.md` 中对应的说明。
- 默认使用中文沟通和编写项目说明；代码标识符沿用现有英文命名。
- 保留已有功能、数据及用户未提交的改动，围绕当前任务进行必要修改，避免无关重构和全文件格式化。
- 本机环境遵循上方原有约定，统一使用 Conda `test` 环境。README 和运行手册中的 `.venv` 创建示例不作为本机环境切换指令。

## 项目概况与目录职责

Scenario 是军事想定工作区，按背景、编成、任务、定稿四个步骤生成、确认和恢复想定。后端使用 FastAPI、Pydantic、SQLite/aiosqlite，生成与检索使用 LangChain、LangGraph、Chroma 和 LightRAG；前端为原生 HTML、CSS、JavaScript。

| 路径 | 职责 |
| --- | --- |
| `src/main.py` | FastAPI 入口、应用生命周期、路由注册、静态资源挂载及旧接口 |
| `src/api/` | HTTP 路由、请求响应适配和依赖接入 |
| `src/schemas/` | 输入输出模型、枚举及字段校验 |
| `src/services/` | 工作流、生成、地址查询、检索、知识沉淀和审核等业务逻辑 |
| `src/repositories/` | 场景持久化、版本管理和数据库迁移 |
| `src/agents/`、`src/models/`、`src/rag/` | Agent 编排、模型工厂和知识检索实现 |
| `src/config/`、`src/prompts/` | YAML/JSON 配置和提示词模板 |
| `src/utils/` | 配置读取、路径处理、日志和旧会话存储等公共能力 |
| `src/static/` | 页面 `new_new.html`、脚本 `scenario.js`、样式 `scenario.css` 及本地前端依赖 |
| `tests/unit/`、`tests/integration/` | 单元测试和 API 集成测试 |
| `scripts/validate_migration.py` | 对指定数据库副本执行并检查迁移 |
| `docs/RUNBOOK.md` | 配置、备份、迁移、启动和维护流程 |

## 开发与运行

命令默认从仓库根目录在 PowerShell 中执行：

```powershell
conda activate test
python -m pip install -r requirements.txt
```

仅在缺少依赖或依赖发生变更时执行安装。无法在当前 shell 中激活环境时，使用 `conda run -n test python ...`，不要改用系统 Python 或另建环境。项目文档要求 Python 3.11/3.12；遇到版本不符时先报告差异，避免擅自重建现有环境。

启动前将 SQLite 指向开发副本或新的临时数据库，避免默认打开用户数据库：

```powershell
$env:SCENARIO_DB_PATH = Join-Path $env:TEMP ("scenario-development-" + [guid]::NewGuid().ToString("N") + ".db")
python -m uvicorn main:app --app-dir src --host 127.0.0.1 --port 8000
```

- 页面：`http://127.0.0.1:8000/static/new_new.html`。
- 健康检查：`http://127.0.0.1:8000/api/health`。
- 模型密钥通过服务端环境变量提供，例如 `DASHSCOPE_API_KEY`、`OPENAI_API_KEY`；不要写入源码、配置、前端或测试数据。
- `pytest.ini` 已配置 `pythonpath = src`。保持现有以 `src` 为导入根目录的方式，不为解决局部导入问题批量改写包路径。
- `src/utils/path_tools.py` 的 `get_project_root()` 实际返回 `src` 目录；使用路径辅助函数时核实这一基准，不要与仓库根目录混淆。

## 实现约定

- 依照现有分层扩展功能：路由处理 HTTP，服务承载业务规则，仓储处理数据库，Schema 负责数据契约。优先复用已有配置、日志和模型工厂。
- Python 使用四空格缩进；新增或修改的公共函数尽量提供类型标注，遵循所在模块的命名和异步风格。异步请求链路中避免直接引入阻塞网络调用。
- 保持“背景 → 编成 → 任务 → 定稿”的前置确认规则、版本冲突检查、历史版本快照、上游变化后下游状态失效及生成请求幂等性。
- 生成失败或取消时保留已有有效结果；修改相关逻辑时检查状态恢复和并发行为。
- 新页面使用 `/api/scenarios` 工作流接口；保留已弃用的 `/api/chat` 兼容行为，除非任务明确要求移除。
- 流式生成采用 NDJSON。调整事件、错误结构或 Schema 字段时，同步检查前端消费逻辑、旧输入兼容逻辑和 API 测试。
- 前端沿用现有静态资源结构；渲染模型输出时保留 `DOMPurify.sanitize` 清洗，不直接把未清洗的模型输出插入 HTML。更新资源版本参数时同步检查前端契约测试。
- 提示词和可配置参数优先放在 `src/prompts/`、`src/config/`，通过现有加载器读取；新增依赖写入 `requirements.txt`。

## 检索与知识约定

- 保持普通 Chroma 优先检索，低分、空结果或已审核命中不足时，再按类别和阵营检索统一库当前发布版本。旧七库原地封存，不再接入 Agent；红蓝查询包含本方和 shared，排除另一方及 unknown。
- 保留类别、层级、阵营、来源、来源 ID、审核状态和内容哈希等元数据；避免跨库混用或绕过内容去重。
- 自动沉淀条目默认 `verified=false`，经人工批准后才计入可靠命中；反馈集合与事实知识分开。
- 知识沉淀使用有界异步队列，队列满、模型失败或写入失败不应阻断当前检索与生成。
- 复用现有结构化日志与脱敏机制，保留请求、场景、步骤和耗时等必要上下文，不记录明文密钥。

## 数据保护与迁移

- `src/lw_db/` 包含用户 SQLite 数据库和 Chroma 持久化文件；根目录的 `environment/`、`red_formation/`、`blue_formation/`、`red_weapon/`、`blue_weapon/`、`red_task/`、`blue_task/` 为知识库数据目录，不作为可随意清理的缓存。
- `SCENARIO_DB_PATH` 仅隔离会话/场景 SQLite 数据，不会同时隔离 Chroma 或 LightRAG。涉及知识库写入的开发和验证，应使用临时存储、数据副本或测试替身。
- 数据库结构变更通过 `src/repositories/migrations.py` 管理，保持迁移可重复执行，并保留旧会话、消息、任务配置及迁移映射。
- 迁移验证脚本会实际修改传入数据库，必须指向副本。操作真实数据库前依照运行手册停止服务并创建带时间戳备份。
- 不将测试产生的数据库、知识索引、日志、备份和密钥文件纳入提交；不要因这些文件已被 Git 跟踪而覆盖或删除用户数据。

## 验证与交付

按改动范围选择验证。业务逻辑和 API 变更先运行相关测试；跨模块变更或交付前执行完整测试和语法编译检查，依赖变更时额外检查依赖一致性：

```powershell
conda run -n test python -m pytest -q tests/unit/test_scenario_service.py
conda run -n test python -m pytest -q
conda run -n test python -m compileall -q src
conda run -n test python -m pip check
```

- 首条命令为定向测试示例，按实际修改替换测试文件；完整测试通过后，不在代码未变化时重复执行。
- 测试使用临时数据库和模型、地址服务、LightRAG 的替身，不依赖真实密钥或外部网络。为业务行为变化补充有效回归测试，不为纯文档或低影响样式修改添加形式化测试。
- 前端功能修改运行相关契约测试，并在可用时检查页面交互、流式输出和 Markdown 显示；契约测试不能替代浏览器检查。
- 纯文档修改检查内容、路径、命令和 `git diff --check`，无需启动服务或运行全量测试。
- 完成后说明改动、实际执行的验证及结果；未执行或受环境限制的检查应明确说明。配置、接口或操作流程变化时同步更新对应文档。
