import argparse
import asyncio
import json
import os
import re
import statistics
import time
import uuid
import httpx

RESIDUE_PATTERNS = re.compile(
    r"(<antml:invoke|<tool_call>|apply_diff|search_replace|claude code|cursor ide|delta)",
    re.IGNORECASE,
)

CANARIES = [
    {
        "prompt": 'Return ONLY valid JSON: {"sum": <int>, "rev": "<str>"} where sum is 37*49 and rev is "albatross" reversed.',
        "check": lambda t: _check_json_canary(t, 1813, "ssortabla"),
    },
    {
        "prompt": "Compute A=12, B=A*3-5, C=B//2. Reply ONLY with the integer value of C.",
        "check": lambda t: re.search(r"\b15\b", t.strip()) is not None and len(t.strip()) <= 20,
    },
    {
        "prompt": "In Python, what does len(set('mississippi') - {'i', 's'}) return? Reply ONLY with a single integer.",
        "check": lambda t: re.search(r"\b2\b", t.strip()) is not None and len(t.strip()) <= 20,
    },
]


def _check_json_canary(text: str, expected_sum: int, expected_rev: str) -> bool:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        obj = json.loads(cleaned)
        return obj.get("sum") == expected_sum and obj.get("rev") == expected_rev
    except Exception:
        return False


def build_endpoint(base_url: str, protocol: str) -> str:
    b = base_url.rstrip("/")
    if protocol == "anthropic":
        return f"{b}/messages" if b.endswith("/v1") else f"{b}/v1/messages"
    return f"{b}/chat/completions" if b.endswith("/v1") else f"{b}/v1/chat/completions"


def build_headers(api_key: str, protocol: str) -> dict:
    if protocol == "anthropic":
        return {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
    return {
        "Authorization": f"Bearer {api_key}",
        "content-type": "application/json",
    }


async def fetch_usage_cents(client: httpx.AsyncClient, base_url: str, api_key: str) -> float | None:
    b = base_url.rstrip("/")
    url = f"{b}/dashboard/billing/usage" if b.endswith("/v1") else f"{b}/v1/dashboard/billing/usage"
    try:
        r = await client.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=10.0)
        if r.status_code == 200:
            val = r.json().get("total_usage")
            return float(val) if val is not None else None
    except Exception:
        pass
    return None


