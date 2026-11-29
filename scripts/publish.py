#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
publish.py —— 一条命令：题材 → 正文 → 排版 → 封面 → 草稿箱
==============================================================
把已实测可用的四个环节串成一条链：
    ① LLM 写正文（OpenAI 兼容端点，可换任意厂商）
    ② md2wx.js 渲染成公众号 HTML（doocs 引擎 + 内联修复）
    ③ 生成并上传封面（永久素材，900×383）
    ④ draft/add 建草稿

**永不自动群发**。最后一步「发布」必须人在后台点。

用法：
    # 全链路（需要 LLM_API_KEY）
    python publish.py --topic "为什么先查接口再谈自动化"
    python publish.py --topic "..." --angle "接口权限决定上限" --words 1500

    # 已有 Markdown，跳过 LLM（无需 key）
    python publish.py --md 文章.md --title "标题"

    # 只做到 HTML，不建草稿
    python publish.py --md 文章.md --title "标题" --stop-at render

    # 只写稿不发布（看效果）
    python publish.py --topic "..." --stop-at render

环境变量（.env 或系统环境）：
    LLM_BASE_URL   默认 https://api.deepseek.com/v1
    LLM_API_KEY    必填（除 --md 模式）
    LLM_MODEL      默认 deepseek-chat
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

# 本脚本常由插件/计划任务在无控制台的父进程里调用（windowsHide / pythonw）。
# 那种情况下任何控制台子进程（node / python）都会被分配新控制台 → 闪一个黑窗。
# 所有子进程一律带这个标志。
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OUT = os.path.join(PROJECT, "out")

for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(k, None)
os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1,api.weixin.qq.com,api.deepseek.com")


def log(msg):
    print(f"[publish] {msg}", file=sys.stderr, flush=True)


