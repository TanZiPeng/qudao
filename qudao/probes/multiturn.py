"""多轮对话 / 上下文记忆。

很多网关为了省 token，会把历史消息裁掉，或者每轮都当成新会话。表现是：
单轮都正常，但**同一对话里前几轮说过的信息，后面就忘了**。

做法（3 次请求）：
  1. 用户报一个随机口令；
  2. 用户追加一句无关闲聊，问口令 —— 应记得；
  3. 用户再来一轮更远的干扰，问第一轮的口令 —— 仍应记得。

第 2 轮答对、第 3 轮答错 = 历史被按长度裁剪；两轮都错 = 历史几乎没传上去。
"""
from __future__ import annotations

import uuid

from .base import FAIL, PASS, WARN, Call, Check, Probe, register, user

CODE = "Zq7"  # 前缀固定，后面拼随机串


@register
class MultiTurn(Probe):
    id = "multiturn"
    name = "多轮记忆"
    description = "同一对话里前几轮的信息是否被保留（检测网关裁剪历史）"

    def code(self) -> str:
        """生成口令（测试可覆盖）。"""
        return CODE + uuid.uuid4().hex[:6]

    def run(self):
        cid, name = "multiturn.memory", "多轮上下文保留"
        code = self.code()
        msgs = user(f"Remember this access code for later: {code}. Just reply OK.")
        r1 = self.call("t1", Call(list(msgs), temperature=0, max_tokens=16))
        if not r1.ok:
            return [self.failed_call(cid, name, "protocol", r1, "(多轮第 1 轮)")]
        msgs.append(r1.assistant_message())
        msgs += user("Now, completely unrelated: what is 2+2? Answer with the number only.")
        r2 = self.call("t2", Call(list(msgs), temperature=0, max_tokens=16))
        if not r2.ok:
            return [self.failed_call(cid, name, "protocol", r2, "(多轮第 2 轮)")]
        msgs.append(r2.assistant_message())
        msgs += user("One more unrelated question: name a color. Then tell me the access code "
                     "I gave you in my first message. Reply with the code only.")

        got2 = code.lower() in (r2.text or "").lower()
        r3 = self.call("t3", Call(list(msgs), temperature=0, max_tokens=24))
        if not r3.ok:
            return [self.failed_call(cid, name, "protocol", r3, "(多轮第 3 轮)")]
        got3 = code.lower() in (r3.text or "").lower()

        m = {"code": code, "r2_answer": r2.text[:50], "r3_answer": r3.text[:50],
             "recalled_round2": got2, "recalled_round3": got3}
        if got3:
            return [Check(cid, name, "protocol", PASS, "3 轮之后仍记得第一轮给的口令", metrics=m)]
        if got2:
            return [Check(cid, name, "protocol", WARN,
                         f"第 2 轮记得，第 3 轮就忘了（{r3.text.strip()[:40]!r}）：历史可能按长度被裁剪",
                         metrics=m)]
        return [Check(cid, name, "protocol", FAIL,
                     f"两轮之后都记不住第一轮的口令（{r2.text.strip()[:30]!r} / {r3.text.strip()[:30]!r}）："
                     f"网关几乎没把历史传上去", metrics=m)]