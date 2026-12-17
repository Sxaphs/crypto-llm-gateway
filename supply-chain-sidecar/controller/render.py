"""Render LiteLLM configuration without resolving any credentials."""

import re


_POOLS = {"premium": "tier-official", "standard": "tier-vip", "economy": "tier-lab"}


def render(inventory: list[dict], *, allow_lab_fallback: bool = False) -> dict:
    if not isinstance(allow_lab_fallback, bool):
        raise TypeError("allow_lab_fallback must be a bool")
    model_list = []
    groups = set()
    ids = set()
    for row in sorted(inventory, key=lambda item: item["id"]):
        ident, tier, model = row["id"], row["tier"], row["model"]
        provider, env = row["api_format"], row["api_key_env"]
        if ident in ids:
            raise ValueError("duplicate deployment id")
        if tier not in _POOLS or provider not in ("openai", "anthropic", "gemini"):
            raise ValueError("unsupported tier or API format")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env):
            raise ValueError("api_key_env must name an environment variable")
        ids.add(ident)
        groups.add((tier, model))
        model_list.append({
            "model_name": f"{_POOLS[tier]}/{model}",
            "litellm_params": {
                "model": f"{provider}/{row['upstream_model']}",
                "api_base": row["api_base"],
                "api_key": f"os.environ/{env}",
                "tpm": row["tpm"],
                "stream_timeout": 15 if tier == "premium" else 5,
                "timeout": 90 if tier == "premium" else 30,
            },
            "model_info": {"id": ident},
        })

    fallbacks = [
        {f"tier-vip/{model}": [f"tier-official/{model}"]}
        for tier, model in sorted(groups)
        if tier == "standard" and ("premium", model) in groups
    ]
    if allow_lab_fallback:
        for model in sorted(model for tier, model in groups if tier == "economy"):
            targets = [f"{_POOLS[tier]}/{model}" for tier in ("standard", "premium")
                       if (tier, model) in groups]
            if targets:
                fallbacks.append({f"tier-lab/{model}": targets})
    return {
        "model_list": model_list,
        "router_settings": {
            "routing_strategy": "latency-based-routing",
            "redis_host": "supply-redis", "redis_port": 6379,
            "redis_password": "os.environ/SUPPLY_REDIS_PASSWORD",
            "fallbacks": fallbacks, "num_retries": 2, "retry_after": 1,
            "retry_policy": {"TimeoutErrorRetries": 0},
            "allowed_fails": 3, "cooldown_time": 120,
        },
        "litellm_settings": {
            "redact_user_api_key_info": True,
            "turn_off_message_logging": True, "set_verbose": False, "cache": False,
            "success_callback": [], "failure_callback": [],
        },
        "general_settings": {
            "master_key": "os.environ/LITELLM_MASTER_KEY", "disable_spend_logs": True,
        },
    }
