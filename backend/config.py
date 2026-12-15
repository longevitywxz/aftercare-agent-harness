from dataclasses import dataclass
import os
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    database_url: str = f"sqlite:///{ROOT / 'data' / 'harness.sqlite'}"
    model_mode: str = "demo"
    workflow_variant: str = "legacy"
    queue_mode: str = "sqlite"
    retrieval_mode: str = "demo"
    paper_memory_mode: str = "titles"
    embedding_mode: str = "demo"
    kafka_bootstrap: str = "127.0.0.1:19092"
    kafka_topic: str = "hm.workorder.analyze.v1"
    kafka_group: str = "hm.workorder.worker.v1"
    kafka_dlq_topic: str = "hm.workorder.dlq.v1"
    milvus_uri: str = "http://127.0.0.1:19541"
    milvus_collection: str = "hm_workorder_approved_v1"
    embedding_dimensions: int = 128
    provider_requests_allowed: bool = False
    model_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    model_name: str = "qwen-plus"
    embedding_name: str = "text-embedding-v3"
    rerank_url: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    rerank_name: str = "gte-rerank-v2"
    model_key: str = ""
    jwt_secret: str = "local-teaching-only-change-me"
    username: str = "user"
    password: str = "demo-password"
    max_attempts: int = 3
    deadline_seconds: int = 120
    max_model_calls: int = 12
    max_tool_calls: int = 10
    lease_seconds: int = 150

    tool_transport: str = "native"
    skill_mode: str = "off"
    mcp_timeout_seconds: int = 15

    def __post_init__(self):
        if self.tool_transport not in ("native", "direct", "mcp") or self.skill_mode not in ("off", "all", "routed"):
            raise ValueError("Invalid tool transport or skill mode")
        if self.mcp_timeout_seconds <= 0:
            raise ValueError("MCP timeout must be positive")
        if self.tool_transport != "native" or self.skill_mode != "off":
            if self.workflow_variant != "two" or self.paper_memory_mode != "titles":
                raise ValueError("Use two roles with titles for MCP/Skills")

    def profile(self):
        names = (
            "model_mode",
            "retrieval_mode",
            "embedding_mode",
            "model_base_url",
            "model_name",
            "embedding_name",
            "embedding_dimensions",
            "rerank_url",
            "rerank_name",
            "provider_requests_allowed",
            "max_model_calls",
            "max_tool_calls",
            "deadline_seconds",
        )
        values = {name: getattr(self, name) for name in names}
        values["implementation"] = (
            "harness-quality-v3-offline/knowledge-schema2/preprocess-v1"
        )
        if self.workflow_variant != "legacy":
            from .agents.devices import catalog_signature
            values.update(workflow_variant=self.workflow_variant,
                          implementation="device-diagnosis-v2",
                          catalog=catalog_signature())
            if self.paper_memory_mode != "titles":
                values["paper_memory_mode"] = self.paper_memory_mode
        if self.tool_transport != "native" or self.skill_mode != "off":
            values.update(tool_transport=self.tool_transport, skill_mode=self.skill_mode,
                          mcp_timeout_seconds=self.mcp_timeout_seconds)
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()

    @classmethod
    def from_env(cls):
        values = {}
        for name, field in cls.__dataclass_fields__.items():
            value = os.getenv("HMX_" + name.upper())
            if value is not None:
                if field.type is bool:
                    value = value.lower() == "true"
                elif field.type is int:
                    value = int(value)
                values[name] = value
        values.setdefault("workflow_variant", "two")
        result = cls(**values)
        if result.model_mode not in {"demo", "live", "local"}:
            raise ValueError("HMX_MODEL_MODE must be demo, live or local")
        if result.workflow_variant not in {"legacy", "single", "two", "three"}:
            raise ValueError("HMX_WORKFLOW_VARIANT must be legacy, single, two or three")
        if result.model_mode == "local" and result.workflow_variant == "legacy":
            raise ValueError("Local Ollama mode requires a multi-device graph")
        if result.queue_mode not in {"sqlite", "kafka"}:
            raise ValueError("HMX_QUEUE_MODE must be sqlite or kafka")
        if result.retrieval_mode not in {"demo", "milvus"}:
            raise ValueError("HMX_RETRIEVAL_MODE must be demo or milvus")
        if result.paper_memory_mode not in {"titles", "cases", "wiki"}:
            raise ValueError("HMX_PAPER_MEMORY_MODE must be titles, cases or wiki")
        if result.embedding_mode not in {"demo", "live"}:
            raise ValueError("HMX_EMBEDDING_MODE must be demo or live")
        return result
