# Aftercare · 售后诊断 Agent Harness

A small, inspectable support-ticket workflow with role handoffs, durable budgets and human approval.

面向设备售后：整理工单、补问信息、查适用资料，人工确认后派单。

[Quick start / 启动](docs/quickstart.md) · [Architecture / 架构](docs/architecture.md) · [Evaluation / 评测](docs/evaluation.md) · [Security](SECURITY.md) · [Contribute](CONTRIBUTING.md)

![Application screenshot](docs/assets/screenshot.png)

## Why this exists

A suggested action can be valid but unnecessary because the customer already completed it. A retried message can repeat paid inference. This project treats confirmed facts, event identity and uncertain calls as business state.

## What you can run

- 学习机与联网打印机工单、单/双角色对照、缺项补充、建议与人工采纳。
- 已确认检查项会从经验候选中移除，并在采纳前复核；事实更新产生新版本。
- Independent frontend and API; local zero-cost mode; tests and GitHub Actions.
- Owner-scoped trace view; source/version guards; explicit failure and budget limits.

## Start locally

See [the short setup guide](docs/quickstart.md). Python 3.12. No API key is needed for the offline walkthrough.

```sh
pip install -r requirements.txt
uvicorn backend.main:app_factory --factory --port 18083
```

Run `python -m backend.worker --serve` in another terminal, then start the frontend.
`python -m scripts.serve_frontend --port 5174 --api-port 18083`

## Evidence, not marketing numbers

Historical model experiments and current scripted checks are [reported separately](docs/evaluation.md).
Offline success is not a claim about model quality, customer repair outcomes or production capacity.
Known failures are retained. Paid model requests require explicit configuration.

## Repository map

| Directory | What to read |
| --- | --- |
| `backend/agents` | 角色交接、设备适用性和研判 |
| `backend/analysis` | 持久预算、租约和恢复 |
| `frontend` | 独立页面源代码，无密钥 |
| `tests` | 正常、失败、权限和恢复检查 |
| `docs` | 如何运行、如何验证、还有哪些缺口 |

## Scope

Not an autonomous repair or payment system. Model suggestions do not execute dispatch or close a ticket.
This is an engineering portfolio and reusable learning base, not a claim of production readiness.
See [source boundaries](docs/source-and-license.md) and [roadmap](docs/roadmap.md).

## Companion project

[longevitywxz/insurance-agentic-rag](https://github.com/longevitywxz/insurance-agentic-rag) focuses on the other half of the workflow.

[Learning path / 学习顺序](docs/learning.md) · [Change history / 改进记录](CHANGELOG.md)
