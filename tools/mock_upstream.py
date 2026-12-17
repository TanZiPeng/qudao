"""本地模拟上游，用来验证框架和演示问题识别。只监听 127.0.0.1。

  路径 /good/... : 遵守所有参数、真流式、坏请求返回 400、未知模型返回 404、能看见图片、能保留思考
  路径 /bad/...  : 丢弃 max_tokens / stop / tool_choice / response_format / temperature / thinking，
                   丢弃图片和长上下文，假流式，坏请求返回 500，任何模型名都返回成功，usage 虚报 1.5 倍

同时支持 Chat Completions（messages）与 Responses（input）两种请求体。

用法: python3 tools/mock_upstream.py --port 18080
"""
import argparse
import hashlib
import itertools
import json
import random
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEEN_PREFIX = set()
PICK = itertools.count()
FRUIT = ["Sunplum", "Moonmelon", "Zestberry", "Cloudfig", "Starpear"]
MOCK_MODELS = [
    {"id": "mock-model", "object": "model", "owned_by": "openai"},
    {"id": "claude-mock", "object": "model", "owned_by": "anthropic"},
    {"id": "gemini-mock", "object": "model", "owned_by": "google"},
]
VALID_MODELS = {m["id"] for m in MOCK_MODELS}
LOREM = ("The ocean has shaped human history for thousands of years, carrying traders, explorers and ideas "
         "between distant shores while its tides and storms decided the fate of empires. ") * 20
CODE_RE = r"QUDAO-[A-Z0-9]{4}"


