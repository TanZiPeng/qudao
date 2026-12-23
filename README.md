# qudao 上游渠道测试平台

## 多客户渠道测试门户

与下方的本地控制台独立运行。管理员在「用户管理」创建客户登录账号，按渠道类型设置验收门槛。客户在「渠道测试」添加多个渠道账号，同类渠道可以使用不同名称、接口、密钥和模型列表。渠道配置按账号永久保存，登录和重启后仍可见，直到手动删除或账号停用；编辑渠道时密钥留空即可沿用已保存密钥（修改地址、类型或协议也无需重填），手动删除后不再保留密钥。点击「添加并继续」连续录入，按行测试或重测，也可以一次提交所有未测渠道；历史记录中的「重测」可预填原渠道信息并重新输入密钥后保存并测试。一个渠道的模型依次执行，全部达标才自动进入「待审核」。管理员可通过或驳回并填写意见。页面每 2 秒同步并显示逐模型、逐请求进度；通知在站内，不发送邮件。点击「详情」进入独立质检详情页，可按模型切换查看每个检测项（通过为绿色、未通过为红色），并展开查看脱敏后的原始请求头、请求体和响应内容；历史记录支持删除（运行中的任务需等待完成）。报告可下载包含原始请求与响应的独立 HTML、打印 PDF，或创建 7 天有效的公开链接：公开链接与登录后的质检详情页一致，可按模型查看检测项、模型回复和脱敏后的原始请求/响应（密钥、Cookie 等自动隐藏；提交人与内部审核备注不对外展示），不可执行删除、分享或审核操作。重建、撤销或停用客户会使旧链接失效。渠道和审核材料见 `CHANNELS.md`。

