# 上游渠道测试平台 设计方案书

版本 0.5 · 2026-12-05

## 1. 目标

对接入的每个上游渠道（官方 API、云厂商、各类中转网关），按"渠道 × 模型 × 协议"逐一体检，回答五个问题：

| 问题 | 对应检查 |
|---|---|
| 能不能用 | 基础连通、并发成功率、错误分布 |
| 快不快 | TTFT 分位、输出速度、延迟稳定性 |
| 参数有没有被偷偷丢掉 | max_tokens、stop、system、结构化输出、temperature、tool_choice |
| 协议是否完整 | 真假流式、流式 usage、结束原因、错误码、request id、工具调用全链路 |
| 是不是真模型、计费准不准 | 未知模型拒绝、自报厂商、模型名回显、input token 增量、缓存命中 |

最终产出：每个目标一个 0–100 分和 A/B/C/D 等级，一份 HTML 报告，一份逐请求 JSONL 明细。

## 2. 范围

| 平台 | 协议 (protocol) | 鉴权 | 状态 |
|---|---|---|---|
| OpenAI 官方 / 兼容网关 (new-api、one-api 等) | `openai_chat` | Bearer | 已实现 |
| Azure OpenAI | `azure_openai` | `api-key`；支持 deployments 路径和 `/openai/v1` | 已实现 |
| Anthropic 官方 / 中转 | `anthropic` | `x-api-key` 或 Bearer | 已实现 |
| Google Gemini (AI Studio) / 中转 | `gemini` | `x-goog-api-key` 或 Bearer | 已实现 |
| AWS Bedrock | `bedrock` (Converse / ConverseStream) | Bedrock API Key 或 SigV4 | 已实现 |
| OpenAI Responses API | `openai_responses` | Bearer | 已实现 |
| Vertex AI (Gemini / Claude) | `vertex` | OAuth | 规划 |

同一个中转网关往往同时暴露多种协议，配置成多个 channel 即可分别测试（例如 `relay-a` 走 OpenAI 协议，`relay-a-claude` 走 Anthropic 原生协议）。

## 3. 架构

```
channels.json ─▶ Runner ──┬─▶ Ctx(渠道, 模型) ──▶ Probe × N ──▶ Check[]
                          │        │
                          │        └─▶ Adapter(协议) ──HTTP/SSE/EventStream──▶ 上游
                          │                  │
                          │                  └─▶ Recorder ─▶ requests.jsonl
                          └─▶ Scoring ─▶ results.json ─▶ Report ─▶ report.html
```

| 模块 | 文件 | 职责 |
|---|---|---|
| 统一模型 | `qudao/core.py` | `Call`（中立请求）、`Result`（中立响应 + 计时）、`Check`（检查结果）；`content_parts` 统一文本/图片部件 |
| 协议适配器 | `qudao/adapters/*.py` | 中立请求 ⇄ 各家原生格式；流式解析；SigV4；event-stream 解码；`supports` 声明协议能力 |
| 探针 | `qudao/probes/*.py` | 一组相关检查；只依赖 `Call`/`Result`，与协议无关 |
| 调度 | `qudao/runner.py` | 展开目标、并行执行、记录请求、计算分数 |
| 报告 | `qudao/report.py` | 单文件 HTML，内联 SVG 图，离线可开 |
| 模型清单 | `qudao/models.py` | 直连 URL + Key，协议自动探测，拉取 `/models`、`deployments`、`foundation-models` |
| 归属识别 | `qudao/providers.py` | 域名/响应头/响应体/模型元数据打分，平台/厂商/官方/中转/逆向/混合资源 |
| Web 控制台 | `qudao/web.py` + `qudao/webui/*` | 本地 HTTP 服务、后台运行、实时日志、历史运行、报告浏览、直连测试 |
| 配置校验 | `qudao/validate.py` | 发请求前找出未知协议、重复名、缺失密钥、悬空基线等 |
| CLI | `qudao/cli.py` | `run` / `serve` / `validate` / `report` / `probes` |