async def call_stream(
    client: httpx.AsyncClient,
    url: str,
    headers: dict,
    protocol: str,
    payload: dict,
    timeout: float = 90.0,
) -> dict:
    t0 = time.perf_counter()
    ttft = None
    text_parts = []
    thinking_parts = []
    tool_chunks = []
    finish_reason = None
    saw_done = False
    usage = {}

    try:
        async with client.stream("POST", url, headers=headers, json=payload, timeout=timeout) as resp:
            status = resp.status_code
            if status != 200:
                body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                return {
                    "ok": False,
                    "status": status,
                    "error": body,
                    "ttft_ms": None,
                    "total_ms": round((time.perf_counter() - t0) * 1000, 1),
                }

            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    saw_done = True
                    continue
                try:
                    ev = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if protocol == "anthropic":
                    etype = ev.get("type")
                    if etype == "message_start":
                        usage.update(ev.get("message", {}).get("usage", {}))
                    elif etype == "content_block_delta":
                        delta = ev.get("delta", {})
                        chunk = delta.get("text") or delta.get("thinking") or delta.get("partial_json") or ""
                        if chunk and ttft is None:
                            ttft = (time.perf_counter() - t0) * 1000
                        dtype = delta.get("type")
                        if dtype == "text_delta":
                            text_parts.append(delta.get("text", ""))
                        elif dtype == "thinking_delta":
                            thinking_parts.append(delta.get("thinking", ""))
                        elif dtype == "input_json_delta":
                            tool_chunks.append(delta.get("partial_json", ""))
                    elif etype == "message_delta":
                        if ev.get("delta", {}).get("stop_reason"):
                            finish_reason = ev["delta"]["stop_reason"]
                        if ev.get("usage"):
                            usage.update(ev["usage"])
                    elif etype == "message_stop":
                        saw_done = True
                else:
                    if ev.get("usage"):
                        usage.update(ev["usage"])
                    choices = ev.get("choices") or []
                    if choices:
                        c0 = choices[0]
                        if c0.get("finish_reason"):
                            finish_reason = c0["finish_reason"]
                        delta = c0.get("delta") or {}
                        chunk = delta.get("content") or delta.get("reasoning_content") or ""
                        if chunk and ttft is None:
                            ttft = (time.perf_counter() - t0) * 1000
                        if delta.get("content"):
                            text_parts.append(delta["content"])
                        if delta.get("reasoning_content"):
                            thinking_parts.append(delta["reasoning_content"])
                        if delta.get("tool_calls"):
                            for tc in delta["tool_calls"]:
                                if ttft is None:
                                    ttft = (time.perf_counter() - t0) * 1000
                                fn = tc.get("function", {})
                                if fn.get("arguments"):
                                    tool_chunks.append(fn["arguments"])

        total_ms = (time.perf_counter() - t0) * 1000
        complete = bool(finish_reason) and saw_done and ttft is not None
        return {
            "ok": complete,
            "status": 200,
            "stream_complete": complete,
            "finish_reason": finish_reason,
            "ttft_ms": round(ttft, 1) if ttft is not None else None,
            "total_ms": round(total_ms, 1),
            "text": "".join(text_parts),
            "thinking": "".join(thinking_parts),
            "tool_args": "".join(tool_chunks),
            "usage": usage,
        }
    except Exception as e:
        return {
            "ok": False,
            "status": 0,
            "error": f"{type(e).__name__}: {e}",
            "ttft_ms": round(ttft, 1) if ttft is not None else None,
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
        }


def make_payload(
    protocol: str,
    model: str,
    messages: list,
    max_tokens: int = 1024,
    temperature: float | None = None,
    tools=None,
    effort: str | None = None,
) -> dict:
    p = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": True}
    if temperature is not None:
        p["temperature"] = temperature
    if protocol == "anthropic" and effort and effort != "none":
        p["thinking"] = {"type": "adaptive", "display": "summarized"}
        p["output_config"] = {"effort": effort}
    if protocol == "openai":
        p["stream_options"] = {"include_usage": True}
    if tools:
        p["tools"] = tools
    return p


