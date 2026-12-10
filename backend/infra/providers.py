import httpx
from ..contracts import Problem


class Provider:
    def __init__(self, settings):
        self.settings = settings

    def post(self, url, payload, *, budget=None, agent="diagnostician", service="chat"):
        if not self.settings.provider_requests_allowed:
            raise Problem(
                "ProviderRequestsDisabled",
                "当前未授权供应商请求；不会切换为演示结果。",
                503,
                False,
            )
        if not self.settings.model_key:
            raise Problem("ModelNotConfigured", "真实模型密钥尚未配置。", 503, False)
        if budget is None:
            raise Problem(
                "MissingProviderBudget",
                "供应商请求缺少本轮持久预算，已阻止。",
                503,
                False,
            )
        # Chat, Embedding and Rerank share the same durable model-service request limit.
        request_id = budget.reserve_provider(agent, service)
        try:
            response = httpx.post(
                url,
                json=payload,
                headers={"Authorization": "Bearer " + self.settings.model_key},
                timeout=20,
            )
            response.raise_for_status()
            result = response.json()
            budget.finish_provider(request_id, "RETURNED")
            return result
        except httpx.TimeoutException as exc:
            budget.finish_provider(request_id, "UNKNOWN")
            raise Problem(
                "ProviderOutcomeUnknown",
                "供应商请求超时，是否执行或计费未知；不会自动重发，请人工确认后另建请求。",
                503,
                False,
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            budget.finish_provider(request_id, "UNKNOWN")
            raise Problem(
                "ProviderOutcomeUnknown",
                "供应商未返回可确认结果；不会自动重发，请人工核实。",
                503,
                False,
            ) from exc