关键设计：

- **协议与探针解耦。** 探针只写一次，自动适用所有协议。加一个新平台只需写一个适配器（约 150 行）。
- **协议能力显式声明。** `Adapter.supports` 标记 stop / seed / json_schema 等；协议本身没有的参数（例如 Responses 没有 stop）探针直接 skip，不冤枉渠道。
- **零依赖。** 仅 Python 3.10+ 标准库，可在任意机器、CI、跳板机直接跑。
- **计时在适配器层统一做。** 记录首字节、首个内容块 (TTFT)、最后内容块、总耗时、分块数。
- **假流式识别。** 输出足够多但所有内容块在 0.3s 内burst 到达，视为上游非流式后拆块；压测吞吐会剔除这些请求，全部为假流式时 `load.tps` 直接 fail，避免"假流式拿满分"。
- **多轮回传保留原生消息。** 工具结果回传时，助手消息用上一轮的原生内容（保留 Gemini 的 `thoughtSignature`、Responses 的 output items 等），避免因格式转换造成误判。
- **代理可控。** 每个渠道可设 `proxy`：不填用系统代理，`"none"` 直连，或指定地址；本机地址始终直连。

## 4. 检查项与判定规则

总原则：**渠道用 4xx 明确拒绝参数 = warn（透明）；请求成功但参数没生效 = fail（静默丢参）。**

### 4.1 可用性 availability

| 检查 | 方法 | 判定 |
|---|---|---|
| basic.http | 一次非流式调用 | 成功 pass，否则 fail 并跳过后续探针 |
| load.success | N 个流式请求，C 并发 | 得分 = 成功率；≥99% pass，≥90% warn，否则 fail；记录状态码分布与首个错误 |

### 4.2 参数保真 params

| 检查 | 方法 | fail 条件 |
|---|---|---|
| params.max_tokens | 限 24 token 写 600 词文章 | 输出 > 24×1.2+2 token；结束原因不是 length 记 warn |
| params.stop | 从 1 数到 30，stop=["15"] | 输出中出现 ≥16 的数字 |
| params.system | system 要求只回 BANANA | 回答里没有 BANANA |
| params.json_schema | json_schema 严格模式抽取 | 返回不是纯 JSON（被 markdown 包裹也算） |
| params.temperature | T=0+seed 3 次 vs T=1 3 次 | warn：T=1 三次完全相同（温度被改写或响应被缓存），或 T=0 不比 T=1 稳定 |
| basic.answer | 要求原样输出 QUDAO-OK | 不一致记 warn |

### 4.3 工具调用 tools

| 检查 | 方法 | 判定 |
|---|---|---|
| tools.auto | 给两个工具，问巴黎天气 | 未触发 / 参数非法 JSON 为 fail |
| tools.finish | 同上 | 结束原因不是 tool_calls 记 warn |
| tools.forced | tool_choice 指定 get_time，问笑话 | 没调用 get_time 为 fail（tool_choice 被丢） |
| tools.parallel | 同时问两个城市 | 2 个调用 pass，1 个 warn，0 个 fail |
| tools.roundtrip | 回传工具结果 23°C | 回答未引用 23 为 fail |
| tools.stream | 流式下的工具调用 | 增量参数拼接后非法为 fail |

### 4.4 协议兼容 protocol

| 检查 | 判定 |
|---|---|
| stream.ok | 流式可用 |
| stream.real | 分块 ≤2，或 ≥80 token 在 0.3s 内全部到达 = 假流式 fail |
| stream.finish | 流式结尾有结束原因 |
| basic.request_id | 有 request id（响应头或响应体），便于向上游追溯 |
| errors.bad_body | 坏请求体应 4xx；返回 5xx 为 fail（客户端会误重试） |
| errors.bad_key | 错误密钥应 401/403；成功为 fail |

