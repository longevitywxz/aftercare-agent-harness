<div align="center">

# Aftercare 售后工单 Agent

**受理与研判 · 异步处理 · 失败恢复 · 人工采纳**

Inspectable support tickets with bounded role handoffs and human approval.

[![本地体验](https://img.shields.io/badge/本地体验-无需密钥-236674?style=flat-square)](docs/quickstart.md)
[![操作演示](https://img.shields.io/badge/操作演示-查看动图-455A64?style=flat-square)](#操作演示)
[![评测报告](https://img.shields.io/badge/评测报告-结果与失败样例-286857?style=flat-square)](docs/evaluation.md)
[![Stars](https://img.shields.io/github/stars/longevitywxz/aftercare-agent-harness?style=flat-square&label=Stars&color=BD8734)](https://github.com/longevitywxz/aftercare-agent-harness/stargazers)
[![CI](https://github.com/longevitywxz/aftercare-agent-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/longevitywxz/aftercare-agent-harness/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-487867?style=flat-square)](LICENSE)

[快速开始](docs/quickstart.md) · [架构与目录](docs/architecture.md) · [评测与限制](docs/evaluation.md) · [版本下载](https://github.com/longevitywxz/aftercare-agent-harness/releases) · [反馈问题](https://github.com/longevitywxz/aftercare-agent-harness/issues)

</div>

**Aftercare 是一个帮助客服处理设备故障工单的系统。** 用户描述学习机或打印机故障，受理角色检查信息，研判角色查适用资料并提出建议；客服确认后再采纳。模型提出建议，业务程序控制状态和写回。

**[MCP 与 Skills · 接入说明和五组回放](docs/mcp-skills.md)**　可选启用 4 个只读工具，按设备和症状加载 3 类排障 Skill。下方动图使用原生离线流程。

## 操作演示

**打印机提示纸张尺寸不匹配，客服如何跟进？** 提交工单后，先看后台给出的排查建议和手册出处。客服确认已检查实际装纸尺寸并保存，原工单从 v1 更新到 v2，建议仍待人工确认。

![从打印机工单入队到核对手册、更新排查记录](docs/assets/demo.gif)

约 13 秒 · 本地模拟模型 · SQLite 队列 · [查看原图](docs/assets/demo.gif) · [在本机复现](docs/quickstart.md) · [查看评测范围](docs/evaluation.md)

<details>
<summary>查看静态截图</summary>

下图来自本项目的本地演示验收：创建工单、等待后台分析、保存已完成检查、查看安全执行轨迹。

![售后工单实际运行截图](docs/assets/screenshot.png)

</details>

- **本地体验：** 按[启动说明](docs/quickstart.md)运行，默认演示模式不需要模型密钥。
- **业务重点：** 信息不全先追问；已确认做过的排查不重复建议；旧版本结果不覆盖新工单。
- **执行重点：** 请求预算、事件幂等、失败状态与人工确认；外部调用结果未知时不盲目重试。

## 它解决什么问题

![Aftercare 售后工单 Agent业务流程示意](docs/assets/cover.svg)

| 业务中会遇到的问题 | 项目怎么处理 |
| --- | --- |
| 客户描述不完整或更改了信息 | 受理检查缺项，补充或更正后形成新版本 |
| 同一条消息重复投递 | 工单与Outbox同事务保存，按事件身份幂等处理 |
| 模型重复建议用户已做过的检查 | 独立保存3种确认事实，经验候选与采纳前均复核 |
| 模型输出额外字段或错误来源 | JSON Schema校验、资料适用范围与版本校验，不直接采用原始输出 |
| 请求发出后进程崩溃或模型超时 | 持久记录调用阶段，未知结果不自动重发；保留明确处理入口 |
| 模型建议被直接变成业务操作 | 客服确认后才采纳和派单，写回时再次核对版本 |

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

## 架构与技术栈

```mermaid
flowchart LR
    A[录入故障] --> B[工单与Outbox]
    B --> C[独立Worker]
    C --> D[受理角色：事实与缺项]
    D --> E[研判角色：资料与建议]
    E --> F[来源、版本与动作校验]
    F --> G[回写建议，客服确认]
```

| 部分 | 实现 |
| --- | --- |
| 前端与接口 | 独立 HTML/CSS/JavaScript，FastAPI、Pydantic |
| 角色协作 | LangGraph共享State；单/双角色对照，默认受理与研判 |
| Harness | 持久请求预算、输出校验、执行租约、不确定调用与失败恢复 |
| 资料与经验 | 设备适用范围过滤、Milvus适配、已审核历史经验；Memory Wiki可选 |
| 业务与异步 | SQLAlchemy、SQLite/MySQL、事务Outbox、Kafka适配与事件幂等 |
| 交付 | pytest、GitHub Actions、Docker、独立API/Worker/前端 |

双角色在图内通过State交接，Kafka负责业务事件，不使用A2A。默认工作流的资料工具由节点调用；不把每个步骤都描述为模型自主选工具。[详细取舍](docs/architecture.md)

## 评测结果，连同失败一起公开

| 检查 | 修改前 | 修改后 |
| --- | --- | --- |
| 固定7例真实Qwen任务回归 | 1/7 | 5/7，仍有2例失败 |
| 64种确定性动作组合中的冗余已确认动作 | 48 | 0；不是模型理解准确率 |
| 程序检查 | — | 69项通过 |
| 干净环境交付 | — | GitHub Linux测试、镜像构建与启动健康检查通过 |

仍失败的两例：**账号问题过度转人工、驱动问题误分为网络问题**。小样本单轮结果不证明普遍提升，也没有把同时修改的多个因素分开归因。
历史角色对照、基础设施压测和Memory Wiki实验单独列出，不混成当前版本成绩。

→ [查看前后结果、失败样例、费用与评分口径](docs/evaluation.md)

## 从哪个文件开始读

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
