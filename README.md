# 多品类终端设备售后诊断 Agent · Aftercare

[作品集](https://github.com/longevitywxz/rag-agent-portfolio) · [操作演示](#操作演示) · [本地运行](docs/quickstart.md) · [架构](docs/architecture.md) · [评测](docs/evaluation.md) · [CI](https://github.com/longevitywxz/aftercare-agent-harness/actions/workflows/ci.yml) · [MIT](LICENSE)

面向学习机和联网打印机售后。用户提交故障，后台检查缺失信息、查询适用资料，将建议和依据写回原工单。客服确认后才能采纳和派单。

## 操作演示

**打印机提示纸张尺寸不匹配，客服如何跟进？** 提交工单后，先看后台给出的排查建议和手册出处。客服确认已检查实际装纸尺寸并保存，原工单从 v1 更新到 v2，建议仍待人工确认。

![从打印机工单入队到核对手册、更新排查记录](docs/assets/demo.gif)

约 13 秒 · 本地模拟模型 · SQLite 队列 · [查看原图](docs/assets/demo.gif) · [在本机复现](docs/quickstart.md) · [查看评测范围](docs/evaluation.md)

<details>
<summary>查看静态截图</summary>

下图来自本项目的本地演示验收：创建工单、等待后台分析、保存已完成检查、查看安全执行轨迹。

![售后工单实际运行截图](docs/assets/screenshot.png)

</details>

## 从建单到写回

1. **建单**　[工单服务](backend/tickets/)在同一事务保存工单与 Outbox 事件，提交后即可返回工单号。默认用 SQLite 演示，外部 MySQL、Kafka 和 Milvus 需另行配置。
2. **诊断**　[工作流](backend/agents/workflow.py)通过 LangGraph State 传递受理结果。信息不足时等待补充，信息齐全后按设备范围查资料、生成建议。
3. **工具与技能**　默认走原生调用。可选 [4 个只读 MCP 工具](backend/agents/mcp_tools.py)查询工单快照、手册、SOP 和审核经验。[Skill 加载器](backend/agents/skill_loader.py)按需选择打印机网络、纸张或学习机播放排障说明。
4. **恢复与写回**　[执行控制](backend/analysis/runtime.py)检查调用预算、租约和工单版本。外部调用结果不明时暂停自动重发，等待人工确认。旧版本结果无法覆盖新工单。

<details>
<summary>展开业务流程图</summary>

![业务流程图](docs/assets/cover.svg)

</details>

## 评测与复现

| 检查范围 | 结果与限制 |
| --- | --- |
| [公开版 Qwen 回归](docs/evaluation.md) | 固定 7 例通过数 1 → 5。账号问题仍过度转人工，驱动问题仍可能误判为网络故障。 |
| [MCP 与 Skills 回放](docs/mcp-skills.md) | 5 组脚本模型各通过 24/24。全量改为按需加载后，Skill 正文从 16,460 降至 3,592 字符。未测真实 Token 费用。 |
| [历史双角色对照](docs/evaluation.md) | 本地 Qwen、24 张合成工单，单角色 6/24 → 双角色 19/24，Chat 调用 21 → 31 次。 |
| 手册范围过滤 | 11 段手册、20 条标注查询，平均 Recall@3 从 82.5% 升至 95.0%，超范围候选从 22 条降至 0 条。 |
| 消息回放 | MySQL 和 Kafka 上模拟 1 万张工单，2,000 条重复投递未触发额外提取，500 条过期事件被拦截。提取器使用替身。 |

安装依赖后，在仓库根目录检查工具隔离、技能路由和异常恢复，无需模型密钥。

```sh
python -m pytest -q tests/test_mcp_skills.py tests/test_recovery.py
```

[评分口径与失败记录](docs/evaluation.md) · [完整测试目录](tests/)

## 快速开始

需要 Python 3.12。完整的密码、容器和真实模型配置见[启动说明](docs/quickstart.md)。

```sh
pip install -r requirements.txt
uvicorn backend.main:app_factory --factory --host 127.0.0.1 --port 18083
```

另开两个终端，分别启动Worker与前端：

```sh
python -m backend.worker --serve
```

```sh
python -m scripts.serve_frontend --port 5174 --api-port 18083
```

打开 **http://127.0.0.1:5174**。本机演示账号 `user`，密码 `demo-password`；部署前按说明修改。默认Compose使用SQLite，外部Kafka/MySQL/Milvus需要另配。

## 代码目录

| 目录 | 负责什么 |
| --- | --- |
| `backend/tickets/` | 建单、补充、采纳、派单、版本与安全轨迹 |
| `backend/agents/` | 受理、研判、角色输出与设备范围 |
| `backend/analysis/` | 持久预算、租约、运行与恢复 |
| `backend/knowledge/` | 经验审核、确认事实与动作必要性 |
| `backend/infra/` | 队列、模型与检索适配 |
| `frontend/` | 独立交互页面 |
| `evaluation/`、`tests/` | 模型对照、规则与异常验收 |
| `docs/`、`reports/` | 启动、架构、结果与限制 |

## 文档与参与

[架构与文件讲解](docs/architecture.md) · [学习顺序](docs/learning.md) · [改进记录](CHANGELOG.md) · [下一步](docs/roadmap.md) · [参与贡献](CONTRIBUTING.md) · [安全说明](SECURITY.md)

业务思想参考公开工单介绍，代码独立实现。自写实现使用MIT许可，不包含课程源码、用户数据库或模型密钥。[来源与许可边界](docs/source-and-license.md)

另一个项目：[ClauseGuard 保险顾问 Agentic RAG](https://github.com/longevitywxz/insurance-agentic-rag)，重点是条款条件、版本与可追溯证据。
