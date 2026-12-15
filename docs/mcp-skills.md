# MCP 只读工具与按需加载 Skill

工单进入研判后，Worker 可以通过 MCP 查询本次任务允许读取的四类资料。设备与问题方向决定要加载的本地操作说明。受理、人工确认和写回仍由原工作流负责。

## 本地运行

使用 Python 3.12，在仓库根目录安装 requirements.txt。按[快速启动](quickstart.md)运行 API 和 Worker。两个终端都设置以下变量，使用 Compose 时可放进 .env。

```sh
export HMX_WORKFLOW_VARIANT=two
export HMX_MODEL_MODE=demo
export HMX_TOOL_TRANSPORT=mcp
export HMX_SKILL_MODE=routed
export HMX_MCP_TIMEOUT_SECONDS=15
```

PowerShell 使用 `$env:HMX_TOOL_TRANSPORT='mcp'` 等价写法。新路径要求 paper_memory_mode=titles。API 与 Worker 配置须一致，部署时先处理完旧事件。原生默认值为 native/off。direct 使用相同四项读取但直接调用 Python。Skill 模式 off、all、routed 分别代表关闭、全量对照、按需加载。

## 工具与隔离

[服务和客户端](../backend/agents/mcp_tools.py)用官方 Python SDK。每次研判创建进程内 MCP 会话，初始化后通过 tools/list 核对目录，再通过 tools/call 依次调用。图节点决定顺序，每次调用先从持久化预算扣一次。未进入研判的缺项工单不会执行这四次读取。

- get_ticket_snapshot 取事件版本及模型可见字段，描述保留末尾 850 字符。
- find_approved_sources 取适合设备和当前故障方向的手册摘要。
- get_diagnostic_sop 读取当前类别最新已发布 SOP。写回和采纳再核对版本与正文摘要。
- search_approved_history 查询同一用户可见的已审核经验，遵循原设备范围和预算。无适用记录时可返回空数组。

调用参数均为 {}，用户、设备及工单由 Worker 绑定。没有派单、修改和关闭工具。工具缺失、读取失败、返回不一致或超时会中止本次自动研判。超时限制等待时间，后台阻塞读取可能稍后才结束。未开放跨用户远程接口。

独立客户端可以用当前虚拟环境的 Python，参数为 `-m backend.agents.mcp_tools`，工作目录为仓库根目录。stdio 服务仅展示内置 TS-02 样例和临时数据库，历史结果为空。用以下命令实际启动子进程、发现工具并检查四次调用及非法参数。

```sh
python -m pytest -q tests/test_mcp_skills.py -k stdio
```

## Skill 路由

[路由代码](../backend/agents/skill_loader.py)按固定目录选择 [打印机网络](../backend/skills/printer-network-diagnosis/SKILL.md)、[纸张与耗材](../backend/skills/printer-paper-diagnosis/SKILL.md) 或 [学习机播放](../backend/skills/tablet-playback-diagnosis/SKILL.md)。routed 每次读取零或一份 SKILL.md，注入研判指令。文件名、字符数和摘要进入 trace。Skill 是本地指导规则，数据库 SOP 单独加载。未使用 MCP Skills 扩展。

初版命中“课程”就加载播放说明，会误选“作业应用白屏，课程都能打开”。现在按更正后的分句检查媒体与异常线索，并测试否定描述和未命中时不加载的情况。规则无法覆盖全部自然语言表达。

## 2026-12-15 离线验收

```sh
python -m evaluation.mcp_replay
python -m pytest -q
```

Windows、Python 3.12、mcp 1.30.0、SQLite、脚本模型。五组轮换顺序运行[相同的 24 张冻结合成工单](../evaluation/device_cases_v2.json)，各组独立临时库。每组 30 次模拟模型调用，20 次进入资料研判。[回放脚本](../evaluation/mcp_replay.py)按原有断言评分，并对照每轮状态、版本、提取结果、资料、步骤、人工标记及经验 ID，差异均为 0。

| 路径 | 通过 | 工具次数 | Skill 正文总字符 | 整单 P50 / P95 (ms) |
|---|---:|---:|---:|---:|
| 旧路径 / 关闭 | 24/24 | 30 | 0 | 125.73 / 166.63 |
| 四工具直调 / 按需 | 24/24 | 80 | 3592 | 147.69 / 223.91 |
| MCP / 关闭 | 24/24 | 80 | 0 | 148.36 / 196.37 |
| MCP / 全量 | 24/24 | 80 | 16460 | 150.94 / 215.99 |
| MCP / 按需 | 24/24 | 80 | 3592 | 150.50 / 210.25 |

按需相对全量减少 78.2% 的 Skill 文件注入字符（含头部和分隔符），不含 SOP、工具结果和基础提示词。未测真实 Token、费用或模型效果。脚本模型不理解指令，验收只验证装配、分流和业务回归。P50/P95 为单轮整单墙钟时间，含建单、补充和本地处理。对比传输方式应看四工具直调与 MCP 按需两组，中位数相差 2.81 ms。小样本尾延迟有波动，不能推断线上收益。

全量测试通过 86 项，其中[新增 17 项](../tests/test_mcp_skills.py)。含 stdio 工具发现与执行、Skill 选择、已审核历史隔离、缺失 SOP、工具缺失、预算、畸形响应和超时。3 条警告来自既有测试的短 JWT 测试密钥。未在本轮回放中连接付费模型、生产消息队列或外部向量库。
