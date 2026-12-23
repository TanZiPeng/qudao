# 11 类模型渠道调研与审核标准

仅评估官方接口与授权兼容网关；不逆向、不提取凭据、不绕过计费。采样不能证明真实上游。

## 采购验收口径

管理员在「测试标准 → 调整标准」按渠道类型设置。每个模型独立执行，硬门槛全部通过才可送审；复核项不自动认定作弊。历史报告沿用提交时的标准快照。已有旧标准保留原有字段，新增指标采用采购默认值；正式送测前用己方已知来源的同型号、同区域资源校准。

| 指标 | 默认要求 | 统计方式 |
|---|---|---|
| 基础成功率 / 流式成功率 | 各 100% | 两组独立计算；非 200、解析失败、随机内容不符都计失败 |
| 基础请求 P95 | 按渠道 9–18 秒 | 含异常请求；不包括工具和流式调用 |
| TTFT P10 / 平均 / P95 | ≤ 2 / 4 / 8 秒 | 从请求发起（含 DNS、TCP、TLS）到首块非空可见正文，排除角色、心跳和思考；仅计成功挑战 |
| 速度 P10 | ≥ 8 tok/s | (上游输出计量 − 已报告推理量 − 1) / 首末正文到达间隔；是单流近似值，不是并发容量 |
| 持续增量 | 达到成功率要求 | 至少两块正文，跨度 ≥ 20 ms；单块、集中到达可能来自缓冲，不直接证明伪造 |

分位数使用排序后第 `ceil(p × n)` 项。P10 代表低分位，不是九成请求的上限；小样本下 P10 可能只是最小值，建议 10–20 次并跨时段复测。速度缺少可信用量或跨度时不计速；启用速度门槛时可计速样本比例也须达到最低成功率。TTFT 和速度门槛单独填 0 可只观察。输出计量依赖上游，整块合并、隐藏推理、伪造 usage 均可影响结果。速度异常须核对独立计费凭据。

## 探针覆盖