### 4.5 性能 latency

| 检查 | 得分 |
|---|---|
| load.ttft | 0.7×线性(p50; good→bad) + 0.3×线性(p90; 1.5×good→1.5×bad) |
| load.tps | 输出 tok/s 在 tps_bad→tps_good 间线性 |
| load.stability | p90/p50 ≤2 pass，≤4 warn |

阈值默认 `ttft_good=2s, ttft_bad=10s, tps_good=40, tps_bad=8`，可按渠道或模型覆盖（思考模型应放宽）。

### 4.6 计费与缓存 billing

| 检查 | 方法 | 判定 |
|---|---|---|
| basic.usage / stream.usage | 是否返回 token 用量 | 缺失 fail / warn |
| billing.input_delta | 加 1000 个 " apple" 填充，看 input_tokens 增量 | 比值 0.85–1.25 pass，0.6–1.45 warn，其余 fail（虚报或截断） |
| cache.hit | 6000 token 随机前缀，重复 3 次 | 后两次都没缓存命中为 fail；无缓存字段为 warn |
| cache.write | Anthropic / Bedrock 首次写入计量 | 无写入计量 warn |

### 4.7 模型真实性 identity

| 检查 | 判定 |
|---|---|
| errors.unknown_model | 不存在的模型名返回成功 = fail（强信号：渠道在换模型） |
| basic.model_echo | 响应模型名与请求不符 = warn。只认"完全相同"或"差异仅为版本/日期/exp 后缀"；`gpt-4` 对 `gpt-4o`、`gpt-4o` 对 `gpt-4o-mini` 一律判为不一致（前缀相同不等于同一模型） |
| identity.vendor | 自报厂商与预期不符 = warn（弱信号）；预期厂商复用 `providers.vendor_from_model`，与归属识别同一套口径 |

### 4.7.2 换模型 / 降配检测（v0.5 新增）

前面几节证明"参数有没有被丢"，这一组证明"后端到底是不是那个模型、能力有没有被砍"：

| 探针 | 检查 | 方法 | 判定 |
|---|---|---|---|
| `cutoff` | cutoff.knowledge | 用有明确时间点、答案唯一的事件（2024 大选、巴黎奥运、马斯克收购推特…）从新到旧问，答对即停 | 答对最新事件 pass；截止比预期旧 ≥2 年 warn；近期事实全错 fail |
| `multiturn` | multiturn.memory | 第 1 轮报随机口令，第 3 轮追问 | 3 轮后仍记得 pass；第 2 轮记得、第 3 轮忘 warn（按长度裁剪）；都忘 fail（历史没传） |
| `search` | search.real | 让模型联网查一个不存在的随机串，要求给 `FOUND <url>` 或 `NOTFOUND` | 明确 NOTFOUND 或给出来源 URL pass；称无法联网 warn；既无 URL 也无结论 fail（凭记忆编） |
| `logprobs` | logprobs.fingerprint | 请求 `logprobs=true`，取 token 分布特征（平均熵 + top-1 token） | 拿到分布 pass；渠道丢弃 logprobs warn；不支持 skip。与基线比对留作 P3 |
| `limits` | limits.max_tokens / limits.context | 要一个超过常见限额的输出量；按 `context_tokens` 的 45% 发长输入看是否被静默截断 | 模型自行停笔或输出够长 pass；结束原因是 length 且远小于请求 fail；4xx 明确拒绝 warn（透明） |
| `ratelimit` | ratelimit.concurrent / ratelimit.honesty | 逐级加压到 1/4/8 并发 | 全部成功 pass；被 429 规范限流 pass；出现 5xx/超时 warn/fail（客户端会误判为故障） |

判定原则与前文一致：**4xx 明确拒绝 = 透明（warn），成功但能力缩水 = fail**。
这几项的成本都很低（多在 2-5 次请求），日常巡检建议默认开启。

