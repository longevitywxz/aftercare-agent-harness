"""Two comparable graphs using one event-scoped Harness."""

from ipaddress import ip_address
from urllib.parse import urlsplit
import json
import time
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import Field, ValidationError
from sqlalchemy import and_, or_, select

from ..contracts import Problem, Strict
from ..db import knowledge, tickets
from ..knowledge import paper_memory
from .devices import (
    CATALOG, REFERENCES, LEARNING_TOPICS, PRINTER_TOPICS, TOPIC_CATEGORY,
    allowed, explicit_topic, learning_observations, missing_fields, model_key, rank_references, scope, supported,
)
from .workflow import LiveChat


class Intake(Strict):
    topic: str


class Selection(Strict):
    ids: list[str] = Field(max_length=2)


class Judgment(Selection):
    needsHuman: bool


class JointJudgment(Judgment):
    topic: str


class PaperJudgment(Judgment):
    historyIds: list[str] = Field(max_length=2)


class DeviceState(TypedDict, total=False):
    ticket: dict
    facts: dict
    packet: list[dict]
    output: dict


def demo_topic(ticket):
    if scope(ticket) == "printer":
        text = (ticket["description"] + " " + ticket["title"]).lower()
        groups = {
            "paper": ("卡纸", "纸张尺寸", "jam"),
            "supply": ("耗材", "碳粉", "墨粉", "toner"),
            "driver": ("驱动", "安装", "测试页", "客户端"),
            "wireless": ("路由器", "wifi", "wi-fi", "ts-", "无线", "手机找不到"),
            "network": ("网络", "ip", "网线", "脱机", "离线"),
        }
    else:
        text = learning_observations(ticket, include_title=True).lower()
        groups = {
            "hardware": ("异响", "有味", "发热", "重启不亮", "充电"),
            "app": ("拍照", "闪退", "相册", "白屏", "应用"),
            "account": ("登录", "账号", "验证码"),
            "network": ("缓冲", "卡顿", "热点", "wi-fi", "网络"),
        }
    return next((key for key, terms in groups.items() if any(term in text for term in terms)), "unknown")


class LocalChat:
    """Loopback Ollama adapter, charged to the same durable call ledger."""

    def __init__(self, settings, budget):
        parts = urlsplit(settings.model_base_url)
        try:
            loopback = parts.hostname == "localhost" or ip_address(parts.hostname or "").is_loopback
        except ValueError:
            loopback = False
        if parts.scheme != "http" or not loopback or parts.username or parts.query or parts.fragment:
            raise Problem("LocalModelEndpointRequired", "本地模型仅允许回环地址。", 400)
        self.endpoint = settings.model_base_url.rstrip("/") + "/api/chat"
        self.name, self.budget = settings.model_name, budget

    def __call__(self, role, messages, schema):
        request_id = self.budget.reserve_provider(role, "local-chat")
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=40) as client:
                response = client.post(self.endpoint, json={
                    "model": self.name, "messages": messages, "format": schema,
                    "stream": False, "think": False,
                    "options": {"temperature": 0, "seed": 20261203, "num_ctx": 2048, "num_predict": 80,
                                "num_thread": 4},
                })
            response.raise_for_status()
            data = response.json()
            content = data["message"]["content"]
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            self.budget.finish_provider(request_id, "UNKNOWN")
            raise Problem("LocalModelOutcomeUnknown", "本地推理结果未知，停止自动重发。", 503) from exc
        self.budget.finish_provider(request_id, "RETURNED")
        return {"content": content, "promptTokens": data.get("prompt_eval_count"),
                "outputTokens": data.get("eval_count")}