- 普通文本：动态随机回显、原生响应结构、版本一致性、结束原因、响应 ID 重复、渠道头、输入输出计量。可选要求工具调用返回指定随机参数、16 token 输出上限及截断标记。代理丢字段、推理预算不足或不支持参数会导致失败或复核，并不单独证明换模。
- GPT-4.1、常见 GPT-4o（排除早期 2024-05 快照）在 Chat / Responses、Gemini 2.5 在 Gemini / Vertex：随机枚举值仅写入 JSON Schema，验证是否真的满足约束。Claude 3 / 4 在 Messages / Converse：随机停止序列与截断原因。推理系列只记录推理用量覆盖，不要求短回显产生推理。未知别名走通用规则，不推断具体版本。Azure 部署和 Bedrock 推理配置须人工核验映射。
- 向量核对数值、维度稳定性、默认维度和随机输入区分度；图片仅核对 HTTPS 链接格式或文件头；重排核对首位及分数。三者不使用文本流式门槛。
- 真假流式：流式挑战须满足成功率与持续增量；至少两块可见正文且首末到达跨度 ≥ 20 ms 计为持续增量，单块或集中到达疑似假流式/网关缓冲。速度门槛同时要求可计量样本比例达到最低成功率，否则说明“无法确认速度”而非仅比较阈值。
- 多轮对话：3 轮随机口令记忆，3 轮后仍记得第一轮口令通过；第 2 轮记得、第 3 轮遗忘记复核；两轮后均遗忘计失败。
- Claude 签名标签：在 Anthropic Messages 或 Bedrock Converse 上启用扩展思考，响应中的 thinking 内容块须带非空 `signature` 标签；缺少或格式异常计失败。Claude 5 代在 Anthropic 协议下直接使用 `thinking.type=adaptive`；协议或模型明确以 4xx 拒绝 thinking 参数时记复核；OpenAI 兼容协议不暴露该字段时记复核。
- 参数校验：对 Claude 5 代及以后本不支持 `temperature` 的模型故意传入该参数，按预期返回 4xx 拒绝通过；接受并成功返回只记复核（中转层可能忽略该参数，不能单独证明换模型）；支持 `temperature` 的模型正常返回通过，被 4xx 拒绝记复核。
- 工具参数：`tool_choice=required` 被模型以 4xx 明确拒绝时自动用 `auto` 重试，成功则通过并标注复核提示。
- 提示缓存命中率：发送 N 次相同长前缀（约 2500 token 随机前缀）请求（N 可在标准中配置，范围 2–20，默认 5）：首次请求预热写入，后续 N−1 次统计缓存读取并按协议计算 `cached_tokens / 总输入 tokens`（Anthropic/Bedrock 计入 cache write，OpenAI/Gemini 按包含缓存的输入计量），取各次汇总的平均命中率。命中率 ≥ 标准门槛（默认 50%）通过；命中 0 计失败；响应未返回缓存用量字段记复核，不直接判失败。
- 知识截止：先问 2024 年明确事实，答对通过；答错但能答对 2023 年事实记复核；两者均错计失败。
- 身份询问：询问创建公司与模型名，自报厂商与渠道/模型声明一致通过；自报其他厂商计失败；拒答或未提及已知厂商记复核。
- Bedrock 请求标识：Bedrock 协议每个基础响应均须包含 `x-amzn-requestid` 响应头；缺失计失败，提示可能非原生端点或代理改写了响应头。
- 核对参考：[OpenAI Chat](https://github.com/openai/openai-python/blob/main/src/openai/types/chat/chat_completion_chunk.py)、[Responses](https://github.com/openai/openai-python/blob/main/src/openai/types/responses/response.py)、[Anthropic Messages](https://github.com/anthropics/anthropic-sdk-python/blob/main/src/anthropic/types/message.py)、[ConverseStream](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ConverseStream.html)、[Google Gen AI SDK](https://github.com/googleapis/python-genai/blob/main/google/genai/types.py)、[Azure OpenAI](https://learn.microsoft.com/en-us/azure/ai-foundry/openai/how-to/chatgpt)。SDK 字段不代表所有版本、网关或区域都必然支持。

## 九类特点与公开来源

- **Azure OpenAI**：官方资源与部署入口；核对资源归属、账单与合同；来源 Microsoft Learn Azure OpenAI 文档。局限：区域、预览与内容过滤差异。
- **OpenAI**：官方 Chat/Responses 接口；核对组织、合同与密钥归属；来源 platform.openai.com/docs。局限：文档访问受限、限速调整。
- **GPT 订阅**：Codex 订阅经授权网关承接，无公开第三方直连合同；核对授权书、订阅归属与网关日志；来源 developers.openai.com/codex。局限：勿索要密码、Cookie 或 OAuth 令牌。
- **AWS Bedrock**：区域端点、Converse 与流式规范公开；核对 AWS 账户、项目与账单；来源 docs.aws.amazon.com/bedrock。局限：跨区与模型可用性差异。
- **CCMax**：Claude 订阅聚合或转售，无官方公开 API 规范；核对合同、供应来源与计费，公开依据仅 Anthropic 商业条款。局限：内部渠道名不可远程验证，响应可被重写。
- **Kiro**：文档覆盖 IDE/CLI 客户端与账号，非第三方模型 API；核对 AWS/Kiro 企业授权与许可；来源 kiro.dev/docs。局限：禁止逆向或提取客户端凭据。
- **Google Vertex AI**：区域、项目路径与服务账号鉴权公开；核对 GCP 项目、授权与账单；来源 cloud.google.com/vertex-ai/generative-ai/docs。局限：区域、模型与配额差异。
- **Google Antigravity**：文档覆盖客户端与模型选择，无公开转售 API；核对项目或企业授权与服务条款；来源 antigravity.google/docs。局限：不得提取客户端凭据。
- **Gemini Studio**：Google AI Studio / Gemini API 公开；核对 Google 项目、密钥归属与账单；来源 ai.google.dev/gemini-api/docs。局限：免费层、限流与地区差异。

## 各渠道类型的专属探针与复核项

基础随机回显、协议结构、耗时、流式/真假流式、工具参数、输出上限、多轮对话、知识截止、身份询问、temperature 校验和提示缓存命中率按支持情况通用执行；以下为各渠道类型额外启用或差异化的探针与复核项：

| 渠道类型 | 专属/差异化探针 | 默认签名探针 |
|---|---|---|
| Azure OpenAI | 部署映射复核、平台响应头；模型专用探针按模型执行 | 否 |
| Anthropic 原生 API | Anthropic 平台响应头与组织额度复核、停止序列透传、Claude 签名标签；支持 NewAPI 中转 `/v1/models` | 是 |
| OpenAI 官方 API | OpenAI 项目用量与平台响应头复核；GPT-4.1/4o 随机 Schema | 否 |
| GPT 订阅渠道 | 订阅来源与额度复核；兼容网关行为检查 | 否 |
| AWS Bedrock | `x-amzn-requestid` 请求标识强制校验、推理配置复核、停止序列透传、Claude 签名标签 | 是 |
| CCMax 订阅渠道 | 来源与窗口限额复核、停止序列透传、Claude 签名标签、NewAPI 中转特征识别 | 是 |
| Kiro 渠道 | Kiro 授权与凭据复核、停止序列透传、Claude 签名标签 | 是 |
| Gemini 原生 API | Gemini 原生中转与平台响应头复核、Gemini 2.5 随机 Schema；支持 NewAPI 中转 `/v1beta/models` 并回退 `/v1/models` | 否 |
| Google Vertex AI | 项目/区域与平台响应头复核、Gemini 2.5 随机 Schema | 否 |
| Antigravity 反重力 | 反重力来源与配额复核、Gemini 2.5 随机 Schema | 否 |
| Google AI Studio | Google 配额与平台响应头复核、Gemini 2.5 随机 Schema | 否 |

管理员可在「测试标准」按渠道类型单独开关上述探针并调整门槛；非对话协议（Embeddings、图片生成、重排）运行时自动关闭文本类探针，仅执行对应任务校验。

## 审核凭据

供应商主体与合同；云项目、资源或账户归属；脱敏但可核验的官方账单或订阅凭证；网关访问控制、审计日志、密钥托管与故障通知。禁交账号密码、Cookie、OAuth 令牌。

## 共同局限

文档与预览能力会变更；中转可重写响应头、错误和正文，测试不能证明上游归属、模型未替换或长期质量；共享订阅与路由池会波动；逆向及未授权转售不合规。