### 4.7.1 掺水指纹 fingerprint（v0.4 新增）

前四项只能证明"参数被丢/协议有问题"，证明不了**后端到底是不是那个模型**。这一组用约 9 次短请求直接验证：

| 检查 | 方法 | 判定 |
|---|---|---|
| fingerprint.knowledge | 6 道有唯一标准答案、且必须"记得"才能答对的常识题（元素符号、最大行星、澳洲首都、小提琴弦数、柏林墙倒塌年份、最小质数） | 答对率 ≥90% pass，≥70% warn，否则 fail（几乎可以断定不是声称的模型） |
| fingerprint.consistency | 同一提示 ×3，`temperature=0` + 固定 seed | 3 次完全一致 pass；2 种输出 warn；≥3 种 fail（模型池/随机路由） |
| fingerprint.identity | 让它自报厂商与模型名 | 自报别的厂商 = fail；含糊/拒答 = warn；一致 = pass |

为什么选"记忆题"而不是推理题：推理题小模型也能蒙对，记忆题答错基本只能说明知识被砍过或换了模型。这三个检查同时进入**掺水风险**，见 5.1。
更强的换模型识别见第 9 节。

### 4.8 思考参数 reasoning

模型配置 `"reasoning": true` 后启用。按协议自动带上思考参数（OpenAI `reasoning_effort` / Responses `reasoning.effort` / Anthropic `thinking.budget_tokens` / Gemini `thinkingConfig`），提一个需要推理的球拍问题。

| 检查 | 判定 |
|---|---|
| reasoning.signal | 有思考内容（thinking / reasoning_content / thought）或 usage 里有 `reasoning_tokens` 为 pass；两者都没有且答案错误为 fail；答案对但无任何思考痕迹为 warn（部分官方 API 不暴露思考内容，只作弱信号） |

### 4.9 图片输入 vision

模型配置 `"vision": true` 后启用。发送左红右蓝的 PNG（标准库生成，无需图片文件），要求模型说出两种颜色。

| 检查 | 判定 |
|---|---|
| vision.image | 答出红/蓝为 pass；明确表示看不到图为 fail（图片部件被网关丢弃）；只答出一种或答非所问为 warn |

### 4.10 长上下文 longctx

模型配置 `"context_tokens": N` 后启用。在约 N token 的填充文本前 8% 处埋入口令，文末提问。

| 检查 | 判定 |
|---|---|
| longctx.needle | 答不出口令，或上报 input_tokens 不足请求量 60% 为 fail（静默截断）；60%–85% 为 warn；渠道明确 4xx 拒绝为 warn（透明） |

这三项都属于 `params` 类别：输入被悄悄丢掉和参数被丢掉一样危险，会触发"最高 C"的硬门槛。不想测的模型不要打开对应开关。

### 4.11 上游归属与混合资源 provider

`basic` 探针顺带做一次归属识别，使用这次对话的响应头、响应体、请求域名和模型配置，输出 `provider.platform`（类别 `provider`，权重 0，只展示不评分）：

| 维度 | 判定依据 |
|---|---|
| 平台 | 官方域名（`api.openai.com`、`*.openai.azure.com`、`api.anthropic.com`、`generativelanguage.googleapis.com`、`*aiplatform.googleapis.com`、`bedrock-runtime.*`）；响应头 `x-amzn-*` / `x-ms-*` / `x-goog-*` / `anthropic-*` / `openai-*`；非官方域名+`nginx`/`Cloudflare`/`one-api`/`new-api` 等判为第三方中转 |
| 模型厂商 | 模型名前缀（`gpt`/`claude`/`gemini`/`deepseek`/`qwen`/`glm`/`llama`/`mistral`…）、`/models` 的 `owned_by`/`providerName`、Bedrock 复合 ID、Vertex publishers 路径 |
| 官方/中转 | 官方域名且平台匹配为官方；否则 `relay=True` |
| 疑似逆向 | 只使用强特征（`cf_clearance`、`oai-did`、`chatgpt.com`、`claude.ai`、`__secure-next-auth` 等），仍标“疑似” |
| CCMax | 域名/响应头/错误体出现 `ccmax` 特征才标；聚合平台内部渠道名不会出现在 API 响应中，不能保证识别 |
| 混合资源 | `/models` 列表横跨 ≥2 家厂商；或同一次测试的不同模型命中 ≥2 个平台（官方+中转也算） |

