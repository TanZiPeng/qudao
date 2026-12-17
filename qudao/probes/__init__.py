from . import (basic, cache_load, cutoff, fingerprint, limits, logprobs, longctx, multiturn,  # noqa: F401  注册所有探针
               params, ratelimit, reasoning, search, stream_tools, upstream, vision)
from .base import PROBES

# 默认执行顺序：先便宜的连通性，再功能，最后压测；长上下文和限流最贵，放在压测前
DEFAULT_ORDER = ["basic", "errors", "params", "billing", "reasoning", "stream", "tools", "vision",
                 "multiturn", "cutoff", "search", "logprobs", "limits", "longctx", "cache",
                 "identity", "fingerprint", "upstream", "ratelimit", "load"]