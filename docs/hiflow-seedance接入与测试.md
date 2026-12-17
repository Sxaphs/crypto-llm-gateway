# hiflow Seedance 接入与页面测试

本文记录 video.example.invalid 接入本项目的实际配置、模型映射、验证方法和公开上传前的检查项。文中不包含 API Key、账号密码、会话令牌或签名视频地址，可以随仓库公开。

## 1. 当前已验证的结果

- hiflow 的 Seedance pro 已通过本站完成「提交任务 → 轮询 → 下载 MP4」。
- 本站公开模型：`doubao-seedance-2-0-260128`。
- hiflow 上游模型：`dreamina-seedance-2-0-260128`。
- 渠道测试按钮已支持真实视频测试，页面同源接口实测返回 `success=true`。
- 测试任务记录扣费 `125000 quota`，对应测试售价 `0.25 USDT/次`。
- 验收视频为 5.056 秒、1280×720、H.264 + AAC。

这些结果来自真实小额测试，不代表 hiflow 的所有模型都可用，也不代表当前价格适合正式营业。

## 2. 先以官方接口和模型广场为准

供应商手册中的部分模型名已经过时。不要照抄手册日志里的 `dreamina-seedance-2-0-fast-hc`，先查询当前 Key 实际可访问的模型：

```bash
export HIFLOW_KEY='替换为你的测试Key'
python scripts/hiflow_probe.py models
```

本次测试 Key 返回三个模型：

```text
dreamina-seedance-2-0-260128
dreamina-seedance-2-0-fast-260128
dreamina-seedance-2-0-mini-260615
```

官网模型广场：<https://video.example.invalid/pricing>（需要登录供应商账号）。

本次选择 pro 的原因：官网显示其状态为 100%，fast 卡片当时没有可用状态。实际可用性会变化，配置前应重新检查。

## 3. Seedance 渠道配置

在 New API 管理后台打开「渠道」，编辑 `doubao-video`。当前渠道 ID 为 2，类型为 54。

| 字段 | 配置 |
|---|---|
| 渠道类型 | Doubao / 火山方舟（type 54） |
| Base URL | `https://video.example.invalid` |
| API Key | 在页面中填写，不写入本文 |
| 分组 | `default` |
| 本站模型 | `doubao-seedance-2-0-260128` |
| 模型映射 | 见下方 JSON |

```json
{
  "doubao-seedance-2-0-260128": "dreamina-seedance-2-0-260128"
}
```

这里选 type 54 而不是 type 60：当前 hiflow 已验证可用的路径是火山方舟原生路径 `/api/v3/contents/generations/tasks`。type 60 用于特定 New API 原生插件路径，不是本次已验证的接法。

也可以在本项目根目录用脚本写入相同配置。脚本从 `HIFLOW_KEY` 读取密钥，不打印或保存到脚本：

```bash
export HIFLOW_KEY='替换为你的测试Key'
python scripts/configure_hiflow.py
```

脚本会保留渠道已有的其它模型，新增公开模型及映射，并写入测试价格。不要随后直接运行旧的 `bootstrap.py --apply` 覆盖这套配置；如需修改初始化脚本，应先把相同映射纳入配置。

## 4. 测试价格

`pricing/model_ratios.json` 中当前测试价格为：

```json
"doubao-seedance-2-0-260128": 0.25
```

这表示每次任务收取 0.25 USDT，仅用于验证扣费，不是建议零售价。正式营业前必须根据上游实际分辨率、时长、音频、输入视频和利润率重新定价。

验收脚本按 `500000 quota = 1 USDT` 核对，因此预期扣费为 `125000 quota`。

## 5. 通过本站做完整视频验收

先启动服务并导出本地 Caddy 根证书。Git Bash 执行：

```bash
docker compose up -d
mkdir -p research
MSYS_NO_PATHCONV=1 docker compose exec -T gateway cat /data/caddy/pki/authorities/local/root.crt > research/caddy-root.crt
export SSL_CERT_FILE="$PWD/research/caddy-root.crt"
python scripts/test_hiflow_relay.py
```

