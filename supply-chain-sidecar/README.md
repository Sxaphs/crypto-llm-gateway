# 模型路由

New API 将对话请求转发给 Sidecar。用户使用本站令牌，支付、视频和语音渠道保持独立。

## 本地测试

需要 Docker（Linux 容器）、Docker Compose v2 和 Python 3.11 以上版本。在仓库根目录运行：

```bash
bash supply-chain-sidecar/scripts/verify_e2e.sh
```

脚本使用生成的 Excel 和模拟上游，无需供应商密钥。结果写入 `supply-chain-sidecar/scripts/verify_e2e.report.json`。退出码为 0 且 `status` 为 `PASS` 表示通过；失败时查看 `failure.stage`。

## 报价表与采购配置

`1205报价表.xlsx` 是批发目录，不是渠道清单。`Sheet1` 有 114 个数据行，第二列没有列名，供应商列是第三列。没有分组前缀或没有供应商配置的行，不应自动开通。更新前先备份已有配置，确认白名单、模型、上游归属和报价后再应用。

- `tier-official`：无风险备注、稳定性等于 1、资源来源满足官方规则。这个名字表示按报价表分类，并不是对上游真实身份的认证。
- `tier-vip`：性价比主力。只有同一基础模型的 official 池存在时才配置跨池保底。
- `tier-lab`：含微注入、不保稳定或逆向等风险备注，或稳定性低于 0.9。默认不借调官方预算。

生成配置使用 `latency-based-routing`，`allowed_fails=3`、冷却 120 秒、通用重试 2 次、`retry_after=1`。VIP 和 lab 的流式/总超时为 5/30 秒，official 为 15/90 秒。超时错误单独设置 `TimeoutErrorRetries=0`：有官代兜底时不先在慢节点上重复等待两轮；实验池仍遵守不跨层的限制。

`svip` 只作采购元数据，不改 New API 零售价。提供商调整 `/v1/models` 时先看 dry-run diff，不要把意外清空或大面积模型下架直接用于营业。

**凭证与构建边界：** `suppliers.yaml` 只放环境变量引用，不放真实 Key。原项目的 New API 以仓库根目录为 Docker build context；Sidecar 自己的 `.gitignore` 不会替上层构建排除文件。生产密钥由部署环境或密钥管理器注入，不把带密钥的文件放在仓库后交给远程 builder。此方案不需要重建 New API。

## 生产启动：先预览，再发布

在项目根目录打开 Git Bash，首次运行下面两行（`-n` 不覆盖已有文件）：

```bash
cp -n supply-chain-sidecar/.env.example supply-chain-sidecar/.env
cp -n supply-chain-sidecar/configs/suppliers.example.yaml supply-chain-sidecar/configs/suppliers.yaml
```

1. 在 **Sidecar 的** `.env` 中为 `LITELLM_MASTER_KEY`、`SUPPLY_REDIS_PASSWORD` 分别设置独立随机值。不要替换根目录原有 `.env`。
2. 编辑 `suppliers.yaml`。模板中的 `.example.invalid` 不是真实地址；把获准的供应商地址同时填入 `allowlist` 和该供应商的 `base_url`，包括协议版本路径。`name` 应与 Excel C 列一致；只保留已采购的 `enabled_groups`，生产配置移除 Mock 条目。
3. 单 Key 分组前缀模式填 `auth_mode: single_key_prefix` 和 `api_key: os.environ/SUPPLY_CLAUDE_API_KEY`；一组一 Key 则选 `per_group_key`，例如 `group_keys: {gm-vip-: {env: SUPPLY_GEMINI_VIP_KEY}}`。对应的实际值放在 Sidecar `.env` 或容器密钥环境中。`models_override` 只列供应商确认可用的精确对话模型 ID。
4. 接着执行以下命令。若 dry-run 没有候选节点，先看 `skipped` 的行号和原因，不要通过放开所有分组来消除警告。

```bash
dc=(docker compose --env-file .env --env-file supply-chain-sidecar/.env -f docker-compose.yml -f supply-chain-sidecar/docker-compose.supply.yml)
"${dc[@]}" build supply-controller
"${dc[@]}" run --rm --no-deps supply-controller python -m controller.sync_supply --dry-run
# 核对输出中的模型、分组、跳过项和 Diff；不符合预期就停在这里。
"${dc[@]}" run --rm --no-deps supply-controller python -m controller.sync_supply
"${dc[@]}" up -d supply-redis litellm supply-controller
"${dc[@]}" ps supply-redis litellm supply-controller
```

