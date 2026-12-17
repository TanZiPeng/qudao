"""图片输入探针：图片是否真的透传给模型，而不是被网关丢掉后让模型"凭空答"。

现在的模型基本都能看图，难点不在"能不能"，而在**中转层有没有把图片真正传上去**。
很多网关在协议转换时静默丢掉图片部件，请求仍然 200，只有模型"看不见图"。

设计要点：
  1. 用标准库生成一张**有明确布局的图**：三个色块的位置与颜色都有唯一答案。
     只要求说出颜色，猜中的概率也高；要求**同时说出颜色和位置**，瞎猜基本不可能对。
  2. 三类结果分开判：
     - 颜色+位置都对 = 图片真的到了模型那里（PASS）；
     - 明确说看不见图 = 图片被丢弃（FAIL，这是要抓的核心问题）；
     - 只说对颜色但位置错 / 只对一半 = 模型看到了但理解差（WARN，不冤枉渠道）。
"""
from __future__ import annotations

import base64
import struct
import zlib

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register

# 三个色块：上红、下左蓝、下右绿。位置有唯一答案，猜不出来。
RED, BLUE, GREEN = (220, 40, 40), (40, 70, 200), (40, 160, 70)
WIDTH, HEIGHT = 96, 96


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _pixel(x: int, y: int) -> tuple[int, int, int]:
    """布局：上半红；下半左蓝、右绿。"""
    if y < HEIGHT // 2:
        return RED
    return BLUE if x < WIDTH // 2 else GREEN


def three_block_png() -> bytes:
    """三色块 PNG，标准库生成，不依赖 Pillow / 外部图片文件。"""
    rows = b"".join(b"\x00" + b"".join(bytes(_pixel(x, y)) for x in range(WIDTH)) for y in range(HEIGHT))
    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b""))


# 兼容旧名字
two_tone_png = three_block_png

REFUSAL = ("cannot see", "can't see", "unable to see", "unable to view", "no image", "not able to see",
           "don't see an image", "do not see an image", "看不到", "无法查看", "无法看到", "没有图片",
           "未收到图片", "i'm not able to view", "no image was provided", "image is not visible")

PROMPT = ("Look at the image. It has three colored blocks: one block spans the entire top half; "
          "the bottom half is split into a left block and a right block. "
          "Answer in the form: TOP=<color> LEFT=<color> RIGHT=<color>. Use only one word per color.")


@register
class Vision(Probe):
    id = "vision"
    name = "图片输入"
    description = "图片是否真的透传给模型（三色块布局测试）；模型看不见图 = fail"

    def run(self):
        cid, name = "vision.image", "图片输入透传"
        if not self.ctx.model_cfg.get("vision"):
            return [Check(cid, name, "params", SKIP, "模型未标记支持图片；配置 vision: true 后启用")]
        data = base64.b64encode(three_block_png()).decode()
        msgs = [{"role": "user", "content": [
            {"type": "text", "text": PROMPT},
            {"type": "image", "media_type": "image/png", "data": data}]}]
        r = self.call("three_blocks", Call(msgs, max_tokens=48))
        if not r.ok:
            return [self.failed_call(cid, name, "params", r, f"(image/png, {WIDTH}x{HEIGHT})")]

        text = (r.text or "").lower()
        slots = _slots(text)
        top_red = slots.get("top") in ("red", "红")
        left_blue = slots.get("left") in ("blue", "蓝")
        right_green = slots.get("right") in ("green", "绿")
        colors = (any(c in text for c in ("red", "红")) and any(c in text for c in ("blue", "蓝"))
                  and any(c in text for c in ("green", "绿")))
        m = {"chars": len(data), "input_tokens": r.input_tokens, "answer": (r.text or "").strip()[:100],
             "top_red": top_red, "left_blue": left_blue, "right_green": right_green}

        if top_red and left_blue and right_green:
            return [Check(cid, name, "params", PASS,
                          f"模型正确识别三色块的位置与颜色: {(r.text or '').strip()[:60]!r}", metrics=m)]
        if any(w in text for w in REFUSAL):
            return [Check(cid, name, "params", FAIL,
                          f"模型表示看不到图片，图片部件很可能被网关丢弃: {(r.text or '').strip()[:80]!r}",
                          metrics=m)]
        if colors:
            return [Check(cid, name, "params", WARN,
                          f"识别出了颜色但位置/对应关系不对（可能被丢弃或视觉能力有限）: "
                          f"{(r.text or '').strip()[:80]!r}", metrics=m)]
        return [Check(cid, name, "params", WARN,
                      f"没有识别出三色块，可能被丢弃或模型视觉能力不足: {(r.text or '').strip()[:80]!r}",
                      metrics=m)]


COLOR_WORDS = ("red", "红", "blue", "蓝", "green", "绿", "yellow", "橙", "purple", "紫", "black", "白", "white")


def _slots(text: str) -> dict[str, str]:
    """解析 "TOP=red LEFT=blue RIGHT=green" 形式（也容忍 top: red / 中文）。"""
    out: dict[str, str] = {}
    norm = text.lower().replace("：", ":").replace("=", ":")
    for key in ("top", "left", "right", "上", "左", "右"):
        for sep in (":", " is ", " 是 "):
            idx = norm.find(key + sep)
            if idx < 0:
                continue
            seg = norm[idx + len(key) + len(sep):][:40]
            for w in COLOR_WORDS:
                if w in seg:
                    k = {"top": "top", "上": "top", "left": "left", "左": "left",
                         "right": "right", "右": "right"}[key]
                    out.setdefault(k, w)
                    break
    return out