输出包含 `confidence` 和 `evidence`，UI 直接展示证据。识别是指纹启发式，不是密码学证明；报告和页面都按“证据 + 置信度”表述。

模型清单由 `models.detect` 完成：按协议尝试 `/v1/models`、`/v1beta/models`、Azure `deployments`、Bedrock `foundation-models`，选第一个拿到模型列表的地址，并据此反推适配器需要的 `base_url` / `path` / `api_version`。直连 Key 只保留在内存连接缓存（2 小时），不写 `run.json` 或日志。

## 5. 评分

1. 每个检查：pass=1，warn=0.5，fail=0，error=0，skip 不计；带连续得分的检查（成功率、延迟）用实际分数。
2. 类别分 = 类别内平均 × 100。
3. 总分 = 类别分按权重加权（默认 可用性 25、参数保真 20、工具 15、协议 15、性能 15、计费 5、真实性 5，可配置）。
4. 等级：A ≥ 90，B ≥ 75，C ≥ 60，D < 60。
5. 硬门槛：有任何参数静默丢弃（含图片、思考、长上下文被丢），或成功率 fail，最高 C。
6. 压测中若多数请求为假流式，`load.tps` 记 0 分（吞吐不可测量），TTFT 得分减半并注明。

### 5.1 掺水风险（0–100，独立于总分）

总分回答"渠道好不好用"，风险分回答"渠道是不是真货"。它不进等级，但和等级并列展示，因为一个渠道可能又慢又好用（低分）却是真的，也可能 100 分却是换过模型的冒牌货。

- 只取"最能说明掺水/换模型"的检查：`fingerprint.knowledge`（30）、`fingerprint.consistency`（25）、`fingerprint.identity`（15）、`errors.unknown_model`（15）、`basic.model_echo`（8）、`params.max_tokens` / `stream.real` / `billing.input_delta`（各 5）。
- fail 计全权重，warn 计半权重，封顶 100。
- 等级：<25 低（未发现掺水迹象），<55 中（存在可疑迹象，建议复测），否则高（高度可疑：疑似换模型或掺水）。触发硬门槛时在标签里注明。
- 每次产出 `evidence`（最多 6 条），UI 与 HTML 报告都直接展示。

## 6. 基线对比

模型配置里写 `"baseline": "官方渠道名 / 模型名"`，报告会单独列出"官方通过、渠道未通过"的检查项。这是判断"渠道问题还是模型本身问题"的主要依据：同一检查在官方也不通过，说明是模型行为，不怪渠道。

## 7. 数据与产物

```
reports/<时间>/
  requests.jsonl   每次请求一行：渠道、协议、用例、脱敏请求头、请求体（截断）、状态码、request id、
                   首字节/TTFT/总耗时、分块数、流式跨度、结束原因、token 用量、缓存、文本前 1000 字、工具调用、响应头
  results.json     每个目标的全部检查结果、指标、类别分、总分、等级
  report.html      总览表、关键指标表（成功率/TTFT/速度/假流式/计量比/缓存/思考 token）、
                   得分与延迟图、关键问题、基线对比、检查矩阵、逐目标详情（含原始指标）
  run.json         Web 运行元数据：配置、选择、状态、时间、结果摘要
  run.log          Web 运行的实时日志
```

### 7.1 Web 控制台

`python3 -m qudao serve -c config/channels.json` 启动本地单页控制台，默认 `127.0.0.1:8765`。