def load_env():
    env = {}
    p = os.path.join(PROJECT, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    # 系统环境优先
    for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


# ---------------------------------------------------------------- ① LLM 写作
WRITE_PROMPT = """你是一个公众号写作者。写一篇关于「{topic}」的文章。

{focus}

【文风：观察开场 + 技术硬度 + 第一人称】

三段式结构，按顺序写：

1. **开场：描述一个具体场景**（1-2 段）
   写一个人在做某件事的具体画面：时间、动作、屏幕上是什么。
   只描述，不评论，不说「很多人」「现在大家都」。
   例：「凌晨一点，他打开后台，把昨天的图文复制进来，只改三处标题。」

2. **中段：拆机制**（2-3 节，每节用 ## 小标题）
   拆开这个场景背后的机制：为什么会这样、卡在哪一环。
   必须给出可验证的硬信息：版本号、错误码、具体参数、时间成本。
   用「不是因为 A，而是因为 B」这类对比揭示真实原因。

3. **收尾：给一个判断标准**
   不是鸡汤，不是口号。读者能用它判断自己的情况。
   例：「如果这一步失败你能接受它悄悄发生，那就自动化；不能，就留给人。」

【硬性要求】

结构：
- Markdown 输出，用 ## 分小节，3-5 节，不要一级标题
- **每段 20-45 个汉字**（区间，不是上限）。太短像提纲，太长是文字墙
- 必须包含：至少 1 个无序列表、至少 3 处 **加粗**、至少 1 处 > 引用
- 小标题用具体说法，不要「一、二、三」编号

内容：
- 全文用第一人称或一个具体的人（「我」「他」「小周」），不要用「我们」「大家」
- 第一句就进场景。禁止：「随着」「在当今」「众所周知」「作为一名」「在信息爆炸」
- 至少 3 个硬信息：版本号 / 错误码 / 具体参数 / 真实耗时 / 价格
- 没有真实数据的地方写【待补数据】，不许编造统计数字
- 必须有一节讲「这套方法什么情况下会失效」，写清具体失效条件
- 段落间不要用「接下来」「下面我们」过渡，直接换段

禁止：
- 禁词：赋能、抓手、闭环、生态、护城河、颠覆、打通、拉齐、对齐颗粒度、综上所述、总而言之
- 禁止结尾喊口号、禁「希望对你有帮助」「欢迎点赞转发关注」
- 禁止连续三个排比句
- 禁止把简单的事说复杂来凑字数

目标 {words} 字。只输出正文 Markdown，不要任何前言、说明、代码围栏。"""

# 口语随笔风格：段落规则放宽到 60-80 字，因为口语叙述天然是连贯长句。
# 硬压到 45 字会让它失去语感（实测：压到 45 字后模型写出 100 个短句，像提纲）。
WRITE_PROMPT_CASUAL = """你是一个写公众号的普通人，不是编辑。写一篇关于「{topic}」的文章。

{focus}

用第一人称讲你自己经历过的事，像跟朋友讲话。

【这种风格的段落规则与标准版不同】
- 每段 50-80 个汉字。口语叙述本来就是连贯的长句，压太短会失去语感
- 但每段里必须有 **加粗** 强调关键句，否则手机上是一堵墙
- 长段之间插 1-2 个短段（10-20 字）做呼吸，如「后来我发现我错了。」

【硬性要求】
- Markdown 输出，## 分小节，3-5 节
- 至少 1 个无序列表、至少 3 处 **加粗**、至少 1 处 > 引用
- 至少 2 个具体数字（时间、成本、版本号）；没真实数据写【待补数据】
- 必须有一节写「这套方法什么情况下会失效」
- 允许写「我不确定」「当时也没想明白」这类不确定的话
- 讲完事情就停，不要总结升华
- 禁词：赋能、抓手、闭环、生态、护城河、颠覆、打通、拉齐、综上所述、总而言之
- 禁开头：随着、在当今、众所周知、作为一名
- 禁结尾喊口号

目标 {words} 字。只输出正文 Markdown，不要任何说明或代码围栏。"""

# 风格档位：paragraph_max 用于质检，不同风格不同标准
STYLE_PROFILES = {
    "mixed": {"prompt": WRITE_PROMPT, "para_min": 18, "para_max": 55,
              "label": "观察开场+技术硬度"},
    "casual": {"prompt": WRITE_PROMPT_CASUAL, "para_min": 10, "para_max": 85,
               "label": "口语随笔（放宽段落）"},
}

TITLE_PROMPT = """给下面这篇文章起 5 个标题。

{body}

要求：
- 每个 8-22 个汉字
- 不用感叹号，不用「震惊」「必看」类词，不用省略号
- 必须能被正文兑现，不许承诺文章没有的东西
- 5 个不同类型：数字型、反常识型、方法承诺型、疑问型、对比型

以 JSON 格式输出（必须用 json_object，prompt 里必须出现 json 字样），
严格按这个结构，不要加任何其他字段：
{{"titles":[{{"title":"标题一","type":"数字型"}},{{"title":"标题二","type":"反常识型"}}]}}"""


def call_llm(env, prompt, temperature=0.8, max_tokens=16000, json_mode=False):
    """
    调用 OpenAI 兼容端点。

    推理模型的坑（实测 2026-11-22，DeepSeek-V4.1-Flash-HS）：
      · 思考 token 也计入 max_tokens，且占比很高（写 1000 字文章时思考吃了 13107 token）
      · max_tokens 不够时 content 会在半句截断（finish_reason=length）
      · 空 content 则是思考吃满上限
      → 两种情况都自动加倍重试，上限 64000

    用户明确说过「token 可以用的多一点，没关系」，所以这里不为了省钱做妥协：
    默认 16000 起步，重写轮次给足 3 轮，供参考的上一稿给 3000 字。
    """
    base = env.get("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    key = env.get("LLM_API_KEY", "")
    model = env.get("LLM_MODEL", "deepseek-chat")
    if not key:
        raise RuntimeError("LLM_API_KEY 未设置")
    max_tokens = max(int(max_tokens), 12000)

    payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
               "temperature": temperature, "max_tokens": max_tokens}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = ""
    for attempt in range(1, 5):          # 4 次机会，token 不紧张
        req = urllib.request.Request(
            f"{base}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST")
        try:
            with opener.open(req, timeout=600) as r:
                d = json.loads(r.read())
            choice = d["choices"][0]
            content = (choice["message"].get("content") or "").strip()
            usage = d.get("usage", {})
            reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
            finish = choice.get("finish_reason", "")

            if content and finish != "length":
                log(f"   LLM ok（tokens={usage.get('total_tokens')}, "
                    f"思考={reasoning}, finish={finish}）")
                return content, usage

            if finish == "length":
                last = (f"输出被截断（finish=length, completion="
                        f"{usage.get('completion_tokens')}, 思考={reasoning}）")
                log(f"   {last} → max_tokens {max_tokens} → {max_tokens * 2}")
                max_tokens *= 2
                payload["max_tokens"] = max_tokens
            else:
                last = (f"content 为空（completion={usage.get('completion_tokens')}, "
                        f"思考={reasoning}）")
                log(f"   LLM 空内容（attempt {attempt}）：{last} → 加倍")
                max_tokens *= 2
                payload["max_tokens"] = max_tokens
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}"
            log(f"   LLM 失败({attempt}/4): {last}")
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            log(f"   LLM 失败({attempt}/4): {last}")
        if attempt < 4:
            import time
            time.sleep(2 ** attempt)
    raise RuntimeError(f"LLM 多次失败：{last}")


