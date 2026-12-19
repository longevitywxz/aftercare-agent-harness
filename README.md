# Aftercare · 设备售后诊断 Agent

**Python · FastAPI · LangGraph · MySQL · Kafka · MCP**

面向学习机和联网打印机的售后工单系统。客服提交故障后即可获得工单号，后台异步检查缺失信息、查询设备手册，并将排查建议和依据写回工单。采纳和派单由客服确认。

[本地运行](docs/quickstart.md) · [系统架构](docs/architecture.md) · [评测报告](docs/evaluation.md) · [作品集](https://github.com/longevitywxz/rag-agent-portfolio)

## 操作演示

打印机提示纸张尺寸不匹配。客服查阅手册后，记录「已核对实际装纸尺寸」。工单从 v1 更新到 v2，后台需要根据最新记录判断还有哪些检查要做。

![打印机故障建单、查看手册依据和补充排查记录](docs/assets/demo.gif)

*离线演示使用模拟模型和 SQLite 队列。MySQL、Kafka 和 MCP 可按需启用。*

## 从故障描述到排查建议

- **信息不足时先追问。** [受理与研判工作流](backend/agents/workflow.py)将缺项检查和诊断分开。信息齐全后，研判角色按设备类型查找适用手册和已审核经验，可通过[只读 MCP 工具](docs/mcp-skills.md)访问资料。
- **补充记录后拦截旧建议。** [工单服务](backend/tickets/)在同一事务保存工单和待发事件。后台按事件去重，写回时核对工单版本，采纳前复核已完成的检查项。
- **调用中断后避免重复请求。** Worker 租约失效时，[恢复逻辑](backend/analysis/runtime.py)检查外部调用记录。若请求已发出但结果未知，系统暂停自动重试，等待人工确认。

## 评测

| 验证内容 | 结果 |
| --- | --- |
| [模型诊断](docs/evaluation.md) | 调整输出格式约束和转人工条件后，Qwen Plus 在同一组 7 例中从 1 例通过提高到 5 例。账号问题仍出现不必要的转人工，驱动故障仍会误判为网络问题。 |
| [重复与过期消息](https://github.com/longevitywxz/rag-agent-portfolio/blob/main/docs/evaluation.md) | MySQL 与 Kafka 回放 1 万张模拟工单，2,000 条重复消息未触发额外提取，500 条过期事件全部被拦截。使用模拟提取器。 |
| [重复建议](reports/check-policy.json) | 枚举 3 个检查项的 64 种完成与建议组合，规则过滤后，已完成动作被重复建议的次数从 48 降至 0。 |

[本地启动与服务配置](docs/quickstart.md) · [故障恢复测试](tests/test_recovery.py) · [数据来源与许可](docs/source-and-license.md)