- 页面做四件事：本地配置 / URL+Key 直连、拉模型并批量勾选、看实时日志、看历史结果与完整报告。
- `POST /api/connection/models` 接收 URL/Key/协议，返回识别出的协议、模型列表、探测过程和归属分析；`POST /api/runs` 用 `connection_id` 启动直连测试，避免把 Key 再写进运行记录。
- 服务端用标准库 `ThreadingHTTPServer`，后台线程调用现有 `runner.run`，不开子进程。
- 同一时间只允许一个运行；运行状态写入 `reports/<id>/run.json`，历史在服务重启后仍可读。
- 页面加载历史时同时兼容 CLI 产生的 `results.json`，所以 CLI 和 Web 的运行可以混在一起看。
- 安全：默认只监听本机；`POST /api/runs` 与 `POST /api/connection/models` 必须带页面内嵌的随机 `X-Qudao-Token`，跨站页面拿不到，避免被恶意网页触发付费请求或向任意地址发请求；配置接口不返回密钥值；直连 Key 不落盘。没有登录鉴权，远程访问必须自行加反向代理和访问控制。
- 目录访问只允许 `config/` 下的文件名和 `reports/<run-id>/` 下的白名单文件，阻止路径穿越。
- **运行进度**：`runner.run` 用 `on_progress(done, total)` 回传"目标 × 探针"步数，页面显示进度条。
- **运行中取消**：`POST /api/runs/cancel` 置位该运行的取消事件。只阻止后续目标/探针启动，已发出的 HTTP 请求仍会跑到结束（不中断连接），这比强行断开更尊重上游和计费。结束后状态为 `cancelled`，已完成的目标照常保留。
- **深链接**：地址栏 `#<运行ID>` 可直接打开某次运行，方便把结果发给同事复看。

## 8. 配置

见 `config/channels.example.json`。要点：

- 密钥只写环境变量名（`api_key_env`、`access_key_env` 等），请求头写入 JSONL 前自动打码。
- `models` 可以是字符串，也可以是对象：`vendor`、`baseline`、`max_tokens`、`timeout`、`thresholds`、`skip_probes`、`extra_body`（原样并入请求体，例如思考参数，优先级高于探针默认值）、`vision`（启用图片检查）、`reasoning`（启用思考检查）、`reasoning_budget` / `reasoning_effort`、`context_tokens`（启用长上下文检查，按模型真实窗口填写）。
- 渠道级：`headers`（额外请求头）、`proxy`、`path`、`max_tokens_field`（新 OpenAI 模型用 `max_completion_tokens`）、`api_version`、`region`、`auth`、`enabled`、`skip_probes`。
- `probes.<id>` 下调整探针参数：压测请求数和并发、缓存前缀长度、假流式阈值、思考预算、长上下文开关等。
- 运行前用 `python3 -m qudao validate -c config/channels.json` 体检；`run --fail-under 75` 可让 CI 在低分时失败。

## 9. 路线图

| 阶段 | 内容 |
|---|---|
| P1（已完成） | 5 种协议适配器、9 个探针、评分、HTML/JSONL 报告、本地模拟上游与单元测试 |
| P2（本次已完成） | Responses API 适配器；思考参数是否生效；多模态图片输入；长上下文截断检测；配置校验；压测假流式识别；报告关键指标 |
| P2（剩余） | Vertex 适配器（Gemini / Claude）；指纹题库扩充（代码、知识截止、logprobs 分布对比，需按模型族手工核对答案） |
| P3 | 定时巡检（cron 每小时跑轻量探针，每日跑全量）、结果入库（SQLite → PostgreSQL）、趋势图、低于阈值自动告警 |
| P3 | Web 控制台进阶：配置在线编辑、渠道管理、历史对比；与 new-api 渠道表联动，自动禁用不合格渠道 |
| P3 | 归属识别进阶：更多中转实现特征库、模型指纹相似度、TLS/证书信息、可配置的厂商签名；CCMax 等内部渠道名只能做特征匹配，不能承诺识别 |

