#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按方向拟题 —— 不靠 RSS，直接用你填的「选题范围」生成题材
==========================================================
为什么换掉 RSS：
  原来抓少数派/阮一峰/掘金，产出的是「LangChain 笔记」「JVM 调优」这类技术文，
  跟公众号写作几乎零交集。实测 7 条真实标题里只有 1 条命中关键词表，
  相关度恒为 0，全靠「降低门槛」是救不了的——词表和内容根本不是一个世界。

现在的做法：
  读「选题范围」（方向 + 必须要有的词 + 不要的词）+ 最近写过的标题，
  让 LLM 按这个方向拟 N 个「具体、能写、不重复」的题材。

为什么要喂「最近写过的」：
  不喂的话 LLM 会反复给同一批题（AI 工具、效率提升这类大路货）。

用法：
    python scripts/propose_topics.py               # 拟 5 条写进池子
    python scripts/propose_topics.py --count 3
    python scripts/propose_topics.py --dry-run     # 只看拟了什么，不写盘
    python scripts/propose_topics.py --direction "..."   # 临时覆盖方向

退出码：
    0 成功（可能有 0 条新增，比如全被去重掉）
    2 没填方向（需要先去「范围」页签填）
"""

import json
import os
import sys
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import config
from publish import call_llm, load_env

CST = timezone(timedelta(hours=8))
TOPICS = os.path.join(PROJECT, "topics.json")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def load_topics():
    if not os.path.exists(TOPICS):
        return []
    try:
        with open(TOPICS, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        log(f"[propose] topics.json 解析失败：{e}")
        return []


def save_topics(items):
    tmp = TOPICS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, TOPICS)


def next_id(items):
    used = set()
    for t in items:
        tid = str(t.get("id") or "")
        if tid.startswith("t") and tid[1:].isdigit():
            used.add(int(tid[1:]))
    n = 1
    while n in used:
        n += 1
    return f"t{n:03d}"


def build_prompt(scope, recent, count):
    """拼拟题提示词。

    关键约束（都是从实际写稿踩坑来的）：
      · 要「具体」不要「宏大」——「AI 与未来」这种没法写
      · 要有「你的角度」的位置——否则写出来是大路货
      · 避开已经写过的——否则重复
    """
    direction = scope.get("direction") or ""
    must = scope.get("must") or []
    deny = scope.get("deny") or []

    lines = [
        "你在帮一个公众号作者拟选题。",
        "",
        f"【账号方向】{direction}",
    ]
    if must:
        lines.append(f"【必须要沾】{'、'.join(must)}")
    if deny:
        lines.append(f"【绝对不写】{'、'.join(deny)}")
    if recent:
        lines.append("")
        lines.append("【已经写过的，不要重复】")
        for r in recent[:20]:
            lines.append(f"  - {r}")

    lines += [
        "",
        f"请拟 {count} 个选题。每个选题要有：",
        "  · topic：具体的题目，一句话。不要「浅谈」「漫谈」「探析」这类虚词。",
        "     要有明确的对象和场景，看到就知道写什么。",
        "  · angle：作者自己的一句话立场或切入角度。这是文章不写成大路货的关键。",
        f"  · why：为什么这个题值得写（一句话）",
        "",
        "硬要求：",
        "  1. 每个题必须落在【账号方向】里，不能跑偏",
        "  2. " + ("必须沾到上面【必须要沾】的词，至少一个" if must else "不设词限制"),
        "  3. 绝对不能出现【绝对不写】里的东西",
        "  4. 五个题之间要有明显区分，不要都是同一个套路",
        "  5. 不要用「XX的重要性」「如何做好XX」这类空题",
        "",
        '输出 JSON：{"topics":[{"topic":"...","angle":"...","why":"..."}]}',
    ]
    return "\n".join(lines)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="按「选题范围」拟题材，写进 topics.json")
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--direction", default="")
    a = ap.parse_args()

    scope = {
        "direction": a.direction.strip() or str(config.cfg("选题范围.方向", "") or "").strip(),
        "must": [str(x).strip() for x in (config.cfg("选题范围.必须要有的词", []) or []) if str(x).strip()],
        "deny": [str(x).strip() for x in (config.cfg("选题范围.不要的词", []) or []) if str(x).strip()],
    }

    if not scope["direction"]:
        print(json.dumps({
            "ok": False,
            "reason": "no_direction",
            "message": "还没填「账号方向」。打开抽屉 → 「范围」页签 → 填一句话说明这个号写什么。",
        }, ensure_ascii=False, indent=2))
        return 2

    topics = load_topics()
    # 已写过的 + 池里待用的都算「不要重复」
    recent = []
    for t in topics:
        title = (t.get("draft_title") or "").strip()
        if title:
            recent.append(title)
    for t in topics:
        if not t.get("used"):
            recent.append((t.get("topic") or "").strip())

    log(f"[propose] 方向：{scope['direction']}")
    log(f"[propose] 参考已写 {len(recent)} 条，拟 {a.count} 个新题")

    env = load_env()
    prompt = build_prompt(scope, recent, a.count)
    # call_llm 返回 (content, usage) 元组，不是裸字符串
    raw, _usage = call_llm(env, prompt, temperature=0.9, max_tokens=8000, json_mode=True)
    raw = raw or ""

    try:
        data = json.loads(raw)
    except Exception:
        # 有些模型会包一层 ```json
        s = raw.find("{")
        e = raw.rfind("}")
        data = json.loads(raw[s:e + 1]) if s >= 0 and e > s else {}

    ideas = data.get("topics") or data.get("items") or []
    if not ideas:
        print(json.dumps({"ok": False, "reason": "empty_result",
                          "message": "模型没给出可用选题，重试一次看看", "raw": raw[:400]},
                         ensure_ascii=False, indent=2))
        return 1

    # 去重：跟已有题材太像的丢掉
    from difflib import SequenceMatcher
    existing = [(t.get("topic") or "") for t in topics]
    fresh = []
    for it in ideas:
        topic = str(it.get("topic") or "").strip()
        if not topic:
            continue
        if any(SequenceMatcher(None, topic, e).ratio() > 0.75 for e in existing if e):
            log(f"[propose] 跳过（太像已有的）：{topic[:30]}")
            continue
        if any(SequenceMatcher(None, topic, f["topic"]).ratio() > 0.75 for f in fresh):
            continue
        fresh.append({
            "topic": topic,
            "angle": str(it.get("angle") or "").strip(),
            "why": str(it.get("why") or "").strip(),
        })

    if a.dry_run:
        print(json.dumps({
            "ok": True, "dry_run": True, "direction": scope["direction"],
            "proposed": fresh, "would_add": len(fresh),
        }, ensure_ascii=False, indent=2))
        return 0

    added = []
    for f in fresh:
        tid = next_id(topics)
        topics.append({
            "id": tid,
            "topic": f["topic"],
            "angle": f["angle"],
            "why": f["why"],
            "used": False,
            "added_at": datetime.now(CST).isoformat(),
            "origin": "propose",
        })
        added.append({"id": tid, "topic": f["topic"], "angle": f["angle"]})
        log(f"[propose] +{tid} {f['topic'][:36]}")

    if added:
        save_topics(topics)

    print(json.dumps({
        "ok": True,
        "added": added,
        "pool_total": len(topics),
        "pool_pending": len([t for t in topics if not t.get("used")]),
        "direction": scope["direction"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())