- 添加或编辑时填写基础地址和密钥，点击「获取模型」按所选协议查询上游模型列表，不会运行测试。模型以 NewAPI 风格标签展示，可手动输入、逗号/换行批量粘贴或逐项移除；不限制模型数量。支持一键清空、全部复制和「填入相关模型」（自动填入上游发现的相关模型）；上游列出的模型不保证都可调用，未开放该接口的渠道仍可手动填写。
- 支持编辑模型映射：为某个声明模型指定实际发往上游的模型或部署 ID（留空表示同名）。检测请求与原始请求记录使用映射后的上游模型，报告仍按声明模型名称展示并标注映射关系。
- 渠道类型决定验收门槛，接入协议独立决定请求路径、鉴权与响应检查。所有渠道都可选 OpenAI Chat、Responses、Anthropic、Gemini、Embeddings、Image Generation、Jina Rerank、Azure、Bedrock、Vertex。渠道类型包含 Azure OpenAI、OpenAI 官方 API、GPT 订阅、Anthropic 原生 API、AWS Bedrock、CCMax 订阅、Kiro、Gemini 原生 API、Vertex AI、Antigravity 反重力、Google AI Studio。地址自动判断连接方式：使用与类型对应的官方域名时按直连，其他地址按兼容网关，无需手动勾选；渠道仅表示申报来源，实际支持情况以测试为准。填 HTTPS 基础地址即可，已含 `/v1` 或完整接口地址会自动规范化；官方 Vertex 填至 `publishers/google`，中转根地址会自动补 `/v1`，Jina Rerank 自动规范为 `/v1/rerank`。模型列表按协议查询，并支持带或不带 `/v1` 的基础地址：Anthropic 为 `/v1/models`（`x-api-key`），Gemini 为 `/v1beta/models`（Google 官方使用 `x-goog-api-key`，网关同时携带 Bearer 与 `x-goog-api-key`），Vertex 官方地址追加 `/models`、中转根地址自动补 `/v1`，Azure 官方地址使用 `api-key` 请求头、中转使用 Bearer，其余协议为 `/v1/models`；主路径返回 404 或非 JSON 时会自动尝试通用 `/v1/models`，仍不可用则提示手动填写。非原生组合按兼容网关标注，不代表官方支持。向量、图片和重排仅验证向量数值、图片链接格式或文件头、重排首位和得分，不测流式与工具。图片测试按采样次数真实调用，可能产生多次费用。
- `qudao/workbench.py`：每个账号最多配置 12 个渠道，每渠道模型数量不限。渠道配置按账号永久保存，同一账号重新登录或其他会话可见，刷新、退出登录和服务重启后仍保留（数据库 `workbench` 表位于受保护的 `/var/lib/qudao-portal/`）；仅手动删除或账号停用时清除。历史记录保留渠道别名、完整地址、主机名、类型、协议、模型、映射、标准和结果，不保存密钥；详情页另行保存脱敏后的原始请求/响应（认证密钥、Cookie 等自动替换为 `[已隐藏]`）；登录后仅记录归属用户和管理员可查看，也可通过 7 天有效的公开分享链接只读查看。
- `qudao/portal.py`：Flask、SQLite WAL、角色和资源隔离。单 Gunicorn 进程、4 条检测线程、16 个在途任务；每用户同时最多 12 个在途任务，不限制单个渠道的模型数量（受 512 KB 请求体大小约束）。重启后中断任务需重提。不要多进程启动。
- `qudao/catalog.py`：11 类渠道验收标准是采购建议，非官方 SLA，并为各渠道类型配置独立的专属探针清单（如 Bedrock 强制 `x-amzn-requestid`、Claude 渠道默认签名标签、Azure 部署映射复核、Vertex 项目/区域复核等）。标准改动不追溯历史。`qudao/inspection.py` 执行 3–10 次基础采样、可选的 3–20 次流式采样，以及工具、输出上限、真假流式、多轮对话、Claude 签名标签、temperature 参数校验、知识截止、身份询问、提示缓存命中率、模型专用挑战和 Bedrock `x-amzn-requestid` 响应头校验。提示缓存探针发送可配置次数（2–20 次，默认 5 次）约 2500 token 的相同前缀：首次预热写入，后续采样汇总平均命中率并设门槛（默认 ≥ 50%），可在标准中关闭或调整采样次数与门槛。按默认配置，每个对话模型最多发出约 22–28 次请求（随渠道类型、模型和开关而定）；关闭不需要的检查项可降低成本。检测项清单按渠道类型与模型固定展示：基础请求未达标或被策略关闭的探针会显示为“未执行”，不会从结果中消失。
- `qudao/performance.py` 在线计时并按模型计算分位；`qudao/evidence.py` 区分硬性失败和人工复核。完整口径、适用模型和规则局限见 `CHANNELS.md`。门户不运行本地控制台的全部重型探针。
- `qudao/transport.py`：仅支持公网 IPv4 HTTPS 443，校验证书、固定解析地址、不跟随重定向。客户密钥会发送到填写的接口；只使用短期、最小权限、限额的专用密钥。公开分享页包含检测项与脱敏后的原始请求/响应（认证信息与 Cookie 等会隐藏），不包含提交人和内部审核备注；模型名与请求地址会显示，不要写入隐私。
- 部署：将 `qudao/` 复制至 `/opt/qudao-portal/`，在该目录创建 `venv` 并安装 `requirements-portal.txt`，安装 `deploy/` 内的 systemd 单元，执行 `sudo systemctl daemon-reload && sudo systemctl enable --now qudao-portal qudao-check.timer`。服务默认在 `0.0.0.0:9443` 提供 HTTP，访问地址为 `http://<服务器IP>:9443`。若需要 HTTPS，可在前面加带正式证书的反向代理，并同步调整 `qudao-check.service` 的健康检查地址。
- 首次用 `admin` 和 `sudo cat /var/lib/qudao-portal/admin-password` 登录，改密后初始文件自动删除。数据库位于 `/var/lib/qudao-portal/portal.db`，定期用 SQLite 在线备份。健康检查 `journalctl -u qudao-check`。运行全量测试：`/opt/qudao-portal/venv/bin/python -m unittest discover tests`。

## 原有本地工具

