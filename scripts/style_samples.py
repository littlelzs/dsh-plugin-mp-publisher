#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
四种文风的样例生成器 —— 用于选定公众号写作风格
================================================
同一个题材，用 4 种不同的写作指令各生成一篇，便于对比选型。

用法：
    python style_samples.py --topic "你的题材" --angle "你的角度"
    python style_samples.py --topic "..." --words 800

产出：out/styles/{风格}.md，以及在终端打印字数统计与片段预览。
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
OUT = os.path.join(PROJECT, "out", "styles")

for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(k, None)
os.environ.setdefault("NO_PROXY", "*")

# ------------------------------------------------------------------ 共用骨架
COMMON = """
【通用硬约束，四种风格都要遵守】
- Markdown 输出，用 ## 分小节，3-5 节，不要一级标题
- 每段 20-45 个汉字（区间，不是上限）
- 至少 1 个无序列表、至少 3 处 **加粗**、至少 1 处 > 引用
- 至少 2 个具体数字或参数；没有真实数据就写【待补数据】，不许编
- 必须有一节写「这套方法什么情况下会失效」
- 禁词：赋能、抓手、闭环、生态、护城河、颠覆、打通、拉齐、综上所述、总而言之
- 禁开头：随着、在当今、众所周知、作为一名、在信息爆炸
- 禁结尾喊口号、禁「希望对你有帮助」「欢迎点赞转发」
- 目标 {words} 字
只输出正文 Markdown，不要任何说明或代码围栏。
"""

STYLES = {
    "A-口语随笔": """你是一个写公众号的普通人，不是编辑。写一篇关于「{topic}」的文章。

{angle_line}

用第一人称讲你自己经历过的事。要求：
- 像跟朋友讲话，可以有口语词（「其实」「说白了」「真的」），但不油腻
- 可以自嘲，可以写自己踩过的坑、浪费的钱和时间
- 允许写「我不确定」「我当时也没想明白」这类不确定的话
- 不要总结升华，讲完事情就停
- 每个观点后面跟一个具体场景，不要空谈
""",

    "B-干货方法论": """你是一个方法论写作者。写一篇关于「{topic}」的文章。

{angle_line}

读者看完要能直接照着做。要求：
- 每节给可执行动作，不是抽象原则
- 步骤要写清「做到什么程度算完成」，给判断信号
- 给出具体的检查清单或对照表
- 允许用数字编号、允许小标题里带编号
- 不要讲故事，不要铺垫情绪
- 结尾给一句话结论，不要喊口号
""",

    "C-观察分析": """你是一个观察者。写一篇关于「{topic}」的文章。

{angle_line}

要求：
- 开头描述一个具体现象或场景（不要评论，先描述）
- 然后拆解这个现象背后的机制：为什么会这样
- 用「不是因为A，而是因为B」这类对比揭示真实原因
- 允许提出反直觉的判断，但要有依据
- 结尾给一个可以带走的判断标准，不是鸡汤
- 全程克制，不煽情
""",

    "D-技术复盘": """你是一个技术实践者。写一篇关于「{topic}」的技术复盘。

{angle_line}

要求：
- 写清具体做了什么、用了什么工具/版本/参数
- 出错的地方要写清错误码、报错原文、怎么定位的
- 给可复现的命令或配置片段（用代码块）
- 写清哪些方案试过但失败了，为什么失败
- 如果有性能/成本数字，直接给出来
- 不要美化过程，失败就说失败
""",
}


def log(m):
    print(f"[samples] {m}", file=sys.stderr, flush=True)


def load_env():
    env = {}
    p = os.path.join(PROJECT, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def call_llm(env, prompt, max_tokens=8000):
    base = env.get("LLM_BASE_URL", "").rstrip("/")
    key = env.get("LLM_API_KEY", "")
    model = env.get("LLM_MODEL", "deepseek-chat")
    if not key:
        raise RuntimeError("LLM_API_KEY 未设置")
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
               "temperature": 0.85, "max_tokens": max_tokens}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = ""
    for attempt in range(1, 4):
        req = urllib.request.Request(
            f"{base}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST")
        try:
            with opener.open(req, timeout=300) as r:
                d = json.loads(r.read())
            c = (d["choices"][0]["message"].get("content") or "").strip()
            u = d.get("usage", {})
            if c:
                return c, u
            # 推理模型思考吃满 max_tokens → 加倍重试
            log(f"   空内容，max_tokens {max_tokens} → {max_tokens*2}")
            max_tokens *= 2
            payload["max_tokens"] = max_tokens
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:150]}"
            log(f"   失败({attempt}/3): {last}")
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            log(f"   失败({attempt}/3): {last}")
        if attempt < 3:
            time.sleep(2 ** attempt)
    raise RuntimeError(f"三次失败：{last}")


