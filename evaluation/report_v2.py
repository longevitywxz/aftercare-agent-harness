"""Build the second acceptance report from paired and retrieval artifacts."""
import hashlib
import json
import xml.etree.ElementTree as ET

from .compare_devices import ROOT


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8-sig"))


def result():
    manifest, demo = (read(f"runs/{name}/manifest.json") for name in ("local-v2", "demo-v2"))
    assert manifest["status"] == demo["status"] == "completed"
    assert len(manifest["caseIds"]) == 24 and manifest["variants"] == ["single", "two"]
    assert manifest["backendSha256"] == demo["backendSha256"]
    assert all(hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == h
               for p, h in manifest["backendSha256"].items())
    search = read("runs/retrieval-v2/summary.json")
    assert search["fixtureSha256"] == manifest["fixtureSha256"] == demo["fixtureSha256"]
    smoke = read("runs/api-v2/result.json")
    assert smoke["status"] == "pass" and all(r["roles"] == ["extractor", "diagnostician"] for r in smoke["cases"])
    totals = read("runs/local-v2/summary.json")
    script_totals = read("runs/demo-v2/summary.json")
    raw = [json.loads(line) for line in (ROOT / "runs/local-v2/cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(raw) == len({(r["id"], r["variant"]) for r in raw}) == 48
    data = {(r["id"], r["variant"]): r for r in raw}
    known_manifest = read("runs/local-known-regression/manifest.json")
    assert known_manifest["status"] == "completed" and known_manifest["caseIds"] == ["P12", "P13", "P14"]
    assert known_manifest["backendSha256"] == manifest["backendSha256"]
    known = read("runs/local-known-regression/summary.json")
    old_file = ROOT.parent/"项目二多品类终端诊断_20261203/runs/local-02/cases.jsonl"
    old = [json.loads(line) for line in old_file.read_text(encoding="utf-8").splitlines()]
    old_two = [r for r in old if r["variant"] == "two" and r["id"] in known_manifest["caseIds"]]
    assert len(old_two) == 3
    suites = list(ET.parse(ROOT/"runs/checks/program.xml").getroot())
    suites += list(ET.parse(ROOT/"runs/checks/device_rules.xml").getroot())
    assert all(int(s.attrib["failures"]) == int(s.attrib["errors"]) == 0 for s in suites)
    tests = sum(int(s.attrib["tests"]) for s in suites)

    a, b = totals["single"]["all"], totals["two"]["all"]
    wins, losses = totals["pairs"]["improved"], totals["pairs"]["regressed"]
    k = search["k"]
    retrieval_rows = []
    names = ("仅关键词排序", "按设备范围过滤后排序", "按设备和正确故障类别过滤后排序")
    for name, key in zip(names, ("lexical_global", "device_only", "device_and_topic")):
        row = search["scores"][key]
        retrieval_rows.append(
            f"| {name} | {row['anyHit']}/{row['queries']} | {row['recallAtK']:.1%} | "
            f"{row['precisionOfReturnedTopK']:.1%} | {row['wrongScopeCandidates']} | {row['meanReturned']:.2f} |"
        )
    detail = []
    for cid in wins + losses + totals["pairs"]["both_fail"]:
        sa, sb = data[cid, "single"], data[cid, "two"]
        def describe(row):
            why = [name for name, ok in row["correct"].items() if name != "all" and not ok]
            return f"{row['topic']} · {','.join(row['sourceIds']) or '无引用'} · {'/'.join(why) or '通过'}"
        detail.append(f"| {cid} | {','.join(sa['expectedAny']) or sa['expectedMode']} | {describe(sa)} | {describe(sb)} |")
    outcome = (
        f"双角色在这批固定工单中多通过 {b['pass']-a['pass']} 题。结果只适用于本地模型、当前手册和这套对照。"
        if b["pass"] > a["pass"] else
        "双角色在本批工单中没有获得更高的完整通过数。保留双角色作为编排清晰的主流程，效果优势不能写入简历。"
    )
    return f"""# 项目二 · 双角色与证据检索验收报告

2026 年 12 月 3 日。终端设备工单继续支持学习机和联网打印机。服务默认走受理、研判两角色，单角色保留为可复现基线。系统日志留在工单事件及调用记录里。所有推理均使用本机缓存模型，付费供应商请求为 0。

## 1. 改了什么

- 把打印机明确的卡纸、纸张和耗材提示作为结构化线索。用户报告的 `JAM REAR`、`JAM INSIDE` 或 `REPLACE TONER` 可以直接约束故障类别。单、双角色用同一套规则。
- 双角色的受理和研判各自有独立上下文。研判先取得适合设备与故障类别的资料，最终再校验引用。单角色同样使用质量门禁、可见资料及事件预算，从适用候选中联合判断类别和引用。它一次提交类别、引用和处置，属于有效的低延迟基线。
- {tests} 项程序检查通过，独立 FastAPI 与后台 Worker 进程默认走双角色，分别跑通学习机和打印机工单。 [API 验收](runs/api-v2/result.json) · [测试记录](runs/checks/program.xml) · [设备规则检查](runs/checks/device_rules.xml)

## 2. 证据检索怎么评

新编制 24 个工单，两个品类各 12 个。逐题预先定义允许的证据 ID。先独立测 20 条查询的候选检索，在同一批 11 条资料摘要上做三个逐步对照。总体 Recall@{k} 为每题召回比例的平均数。候选精确率用命中数除以实际返回数，返回上限为 {k}，因此同时汇报平均返回条数。

| 检索方式 | 至少找到一条正确证据 | Recall@{k} | 候选精确率 | 超出设备等适用范围的候选 | 平均返回 |
| --- | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(retrieval_rows)}

最后一行使用标注中的正确分类，说明类别准确时，这套过滤与排序能找回哪些依据。端到端验收由模型自己处理类别和证据，独立汇报。资料量很小，数字描述的是控制条件下的效果。

## 3. 单角色和双角色整单对照

两版读取同一份冻结文件、相同资料、结构化规则、超时和模型调用上限，并轮换每题执行顺序。分别记录单调用联合处理和受理后研判。整单通过要求类别、来源、处置、必填信息和补充后的版本均符合标注。这组新编工单与第一阶段 48 题分别报告。脚本模型完整通过分别为 **{script_totals['single']['all']['pass']}/24 和 {script_totals['two']['all']['pass']}/24**，真实本地模型结果如下。

| 指标 | 单角色 | 双角色 |
| --- | ---: | ---: |
| 完整通过 | {a['pass']}/24 | {b['pass']}/24 |
| 端到端证据命中 | {a['sourceHits']}/{a['sourceEligibleCases']} | {b['sourceHits']}/{b['sourceEligibleCases']} |
| 最终处置正确 | {a['disposition']}/24 | {b['disposition']}/24 |
| 工作流 FAILED / DLQ | {a['failedEvents']} | {b['failedEvents']} |
| 跨品类引用 | {a['scopeLeaks']} | {b['scopeLeaks']} |
| 单案例 P50（ms） | {a['medianMs']:.2f} | {b['medianMs']:.2f} |
| 单案例 P95（ms） | {a['p95Ms']:.2f} | {b['p95Ms']:.2f} |
| Chat 调用 | {a['modelCalls']} | {b['modelCalls']} |
| 工具调用 | {a['toolCalls']} | {b['toolCalls']} |
| 输入 Token | {a['promptTokens']} | {b['promptTokens']} |
| 输出 Token | {a['outputTokens']} | {b['outputTokens']} |

有 {len(wins)} 题仅双角色通过，{len(losses)} 题仅单角色通过，{len(totals['pairs']['both_pass'])} 题均过，{len(totals['pairs']['both_fail'])} 题均未通过。{outcome}

| 工单 | 期望依据或处置 | 单角色 | 双角色 |
| --- | --- | --- | --- |
{chr(10).join(detail) or '| 无 | — | — | — |'}

耗时来自本机 CPU、Ollama、本地 SQLite 和顺序回放。该实验评价资料适用性和工单流程。真实维修效果、生产并发和更换模型后的收益需要另行验证。

## 4. 回放上一轮卡纸和耗材失败

对上一轮同一模型实际判错的卡纸位置、纸张尺寸和耗材提示三个原题 P12、P13、P14 做定向回放。旧双角色通过 **{sum(row['correct']['all'] for row in old_two)}/3**，新版双角色通过 **{known['two']['all']['pass']}/3**，新版单角色通过 **{known['single']['all']['pass']}/3**。这些是修复已知问题的回归证据，结果与新编的 24 个工单分别记录。 [原题复验](runs/local-known-regression/cases.jsonl)

## 5. 复现与原始记录

- [本地启动方式](README.md) · [冻结工单与证据标注](evaluation/device_cases_v2.json)
- [逐题检索对照](runs/retrieval-v2/rows.json) · [检索汇总](runs/retrieval-v2/summary.json)
- [模型运行清单](runs/local-v2/manifest.json) · [逐题原始调用与工单结果](runs/local-v2/cases.jsonl) · [单、双角色汇总](runs/local-v2/summary.json)
- [上一阶段双角色与三角色的验收](../项目二多品类终端诊断_20261203/第一阶段验收报告.md)
"""


if __name__ == "__main__":
    (ROOT/"双角色及检索评测报告.md").write_text(result(), encoding="utf-8")