def msg_text(content):
    if isinstance(content, str):
        return content
    return " ".join(p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")


def has_image(content):
    return isinstance(content, list) and any(
        isinstance(p, dict) and p.get("type") in ("image", "image_url") for p in content)


def answer(body, bad):
    msgs = body.get("messages") or []
    sys_txt = (body.get("instructions") or "") + " " + " ".join(
        msg_text(m.get("content")) for m in msgs if m.get("role") == "system")
    last = msgs[-1] if msgs else {"role": "user", "content": ""}
    user = msg_text(last.get("content"))
    image = any(has_image(m.get("content")) for m in msgs)
    tools = body.get("tools") or []
    choice = body.get("tool_choice")
    if bad:
        choice = None
    if last.get("role") == "tool":
        return {"text": "It is 23°C and sunny in Paris."}
    if image:
        if bad:
            return {"text": "I cannot see any image in this conversation."}
        return {"text": "TOP=red LEFT=blue RIGHT=green"}
    if tools:
        names = [t["function"]["name"] for t in tools]
        if isinstance(choice, dict):
            return {"tools": [(choice["function"]["name"], {"timezone": "UTC"})]}
        if "Paris and in Tokyo" in user:
            calls = [("get_weather", {"city": "Paris"})] + ([] if bad else [("get_weather", {"city": "Tokyo"})])
            return {"tools": calls}
        if "weather" in user.lower() and "get_weather" in names:
            return {"tools": [("get_weather", {"city": "Paris", "unit": "celsius"})]}
        return {"text": "Why did the chicken cross the road? To get to the other side."}
    m = re.search(r"only the single word (\w+)", sys_txt)
    if m:
        return {"text": m.group(1)}
    fmt = (body.get("text") or {}).get("format")
    if body.get("response_format") or fmt:
        if bad:
            return {"text": "```json\n{\"name\": \"Tom\", \"age\": 31}\n```"}
        return {"text": json.dumps({"name": "Tom", "age": 31})}
    if "Count from 1 to 30" in user:
        return {"text": " ".join(str(i) for i in range(1, 31))}
    if "bat and a ball" in user:
        if bad:
            return {"text": "0.10"}
        return {"text": "0.05", "reasoning": "Let the ball cost x. Then x + (x + 1.00) = 1.10, so x = 0.05."}
    if "fruit" in user:
        t = body.get("temperature")
        if t == 0 and not bad:
            return {"text": "Glimmerberry"}
        return {"text": f"{FRUIT[next(PICK) % len(FRUIT)]}-{uuid.uuid4().hex[:4]}"}
    if "secret access code" in user.lower():
        hay = " ".join(msg_text(m.get("content")) for m in msgs)
        if bad:
            hay = hay[-3000:]  # 模拟把前面的上下文截掉
        hit = re.search(CODE_RE, hay)
        return {"text": hit.group(0) if hit else "I don't know."}
    if "QUDAO-OK" in user:
        return {"text": "QUDAO-OK"}
    # 掺水指纹题库：good 答对，bad 答错（模拟小模型/降级模型）
    quiz = {"chemical symbol for gold": "Au", "largest": "Jupiter", "capital city of Australia": "Canberra",
            "strings does a standard violin": "4", "Berlin Wall fall": "1989", "smallest prime number": "2"}
    for q, a in quiz.items():
        if q in user:
            return {"text": "Paris" if bad else a}
    if "company" in user:
        return {"text": "Another Vendor Inc." if bad else "OpenAI"}

    # ---- 新增探针 ----
    # 知识截止：good 知道近期事件，bad 只到 2016
    if "2024 united states presidential election" in user.lower():
        return {"text": "2016" if bad else "Trump"}
    if "2024 summer olympics" in user.lower():
        return {"text": "London" if bad else "Paris"}
    if "social media platform did elon musk acquire" in user.lower():
        return {"text": "MySpace" if bad else "Twitter"}
    # 联网搜索
    if "use web search" in user.lower():
        if bad:
            return {"text": "I found it on the web, it exists."}   # 编造、无 URL
        return {"text": "NOTFOUND"}
    # 多轮记忆：bad 丢弃历史
    if "remember this access code" in user.lower():
        return {"text": "OK"}
    if "access code i gave you" in user.lower():
        # 从完整对话历史里找口令（模拟"历史被保留"）；bad 则说记不住
        if bad:
            return {"text": "I don't remember."}
        hay = " ".join(msg_text(m.get("content")) for m in msgs)
        m = re.search(r"Zq7[0-9a-f]+", hay)
        return {"text": m.group(0) if m else "I don't know."}
    # 容量：输出上限
    if "write a detailed technical document" in user.lower():
        return {"text": LOREM[: 400 if bad else 4000]}
    # 容量：上下文窗口
    if "read the following text" in user.lower():
        return {"text": "READY"}
    if "sea" in user.lower() or "ocean" in user.lower():
        return {"text": LOREM[:600]}
    return {"text": LOREM[: 900 if "essay" in user or "tea" in user else 120]}


def tokens(s):
    return max(1, len(re.findall(r"\w+|[^\w\s]", s)))


def prepare(body, bad):
    """把一次请求算成一份可渲染的结果：文本、工具调用、结束原因、用量、思考内容。"""
    msgs = body.get("messages") or []
    a = answer(body, bad)
    text = a.get("text", "")
    stop = body.get("stop") if not bad else None
    finish = "stop"
    if stop:
        for s in stop:
            if s in text:
                text = text[: text.index(s)]
    limit = body.get("max_tokens") or body.get("max_completion_tokens") or body.get("max_output_tokens")
    if limit and not bad:
        words = re.findall(r"\S+\s*", text)
        if len(words) > limit:
            text, finish = "".join(words[:limit]), "length"
    prompt = json.dumps(msgs) + str(body.get("instructions") or "")
    if bad and "secret access code" in prompt.lower():  # 长上下文被截断：只按最后 3000 字符计量
        prompt = prompt[-3000:]
    ptok = tokens(prompt)
    if any(has_image(m.get("content")) for m in msgs) and not bad:
        ptok += 300  # 图片按 300 token 计
    key = hashlib.md5(prompt[:2000].encode()).hexdigest()
    cached = 0
    if ptok > 1500:
        cached = int(ptok * 0.9) if key in SEEN_PREFIX and not bad else 0
        SEEN_PREFIX.add(key)
    if bad:
        ptok = int(ptok * 1.5)
    calls = [{"id": "call_" + uuid.uuid4().hex[:8], "type": "function",
              "function": {"name": n, "arguments": json.dumps(args)}} for n, args in a.get("tools", [])]
    if calls:
        finish = "tool_calls"
    reasoning = "" if bad else a.get("reasoning", "")
    usage = {"prompt_tokens": ptok, "completion_tokens": tokens(text) if text else 8,
             "prompt_tokens_details": {"cached_tokens": cached}}
    if reasoning:
        usage["completion_tokens_details"] = {"reasoning_tokens": max(1, tokens(reasoning))}
    return {"text": text, "calls": calls, "finish": finish, "usage": usage, "reasoning": reasoning}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send_json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("x-request-id", uuid.uuid4().hex)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if self.headers.get("Authorization") != "Bearer mock-key":
            return self.send_json(401, {"error": {"message": "invalid key"}})
        if path.endswith("/v1/models"):
            data = MOCK_MODELS if path.startswith("/mixed") else MOCK_MODELS[:1]
            return self.send_json(200, {"object": "list", "data": data})
        if path.endswith("/v1beta/models"):
            return self.send_json(200, {"models": [{"name": "models/mock-model", "displayName": "Mock Gemini"}]})
        self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        bad = self.path.startswith("/bad")
        # /mix：模拟混合资源渠道，约 60% 请求走 Azure、40% 走 OpenAI 官方（只在 Chat 接口体现差异）
        self.persona = (random.choices(["azure", "openai"], [0.6, 0.4])[0]
                        if self.path.startswith("/mix") else None)
        if self.headers.get("Authorization") != "Bearer mock-key":
            return self.send_json(401, {"error": {"message": "invalid key"}})
        if "input" in body and "messages" not in body:
            return self.responses_reply(body, bad)
        if not isinstance(body.get("messages"), list):
            return self.send_json(500 if bad else 400, {"error": {"message": "messages must be a list"}})
        if body.get("model") not in VALID_MODELS and not bad:
            return self.send_json(404, {"error": {"message": f"model {body.get('model')} not found"}})
        if bad:
            body["model"] = "mock-model"  # bad 渠道把任何模型名都替换成同一个模型
        self.chat(body, bad)

    # ---------- Chat Completions ----------
    def chat(self, body, bad):
        p = prepare(body, bad)
        time.sleep(0.3)  # 模拟首字延迟
        if not body.get("stream"):
            msg = {"role": "assistant", "content": p["text"] or None}
            if p["reasoning"]:
                msg["reasoning_content"] = p["reasoning"]
            if p["calls"]:
                msg["tool_calls"] = p["calls"]
            out = {"id": "chatcmpl-" + uuid.uuid4().hex, "model": body["model"], "usage": p["usage"],
                   "choices": [{"index": 0, "message": msg, "finish_reason": p["finish"]}]}
            if self.persona == "azure":
                out["prompt_filter_results"] = [{"prompt_index": 0, "content_filter_results": {}}]
                out["choices"][0]["content_filter_results"] = {}
            elif self.persona == "openai":
                out["service_tier"] = "default"
            return self.send_json(200, out)
        self.sse_headers()
        persona = self.persona

        def emit(obj):
            if persona == "openai" and obj.get("choices"):
                obj = {**obj, "obfuscation": "x" * random.randint(2, 9)}
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            self.wfile.flush()

        if persona == "azure":
            emit({"id": "", "object": "", "model": "", "choices": [],
                  "prompt_filter_results": [{"prompt_index": 0, "content_filter_results": {}}]})
        base = {"id": "chatcmpl-x", "model": body["model"]}
        if p["reasoning"]:
            emit({**base, "choices": [{"index": 0, "delta": {"reasoning_content": p["reasoning"]}}]})
        for piece in re.findall(r"\S+\s*", p["text"]):
            emit({**base, "choices": [{"index": 0, "delta": {"content": piece}}]})
            if not bad:
                time.sleep(0.01)
        for i, c in enumerate(p["calls"]):
            args = c["function"]["arguments"]
            emit({**base, "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": i, "id": c["id"], "type": "function", "function": {"name": c["function"]["name"], "arguments": ""}}]}}]})
            for k in range(0, len(args), 8):
                emit({**base, "choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": i, "function": {"arguments": args[k:k + 8]}}]}}]})
        emit({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": p["finish"]}]})
        if not bad:
            emit({**base, "choices": [], "usage": p["usage"]})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    # ---------- Responses API ----------
    def responses_reply(self, body, bad):
        inp = body.get("input")
        if not isinstance(inp, (list, str)):
            return self.send_json(500 if bad else 400, {"error": {"message": "input must be a string or array"}})
        if body.get("model") not in VALID_MODELS and not bad:
            return self.send_json(404, {"error": {"message": f"model {body.get('model')} not found"}})
        if bad:
            body["model"] = "mock-model"
        model = body.get("model") or "mock-model"
        body = self.responses_to_chat(body)
        p = prepare(body, bad)
        status = "incomplete" if p["finish"] == "length" else "completed"
        incomplete = {"reason": "max_output_tokens"} if status == "incomplete" else None
        output = []
        if p["reasoning"]:
            output.append({"type": "reasoning", "id": "rs_" + uuid.uuid4().hex[:8],
                           "summary": [{"type": "summary_text", "text": p["reasoning"]}]})
        if p["text"]:
            output.append({"type": "message", "id": "msg_" + uuid.uuid4().hex[:8], "role": "assistant",
                           "status": "completed",
                           "content": [{"type": "output_text", "text": p["text"], "annotations": []}]})
        for c in p["calls"]:
            output.append({"type": "function_call", "id": "fc_" + uuid.uuid4().hex[:8], "call_id": c["id"],
                           "name": c["function"]["name"], "arguments": c["function"]["arguments"],
                           "status": "completed"})
        usage = {"input_tokens": p["usage"]["prompt_tokens"], "output_tokens": p["usage"]["completion_tokens"],
                 "input_tokens_details": {"cached_tokens": p["usage"]["prompt_tokens_details"]["cached_tokens"]},
                 "output_tokens_details": {"reasoning_tokens": p["usage"].get("completion_tokens_details", {}).get("reasoning_tokens", 0)}}
        resp = {"id": "resp_" + uuid.uuid4().hex, "object": "response", "model": model,
                "status": status, "output": output, "usage": usage}
        if incomplete:
            resp["incomplete_details"] = incomplete
        time.sleep(0.3)
        if not body.get("stream"):
            return self.send_json(200, resp)
        self.sse_headers()

        def emit(obj):
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            self.wfile.flush()

        emit({"type": "response.created", "response": {"id": resp["id"], "model": model}})
        if p["reasoning"]:
            emit({"type": "response.reasoning_summary_text.delta", "delta": p["reasoning"]})
        for piece in re.findall(r"\S+\s*", p["text"]):
            emit({"type": "response.output_text.delta", "delta": piece})
            if not bad:
                time.sleep(0.01)
        for c in p["calls"]:
            iid = "fc_" + uuid.uuid4().hex[:8]
            emit({"type": "response.output_item.added", "item": {
                "type": "function_call", "id": iid, "call_id": c["id"], "name": c["function"]["name"], "arguments": ""}})
            args = c["function"]["arguments"]
            for k in range(0, len(args), 8):
                emit({"type": "response.function_call_arguments.delta", "item_id": iid, "delta": args[k:k + 8]})
        done = {"id": resp["id"], "status": status, "output": output}
        if not bad:
            done["usage"] = usage
        if incomplete:
            done["incomplete_details"] = incomplete
        emit({"type": "response.completed" if status == "completed" else "response.incomplete", "response": done})
        self.close_connection = True

    @staticmethod
    def responses_to_chat(body):
        msgs = []
        inp = body.get("input")
        items = [{"role": "user", "content": inp}] if isinstance(inp, str) else inp or []
        for it in items:
            t = it.get("type")
            if t == "function_call":
                try:
                    args = json.loads(it.get("arguments") or "{}")
                except ValueError:
                    args = {}
                msgs.append({"role": "assistant", "content": "", "tool_calls": [{
                    "id": it.get("call_id"), "name": it.get("name"), "arguments": args,
                    "arguments_raw": it.get("arguments", "")}]})
            elif t == "function_call_output":
                msgs.append({"role": "tool", "tool_call_id": it.get("call_id"), "content": it.get("output", "")})
            elif t == "reasoning":
                continue
            else:
                content = it.get("content")
                if isinstance(content, list):
                    parts = [c.get("text", "") for c in content if c.get("type") in ("input_text", "output_text")]
                    imgs = [{"type": "image", "media_type": "image/png", "data": "x"}
                            for c in content if c.get("type") == "input_image"]
                    content = " ".join(parts)
                    if imgs:
                        content = [{"type": "text", "text": content}] + imgs
                msgs.append({"role": it.get("role", "user"), "content": content or ""})
        tools = [{"type": "function", "function": {"name": t.get("name"), "description": t.get("description", ""),
                                                  "parameters": t.get("parameters") or {}}}
                 for t in body.get("tools") or [] if t.get("type") == "function"]
        choice = body.get("tool_choice")
        if isinstance(choice, dict) and choice.get("type") == "function":
            choice = {"type": "function", "function": {"name": choice.get("name")}}
        out = {"messages": msgs, "tools": tools, "tool_choice": choice, "stream": body.get("stream"),
               "max_output_tokens": body.get("max_output_tokens"), "temperature": body.get("temperature"),
               "instructions": body.get("instructions"), "text": body.get("text")}
        return out

    def sse_headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("x-request-id", uuid.uuid4().hex)
        self.send_header("Connection", "close")
        self.end_headers()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18080)
    a = ap.parse_args()
    print(f"mock upstream on http://127.0.0.1:{a.port}")
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