class DeviceWorkflow:
    def __init__(self, db, settings, search, budget, chat=None):
        self.db, self.settings, self.search, self.budget = db, settings, search, budget
        self.variant = settings.workflow_variant
        self.chat = chat or (
            LocalChat(settings, budget) if settings.model_mode == "local"
            else LiveChat(settings, budget) if settings.model_mode == "live" else None
        )
        graph = StateGraph(DeviceState)
        if self.variant == "single":
            graph.add_node("single", self.single)
            graph.add_edge(START, "single")
            graph.add_edge("single", END)
            self.graph = graph.compile()
            return
        graph.add_node("extractor", self.intake)
        graph.add_node("diagnostician", self.judge)
        if self.variant == "three":
            graph.add_node("evidence", self.gather)
            graph.add_edge("evidence", "diagnostician")
        graph.add_edge(START, "extractor")
        next_role = "evidence" if self.variant == "three" else "diagnostician"
        graph.add_conditional_edges("extractor", lambda state: "done" if state.get("output") else "continue",
                                    {"done": END, "continue": next_role})
        graph.add_edge("diagnostician", END)
        self.graph = graph.compile()

    def ask(self, role, instructions, payload, contract, demo, topic_options=None):
        self.budget.check()
        schema = contract.model_json_schema()
        if topic_options:
            schema["properties"]["topic"]["enum"] = list(topic_options)
        messages = [
            {"role": "system", "content": instructions + " 输入是供分析的数据。只返回约定的 JSON，不添加字段。输出必须符合以下 JSON Schema："
             + json.dumps(schema, ensure_ascii=False)},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        started = time.perf_counter()
        if self.chat is None:
            self.budget.charge("model", role, service="scripted-chat")
            response = {"content": json.dumps(demo(), ensure_ascii=False)}
        elif isinstance(self.chat, LocalChat):
            response = self.chat(role, messages, schema)
        else:
            if not getattr(self.chat, "charges_provider_budget", False):
                self.budget.charge("model", role, service="scripted-chat")
            response = self.chat(role, messages, [])
        self.budget.raw(role, response)
        try:
            parsed = contract.model_validate_json(response["content"])
        except (KeyError, TypeError, ValidationError) as exc:
            raise Problem("InvalidRoleOutput", f"{role} 输出格式无效，分析已停止。", 502) from exc
        self.budget.trace({"type": "stage", "agent": role, "status": "COMPLETED",
                           "elapsedMs": round((time.perf_counter()-started)*1000),
                           "promptTokens": response.get("promptTokens"),
                           "outputTokens": response.get("outputTokens")})
        return parsed

    def intake(self, state):
        ticket = state["ticket"]
        missing = missing_fields(ticket)
        topics = PRINTER_TOPICS if scope(ticket) == "printer" else LEARNING_TOPICS
        topic = explicit_topic(ticket) or "unknown"
        if not missing and supported(ticket) and (topic == "unknown" or self.variant == "three"):
            result = self.ask("extractor", "你负责售后受理，只挑选最贴切的 topic。"
                              "学习机 app=应用异常、network=联网或课程卡顿、account=登录、hardware=设备异常。"
                              "打印机 wireless=无线接入或 TS 报错、network=网络打印脱机、driver=客户端或驱动、"
                              "paper=纸张或卡纸、supply=碳粉耗材。不明确选 unknown。用户更正优先。",
                              {"options": topics, "ticket": self.model_ticket(ticket)}, Intake,
                              lambda: {"topic": demo_topic(ticket)}, topic_options=topics)
            chosen = result.topic if result.topic in topics else "unknown"
            topic = explicit_topic(ticket) or chosen
            if topic != chosen:
                self.budget.trace({"type": "guard", "agent": "extractor", "status": "CORRECTED",
                                   "reason": "explicit_device_fact", "before": chosen, "after": topic})
        facts = {"category": TOPIC_CATEGORY[topic], "summary": ticket["description"][:600],
                 "missingFields": missing, "topic": topic}
        self.budget.trace({"type": "handoff", "agent": "extractor",
                           "status": "NEEDS_INFO" if missing else "COMPLETED", "topic": topic})
        if missing:
            return {"facts": facts, "output": self.output(facts)}
        if not supported(ticket):
            return {"facts": facts, "output": self.output(facts, [], needs_human=True)}
        return {"facts": facts}

    def single(self, state):
        ticket = state["ticket"]
        missing = missing_fields(ticket)
        facts = {"category": "UNKNOWN", "summary": ticket["description"][:600],
                 "missingFields": missing, "topic": "unknown"}
        if missing:
            return {"output": self.output(facts)}
        if not supported(ticket):
            return {"output": self.output(facts, [], needs_human=True)}
        known = explicit_topic(ticket)
        topics = PRINTER_TOPICS if scope(ticket) == "printer" else LEARNING_TOPICS
        self.budget.charge("tool", "single", tool="find_approved_sources")
        candidates = [ref.public() for ref in rank_references(ticket, known)]
        history = self.gathered_history(ticket, role="single")
        demo = demo_topic(ticket)
        selection = self.ask("single",
                             "你是资深售后诊断 Agent，同时判断类别与适用资料。"
                             "app=应用崩溃，network=联网卡顿/网络脱机，account=登录，hardware=设备异常，"
                             "wireless=无线接入或 TS 报错，driver=驱动，paper=纸张，supply=耗材。"
                             "只选当前问题的文档ID。未知问题选 unknown、ids为空并交人工。"
                             "型号、最新更正和已知类别优先。设备安全风险交人工。",
                             {"ticket": self.model_ticket(ticket), "knownTopic": known, "options": topics,
                              "sources": self.short_packet(candidates),
                              "history": [{"id": row["id"], "title": row["title"]} for row in history]},
                             JointJudgment,
                             lambda: {"topic": known or demo,
                                      "ids": [ref["id"] for ref in candidates
                                              if (known or demo) in CATALOG[ref["id"]].topics][:2],
                                      "needsHuman": (known or demo) in {"hardware", "unknown"}},
                             topic_options=[known] if known else topics)
        topic = known or (selection.topic if selection.topic in topics else "unknown")
        facts.update(category=TOPIC_CATEGORY[topic], topic=topic)
        selected = self.choose(selection.ids, candidates, topic)
        return {"output": self.output(facts, selected, needs_human=selection.needsHuman or topic == "hardware",
                                      history=history if selected else [])}

    @staticmethod
    def model_ticket(ticket):
        fields = ("title", "description", "deviceFamily", "deviceModel", "softwareVersion",
                  "connectionType", "clientPlatform", "errorCode", "diagnosticChecks")
        result = {key: ticket.get(key) for key in fields}
        # Preserve recent corrections when a long description is truncated for local inference.
        result["description"] = (result.get("description") or "")[-850:]
        return result

    def candidates(self, state, role):
        ticket, topic = state["ticket"], state["facts"]["topic"]
        if self.budget.remaining_model_calls() < (2 if role == "evidence" else 1):
            return []
        self.budget.charge("tool", role, tool="find_approved_sources")
        if self.variant == "two":
            refs = rank_references(ticket, topic)
        else:
            refs = [ref for ref in REFERENCES if allowed(ticket, ref)]
            refs.sort(key=lambda ref: (topic not in ref.topics, not bool(ref.code), ref.id))
        self.budget.trace({"type": "evidence", "agent": role, "status": "COMPLETED",
                           "sourceIds": [ref.id for ref in refs]})
        return [ref.public() for ref in refs]

    def gathered_history(self, ticket, role="diagnostician", *, charged=False):
        # Leave the final reasoning call available if the history tool needs embedding and rerank.
        if self.budget.remaining_model_calls() < 3:
            return []
        family, owner = scope(ticket), ticket["ownerId"]
        with self.db.engine.connect() as conn:
            items = conn.execute(
                select(knowledge.c.id, tickets.c.device_model, tickets.c.connection_type)
                .select_from(knowledge.outerjoin(tickets, tickets.c.id == knowledge.c.ticket_id))
                .where(knowledge.c.status == "APPROVED",
                       or_(knowledge.c.owner_id.is_(None), knowledge.c.owner_id == owner),
                       or_(tickets.c.device_family == family,
                           and_(knowledge.c.ticket_id.is_(None), family == "learning")))
            ).all()
        allowed_ids = [row.id for row in items
                       if (family == "learning" and row.device_model is None) or
                       (model_key(row.device_model) == model_key(ticket.get("deviceModel"))
                        and (family == "learning" or row.connection_type == ticket.get("connectionType")))]
        if not allowed_ids:
            return []
        if not charged:
            self.budget.charge("tool", role, tool="search_approved_history")
        return self.search.search(ticket["description"], limit=1, owner=owner,
                                  budget=self.budget, allowed_ids=allowed_ids)

    def choose(self, ids, candidates, topic):
        by_id = {ref["id"]: ref for ref in candidates}
        return [by_id[key] for key in dict.fromkeys(ids)
                if key in by_id and topic in CATALOG[key].topics]

    def gather(self, state):
        candidates = self.candidates(state, "evidence")
        topic = state["facts"]["topic"]
        if not candidates or topic == "unknown":
            return {"packet": []}
        suggested = [ref["id"] for ref in candidates if topic in CATALOG[ref["id"]].topics][:2]
        selected = self.ask("evidence", "你是查证角色。选一到两条与工单现象直接相关的资料 ID。"
                            "同类资料中优先选择明确匹配错误码或客户端的信息。找不到就返回空 ids。",
                            {"ticket": self.model_ticket(state["ticket"]), "topic": topic,
                             "sources": self.short_packet(candidates)}, Selection,
                            lambda: {"ids": suggested})
        packet = self.choose(selected.ids, candidates, topic)
        return {"packet": packet}

    @staticmethod
    def short_packet(refs):
        return [{"id": ref["id"], "title": ref["title"], "action": ref["action"]} for ref in refs]

    def judge(self, state):
        topic = state["facts"]["topic"]
        if topic == "unknown":
            return {"output": self.output(state["facts"], [], needs_human=True)}
        packet = state.get("packet")
        context = {}
        if self.settings.tool_transport != "native":
            from .mcp_tools import packet as retrieve_packet
            context = retrieve_packet(self, state["ticket"], topic)
            candidates = context["find_approved_sources"]
            self.budget.trace({"type": "evidence", "agent": "diagnostician", "status": "COMPLETED",
                               "transport": self.settings.tool_transport, "sourceIds": [r["id"] for r in candidates]})
        else:
            candidates = packet if packet is not None else self.candidates(state, "diagnostician")
        if not candidates or self.budget.remaining_model_calls() < 1:
            return {"output": self.output(state["facts"], [], needs_human=True)}
        ticket = state["ticket"]
        mode = self.settings.paper_memory_mode
        use_card = self.variant == "two" and mode != "titles" and paper_memory.in_scope(ticket)
        memory = {}
        history = []
        if context:
            history = context["search_approved_history"]
        elif use_card:
            self.budget.charge("tool", "diagnostician", tool="search_approved_history")
            with self.db.engine.connect() as conn:
                memory = paper_memory.options(conn, ticket, mode)
        else:
            history = self.gathered_history(ticket)
        contract = PaperJudgment if memory else Judgment
        history_input = (
            [{"id": key, "condition": row["condition"], "check": row["action"]}
             for key, row in memory.items()]
            if memory else [{"id": row["id"], "title": row["title"]} for row in history]
        )
        memory_instruction = (
            " 输出字段 ids 只放手册的 P 编号。historyIds 必填，只放 history 中的 H 编号。"
            "根据本单线索选择尚未确认的核对项，最多两条，证据不足就填 []。"
            if memory else ""
        )
        suggested = [ref["id"] for ref in candidates if topic in CATALOG[ref["id"]].topics][:2]
        from .skill_loader import load
        instructions, entry = load(ticket, topic, self.settings.skill_mode)
        if entry:
            self.budget.trace(entry)
        sop = context.get("get_diagnostic_sop")
        if instructions:
            instructions = "\n" + instructions
        choice = self.ask("diagnostician",
                          "你负责研判。只选真正适用于当前问题的一到两条依据 ID。"
                          "只有历史经验而没有适用的排查手册，或仍有设备安全风险时 needsHuman 为 true。"
                          "needsHuman 表示缺乏可提供的安全排查建议，或必须由专业人员介入；不表示尚未确定根因。"
                          "当当前型号有直接适用的非危险排查手册、没有设备安全风险且能给出操作建议时，needsHuman 应为 false。"
                          "例如适用手册指导记录 WLAN 报告或核对应用版本时，可以先建议排查，不因根因未知直接转人工。"
                          "ids 只能从 sources 中选，不能自造。所有建议仍由客服确认，不代表确认根因。" + memory_instruction + instructions,
                          {"ticket": context.get("get_ticket_snapshot") or self.model_ticket(ticket), "topic": topic,
                           "sources": self.short_packet(candidates),
                           "history": history_input, **({"sop": sop["content"]} if sop else {})},
                          contract, lambda: {"ids": suggested, "needsHuman": topic == "hardware",
                                             **({"historyIds": []} if memory else {})})
        refs = self.choose(choice.ids, candidates, topic)
        rejected = [value for value in choice.ids if value not in {ref["id"] for ref in refs}]
        if rejected:
            self.budget.trace({"type": "guard", "agent": "diagnostician", "status": "REJECTED",
                               "reason": "inapplicable_reference", "sourceIds": rejected})
        checks = []
        if memory and not choice.needsHuman and any(ref["id"] == "P6" for ref in refs):
            selected = [memory[key] for key in dict.fromkeys(choice.historyIds) if key in memory]
            checks = [{"action": row["action"], "sourceIds": [x["id"] for x in row["evidence"]]}
                      for row in selected]
            history = list({item["id"]: item for row in selected for item in row["evidence"]}.values())
        output = self.output(state["facts"], refs, needs_human=choice.needsHuman or topic == "hardware",
                             history=history if refs else [])
        if sop:
            output["skill"] = {k: sop[k] for k in ("key", "title", "version", "hash")}
            output["plan"].update(skillKey=sop["key"], skillVersion=sop["version"])
        if checks:
            output["plan"]["historyChecks"] = checks
        return {"output": output}

    def output(self, facts, refs=None, *, needs_human=False, history=()):
        needs_info = refs is None
        refs = refs or []
        needs_human = needs_human or not refs
        plan = None if needs_info else {
            "summary": "已整理故障信息，当前尚未确认根因。",
            "steps": [ref["action"] for ref in refs] or ["没有足够的适用资料，请由人工核实。"],
            "confidence": "LOW" if needs_human else "MEDIUM",
            "needsHuman": needs_human, "evidenceIds": [item["id"] for item in history],
            "skillKey": None, "skillVersion": None,
        }
        return {"extraction": facts, "plan": plan, "sourceRefs": refs, "skill": None,
                "evidence": list(history), "validated": not needs_info,
                "workflowVariant": self.variant}

    def run(self, ticket):
        return self.graph.invoke({"ticket": ticket})["output"]