def quality_gate(md, para_min=None, para_max=None):
    """
    写稿质量闸门 —— 提示词说了不等于模型会做，必须用代码验。

    阈值来自 config.json 的「质检」组，不传参就用配置值。
    """
    from config import cfg
    if para_min is None:
        para_min = cfg("质检.段落最短", 18)
    if para_max is None:
        para_max = cfg("质检.段落最长", 55)
    issues = []

    # 1) 段落长度：双向检查
    lines = [l.strip() for l in md.split("\n")]
    long_p, short_p = [], []
    for l in lines:
        if not l or l.startswith("#") or l.startswith("-") or l.startswith(">") \
           or l.startswith("|") or l.startswith("```") or l.startswith("*"):
            continue
        cn = len(re.findall(r"[\u4e00-\u9fff]", l))
        if cn > para_max:
            long_p.append(cn)
        elif 0 < cn < para_min:
            short_p.append(cn)
    if long_p:
        issues.append(f"{len(long_p)} 个段落超过 {para_max} 字（最长 {max(long_p)} 字）")
    body_lines = [l for l in lines if l and not l.startswith(("#", "-", ">", "|", "```", "*"))]
    if body_lines:
        ratio = len(short_p) / len(body_lines)
        if ratio > 0.5 and len(short_p) >= 5:
            issues.append(
                f"碎句过多：{len(short_p)}/{len(body_lines)} 段不足 {para_min} 字（占 {ratio:.0%}）"
                f"——这读起来像提纲不像文章，请把相邻碎句合并成完整段落")

    # 2) 视觉元素（阈值由 config.json 的「质检」组控制）
    need_list = cfg("质检.要求列表数", 1)
    need_bold = cfg("质检.要求加粗数", 3)
    need_quote = cfg("质检.要求引用数", 1)
    need_heads = cfg("质检.要求小标题数", 3)

    if need_list > 0 and not re.search(r"^\s*[-*+]\s+", md, re.M):
        issues.append(f"没有无序列表（要求 ≥{need_list} 个）")
    bold = len(re.findall(r"\*\*[^*]+\*\*", md))
    if bold < need_bold:
        issues.append(f"加粗只有 {bold} 处（要求 ≥{need_bold}）")
    if need_quote > 0 and not re.search(r"^\s*>\s?", md, re.M):
        issues.append(f"没有引用块（要求 ≥{need_quote} 个）")

    # 3) 小标题
    heads = len(re.findall(r"^#{2,4}\s+", md, re.M))
    if heads < need_heads:
        issues.append(f"小标题只有 {heads} 个（要求 ≥{need_heads}）")

    # 4) 禁词 / 禁开头（禁词表来自 config.json，可自行增删）
    banned = cfg("质检.禁词", []) or []
    hit = [w for w in banned if w in md]
    if hit:
        issues.append(f"命中禁词：{'、'.join(hit)}")

    first = next((l for l in lines if l and not l.startswith("#")), "")
    for bad in ("随着", "在当今", "众所周知", "作为一名", "在信息爆炸", "在数字化"):
        if first.startswith(bad):
            issues.append(f"开头用了禁用句式「{bad}」")
            break

    # 5) 字数
    min_chars = cfg("质检.最少字数", 500)
    cn_total = len(re.findall(r"[\u4e00-\u9fff]", md))
    if cn_total < min_chars:
        issues.append(f"正文仅 {cn_total} 字，少于要求 {min_chars} 字")

    return (len(issues) == 0), issues


