# qudao 上游渠道测试平台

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