PowerShell 可这样设置证书路径：

```powershell
$env:SSL_CERT_FILE="D:\daily_update\crypto-llm-mvp\research\caddy-root.crt"
python scripts/test_hiflow_relay.py
```

脚本会：

1. 使用本站管理员会话创建测试令牌；
2. 通过用户域 `https://localhost/v1/video/generations` 提交任务；
3. 轮询任务状态；
4. 检查视频 URL、任务扣费和 MP4 下载；
5. 将证据写入 `acceptance/evidence/`。

每次执行都会新创建一条真实视频并产生一次费用。`acceptance/evidence/` 已被 `.gitignore` 排除，不要手动强制添加其中的签名 URL 或任务记录。

## 6. 后台“测试”按钮补丁

上游 `v1.0.0-rc.49` 默认返回 `Doubao channel test is not supported`。本项目新增：

```text
patches/new-api/0002-doubao-channel-video-test.patch
```

补丁只改变管理员的渠道测试，不改变生产视频调用和计费链路。点击按钮后，后端会提交一个 5 秒、480p 的视频并轮询，成功取得视频 URL 才返回成功，最长等待 8 分钟。

重新构建并启动：

```bash
docker compose build new-api
docker compose up -d new-api
```

单元测试：

```bash
go test ./controller
```

本次 Linux/Docker 环境实测 `go test ./controller` 通过，页面同源接口返回：

```json
{"message":"","success":true,"time":127.899}
```

每次点击页面“测试”同样会产生一次真实上游费用。

## 7. OpenAI 文本渠道现状

已创建 `hiflow-openai`（ID 3，type 1），保存值为：

| 字段 | 配置 |
|---|---|
| Base URL | `https://video.example.invalid` |
| 模型 | `gemini-3.5-flash` |
| 分组 | `default` |
| 状态 | **禁用** |

禁用是有意为之：当前测试 Key 的 `/v1/models` 只返回上述三个 Seedance 模型，没有文本模型权限。实测 `gemini-3.5-flash` 对话返回 `model_not_found`，因此不能把它作为已可用的文本渠道启用。

要启用文本渠道：

1. 在 hiflow 后台创建或改用具有文本模型分组权限的 Key；
2. 重新运行 `python scripts/hiflow_probe.py models`，确认返回中包含目标文本模型；
3. 将 `hiflow-openai` 的 Key 和模型名改为实际可用值；
4. 配置对应文本模型价格；
5. 先做一次小额 `chat/completions` 测试，成功后再启用渠道。

不要仅凭供应商给的一段 curl 就认定该 Key 同时拥有文本和视频权限。

## 8. 上传 GitHub 前检查

- `.env` 和 `.env.*` 已被忽略，只有 `.env.example` 可以公开。
- `research/` 保存本地源码克隆、供应商页面和证书，已被忽略。
- `acceptance/evidence/` 保存任务记录、签名 URL 和测试视频，已被忽略。
- 测试 Key 曾在沟通过程中明文出现，正式使用前应到供应商后台轮换。
- 本文不记录供应商账号、本站管理员密码、Basic Auth 密码或任何完整令牌。
- 补丁修改的是 AGPLv3 的 New API，公开时保留 `patches/new-api/README.md`、`AGPLv3-NOTICE.md`、上游地址和 commit。
- 提交前执行 `git status --short` 和 `git diff --check`，确认没有本地证据、证书、源码克隆或密钥进入暂存区。

## 9. 相关文件

- `scripts/configure_hiflow.py`：写入 Seedance 渠道、映射和测试价格。
- `scripts/hiflow_probe.py`：查询模型及直连供应商测试。
- `scripts/test_hiflow_relay.py`：通过本站完成视频与扣费验收。
- `pricing/model_ratios.json`：模型价格事实来源。
- `patches/new-api/0002-doubao-channel-video-test.patch`：页面真实视频测试补丁。
- `patches/new-api/README.md`：补丁应用与许可说明。