面向「找模型供应商、验收其渠道质量」的场景：判断对方到底走的什么渠道、模型是不是真货、有没有**掺水/换模型**。覆盖 OpenAI / OpenAI Responses / Azure / Anthropic / Gemini / Bedrock 及各类中转渠道：参数是否被丢、响应时间、成功率、流式真假、工具调用、图片输入、思考参数、长上下文、缓存与计费。只依赖 Python 3.10+ 标准库。

提供两种用法：**本地 Web 控制台**（选配置、勾渠道、一键跑、看历史）和 **CLI**（适合脚本 / CI）。

设计方案见 [DESIGN.md](DESIGN.md)。

## Web 控制台

```bash
# 体验：先起本地模拟上游（终端 A），再起控制台（终端 B）
python3 tools/mock_upstream.py --port 18080
python3 -m qudao serve -c config/demo.json --open-browser

# 测真实渠道
cp config/channels.example.json config/channels.json   # 按需修改
export RELAY_A_KEY=sk-...
python3 -m qudao serve -c config/channels.json --open-browser
```

默认地址 `http://127.0.0.1:8765/`。页面上可以：

- **直连上游**：直接填 URL + API Key，自动识别 OpenAI Chat / Responses / Anthropic / Gemini / Azure / Bedrock，并拉取 `/models` 列表
- 从模型列表里勾选一个或多个模型批量测试；也可以手动补充模型名
- 选择 `config/` 下的配置文件，查看渠道、密钥环境变量是否缺失
- 勾选渠道、模型、探针，覆盖压测请求数 / 并发 / 目标并行数
- 一键开始，**进度条 + 实时日志**，运行中可**取消**（不再启动新探针，已发出的请求会跑完）
- 完成后看等级、总分、分类得分，以及每个目标的**掺水风险**（低/中/高 + 证据）
- 查看**上游归属**：平台（OpenAI / Azure / Gemini / Vertex / Bedrock / 第三方中转 / 疑似逆向）、模型厂商、官方/中转、置信度和证据
- **混合资源检测**：模型列表或测试结果横跨多个厂商/平台时明确标出
- 打开完整 HTML 报告和逐请求明细
- 从左侧历史中回看之前 CLI 或 Web 产生的运行；地址栏 `#<运行ID>` 可直接分享到某次运行
- **报告在页面内直接预览**（“运行结果 → 完整报告”标签），不用跳出去，也可单独在新标签打开

安全与限制：只监听本机；POST 需要页面内嵌的随机令牌（防跨站触发测试）；同一时间只允许一个运行；直连输入的 Key 只保存在本机内存，不写入 `run.json` / 日志，2 小时后失效；没有登录鉴权，**不要**直接暴露到公网。确实需要远程访问时用 `--host 0.0.0.0 --allow-remote`，并自行加反向代理和访问控制。运行中可以点“取消”：只停止启动后续探针/目标，已经发出的 HTTP 请求仍然会跑到结束（不中断连接）。

### 验收一个供应商：推荐流程

1. **直连拿模型列表**：填 URL + Key，看 `混合资源` 是否被标出、平台/厂商/置信度。模型列表横跨多家厂商，通常说明这是个聚合池。
2. **挑最贵的那几个模型跑**：勾 `基础连通 / 错误处理 / 参数保真 / 计费核对 / 流式 / 工具调用 / 掺水指纹`（页面上点“常用”即可）。贵模型最容易被拿来换。
3. **看两个数**：等级（好用程度）和**掺水风险**（真货程度）。两者独立——低等级高风险的渠道直接淘汰；高等级高风险说明它"伪装得很好"，要复测。
4. **有官方 Key 就设 baseline**：模型配置写 `"baseline": "官方渠道 / 同名模型"`，报告会单独列出"官方通过、渠道未通过"的项，把渠道问题和模型本身的毛病分开。
5. **可疑就复测**：模型池常有"好时坏"，`fingerprint.consistency` 一次没抓到就跑 3 次。同一个供应商建议换时段再测一轮。

成本参考：上面这套常用组合约 20 次短请求/目标；`长上下文` 打开后单次可达 32K–128K token，是全套里最贵的一项，按周单独跑。

### 上游归属识别说明

识别结果是“证据 + 置信度”，不是密码学证明：