async def run_all(args):
    from probe_guard import Guard
    guard = Guard(args)
    base_url, api_key = guard.base, guard.key
    # Legacy diagnostics contain arbitrary upstream text. Only emit structured measurements.
    print = guard.suppress
    call_stream = guard.call
    fetch_usage_cents = guard.bill
    url = build_endpoint(base_url, args.protocol)
    headers = build_headers(api_key, args.protocol)
    effort_val = None if args.effort == "none" else args.effort
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=50)
    async with httpx.AsyncClient(limits=limits, trust_env=False) as client:
        start_cents = await fetch_usage_cents(client, base_url, api_key)
        print(
            f"初始累计消费: {start_cents:.4f} 美分 (${start_cents / 100:.5f})\n"
            if start_cents is not None
            else "余额接口不可用\n"
        )

        # 1. Bare request
        print("=== [1/5] 裸请求体检（微注入 & 流式完整度 & 明文思考） ===")
        u0 = await fetch_usage_cents(client, base_url, api_key)
        p1 = make_payload(
            args.protocol,
            args.model,
            [{"role": "user", "content": "Reply with exact word: OK"}],
            max_tokens=args.max_tokens,
            effort=effort_val,
        )
        r1 = await call_stream(client, url, headers, args.protocol, p1)
        await asyncio.sleep(0.8)
        u1 = await fetch_usage_cents(client, base_url, api_key)
        delta1 = (u1 - u0) if (u0 is not None and u1 is not None) else None
        print(
            f"OK={r1['ok']} | HTTP={r1['status']} | TTFT={r1.get('ttft_ms')}ms | "
            f"finish={r1.get('finish_reason')} | text={r1.get('text', '')!r} | "
            f"thinking_len={len(r1.get('thinking', ''))}"
        )
        if not r1["ok"]:
            print(f"  error={r1.get('error')}")
        print(
            f"usage={r1.get('usage')} | 实扣={delta1:.5f} 美分"
            if delta1 is not None
            else f"usage={r1.get('usage')}"
        )

        # 2. Coding: Tool Call
        print("\n=== [2/5] Coding 专项：Tool Call 结构完整性 ===")
        if args.protocol == "anthropic":
            tools = [
                {
                    "name": "run_sql",
                    "description": "Execute read-only SQL",
                    "input_schema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                        "required": ["query", "limit"],
                    },
                }
            ]
        else:
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "run_sql",
                        "description": "Execute read-only SQL",
                        "parameters": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                            "required": ["query", "limit"],
                        },
                    },
                }
            ]
        p2 = make_payload(
            args.protocol,
            args.model,
            [{"role": "user", "content": "Call run_sql to select top 5 rows from users table."}],
            max_tokens=args.max_tokens,
            tools=tools,
            effort=effort_val,
        )
        r2 = await call_stream(client, url, headers, args.protocol, p2)
        valid_tool = False
        try:
            parsed = json.loads(r2.get("tool_args", ""))
            valid_tool = isinstance(parsed.get("query"), str) and isinstance(parsed.get("limit"), int)
        except Exception:
            pass
        print(
            f"OK={r2['ok']} | HTTP={r2['status']} | finish={r2.get('finish_reason')} | "
            f"Tool JSON 合法={valid_tool} | args={r2.get('tool_args', '')[:120]}"
        )
        if not r2["ok"]:
            print(f"  error={r2.get('error')}")

        # 3. Coding: Multi-hit Prompt Caching stickiness + real cost check
        print(f"\n=== [3/5] Coding 专项：{args.cache_runs} 连发 Prompt Caching 粘性与真扣费验证 ===")
        nonce_prefix = uuid.uuid4().hex[:8]
        long_code = f"# cache_session={nonce_prefix}\n" + "\n".join(
            f"def compute_metric_{i}(records: list[dict], factor: float = 1.{i:03d}) -> float:\n"
            f"    '''Calculate weighted score for shard {i} with boundary guard.'''\n"
            f"    return sum(r.get('val', 0.0) * factor for r in records if r.get('active'))\n"
            for i in range(130)
        )
        for attempt in range(1, args.cache_runs + 1):
            ub = await fetch_usage_cents(client, base_url, api_key)
            q = f"What is the default factor of compute_metric_{attempt * 10}? Reply with the number only."
            if args.protocol == "anthropic":
                msgs = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": long_code, "cache_control": {"type": "ephemeral"}},
                            {"type": "text", "text": q},
                        ],
                    }
                ]
            else:
                msgs = [{"role": "user", "content": f"{long_code}\n\nQuestion: {q}"}]
            rc = await call_stream(
                client,
                url,
                headers,
                args.protocol,
                make_payload(args.protocol, args.model, msgs, max_tokens=args.max_tokens, effort=effort_val),
            )
            await asyncio.sleep(1.2)
            ua = await fetch_usage_cents(client, base_url, api_key)
            dc = (ua - ub) if (ub is not None and ua is not None) else None
            u = rc.get("usage", {})
            c_write = u.get("cache_creation_input_tokens", 0)
            c_read = u.get("cache_read_input_tokens", 0) or (u.get("prompt_tokens_details") or {}).get(
                "cached_tokens", 0
            )
            in_tok = u.get("input_tokens") or u.get("prompt_tokens")
            out_tok = u.get("output_tokens") or u.get("completion_tokens")
            cost_s = f"{dc:.4f}¢" if dc is not None else "N/A"
            print(
                f"  第 {attempt} 次: HTTP={rc['status']} | TTFT={rc.get('ttft_ms')}ms | "
                f"ans={rc.get('text', '').strip()[:20]!r} | in={in_tok} write={c_write} read={c_read} out={out_tok} | 实扣={cost_s}"
            )
            if not rc["ok"]:
                print(f"    error={rc.get('error')}")

        # 4. Distillation: Residue + Temperature
        print("\n=== [4/5] 蒸馏专项：套壳残留 & Temperature 参数兼容性 ===")
        p_res = make_payload(
            args.protocol,
            args.model,
            [
                {
                    "role": "user",
                    "content": "Fix a Python bug where list mutation inside a loop skips items. Explain briefly in 2 sentences.",
                }
            ],
            max_tokens=args.max_tokens,
            effort=effort_val,
        )
        r_res = await call_stream(client, url, headers, args.protocol, p_res)
        residue_hit = bool(RESIDUE_PATTERNS.search(r_res.get("text", "")))
        print(
            f"套壳残留命中={residue_hit} | 输出长度={len(r_res.get('text', ''))} chars | "
            f"thinking_len={len(r_res.get('thinking', ''))}"
        )

        temp_prompt = "Invent a unique 3-word codename for a distributed cache system. Output ONLY the 3 words."
        t0_outs, t9_outs = [], []
        for _ in range(3):
            res0 = await call_stream(
                client,
                url,
                headers,
                args.protocol,
                make_payload(
                    args.protocol,
                    args.model,
                    [{"role": "user", "content": temp_prompt}],
                    max_tokens=args.max_tokens,
                    temperature=0,
                    effort=effort_val,
                ),
            )
            t0_outs.append(res0.get("text", "").strip() if res0["ok"] else f"ERR:{res0['status']}")
            res9 = await call_stream(
                client,
                url,
                headers,
                args.protocol,
                make_payload(
                    args.protocol,
                    args.model,
                    [{"role": "user", "content": temp_prompt}],
                    max_tokens=args.max_tokens,
                    temperature=0.9,
                    effort=effort_val,
                ),
            )
            t9_outs.append(res9.get("text", "").strip() if res9["ok"] else f"ERR:{res9['status']}")
        print(f"temp=0  (独立值={len(set(t0_outs))}/3): {t0_outs}")
        print(f"temp=0.9(独立值={len(set(t9_outs))}/3): {t9_outs}")

        # 5. Concurrency + Distillation Canary Batch (Key 2 ONLY!)
        if not args.skip_batch:
            print(f"\n=== [5/5] 并发与暗桩混编压测（总数={args.batch}, 并发={args.concurrency}） ===")
            ub_batch = await fetch_usage_cents(client, base_url, api_key)
            sem = asyncio.Semaphore(args.concurrency)

            async def worker(idx: int):
                async with sem:
                    nonce = uuid.uuid4().hex[:8]
                    is_canary = idx % 4 == 0
                    canary_spec = None
                    if is_canary:
                        canary_spec = CANARIES[(idx // 4) % len(CANARIES)]
                        prompt = f"[req:{nonce}] {canary_spec['prompt']}"
                    else:
                        prompt = (
                            f"[req:{nonce}] Write a 4-line Python function to check if integer "
                            f"{1000 + idx} is prime. Code only."
                        )
                    res = await call_stream(
                        client,
                        url,
                        headers,
                        args.protocol,
                        make_payload(
                            args.protocol,
                            args.model,
                            [{"role": "user", "content": prompt}],
                            max_tokens=args.max_tokens,
                            effort=effort_val,
                        ),
                    )
                    res["idx"] = idx
                    res["is_canary"] = is_canary
                    res["canary_pass"] = (
                        canary_spec["check"](res.get("text", ""))
                        if (is_canary and canary_spec is not None and res["ok"])
                        else None
                    )
                    return res

            results = await asyncio.gather(*(worker(i) for i in range(args.batch)))
            results.sort(key=lambda x: x["idx"])
            await asyncio.sleep(1.5)
            ua_batch = await fetch_usage_cents(client, base_url, api_key)

            ok_list = [r for r in results if r["ok"]]
            err_list = [r for r in results if not r["ok"]]
            err_429 = sum(1 for r in results if r["status"] == 429)
            err_5xx = sum(1 for r in results if 500 <= r["status"] < 600)
            fake_200 = sum(1 for r in results if r["status"] == 200 and not r.get("stream_complete"))
            ttfts = [r["ttft_ms"] for r in ok_list if r.get("ttft_ms") is not None]
            lens = [len(r.get("text", "")) for r in ok_list]
            think_lens = [len(r.get("thinking", "")) for r in ok_list]
            think_toks = [
                (r.get("usage", {}).get("output_tokens_details") or {}).get("thinking_tokens")
                for r in ok_list
            ]
            think_toks = [t for t in think_toks if t is not None]
            canaries = [r for r in results if r["is_canary"]]
            canary_pass = sum(1 for r in canaries if r["canary_pass"])

            half = max(1, len(results) // 2)
            first_err = sum(1 for r in results[:half] if not r["ok"]) / half
            second_err = sum(1 for r in results[half:] if not r["ok"]) / max(1, len(results) - half)

            print(
                f"成功率: {len(ok_list)}/{len(results)} ({len(ok_list) / len(results) * 100:.1f}%) | "
                f"429={err_429} | 5xx={err_5xx} | 假200断流={fake_200}"
            )
            if ttfts:
                ttfts_sorted = sorted(ttfts)
                p95 = ttfts_sorted[min(len(ttfts_sorted) - 1, int(len(ttfts_sorted) * 0.95))]
                print(f"TTFT: P50={statistics.median(ttfts):.0f}ms | P95={p95:.0f}ms | Max={max(ttfts):.0f}ms")
            if lens:
                print(f"输出字符长度: Min={min(lens)} | P50={statistics.median(lens):.0f} | Max={max(lens)}")
            if think_lens:
                has_think = sum(1 for x in think_lens if x > 0)
                t_info = (
                    f" | thinking_tokens P50={statistics.median(think_toks):.0f}"
                    if think_toks
                    else ""
                )
                print(f"思考摘要命中: {has_think}/{len(ok_list)}{t_info}")
            print(
                f"暗桩通过率: {canary_pass}/{len(canaries)} | "
                f"前半程错误率={first_err * 100:.1f}% vs 后半程错误率={second_err * 100:.1f}%"
            )
            if err_list:
                sample = err_list[0]
                print(f"首个异常样本: HTTP={sample['status']} | {sample.get('error', '')[:200]}")
            if ub_batch is not None and ua_batch is not None:
                print(f"本批压测实扣: {ua_batch - ub_batch:.4f} 美分 (${(ua_batch - ub_batch) / 100:.4f})")

        end_cents = await fetch_usage_cents(client, base_url, api_key)
        guard.data['finished'] = True
        guard.save()
        if start_cents is not None and end_cents is not None:
            print(
                f"\n本轮总消耗: {end_cents - start_cents:.4f} 美分 (${(end_cents - start_cents) / 100:.4f}) | "
                f"当前累计: ${end_cents / 100:.4f} / $50.00"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--protocol", choices=["openai", "anthropic"], default="anthropic")
    parser.add_argument("--effort", choices=["none", "low", "medium", "high"], default="low")
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--cache-runs", type=int, default=5, help="Prompt Caching 连续命中测试次数")
    parser.add_argument("--batch", type=int, default=24)
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--skip-batch", action="store_true")
    parser.add_argument('--env-file', default='.probe.local.env')
    parser.add_argument('--key-var', required=True, choices=['KEY_CODE', 'KEY_DISTILL'])
    args = parser.parse_args()
    if args.key_var == 'KEY_CODE' and not args.skip_batch:
        parser.error('KEY_CODE requires --skip-batch')
    import logging
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(run_all(args))
    except Exception as exc:
        raise SystemExit('Stopped: ' + type(exc).__name__) from None