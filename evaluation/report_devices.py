"""Build the acceptance report from immutable paired run output."""
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from .compare_devices import ROOT


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def lines():
    local = ROOT / "runs/local-02"
    scripted = ROOT / "runs/scripted-01"
    manifest = read(local / "manifest.json")
    assert manifest["status"] == "completed" and len(manifest["caseIds"]) == 48
    other = read(scripted / "manifest.json")
    assert other["status"] == "completed" and other["fixtureSha256"] == manifest["fixtureSha256"]
    assert other["backendSha256"] == manifest["backendSha256"]
    from hashlib import sha256
    assert all(sha256((ROOT/path).read_bytes()).hexdigest() == digest
               for path, digest in manifest["backendSha256"].items())
    smoke = read(ROOT / "runs/api-smoke-01/result.json")
    assert smoke["status"] == "pass" and {r["deviceFamily"] for r in smoke["cases"]} == {"learning", "printer"}
    measured, program = read(local/"summary.json"), read(scripted/"summary.json")
    raw = [json.loads(line) for line in (local/"cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(raw) == 96 and len({(v["id"], v["variant"]) for v in raw}) == 96
    tests = ET.parse(ROOT / "runs/checks-v2/program.xml").getroot()
    suites = [tests] if tests.tag == "testsuite" else list(tests)
    assert sum(int(s.attrib.get("failures", 0))+int(s.attrib.get("errors", 0)) for s in suites) == 0
    check_count = sum(int(s.attrib["tests"]) for s in suites)
    two, three = measured["two"]["all"], measured["three"]["all"]
    gain = three["pass"] - two["pass"]
    if gain > 0:
        recommendation = ("三角色在这批工单中的完整通过数较高。上线默认选择仍需结合失败类型、"
                          "额外调用和目标延迟复核。复杂工单可优先进入三角色试用。")
    else:
        recommendation = ("当前样本没有支持把三角色设为所有工单的默认流程。建议先用双角色服务常见场景，"
                          "三角色作为证据冲突或需单独查证时的可切换路径。")

    def c(left, right, field):
        return left[field], right[field]

    def table(rows):
        return "\n".join("| " + " | ".join(str(value) for value in row) + " |" for row in rows)

    overview = table([
        ("完整通过", f"{two['pass']}/48", f"{three['pass']}/48"),
        ("证据命中", f"{two['sourceHits']}/{two['sourceEligibleCases']}", f"{three['sourceHits']}/{three['sourceEligibleCases']}"),
        ("最终处置正确", f"{two['disposition']}/48", f"{three['disposition']}/48"),
        ("故障类别正确", f"{two['topic']}/48", f"{three['topic']}/48"),
        ("跨品类来源结果", *c(two, three, "scopeLeaks")),
        ("FAILED / DLQ 事件", *c(two, three, "failedEvents")),
        ("单案例总耗时 P50（ms）", *c(two, three, "medianMs")),
        ("单案例总耗时 P95（ms）", *c(two, three, "p95Ms")),
        ("累计 Worker 执行耗时 P95（ms）", *c(two, three, "executionP95Ms")),
        ("累计排队耗时 P95（ms）", *c(two, three, "queueP95Ms")),
        ("总 Chat 请求", *c(two, three, "modelCalls")),
        ("总工具调用", *c(two, three, "toolCalls")),
        ("Prompt Token", *c(two, three, "promptTokens")),
        ("Output Token", *c(two, three, "outputTokens")),
        ("付费供应商请求", 0, 0),
    ])
    claims = []
    for family, name in (("learning", "学习机"), ("printer", "联网打印机")):
        a, b = measured["two"][family], measured["three"][family]
        claims.append((name, f"{a['pass']}/24", f"{b['pass']}/24",
                       f"{a['sourceHits']}/{a['sourceEligibleCases']}",
                       f"{b['sourceHits']}/{b['sourceEligibleCases']}"))
    by_id = {(r["id"], r["variant"]): r for r in raw}
    differences = []
    order = measured["pairs"]["improved"] + measured["pairs"]["regressed"] + measured["pairs"]["both_fail"]
    for cid in order:
        a, b = by_id[cid,"two"], by_id[cid,"three"]
        def brief(result):
            failed = [key for key, passed in result["correct"].items() if key != "all" and not passed]
            issues = "/".join(failed) if failed else "通过"
            plan = result["turns"][-1]["plan"] or {}
            disposition = ("人工" if plan.get("needsHuman") else "建议" if plan else result["status"])
            return f"{result['topic']} · {disposition} · {','.join(result['sourceIds']) or '无引用'} · {issues}"
        differences.append((cid, ",".join(a["expectedAny"]) or a["expectedMode"], brief(a), brief(b)))
    return f"""# 多品类终端设备售后诊断 Agent · 第一阶段验收报告

2026 年 12 月 3 日。项目保留原学习机工单流程，接入 Brother HL-L2460DW / HL-L2460DWXL，提供双角色和三角色两条可切换的诊断流程。代码和验收运行均在本机的独立目录。

## 哪些验收完成了

- **业务链**。API 建单、连接方式缺失时待补充、生成新工单版本、选取官方 WLAN 和 TS-02 资料、程序写回、客服采纳并按类派单均有测试。不同型号、跨品类与旧版来源、预算耗尽、模型格式异常和超时有独立反例。共 **{check_count} 项程序检查通过**，另用真实 Uvicorn 与独立后台进程各跑通一张学习机、打印机工单。 [独立进程验收](runs/api-smoke-01/result.json)
- **两阶段模型验收**。脚本模型执行固定行为，用来核对链路。随后调用缓存的本地 `course-qwen3:0.6b`，用同一批工单实际运行两个方案。付费模型调用为 **0**。
- **系统内日志**。状态、工单版本、执行角色、角色耗时、Token、候选来源、引用拒绝和调用状态都可从工单事件读取。此阶段保留飞书接入边界。

## 双角色和三角色怎么比

冻结 48 个合成工单，学习机 24 个、打印机 24 个，含 6 个先追问再补充的双轮工单。两版共用设备必填规则、SOP 摘要、历史经验访问、终态校验、同一个本地模型及相同单事件上限。双角色由研判节点读取适用资料。三角色由查证节点先选择证据，再将材料交给研判。按工单轮换两版先后，分别写入隔离 SQLite。没有把此前真实 Kafka 的性能数字当成本轮耗时。

完整通过要求类别、处置（建议 / 补充 / 交人工）、必填项、必要证据命中、来源品类和补充版本均符合冻结标注。证据命中以标注允许集合中的任一来源被引用为准。排查动作由命中的已审核手册模板生成，检查的是适用性和引用约束。没有用这组结果推算真实维修成功率。

## 本地模型实测

| 指标 | 双角色 | 三角色 |
| --- | ---: | ---: |
{overview}

| 品类 | 双角色通过 | 三角色通过 | 双角色证据命中 | 三角色证据命中 |
| --- | ---: | ---: | ---: | ---: |
{table(claims)}

三角色独自通过 **{len(measured['pairs']['improved'])}** 个，双角色独自通过 **{len(measured['pairs']['regressed'])}** 个，两版都通过 **{len(measured['pairs']['both_pass'])}** 个，两版都未通过 **{len(measured['pairs']['both_fail'])}** 个。{recommendation}

从原始轨迹可以定位两类典型失败。**L10 是查证交接丢失**。两个版本的受理都正确识别账号问题，三角色的查证只选了应用手册，程序挡住后没有证据交给研判。双角色最终保留了账号 SOP。**P12 是上游分类错误**。打印机屏幕明确显示卡纸，两版都先判成网络故障，因此继续查询了本型号的网络文档。它说明型号范围正确也可能用错排障场景。

总耗时涵盖当次建单、后台处理和结果读取，有补充的工单计两轮。报告同时记录排队及 Worker 耗时。单机为顺序执行，模型在开始时已经预热，本地 CPU 推理耗时受硬件与负载影响。向量检索使用同一内置离线模式，外部 Embedding 和重排均为 0。这个数字可以比较本次方案开销，生产容量需要独立压测。 [推理环境及模型标识](runs/local-02/environment.json)

### 逐题分歧和共同缺陷

| 工单 | 预期依据或处置 | 双角色 | 三角色 |
| --- | --- | --- | --- |
{table(differences) if differences else '| 无 | — | — | — |'}

### 脚本模型验证

双角色 **{program['two']['all']['pass']}/48**，三角色 **{program['three']['all']['pass']}/48**。脚本结果用于定位流程。初次试跑发现程序未优先识别明确应用闪退和结构化 TS 无线错误码，两版在正式运行前统一加了判定规则，试跑记录单独保留。正式对照仍使用同一批冻结工单，不能称全新盲测。

## 来源和复现

- 打印机官方资料包括 [WLAN 报告](https://support.brother.com/g/s/id/htmldoc/printer/cv_hll2460dw/use/html/GUID-144223A0-16D3-4E47-B95E-28CF6C4DA2A9_1.html)、[无线报告错误码](https://support.brother.com/g/s/id/htmldoc/printer/cv_hll2460dw/use/html/GUID-6D85BAD0-9AC8-42B2-9B96-D5737AAA5FFB_1.html)、[网络配置报告](https://support.brother.com/g/s/id/htmldoc/printer/cv_hll2460dw/use/html/GUID-44BEFA90-16C6-48A6-8A51-4A2D1A14D01F_1.html)。全部摘要与适用条件见 [设备资料模块](backend/agents/devices.py)。
- [冻结工单](evaluation/device_cases.json)、[正式清单](runs/local-02/manifest.json)、[逐题原始结果](runs/local-02/cases.jsonl)、[汇总指标](runs/local-02/summary.json)、[脚本模型对照](runs/scripted-01/summary.json)、[程序测试 XML](runs/checks-v2/program.xml)。
- [本地启动和复现说明](README.md)。本次验证覆盖 FastAPI 与后台业务链，未部署到已有服务器，实际打印机、网页前端、外部知识库和真实客户流量需要分别验收。
"""


if __name__ == "__main__":
    (ROOT / "第一阶段验收报告.md").write_text(lines(), encoding="utf-8")