- 官方平台看域名、响应头（`x-amzn-*` / `x-ms-*` / `x-goog-*` / `anthropic-*` / `openai-*`）和响应结构
- 模型厂商看模型名、`/models` 的 `owned_by` / `providerName`、Bedrock 复合 ID、Vertex publishers 路径
- 第三方中转/聚合看非官方域名、`Cloudflare` / `Nginx` / `one-api` / `new-api` 等特征
- “疑似逆向/网页转 API”只使用较强特征（如 `cf_clearance`、`oai-did`、`chatgpt.com`、`claude.ai`），仍标记为“疑似”
- **CCMAX 这类聚合平台内部的“渠道名”不会出现在 API 响应里**。只有域名/响应头/错误体里出现 `ccmax` 特征时才会标为 CCMax，否则只能识别为“第三方中转/聚合”并给出模型厂商；不要把内部渠道名当成可远程验证的事实
- 模型列表横跨多家厂商、或同一次运行里不同模型命中不同平台，会标为“混合资源”

## CLI

```bash
# 1. 自检：本机起模拟上游，跑一遍完整流程（不需要密钥）
python3 tools/selftest.py

# 2. 配置真实渠道
cp config/channels.example.json config/channels.json   # 按需修改
export RELAY_A_KEY=sk-...                               # 密钥放环境变量
python3 -m qudao validate -c config/channels.json       # 只校验配置，不发请求

# 3. 运行
python3 -m qudao run -c config/channels.json
python3 -m qudao run -c config/channels.json --channel relay-a --model gpt-6.2-astra
python3 -m qudao run -c config/channels.json -p basic,params,stream,tools     # 只跑部分探针
python3 -m qudao run -c config/channels.json --requests 100 --concurrency 20 # 加大压测
python3 -m qudao run -c config/channels.json --fail-under 75                  # 低于 75 分退出码 1（CI）

# 其他
python3 -m qudao serve -c config/channels.json --port 8765 --open-browser      # Web 控制台
python3 -m qudao probes              # 列出探针
python3 -m qudao report reports/xxx  # 重新生成 HTML
python3 -m unittest discover tests   # 离线单测
```

产物在 `reports/<时间>/`：`report.html`、`results.json`、`requests.jsonl`；Web 运行还会多一个 `run.json` 和 `run.log`。

## 目录

```
qudao/
  core.py            统一请求/响应/检查结构
  adapters/          openai_chat（含 Azure）, openai_responses, anthropic, gemini, bedrock
  probes/            （19 个）basic, errors, params, billing, reasoning, stream, tools, vision,
                     multiturn（多轮记忆）, cutoff（知识截止）, search（联网搜索）, logprobs（概率分布）,
                     limits（容量降配）, longctx, cache, identity, fingerprint, ratelimit（限流并发）, load
  runner.py          调度与评分
  report.py          HTML 报告（总览 / 关键指标 / 图表 / 基线对比 / 检查矩阵 / 明细）
  models.py          直连 URL + Key：协议自动识别、拉取模型列表
  providers.py       上游归属识别：平台/厂商/官方/中转/逆向/混合资源
  web.py             本地 Web 控制台（HTTP API + 后台运行 + 历史）
  webui/index.html   单页控制台，webui/app.js 交互逻辑（无外部依赖）
  validate.py        配置体检
  cli.py             run / serve / validate / report / probes
config/              channels.example.json, demo.json
tools/               mock_upstream.py（模拟上游）, selftest.py
tests/               适配器、探针、配置校验、Web API 单测
```

## 扩展

- 新平台：在 `qudao/adapters/` 继承 `Adapter`，实现 `build / parse / on_event / broken_body`；协议没有的参数在 `supports` 里标 `False`，探针会自动跳过。注册到 `adapters/__init__.py`。
- 新检查：在 `qudao/probes/` 继承 `Probe` 并加 `@register`，返回 `Check` 列表，加入 `DEFAULT_ORDER`。

多模态：消息内容可以是部件列表，`{"type": "image", "media_type": "image/png", "data": "<base64>"}` 会被各适配器转成自家格式。