def check_title_matches(title, md):
    """
    标题与正文一致性检查。
    实测教训：模型给出「个人号自动化的五个边界」，但正文并没有五个边界，
    这种标题发出去会被读者当场抓住。
    """
    # 标题里的中文数字
    cn_num = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    m = re.search(r"([一二两三四五六七八九十]|\d+)\s*(个|条|点|种|步|件|招|类)", title)
    if not m:
        return None
    raw = m.group(1)
    want = int(raw) if raw.isdigit() else cn_num.get(raw, 0)
    if want < 2:
        return None
    # 正文里数一数有几条并列项（列表项 + 小标题）
    items = len(re.findall(r"^\s*[-*+]\s+", md, re.M))
    heads = len(re.findall(r"^#{2,4}\s+", md, re.M))
    got = max(items, heads)
    if got < want:
        return (f"标题说「{want} {m.group(2)}」，但正文只有 {got} 条并列结构"
                f"（列表 {items} / 小标题 {heads}）")
    return None
    focus = f"我的独特角度：{angle}" if angle else ""
    log(f"① LLM 写正文（{words} 字目标）")
    text, usage = call_llm(env, WRITE_PROMPT.format(topic=topic, focus=focus, words=words))
    body = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", text.strip(), flags=re.S)
    if not body or len(body) < 100:
        raise RuntimeError("LLM 返回内容过短")
    log(f"   得到 {len(body)} 字符，tokens={usage.get('total_tokens')}")
    return body, usage


def ai_taste_check(body):
    """
    调 ai_taste.py 做 AI 味检测（基于 humanizer 技能 v4.1 的规则）。
    返回 (等级, 需要模型改的具体问题列表)

    配置开关在 config.json 的「降AI味」组：
      启用 = false  → 直接返回「未检测」，跳过这一步
      容忍等级     → 在这个等级以内算通过（默认 干净/轻度）

    为什么单独调脚本而不是内联函数：
      规则表很长（禁用词、句式、标点、副词），内联会让 publish.py 更难读。
      单独文件也方便你自己往里面加词。
    """
    from config import cfg
    if not cfg("降AI味.启用", True):
        return "未检测", []

    import subprocess as sp
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"content": body}, f, ensure_ascii=False)
        p = sp.run([sys.executable, os.path.join(HERE, "ai_taste.py"),
                    "--in", tmp],
                   capture_output=True, text=True, cwd=PROJECT, timeout=120)
        try:
            r = json.loads(p.stdout)
        except Exception:
            return "未知", []
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

    grade = r.get("grade", "未知")
    fixes = []
    for f in r.get("findings", []):
        cat = f.get("category", "")
        detail = f.get("detail", "")
        if cat == "三毒句式":
            samples = f.get("samples", [])
            fixes.append(
                f"删掉「不是A而是B」这类转折（出现 {detail}）。"
                f"样例：{'；'.join(str(s) for s in samples[:2])}。"
                f"判断是假靶子/同义替换/硬凑，直接说后半句就行")
        elif cat in ("一级禁用词", "高频踩雷词", "自定义禁词"):
            samples = f.get("samples", [])
            fixes.append(f"{cat}：{detail}。命中：{'、'.join(str(s) for s in samples[:6])}。全部换掉，别只换一半")
        elif cat == "堆叠副词":
            fixes.append(f"堆叠副词：{detail}。同一段里只留一处")
        elif cat == "节奏":
            fixes.append(f"段落节奏太整齐：{detail}。打断一段，或让短句独立成段")
        elif cat == "假精确数字":
            fixes.append(f"假精确数字：{detail}。没真实依据就删掉数字")

    return grade, fixes


def taste_passed(grade):
    """按 config.json 的「降AI味.容忍等级」判断是否算通过"""
    from config import cfg
    if not cfg("降AI味.启用", True):
        return True
    tolerance = cfg("降AI味.容忍等级", ["干净", "轻度"])
    if not isinstance(tolerance, list):
        tolerance = ["干净", "轻度"]
    return grade in tolerance or grade == "未检测"


