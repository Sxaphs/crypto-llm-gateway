from unittest import TestCase

from controller.render import render


def deployment(ident, tier, model="chat", provider="openai"):
    return {
        "id": ident, "tier": tier, "model": model, "api_format": provider,
        "api_base": "https://upstream.invalid", "api_key_env": "TEST_KEY",
        "upstream_model": "vendor-chat", "tpm": 12345,
    }


class RenderTests(TestCase):
    def test_routing_is_stable_and_only_falls_back_to_matching_official(self):
        rows = [deployment("b", "premium", provider="anthropic"),
                deployment("a", "standard"), deployment("c", "standard"),
                deployment("d", "economy"), deployment("e", "standard", "other")]
        config = render(rows)
        self.assertEqual(config, render(rows[::-1]))
        self.assertEqual(config["router_settings"]["fallbacks"],
                         [{"tier-vip/chat": ["tier-official/chat"]}])
        models = config["model_list"]
        self.assertEqual([item["model_name"] for item in models],
                         ["tier-vip/chat", "tier-official/chat", "tier-vip/chat",
                          "tier-lab/chat", "tier-vip/other"])
        for row, item in zip(sorted(rows, key=lambda row: row['id']), models):
            self.assertEqual(item["model_info"]["id"], row["id"])
            self.assertEqual(item["litellm_params"], {
                "model": row["api_format"] + "/vendor-chat", "tpm": 12345,
                "api_base": row["api_base"], "api_key": "os.environ/TEST_KEY",
                "stream_timeout": {"standard": 5, "economy": 5, "premium": 15}[row["tier"]],
                "timeout": {"standard": 30, "economy": 30, "premium": 90}[row["tier"]],
            })

    def test_lab_fallback_only_uses_available_pools_for_the_same_model(self):
        rows = [deployment(model, "economy", model, provider="gemini")
                for model in ("both", "vip", "official", "neither")]
        rows.extend([deployment("a", "premium", "both"), deployment("b", "standard", "both"),
                     deployment("c", "standard", "vip"), deployment("d", "premium", "official")])
        default = render(rows)
        self.assertEqual(default, render(rows, allow_lab_fallback=False))
        self.assertEqual(default["router_settings"]["fallbacks"],
                         [{"tier-vip/both": ["tier-official/both"]}])
        lab_models = [entry["litellm_params"]["model"] for entry in default["model_list"]
                      if entry["model_name"].startswith("tier-lab/")]
        self.assertEqual(lab_models, ["gemini/vendor-chat"] * 4)
        enabled = render(rows, allow_lab_fallback=True)
        self.assertCountEqual(enabled["router_settings"]["fallbacks"], [
            {"tier-vip/both": ["tier-official/both"]},
            {"tier-lab/both": ["tier-vip/both", "tier-official/both"]},
            {"tier-lab/vip": ["tier-vip/vip"]},
            {"tier-lab/official": ["tier-official/official"]},
        ])

    def test_lab_fallback_requires_a_keyword_boolean(self):
        for value in (0, 1, "false", "true", None):
            with self.subTest(value=value), self.assertRaises(TypeError):
                render([], allow_lab_fallback=value)
        with self.assertRaises(TypeError):
            render([], True)

    def test_empty_inventory_keeps_private_router_defaults(self):
        config = render([])
        self.assertEqual(config["model_list"], [])
        self.assertEqual(config["router_settings"], {
            "routing_strategy": "latency-based-routing",
            "fallbacks": [], "allowed_fails": 3, "cooldown_time": 120,
            "num_retries": 2, "retry_after": 1,
            "retry_policy": {"TimeoutErrorRetries": 0},
            "redis_host": "supply-redis", "redis_port": 6379,
            "redis_password": "os.environ/SUPPLY_REDIS_PASSWORD",
        })
        self.assertIs(config["litellm_settings"]["redact_user_api_key_info"], True)
        self.assertNotIn("redact_user_api_key_info", config["general_settings"])
        self.assertTrue(config["litellm_settings"]["turn_off_message_logging"])
        self.assertFalse(config["litellm_settings"]["cache"])
        self.assertEqual(config["general_settings"]["master_key"], "os.environ/LITELLM_MASTER_KEY")

    def test_invalid_rows_are_rejected(self):
        row = deployment("a", "standard")
        for rows in ([row, row], [dict(row, tier="unknown")],
                     [dict(row, api_format="unknown")], [dict(row, api_key_env="sk-example")]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                render(rows)