不要给上述 `up` 省略服务名，否则 Compose 可能顺带检查或重建原有栈。生产不加 `--profile test`。空白名单不会产生可用模型；配置为空时代理返回不可用比接错供应商安全。

## 第一次接到 New API

先在隔离的 Mock 项目验收通过，再使用真实环境的渠道设置。三个渠道都使用 OpenAI 兼容类型，Base URL 填 `http://litellm:4000`（不要填浏览器的 `localhost`，也不要多加一层 `/v1`）。密钥填代理的服务端凭证，不是批发商密钥；不要发给终端用户。将下列示例模型替换为实际 dry-run 确认生成的模型。

| 渠道 | 用户组 | 模型重定向 | 说明 |
|---|---|---|---|
| 官代高稳池 | default、vip | `claude-sonnet-4-5` → `tier-official/claude-sonnet-4-5` | vip 直走；在 default 下优先级低于主力 |
| 主力性价比池 | default | `claude-sonnet-4-5` → `tier-vip/claude-sonnet-4-5` | 普通令牌优先走此池 |
| 实验低价隔离池 | lab-exp | `claude-sonnet-4-5` → `tier-lab/claude-sonnet-4-5` | 不把 lab-exp 设为普通用户可自选的组 |

切流前检查**已有的同模型渠道**和 New API 自身重试次数，避免代理重试与外层重试相乘。同组同名模型不会按实际命中供应商自动切换销售价格：若需不同售价，配置 New API 用户分组倍率或不同公开别名。本项目不自动更改任何后台价格或用户权限。

## 下线与回退（只停 Sidecar）

1. 如果已经切流，在 New API 后台先停用新增的三个渠道，确认其他获准渠道能接回正常请求。不要给 `lab-exp` 配官代兜底；实验流量宁可明确报不可用。
2. 等现有流式请求结束后，在项目根目录运行 `docker compose -f docker-compose.yml -f supply-chain-sidecar/docker-compose.supply.yml stop supply-controller litellm supply-redis`。沿用启动时的环境文件和项目名。
3. 不要对合并编排执行 `down -v`：那会同时影响原来的 New API、PostgreSQL 和收款组件。保留隔离记录，避免恢复时把已发现异常的上游直接放回池中。

`main-stable` 指向的镜像可能变化。部署时记录镜像摘要，升级后重新运行测试。

## 巡检与告警

手动执行一轮：`"${dc[@]}" run --rm --no-deps supply-controller python -m controller.canary_probe`。这会真实调用白名单里的上游，可能计费；离线演示请用验收脚本。常驻服务已按 UTC 每 15 分钟调度，不必再加宿主 cron。多实例须共享独立 Redis 和支持文件锁的同一个状态目录。

Token 条件是相对差 **>15%** 且绝对差 **>30**，恰好等于阈值不触发。没有可信分词基线时结果为 `INCONCLUSIVE`，不会因 Token 差值自动隔离。需要校准时，用干净参考端点分别实测两道题的输入量，在 `SUPPLY_CANARY_BASELINES` 中按部署 ID 填两个整数，不要拿可疑节点自身的计数作基准。

通用告警设置 `SUPPLY_WEBHOOK_KIND=generic` 和 `SUPPLY_WEBHOOK_URL`；飞书用 `feishu`，Telegram 用 `telegram` 并设置完整的 `sendMessage` 地址及 `SUPPLY_TELEGRAM_CHAT_ID`。Webhook URL 视为密钥，勿贴日志。告警按隔离状态变化发送；接收侧若需要严格去重，应按事件和部署 ID 去重。

确认供应商已修复后，从隔离记录找到对应的部署 ID，执行 `"${dc[@]}" run --rm --no-deps supply-controller python -m controller.release <部署ID>`，再检查代理就绪状态和该节点的测试请求。命令只移除该 ID，不会清空其他隔离记录；正在进行中的隔离发布不能被手动恢复覆盖。不要删除整个 `state/` 来解除一个节点的隔离。

## 如何解释探针结果

探针发送固定的合成请求，不抽样用户对话。Token 数量偏大是可疑信号，不证明供应商偷偷添加提示词；协议包装、分词器版本和模型族差异都可能导致正常偏差。结构化盲测也只能验证指令遵循，不鉴定模型身份。查看告警中的部署 ID 和指标，向供应商核实后再决定恢复。网络错误和限流表示可用性问题，不应记作掺水证据。

Zero-Log 的边界是本 Sidecar 的请求及回复正文。不对第三方供应商、现有 New API 的计费日志作保证；上线前要另查反代、宿主日志采集和供应商的数据保留策略。不要用打印完整 Compose 环境或请求头的方式排错。