def gen_body(env, topic, angle, words, style="mixed"):
    """
    写正文，带双重闸门：
      1. quality_gate() —— 结构：段落长度、视觉元素、小标题
      2. ai_taste_check() —— 文风：禁用词、三毒句式、节奏（humanizer 规则）

    style: mixed（观察开场+技术硬度，默认）| casual（口语随笔，段落规则放宽到 50-80 字）
    """
    prof = STYLE_PROFILES.get(style, STYLE_PROFILES["mixed"])
    focus = f"我的独特角度：{angle}" if angle else ""
    log(f"① LLM 写正文（{words} 字目标，风格={prof['label']}）")
    prompt = prof["prompt"].format(topic=topic, focus=focus, words=words)

    text, usage = call_llm(env, prompt)
    body = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", text.strip(), flags=re.S)
    if not body or len(body) < 100:
        raise RuntimeError("LLM 返回内容过短")

    qc_issues = []
    taste_grade = ""
    pmin, pmax = prof["para_min"], prof["para_max"]
    # 重写最多 4 轮。用户明确说 token 不紧张，宁可多改几轮把质量做上去。
    for attempt in range(1, 5):
        ok, issues = quality_gate(body, pmin, pmax)
        grade, taste_fixes = ai_taste_check(body)
        taste_grade = grade

        if ok and taste_passed(grade):
            log(f"   质检通过（AI 味：{grade}）")
            break

        qc_issues = issues
        all_issues = issues + taste_fixes
        log(f"   质检未过（第 {attempt} 轮，AI 味={grade}）：")
        for it in all_issues:
            log(f"     · {it}")
        if attempt == 4:
            log("   四轮重写仍未全过，带问题继续（结果里会标注）")
            break

        # 参考稿给 3000 字，让模型看到完整上一稿而不是残缺片段
        fix_prompt = (prompt
                      + "\n\n【上一稿的问题，这次必须改掉】\n"
                      + "\n".join(f"- {x}" for x in all_issues)
                      + "\n\n另外注意这些 AI 写作痕迹，一律不要出现："
                        "「不是A而是B」三毒句式、说白了、本质上、意味着什么、"
                        "值得注意的是、综上所述、仿佛、一丝、一抹、眼中闪过、"
                        "深吸一口气、不容置疑。"
                        "段落长短要参差，不要每段句数一样。"
                      + f"\n\n上一稿原文供参考（改写它，不要照抄，保留好的部分）：\n{body[:3000]}")
        text, u2 = call_llm(env, fix_prompt)
        body = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", text.strip(), flags=re.S)
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if isinstance(usage.get(k), int) and isinstance(u2.get(k), int):
                usage[k] += u2[k]

    cn = len(re.findall(r"[\u4e00-\u9fff]", body))
    log(f"   得到 {cn} 汉字，tokens={usage.get('total_tokens')}，AI味={taste_grade}")
    return body, usage, qc_issues, taste_grade


def gen_titles(env, body):
    """
    生成标题候选。

    实测踩到的两个坑（2026-11-21，DeepSeek-V4.1-Flash-HS 推理模型）：
      1. 推理模型的思考 token 会吃满 max_tokens。给 800 时 reasoning 占 193、
         正文才 414 字符；给 200 时 content 直接是空串（200 全是 reasoning）。
         → max_tokens 至少给 2500，给标题留出足够余量。
      2. json_mode 下返回结构不稳定：可能 {"titles":[...]}、{"items":[...]}、
         或裸数组。只认 "titles" 会导致标题全空、草稿标题变「未命名」。
         → 依次尝试所有常见外层键 + 裸数组。
    """
    log("   生成标题候选")
    text, _ = call_llm(env, TITLE_PROMPT.format(body=body[:1500]),
                       temperature=0.9, max_tokens=2500, json_mode=True)
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.S)

    arr = None
    try:
        parsed = json.loads(t)
        if isinstance(parsed, list):
            arr = parsed
        elif isinstance(parsed, dict):
            # 依次尝试可能的外层键；都不匹配就找第一个是 list 的值
            for k in ("titles", "items", "data", "result", "list", "candidates"):
                if isinstance(parsed.get(k), list):
                    arr = parsed[k]
                    break
            if arr is None:
                for v in parsed.values():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        arr = v
                        break
    except Exception:
        # 最后兜底：从文本里抠出第一个 [ ... ]
        m = re.search(r"\[[\s\S]*\]", t)
        if m:
            try:
                arr = json.loads(m.group(0))
            except Exception:
                arr = None

    if not arr:
        log(f"   标题解析失败，原文前 120 字：{t[:120]}")
        return [{"title": "未命名", "type": "fallback"}]

    out = [x for x in arr if isinstance(x, dict) and x.get("title")]
    if not out:
        log("   标题数组里没有带 title 的项")
        return [{"title": "未命名", "type": "fallback"}]
    # 清理：去掉模型可能加的引号、超长截断
    for x in out:
        x["title"] = str(x["title"]).strip().strip('《》"\'')[:30]
    log(f"   得到 {len(out)} 个标题候选")
    return out


