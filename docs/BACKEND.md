# 后端结构与阅读顺序

后端按 HTTP 适配、业务规则、持久化和外部能力分层。四步工作流使用 `/api/scenarios`；旧 `/api/chat` 保留独立兼容适配，避免两套流程互相约束。

| 层次 | 入口与职责 |
| --- | --- |
| 应用 | `src/main.py` 提供 Uvicorn 入口；`application.py` 装配路由、异常处理、静态资源及资源生命周期 |
| HTTP | `src/api/*_routes.py` 校验请求、调用服务并适配响应；生成输出为 NDJSON |
| 契约 | `src/schemas/` 定义请求、响应、枚举与字段校验 |
| 工作流 | `scenario_service.py` 管理输入和确认；`generation_service.py` 管理生成准备、幂等、流事件与失败恢复 |
| 概述 | `mission_brief_service.py` 管理分析、证据和草稿保护；与正式步骤版本分开保存 |
| 持久化 | `src/repositories/` 管理 SQLite、事务和迁移；`utils/chat_history_handler.py` 保留旧会话的异步存储 |
| 生成 | `agents/scenario_generator.py` 组装步骤提示词；`agents/runtime.py` 统一创建、调用和流式消费 Agent |
| 旧聊天 | `agents/legacy_chat.py` 顺序生成并缓存背景、编成、任务，提供修订与独立反馈总结 |
| 模型 | `src/models/` 统一角色配置、模型工厂和 LightRAG 回调，按需读取密钥 |
| 知识管理 | `knowledge_service.py` 处理列表、新增、去重、审核和删除；同步存储调用放入有界线程池 |
| 检索 | `retrieval_registry.py` 管理共享 Chroma 实例、检索器及沉淀消费者；`retrieval_service.py` 选择普通结果或统一库回退 |
| 知识存储 | `rag/rag.py` 处理 Chroma 分类读写；`unified_retrieval_service.py` 只读查询统一库发布版本 |
| 导入与图谱 | `knowledge_import_service.py` 管理导入阶段和发布；`unified_lightrag_adapter.py` 对接原生建图；图谱服务独立只读 |
| 公共能力 | `src/utils/` 提供路径、配置、提示词加载及脱敏日志；提示词统一调用 `load_prompt(name)` |

建议从 `application.py → api/scenario_routes.py → scenario_service.py / generation_service.py → scenario_repository.py` 阅读主工作流。模型相关实现再看 `agents/scenario_generator.py → agents/runtime.py → models/factory.py`；知识链路从 `retrieval_registry.py` 进入。

## 合并后的规则

- 管理、检索、沉淀共用一个事实知识 Chroma 实例；反馈单独使用 `feedback` 集合。注册表以锁保护按需创建，导入应用时不会创建模型或打开知识存储。
- 普通 Chroma 达到相关度和审核命中要求时直接返回；否则按类别与阵营查询统一库当前发布版本。旧七库不参与回退，专家与反馈检索不调用统一库。
- Chroma 同步和异步写入共用分块、ID、默认元数据与相似度结果处理。既有 ID 和内容哈希算法不变，不重写历史条目。
- 步骤生成统一组装用户选择、自定义要求和已确认上下文；修订仍携带当前正文和修订意见，定稿只整合已确认步骤。
- 旧聊天每完成一个阶段即保存缓存；失败保留已完成结果。阶段提示直接发送，修订退出时回收后台总结任务。

## 已删除的停用实现

- 依赖缺失模块、未接入路由的旧 `scenario_agent.py` LangGraph 流程及其专用 `ReactAgent`、消息裁剪中间件和 `agent.yml`。
- 无调用的同步 `ConversationStore`，保留异步会话存储、旧表及迁移映射。
- 无调用的百科采集脚本、旧七库 LightRAG 读写封装与检索器中的七库回退逻辑。
- Chroma 中无调用的文档/Skills 导入和无分类查询方法、会写真实知识库的模块运行示例。
- `/api/test` 模拟流接口、无使用方的提示词加载函数、失效配置键及专用依赖声明。

`new_agent.py` 与 `react_agent.py` 的现用部分已归入职责明确的三个 Agent 模块，不再保留旧内部导入路径。旧 HTTP 兼容接口仍在，旧七库目录和用户数据库未作迁移或清理；历史图谱查看见 [旧七库封存说明](LEGACY_KNOWLEDGE_ARCHIVE.md)。

## 验证与维护

使用 Conda `test` 环境。相关测试覆盖步骤提示词、旧聊天缓存及中断回收、存储共享与反馈隔离、同步/异步写入一致性；现有完整测试继续覆盖工作流、迁移、检索、导入和发布恢复。

```powershell
conda run -n test python -m pytest -q
conda run -n test python -m compileall -q src
conda run -n test python -m pip check
git diff --check
```

测试注入临时数据库和模型、知识存储替身。`SCENARIO_DB_PATH` 仅隔离场景 SQLite，不能作为 Chroma 隔离手段；启动或手动验证前仍应遵循 [运行手册](RUNBOOK.md)。