def stats(md):
    lines = [l.strip() for l in md.split("\n") if l.strip()]
    body = [l for l in lines if not l.startswith(("#", "-", ">", "|", "*", "`"))]
    cn = [len(re.findall(r"[\u4e00-\u9fff]", l)) for l in body]
    cn = [x for x in cn if x > 0]
    return {
        "汉字": len(re.findall(r"[\u4e00-\u9fff]", md)),
        "小标题": len(re.findall(r"^#{2,4}\s", md, re.M)),
        "列表项": len(re.findall(r"^\s*[-*+]\s", md, re.M)),
        "加粗": len(re.findall(r"\*\*[^*]+\*\*", md)),
        "引用": len(re.findall(r"^\s*>", md, re.M)),
        "代码块": len(re.findall(r"```", md)) // 2,
        "段落数": len(cn),
        "平均段长": sum(cn) // len(cn) if cn else 0,
        "最长段": max(cn) if cn else 0,
    }


def main():
    ap = argparse.ArgumentParser(description="生成四种文风样例")
    ap.add_argument("--topic", required=True)
    ap.add_argument("--angle", default="")
    ap.add_argument("--words", type=int, default=900)
    ap.add_argument("--only", default="", help="只跑某一种，如 A / B / C / D")
    a = ap.parse_args()

    env = load_env()
    os.makedirs(OUT, exist_ok=True)
    angle_line = f"我的独特角度：{a.angle}" if a.angle else ""

    results = {}
    for name, tpl in STYLES.items():
        if a.only and not name.startswith(a.only.upper()):
            continue
        log(f"生成 {name} …")
        prompt = (tpl.format(topic=a.topic, angle_line=angle_line)
                  + COMMON.format(words=a.words))
        t0 = time.time()
        try:
            md, usage = call_llm(env, prompt)
            md = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", md, flags=re.S)
            path = os.path.join(OUT, f"{name}.md")
            open(path, "w", encoding="utf-8").write(md)
            st = stats(md)
            st["tokens"] = usage.get("total_tokens")
            st["耗时s"] = round(time.time() - t0, 1)
            results[name] = {"ok": True, "path": path, "stats": st, "md": md}
            log(f"   {st['汉字']} 汉字，{st['耗时s']}s")
        except Exception as e:
            results[name] = {"ok": False, "error": str(e)}
            log(f"   失败：{e}")

    # 终端对比表
    print("\n" + "=" * 78)
    print("四种文风对比")
    print("=" * 78)
    keys = ["汉字", "段落数", "平均段长", "最长段", "小标题", "列表项",
            "加粗", "引用", "代码块", "tokens", "耗时s"]
    print(f"{'指标':<10}", end="")
    for n in results:
        print(f"{n[:14]:<16}", end="")
    print()
    print("-" * 78)
    for k in keys:
        print(f"{k:<10}", end="")
        for n, r in results.items():
            v = r["stats"].get(k) if r["ok"] else "-"
            print(f"{str(v):<16}", end="")
        print()

    # 每种风格的开头片段
    print("\n" + "=" * 78)
    print("开头 200 字对比")
    print("=" * 78)
    for n, r in results.items():
        if not r["ok"]:
            print(f"\n【{n}】失败：{r['error']}")
            continue
        first = re.sub(r"^#+.*$", "", r["md"], flags=re.M).strip()[:200]
        first = re.sub(r"\n+", " ", first)
        print(f"\n【{n}】\n{first}")

    print("\n" + "=" * 78)
    print(f"完整文件在：{OUT}")
    for n, r in results.items():
        if r["ok"]:
            print(f"  {r['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
