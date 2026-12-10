"""Per-process HTTP gate: one reserved request, one allowed supplier POST, no retries."""

from contextlib import contextmanager
import hashlib
import json
import re
import time
import httpx
from backend.contracts import Problem
from .ledger import CURRENT_ATTEMPT

ENDPOINTS = {
    "chat": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    "embedding": "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
    "rerank": "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
}
MODELS = {
    "chat": "qwen-plus",
    "embedding": "text-embedding-v3",
    "rerank": "gte-rerank-v2",
}
APPROVED_PROXY = "http://127.0.0.1:19745"
PRICE_SOURCE = "https://help.aliyun.com/zh/model-studio/model-pricing"


def estimates(service, usage):
    prompt = usage.get(
        "prompt_tokens", usage.get("input_tokens", usage.get("total_tokens", 0))
    )
    output = usage.get("completion_tokens", usage.get("output_tokens", 0))
    if service == "chat":
        return (
            (prompt * 0.8 + output * 2) / 1_000_000,
            (prompt * 0.8 + output * 8) / 1_000_000,
        )
    rate = 0.5 if service == "embedding" else 0.8
    return (prompt * rate / 1_000_000,) * 2


@contextmanager
def guarded_transport(ledger):
    original = httpx.post

    def send(url, *args, **kwargs):
        current = CURRENT_ATTEMPT.get()
        if not current or current[0] != str(ledger.path.resolve()):
            raise Problem(
                "UnreservedTransport", "HTTP请求没有绑定本轮预留，已阻止。", 403
            )
        identifier = current[1]
        attempt = next(
            (row for row in ledger.records() if row["id"] == identifier), None
        )
        if (
            not attempt
            or attempt["service"] not in ENDPOINTS
            or url != ENDPOINTS[attempt["service"]]
        ):
            raise Problem(
                "UnexpectedEndpoint",
                "只允许冻结的百炼接口，不向其他地址或模型发送。",
                403,
            )
        service = attempt["service"]
        payload = dict(kwargs.get("json") or {})
        if payload.get("model") != MODELS[service]:
            raise Problem("UnexpectedModel", "实际模型不符合本轮批准的固定配置。", 403)
        if service == "chat":
            if payload.get("max_tokens", 0) > 1200:
                raise Problem("OutputBudgetExceeded", "输出预算超出批准范围。", 403)
            payload["enable_thinking"] = False
        if len(json.dumps(payload, ensure_ascii=False).encode()) > 32000:
            raise Problem(
                "InputBudgetExceeded", "请求输入超过本轮保守费用范围，未发请求。", 403
            )
        ledger.mark_transport(identifier)
        started = time.monotonic()
        kwargs["json"] = payload
        kwargs["timeout"] = 20
        kwargs["follow_redirects"] = False
        kwargs["proxy"] = APPROVED_PROXY
        kwargs["trust_env"] = False
        kwargs["verify"] = True
        try:
            response = original(url, *args, **kwargs)
            body = {}
            if response.status_code < 400:
                try:
                    body = response.json()
                except ValueError:
                    pass
            usage = {
                key: value
                for key, value in (body.get("usage") or {}).items()
                if key
                in {
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "input_tokens",
                    "output_tokens",
                }
                and type(value) is int
                and value >= 0
            }
            low, high = estimates(service, usage)
            resolved = body.get("model", "")
            if not isinstance(resolved, str) or not re.fullmatch(
                "[A-Za-z0-9_.:-]{0,100}", resolved
            ):
                resolved = ""
            ledger.note_transport(
                identifier,
                http_status=response.status_code,
                usage_json=json.dumps(usage),
                elapsed_ms=round((time.monotonic() - started) * 1000),
                resolved_model=resolved,
                response_sha256=hashlib.sha256(response.content).hexdigest(),
                estimate_low=low,
                estimate_high=high,
            )
            if response.status_code >= 400:
                ledger.fatal("HTTP" + str(response.status_code))
            return response
        except httpx.HTTPError as exc:
            ledger.note_transport(
                identifier,
                error_type=type(exc).__name__,
                elapsed_ms=round((time.monotonic() - started) * 1000),
            )
            raise

    httpx.post = send
    try:
        yield
    finally:
        httpx.post = original