# ---------------------------------------------------------------- ② 排版
def render(env, md_path, html_path):
    log("② 渲染 HTML（doocs 引擎 + 内联修复）")
    r = subprocess.run(
        ["node", os.path.join(HERE, "md2wx.js"), md_path, "-o", html_path],
        capture_output=True, text=True, cwd=PROJECT, timeout=180,
        creationflags=_NO_WINDOW)
    try:
        info = json.loads(r.stderr.strip().split("\n")[-1])
    except Exception:
        raise RuntimeError(f"渲染失败：{r.stderr[:300]}")
    if not info.get("ok"):
        raise RuntimeError(f"渲染自检未通过：{info}")
    log(f"   自检全过：style块={info['style_blocks']} 变量={info['css_vars']} "
        f"hsl={info['hsl_space']} mix={info['color_mix']} class={info['class_attrs']} "
        f"内联={info['inline_styles']}")
    return info


# ---------------------------------------------------------------- ③④ 草稿
def _gpu_services():
    """按需加载 gpu_services 模块（避免顶层硬依赖，缺文件时主流程仍能跑）"""
    import importlib.util
    p = os.path.join(HERE, "gpu_services.py")
    spec = importlib.util.spec_from_file_location("gpu_services", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def make_and_upload_cover(title, rgb=(26, 109, 60), no_ai=False):
    """
    生成封面并上传为永久素材。

    2026-11-23 改：原来用 wx_draft.make_cover() 生成纯色块，
    用户反馈「封面好像没有图」。现改用 cover.py：
      ComfyUI(SDXL) 出背景图 → Pillow 叠加标题文字 → 900×383
    ComfyUI 不可用时自动降级为「纯色底 + 标题文字」，仍比纯色块好。
    """
    import importlib.util
    from config import cfg
    spec = importlib.util.spec_from_file_location("wxd", os.path.join(HERE, "wx_draft.py"))
    wxd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wxd)

    cover = os.path.join(OUT, "cover-auto.png")
    accent = "#%02x%02x%02x" % rgb

    # 要用 ComfyUI 出图之前，先确保它在跑（不在跑就自动拉起），并续期。
    # 这样用户不用手动开服务；闲置超过 config 里的分钟数后由计划任务自动回收显存。
    if not no_ai and cfg("GPU服务.自动启停", True):
        try:
            gs = _gpu_services()
            r = gs.cmd_ensure("comfyui", wait_seconds=90)
            if r.get("ok"):
                log(f"③ ComfyUI 就绪（{'自动启动 ' + str(r.get('waited_seconds')) + 's' if r.get('started') else '已在线'}）")
            else:
                log(f"③ ComfyUI 起不来（{r.get('reason')}），本次降级纯色封面")
                no_ai = True
        except Exception as e:
            log(f"③ GPU 服务管理器异常（{type(e).__name__}: {e}），本次降级纯色封面")
            no_ai = True

    # 调 cover.py 生成（AI 背景 + 标题）
    cmd = [sys.executable, os.path.join(HERE, "cover.py"),
           "--title", title, "--out", cover, "--accent", accent]
    if no_ai:
        cmd.append("--no-ai")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           cwd=PROJECT, timeout=300, creationflags=_NO_WINDOW)
        info = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    except Exception as e:
        log(f"③ cover.py 调用失败（{type(e).__name__}），降级纯色")
        info = {}
        wxd.make_cover(cover, 900, 383, rgb)

    if info.get("ok"):
        tag = "AI 背景" if info.get("ai_generated") else "纯色降级"
        log(f"③ 封面就绪 [{tag}] {info.get('width')}x{info.get('height')} "
            f"{info.get('bytes')}B" +
            (f" 出图{info.get('gen_seconds')}s" if info.get("gen_seconds") else ""))
    else:
        log(f"③ 封面降级为纯色块")

    up = wxd.act_upload_cover(cover)
    if not up.get("ok"):
        raise RuntimeError(f"封面上传失败：{up}")
    log(f"   上传成功 media_id={up['media_id'][:20]}...")
    return wxd, up["media_id"]


