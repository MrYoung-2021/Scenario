# 旧七库封存说明

自本次统一检索改造起，以下 LightRAG 目录原地封存，默认 Agent 和图谱不再连接：

| 仓库根目录下的路径 | 历史用途 |
| --- | --- |
| `environment/` | 环境 |
| `red_formation/` | 红方编成 |
| `blue_formation/` | 蓝方编成 |
| `red_weapon/` | 红方武器 |
| `blue_weapon/` | 蓝方武器 |
| `red_task/` | 红方任务 |
| `blue_task/` | 蓝方任务 |

封存通过取消运行接入实现，保留原路径、文件内容和权限；不移动、不删除、不重建索引，也不自动将资料合并到统一库。后端精简已移除未被调用的 `rag/lightrag_deepseek.py` 历史读写封装和检索器的七库回退分支；旧工具如曾直接导入该内部封装，需改用统一资料导入流程，历史查看使用下述只读图谱入口。维护时不要将这些目录当作缓存清理。

Agent 继续优先使用 Chroma；需要补充资料时，读取 `SCENARIO_UNIFIED_RAG_ROOT/current.json` 指向的完整已发布版本。统一库未配置、未发布或损坏时不回退旧七库。普通 Chroma、独立反馈集合及用户场景 SQLite 不在这次七库封存范围内，已有内容继续保留。

默认 `src/config/knowledge_graph.yml` 为 `mode: unified`、`default_source_id: unified`。如需查阅历史图谱，复制该文件到管理员本地配置，将 `mode` 改为 `legacy`、`default_source_id` 改为所需旧源（例如 `environment`），保留 `legacy_sources`，通过 `SCENARIO_KNOWLEDGE_GRAPH_CONFIG` 指定后重启。若同时配置统一根目录，sources 可能另含统一源；历史查看只读文件，不初始化 LightRAG，不改变 Agent 的统一库检索接入。查看结束后移除该本地配置覆盖并重启。

统一库发布、备份及回退遵循 [运行手册](RUNBOOK.md#统一资料导入运维)。历史目录需要额外备份时先停止相关读写进程，复制完整目录到带时间戳的备份位置；本次改造没有为旧库生成新的备份副本。
