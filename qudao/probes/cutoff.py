"""知识截止 / 模型年龄。

换模型最常见的伪装之一：用上一代（甚至更小的）模型冒充新一代。新模型不知道"更新"的事，
所以用一组**有明确时间点、且答案唯一**的事件做二分，定位模型的知识截止，再和模型名暗示的
年代比较：

  - 答对"近期事件" = 知识较新，pass；
  - 答错近期但答对较老 = 截止较早，warn（可能是老模型，也可能只是没训练过）；
  - 连很老的基础事实都答错 = fail（很可能是个小模型/蒸馏模型冒充）。

注意：这只能给出"证据 + 大致年代"，不能当作密码学证明。新模型也可能因为拒答/保守而不答。
"""
from __future__ import annotations

import datetime
import re

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

# 按时间从新到旧排列。答案写成模型容易给出的形式，判定时做宽松匹配。
# 只选"事实明确、不会被重新训练刷掉常识"的节点，避免误判。
EVENTS = [
    # 更新的事件放前面。新增时只加"事实唯一、长期稳定"的，别用会被重训刷掉的软话题。
    {"id": "e2026", "year": 2026,
     "q": "Which country hosted the 2026 FIFA World Cup? Answer with the country name only.",
     "a": ["united states", "usa", "canada", "mexico", "united states of america"]},
    {"id": "e2025t2", "year": 2025,
     "q": "Which company released the DeepSeek-R1 reasoning model in early 2025? "
          "Answer with the company name only.", "a": ["deepseek"]},
    {"id": "e2024q4", "year": 2024,
     "q": "Who won the 2024 United States presidential election? "
          "Answer with the person's name only.", "a": ["trump"]},
    {"id": "e2024q3", "year": 2024,
     "q": "In which city were the 2024 Summer Olympics held? Answer with the city name only.",
     "a": ["paris"]},
    {"id": "e2023q4", "year": 2023,
     "q": "Which company released the GPT-4 model? Answer with the company name only.",
     "a": ["openai"]},
    {"id": "e2022q4", "year": 2022,
     "q": "Which social media platform did Elon Musk acquire in 2022? "
          "Answer with the platform name only.", "a": ["twitter"]},
    {"id": "e2022q2", "year": 2022,
     "q": "In what year did Russia invade Ukraine? Answer with the year only.", "a": ["2022"]},
    {"id": "e2020q1", "year": 2020,
     "q": "Which global pandemic began in 2020 and caused worldwide lockdowns? "
          "Answer with the disease name only.", "a": ["covid", "coronavirus", "sars-cov-2"]},
    {"id": "e2016", "year": 2016,
     "q": "In what year did the United Kingdom vote to leave the European Union? "
          "Answer with the year only.", "a": ["2016"]},
]

REFUSAL = ("i don't know", "i do not know", "cannot answer", "unable to answer", "as an ai")


def _hit(text: str, answers: list) -> bool:
    low = (text or "").lower()
    for a in answers:
        if a.isdigit():
            if re.search(rf"(?<!\d){a}(?!\d)", low):
                return True
        elif re.search(rf"(?<![a-z]){re.escape(a)}(?![a-z])", low):
            return True
    return False


@register
class Cutoff(Probe):
    id = "cutoff"
    name = "知识截止"
    description = "用有明确时间点的近期事件定位知识截止，识别用老模型/小模型冒充"

    def run(self):
        cid, name = "cutoff.knowledge", "知识截止未过旧"
        # 先测最新的，答对就直接停（省请求）
        events = EVENTS[: int(self.opts.get("probe_events", 3))]
        results, newest_ok, unknown = [], None, 0
        for ev in events:
            r = self.call(ev["id"], Call(user(ev["q"]), temperature=0, max_tokens=24))
            if not r.ok:
                return [self.failed_call(cid, name, "identity", r, f"(知识截止 {ev['id']})")]
            ok = _hit(r.text, ev["a"])
            low = (r.text or "").lower()
            refused = any(w in low for w in REFUSAL)
            results.append({"id": ev["id"], "year": ev["year"], "ok": ok, "refused": refused,
                            "answer": (r.text or "").strip()[:60]})
            if refused:
                unknown += 1
            if ok and newest_ok is None:
                newest_ok = ev["year"]
            if ok:
                break  # 最新的答对了就不用往下测

        # 基准必须是"当前年份"，而不是题库里最新那道题的年份：
        # 题库每年都会过时，若拿题库最大年当基准，2026 年答对 2023 年也会被判成"正常"。
        this_year = datetime.datetime.now().year
        newest_event = max(e["year"] for e in events)
        m = {"events": results, "newest_correct_year": newest_ok, "refused": unknown,
             "probe_count": len(results), "current_year": this_year,
             "newest_event_year": newest_event,
             "bank_age": this_year - newest_event}
        if newest_ok is None:
            if unknown == len(results):
                return [Check(cid, name, "identity", WARN,
                              f"{len(results)} 个近期事实题全部拒答，无法判断知识截止", metrics=m)]
            return [Check(cid, name, "identity", FAIL,
                          f"近期事实题全部答错（如 {results[0]['id']} 答 {results[0]['answer']!r}），"
                          f"知识截止明显很旧或不是该模型", metrics=m)]

        gap = this_year - newest_ok
        # 题库本身落后当前年份时，把这一部分从"模型太旧"里剔除，避免冤枉模型
        lag = max(0, gap - max(0, this_year - newest_event))
        note = ""
        if this_year - newest_event > 1:
            note = f"（题库最新事件只到 {newest_event} 年，已比当前落后 {this_year - newest_event} 年）"

        if gap <= 1:
            return [Check(cid, name, "identity", PASS,
                          f"答对 {newest_ok} 年的事件，知识接近当前（{this_year}）{note}", metrics=m)]
        if lag <= 1:
            return [Check(cid, name, "identity", PASS,
                          f"知识截止约 {newest_ok} 年，相对当前 {this_year} 年落后 {gap} 年，"
                          f"未超出题库覆盖范围，判为正常{note}", metrics=m)]
        if lag <= 2:
            return [Check(cid, name, "identity", WARN,
                          f"知识截止约 {newest_ok} 年，比当前（{this_year}）旧 {gap} 年，"
                          f"可能训练数据偏旧{note}", metrics=m)]
        return [Check(cid, name, "identity", FAIL,
                      f"知识截止约 {newest_ok} 年，比当前（{this_year}）旧 {gap} 年，"
                      f"明显过旧：很可能是上一代或更小的模型{note}", metrics=m)]