def digest_of(md):
    no_head = re.sub(r"^\s{0,3}#{1,6}\s+.*$", "", md, flags=re.M)
    plain = re.sub(r"[*`\[\]()#>|]", "", no_head)
    plain = re.sub(r"\s+", " ", plain).strip()
    return re.split(r"(?<=[。！？])", plain)[0][:110] if plain else ""


def main():
    # 命令行参数全部改为「不传则读 config.json」，这样你可以只改配置文件
    from config import cfg, apply_overrides

    # ---- 先扫 --set / --add ----
    # 这两个是「本次运行覆盖」：必须在下面把 cfg(...) 当默认值求值之前生效，
    # 所以先用 parse_known_args 单独解析一遍，剩下的参数留给正式解析。
    _pre = argparse.ArgumentParser(add_help=False)
    _pre.add_argument("--set", action="append", default=[], dest="sets")
    _pre.add_argument("--add", action="append", default=[], dest="adds")
    _pre_args, _ = _pre.parse_known_args()
    if _pre_args.sets or _pre_args.adds:
        apply_overrides(_pre_args.sets, _pre_args.adds)
        log(f"本次覆盖：{len(_pre_args.sets)} 项设值 / {len(_pre_args.adds)} 项追加"
            f"（只对这一次运行生效，config.json 不动）")

    ap = argparse.ArgumentParser(
        description="题材→正文→排版→封面→草稿 一条龙",
        epilog="所有默认值来自 config.json，命令行参数优先")
    ap.add_argument("--topic", help="题材（走 LLM 生成）")
    ap.add_argument("--angle", default="", help="你的独特角度")
    ap.add_argument("--words", type=int, default=cfg("写作.字数", 1200))
    ap.add_argument("--style", default=cfg("写作.文风", "mixed"),
                    choices=list(STYLE_PROFILES.keys()),
                    help="文风：mixed=观察开场+技术硬度（默认）| casual=口语随笔")
    ap.add_argument("--md", help="已有 Markdown 文件（跳过 LLM）")
    ap.add_argument("--title", default="", help="标题（--md 模式必填；LLM 模式可覆盖）")
    ap.add_argument("--theme", default=cfg("排版.主题", "grace"),
                    help="排版主题 default|grace|simple")
    ap.add_argument("--color", default=cfg("排版.主色", ""),
                    help="主色，如 #1a6d3c")
    ap.add_argument("--stop-at", default="draft",
                    choices=["render", "cover", "draft"], help="在哪一步停")
    ap.add_argument("--dry-run", action="store_true", help="不真的建草稿")
    ap.add_argument("--no-ai-cover", action="store_true",
                    help="封面不用 ComfyUI，直接纯色底+标题（快，约 0.2 秒）")
    # 上面已经用 parse_known_args 处理过一次，这里只是让正式解析认得这两个参数
    ap.add_argument("--set", action="append", default=[], dest="sets",
                    help="本次运行覆盖配置，如 --set 写作.温度=0.85（不落盘，可重复）")
    ap.add_argument("--add", action="append", default=[], dest="adds",
                    help="给配置里的列表追加一项，如 --add 降AI味.容忍等级=中度（可重复）")
    a = ap.parse_args()

    # config.json 里关掉 AI 配图时，等价于命令行加了 --no-ai-cover
    if not cfg("封面.启用AI配图", True):
        a.no_ai_cover = True

    if not a.topic and not a.md:
        print(json.dumps({"ok": False, "error": "需要 --topic 或 --md"}, ensure_ascii=False))
        return 2

    env = load_env()
    os.makedirs(OUT, exist_ok=True)
    stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S")
    result = {"ok": False, "stamp": stamp, "steps": {}}

    try:
        # ---------- 取正文 ----------
        if a.md:
            log(f"读取已有 Markdown：{a.md}")
            md = open(a.md, encoding="utf-8").read()
            titles = [{"title": a.title or "未命名", "type": "manual"}]
            usage = {}
            qc_issues = []
            taste_grade = ""
            # 手写稿也过一遍 AI 味检测，只报告不重写（那是你的稿子）
            grade, fixes = ai_taste_check(md)
            taste_grade = grade
            if grade not in ("干净", "轻度"):
                log(f"   你的稿子 AI 味={grade}，建议看看：")
                for f in fixes[:5]:
                    log(f"     · {f}")
        else:
            md, usage, qc_issues, taste_grade = gen_body(
                env, a.topic, a.angle, a.words, a.style)
            titles = gen_titles(env, md)
        result["steps"]["write"] = {"ok": True, "chars": len(md),
                                    "tokens": usage.get("total_tokens"),
                                    "qc_issues": qc_issues,
                                    "ai_taste": taste_grade}
        result["title_candidates"] = titles

        # 落盘 md
        md_path = os.path.join(OUT, f"{stamp}.md")
        open(md_path, "w", encoding="utf-8").write(md)

        title = a.title or (titles[0]["title"] if titles else "未命名")

        # 标题与正文一致性检查：标题说「五个边界」正文就得真有五条
        mismatch = check_title_matches(title, md)
        if mismatch:
            log(f"   ⚠ 标题与正文不符：{mismatch}")
            result["title_mismatch"] = mismatch
            # 换一个不含量词的候选
            for cand in titles[1:]:
                if not check_title_matches(cand["title"], md):
                    title = cand["title"]
                    log(f"   改用候选标题：{title}")
                    break

        # ---------- 排版 ----------
        html_path = os.path.join(OUT, f"{stamp}.html")
        if a.theme != "grace" or a.color:
            argv = ["node", os.path.join(HERE, "md2wx.js"), md_path,
                    "-o", html_path, "--theme", a.theme]
            if a.color:
                argv += ["--color", a.color]
            r = subprocess.run(argv, capture_output=True, text=True, cwd=PROJECT, timeout=180,
                               creationflags=_NO_WINDOW)
            try:
                rin = json.loads(r.stderr.strip().split("\n")[-1])
            except Exception:
                raise RuntimeError(f"渲染失败：{r.stderr[:300]}")
            if not rin.get("ok"):
                raise RuntimeError(f"渲染自检未通过：{rin}")
            log(f"② 自检全过：内联={rin['inline_styles']} 无 style 块/变量/hsl/class")
        else:
            rin = render(env, md_path, html_path)
        result["steps"]["render"] = {"ok": True, "html": html_path, **rin}

        if a.stop_at == "render":
            result["ok"] = True
            result["md"] = md_path
            result["html"] = html_path
            result["title"] = title
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        # ---------- 封面 ----------
        rgb = (26, 109, 60)
        if a.color and re.fullmatch(r"#[0-9a-fA-F]{6}", a.color):
            rgb = tuple(int(a.color[i:i + 2], 16) for i in (1, 3, 5))
        wxd, cover_id = make_and_upload_cover(title, rgb, no_ai=a.no_ai_cover)
        result["steps"]["cover"] = {"ok": True, "media_id": cover_id}

        if a.stop_at == "cover":
            result["ok"] = True
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        # ---------- 建草稿 ----------
        art = {"title": title, "content": open(html_path, encoding="utf-8").read(),
               "digest": digest_of(md), "author": env.get("WX_AUTHOR", "")}
        art_path = os.path.join(OUT, f"{stamp}.article.json")
        json.dump(art, open(art_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

        log(f"④ 建草稿：{title}")
        d = wxd.act_create(art_path, cover_id, dry_run=a.dry_run)
        result["steps"]["draft"] = d
        result["ok"] = d.get("ok", False)
        result["title"] = title
        result["digest"] = art["digest"]
        result["article_json"] = art_path
        if d.get("media_id"):
            result["media_id"] = d["media_id"]
            result["next"] = "后台 → 草稿箱 → 预览核对 → 你自己点群发"

        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1

    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