## 10. 风险与成本

- **花费。** 全量一次约 50 次请求/目标，其中缓存探针单次约 6000 input token×3；开启长上下文后单次输入可达 32K/128K token，是最贵的一项。压测按配置增长。建议日常只跑 `basic,params,stream,tools,vision`，全量按天跑；长上下文单独按周跑。
- **误判。** 思考模型可能把 max_tokens 用在思考上、拒绝 temperature / stop；这些会表现为 4xx（warn）而不是 fail。缓存命中受上游路由影响，需多次重复。自报身份只作弱信号。归属识别是启发式：中转可以隐藏或伪造响应头，官方平台也可能套 CDN；结论要结合证据和置信度看，不能当作司法级证据。
- **合规。** 只测有授权的渠道；不要把明文密钥写进配置或提交到仓库。

## 附录 A. 上游来源指纹（`qudao/fingerprints.py` + 探针 `upstream`）

目的：渠道说自己是"官转 / Bedrock / Vertex"，实际可能是订阅号、Kiro 或 Antigravity 逆向。中转换掉了域名，但常把上游的 id、字段、错误原文和注入的系统提示原样带出来。

探针做 6 次短请求：极短提示（量输入开销）、流式、工具调用、系统提示泄露、非法 temperature=7、max_tokens=8。观测拆成 10 类（msg_id / tool_id / header / body / stream / error / leak / model / behavior），逐条匹配签名，按模型家族比较得分。

| 家族 | 平台 | 最强特征（权重 5 = 单条可定论） |
|---|---|---|
| GPT | OpenAI 官方 | `openai-*` 响应头；流式 `obfuscation` 字段；`service_tier` |
| GPT | Azure | `prompt_filter_results` / `content_filter_results`；`x-ms-*`、`apim-request-id` |
| Claude | Anthropic 官方（API Key） | `msg_01*` / `toolu_01*` + `anthropic-ratelimit-requests-*`；无注入开销 |
| Claude | 订阅号 CCMax | `anthropic-ratelimit-unified-*`；泄露出 Claude Code 系统提示；固定输入开销 |
| Claude | Kiro 逆向 | 自报 Kiro / Amazon Q；`Improperly formed request`；`tooluse_*`；非法参数和 max_tokens 被无视 |
| Claude | Bedrock | `msg_bdrk_*` / `toolu_bdrk_*`；`amazon-bedrock-invocationMetrics`；`x-amzn-bedrock-*` |
| Claude / Gemini | Vertex | `msg_vrtx_*` / `toolu_vrtx_*`；`trafficType`、`createTime`、`severityScore` |
| Claude / Gemini | Antigravity | 泄露出 "You are Antigravity..."；`{response:{...}}` 包装；`cloudcode-pa` 错误；上千 token 注入开销 |
| Gemini | Gemini CLI | `cloudcode-pa` / `v1internal`；Gemini CLI 系统提示 |
| Gemini | AI Studio | 有 `responseId` 无 `createTime/trafficType`；`API key not valid` |

判定：最高分 ≥5 且领先 ≥3 为"确定"，≥3 且领先 ≥2 为"很可能"，≥2 且领先 ≥1 为"倾向"，否则"无法判定"。

局限：中转若完全重写响应（id 换成 uuid、只回 OpenAI 格式、清空错误原文、重算 usage），能用的只剩"泄露 + 输入开销 + 参数行为"三类，置信度会下降，报告会标注"中转重写了响应"。对同一中转，优先用它的原生协议入口（`/v1/messages`、`/v1beta/models/...`）测，带出的痕迹最多。

配置 `"expect_upstream": "aws-bedrock"`（可写多个，逗号分隔）后，识别结果与声明不符且置信度 ≥75% 时记 fail，计入"模型真实性"。新特征直接在 `SIGNATURES` 里加一行。
