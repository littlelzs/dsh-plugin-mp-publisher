#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI 味检测 —— 基于 humanizer 技能 v4.1 的规则
==============================================
用途：在写稿后跑一遍，找出「一眼 AI」的痕迹，不合格就触发重写。

规则来源：humanizer 技能（DSH skill）
  · SKILL.md —— 三毒机制、四层自检、处理流程
  · references/banned-words.md —— 禁用词表、标点禁令、口语化词组

实现取舍（重要）：
  代码只能抓「确定性」问题（出现某个词、用了某个标点、句式匹配）。
  「句子读着累不累」「有没有灵魂」这类判断代码做不了，交给模型改写环节。
  所以本脚本定位是「硬规则闸门」，不是「文学评审」。

用法：
    echo '{"title":"...","content":"..."}' | python ai_taste.py
    python ai_taste.py --in article.json --json-out result.json
    python ai_taste.py --in a.json --level  # 只输出等级，用于脚本判断

退出码：0 通过 / 1 有重度问题 / 2 输入错误
"""

import argparse
import json
import os
import re
import sys

CST = None
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

# 配置读取（可以从 config.json 覆盖禁词表）
try:
    sys.path.insert(0, HERE)
    from config import cfg as _cfg
except Exception:
    def _cfg(p, d=None):
        return d


# ---------------------------------------------------------------- 规则表
# 一级禁用词：出现即标记（情态/动作/表情/心理/判断/形容/过渡）
LEVEL1_WORDS = [
    # 情态
    "仿佛", "犹如", "宛若", "如同", "一丝", "一抹", "些许", "几分", "隐约",
    # 动作
    "深吸一口气", "缓缓", "不禁", "微微", "轻轻", "淡淡",
    # 表情
    "眼中闪过", "嘴角勾起", "眉头微皱", "眉眼低垂", "瞳孔微缩",
    # 心理
    "心中一动", "心头一震", "心下了然", "心中暗道", "心底泛起", "不由得",
    # 判断
    "不容置疑", "不容置喙", "不易察觉", "显而易见", "毫无疑问", "不可否认",
    # 形容
    "闪烁着光芒", "狡黠", "深邃", "凛冽",
    # 过渡
    "不由自主", "情不自禁", "自然而然",
]

# 高频踩雷词：AI 特别爱用，出现即修
HOT_WORDS = [
    "说白了", "意味着什么", "这意味着", "本质上", "换句话说",
    "值得注意的是", "不难发现", "让我们来看看", "接下来让我们",
    "在当今", "随着技术的不断进步", "在信息爆炸",
    "从某种意义上说", "值得一提的是", "事实上", "不得不说",
    "坦率地说", "客观来讲", "众所周知", "毫无疑问",
    "意义重大", "影响深远", "其重要性不言而喻", "这引发了广泛的讨论",
    "先说答案", "掰开了揉碎了", "你品一下", "看明白了吗", "看到没有",
    "我会稳稳地接住你", "你的观察很敏锐", "我理解你的感受",
    "首先，其次，最后", "综上所述", "总而言之", "总的来说",
]

# 高频堆叠副词：一段内出现 2 次以上就标记
STACKED_ADVERBS = [
    "极其", "极度", "极为", "猛地", "死死", "狠狠", "稳稳",
    "偏偏", "生生", "硬生生", "活生生", "紧接着", "骤然",
    "下一秒", "那一秒", "零点一秒",
]

# 自定义禁词（来自 config.json 的「质检.禁词」）
CUSTOM_BANNED = _cfg("质检.禁词", []) or []

# 标点禁令（来自 humanizer references/banned-words.md 第九节）
# 注意：这条规则对「技术公众号」过严——代码块、参数说明里冒号很自然。
# 所以这里只统计、不直接判死，按密度给警告。
PUNCT_RULES = {
    "冒号": (r"：", "换成逗号"),
    "破折号": (r"——", "删掉或换逗号"),
}

# 三毒句式检测。「不是A而是B」这个句式本身不算错，
# 错在三种用法：假靶子、同义替换、无关硬凑。
# 代码无法判断是哪一种，只能标记出来让人/模型判断。
POISON_PATTERNS = [
    (r"不是[^，。；！？]{2,20}[，,]?\s*而是[^，。；！？]{2,30}", "「不是A而是B」句式"),
    (r"不是[^。]{2,15}。\s*不是[^。]{2,15}。\s*只是", "NNY 变体「不是X。不是Y。只是Z」"),
    (r"你以为[^，。]{2,20}[，,]?\s*实际上", "「你以为A实际上B」"),
]

# 假精确数字：0.3秒、49cm 这类
FAKE_PRECISION = [
    r"\d+\.\d+秒",
    r"\d+cm",
    r"\d+毫米",
    r"百分之\d+\.\d+",
]


def load_input(path=None):
    if path:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return json.load(sys.stdin)


def strip_code_blocks(text):
    """代码块里的内容不参与文风检测（代码本来就有冒号、符号）"""
    return re.sub(r"```.*?```", "\n[代码块]\n", text, flags=re.S)


def count_chars(text):
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def scan(text):
    """
    执行所有扫描，返回结构化结果。
    """
    plain = strip_code_blocks(text)
    cn = count_chars(plain)
    per_k = cn / 1000.0 if cn else 1

    findings = []          # 每条：{level, category, word/pattern, count, hint}

    # 1) 三毒句式（最高优先级）
    for pat, label in POISON_PATTERNS:
        hits = re.findall(pat, plain)
        if hits:
            findings.append({
                "level": "warn",
                "category": "三毒句式",
                "detail": f"{label} 命中 {len(hits)} 处",
                "samples": [h if isinstance(h, str) else str(h) for h in hits[:3]],
                "hint": "判断属于哪种毒：假靶子（删前半句）/ 同义替换（合并）/ 无关硬凑（删掉转折）",
            })

    # 2) 一级禁用词
    l1_hits = [(w, plain.count(w)) for w in LEVEL1_WORDS if w in plain]
    if l1_hits:
        findings.append({
            "level": "block" if len(l1_hits) > 3 else "warn",
            "category": "一级禁用词",
            "detail": f"命中 {len(l1_hits)} 个词",
            "samples": [f"{w}×{c}" for w, c in l1_hits[:8]],
            "hint": "换成具体动作/白描。例：「眼中闪过悲伤」→「他垂下眼」",
        })

    # 3) 高频踩雷词
    hot_hits = [(w, plain.count(w)) for w in HOT_WORDS if w in plain]
    if hot_hits:
        findings.append({
            "level": "block",
            "category": "高频踩雷词",
            "detail": f"命中 {len(hot_hits)} 个词",
            "samples": [f"{w}×{c}" for w, c in hot_hits[:8]],
            "hint": "这些词一出现立刻暴露 AI，直接删掉或换成口语表达",
        })

    # 4) 自定义禁词（config.json）
    cust_hits = [(w, plain.count(w)) for w in CUSTOM_BANNED if w in plain]
    if cust_hits:
        findings.append({
            "level": "block",
            "category": "自定义禁词",
            "detail": f"命中 {len(cust_hits)} 个",
            "samples": [f"{w}×{c}" for w, c in cust_hits[:8]],
            "hint": "你在 config.json 的「质检.禁词」里配置的词",
        })

    # 5) 堆叠副词：按段落算
    paras = [p for p in re.split(r"\n\s*\n", plain) if p.strip()]
    stack_issues = []
    for i, p in enumerate(paras, 1):
        for adv in STACKED_ADVERBS:
            c = p.count(adv)
            if c >= 2:
                stack_issues.append(f"第{i}段「{adv}」×{c}")
    if stack_issues:
        findings.append({
            "level": "warn",
            "category": "堆叠副词",
            "detail": f"{len(stack_issues)} 处一段内重复",
            "samples": stack_issues[:5],
            "hint": "同一段里删到只留一处",
        })

    # 6) 标点（按密度判断，技术文允许适度使用）
    colon = len(re.findall(r"：", plain))
    dash = len(re.findall(r"——", plain))
    punct_issues = []
    if per_k > 0:
        if colon / per_k > 8:
            punct_issues.append(f"冒号 {colon} 处（每千字 {colon/per_k:.1f}，偏多）")
        if dash / per_k > 2:
            punct_issues.append(f"破折号 {dash} 处（每千字 {dash/per_k:.1f}，偏多）")
    if punct_issues:
        findings.append({
            "level": "warn",
            "category": "标点密度",
            "detail": "；".join(punct_issues),
            "hint": "技术文可以适度用，但密度高会显得像 AI 输出",
        })

    # 7) 假精确数字
    fp_hits = []
    for pat in FAKE_PRECISION:
        fp_hits.extend(re.findall(pat, plain))
    if fp_hits:
        findings.append({
            "level": "warn",
            "category": "假精确数字",
            "detail": f"命中 {len(fp_hits)} 处",
            "samples": fp_hits[:5],
            "hint": "没有真实依据的精确数字直接删，或换成正常表述",
        })

    # 8) 段落节奏：连续 3 段以上句数相近 → 节奏太平
    rhythm_issue = None
    if len(paras) >= 4:
        sent_counts = []
        for p in paras:
            s = len([x for x in re.split(r"[。！？]", p) if x.strip()])
            sent_counts.append(s)
        # 连续 4 段句数完全一致
        run = 1
        for i in range(1, len(sent_counts)):
            if sent_counts[i] == sent_counts[i-1] and sent_counts[i] > 0:
                run += 1
                if run >= 4:
                    rhythm_issue = f"连续 {run} 段都是 {sent_counts[i]} 句，节奏太整齐"
                    break
            else:
                run = 1
    if rhythm_issue:
        findings.append({
            "level": "warn",
            "category": "节奏",
            "detail": rhythm_issue,
            "hint": "打断一段，或让某句独立成段制造停顿",
        })

    # ---------- 定级 ----------
    blocks = [f for f in findings if f["level"] == "block"]
    warns = [f for f in findings if f["level"] == "warn"]

    if len(blocks) >= 2 or len(warns) >= 5:
        grade = "重度"
    elif blocks or len(warns) >= 3:
        grade = "中度"
    elif warns:
        grade = "轻度"
    else:
        grade = "干净"

    return {
        "grade": grade,
        "chars": cn,
        "findings": findings,
        "summary": {
            "block_count": len(blocks),
            "warn_count": len(warns),
            "passed": grade in ("干净", "轻度"),
        },
        "note": (
            "代码只抓确定性硬伤（禁用词/标点/句式）。"
            "「读着累不累」「有没有灵魂」这类判断做不了，"
            "需要模型改写环节（见 humanizer 的 L3/L4 层）。"
        ),
    }


def main():
    ap = argparse.ArgumentParser(description="AI 味检测（基于 humanizer 规则）")
    ap.add_argument("--in", dest="infile", default="", help="输入 JSON 文件")
    ap.add_argument("--json-out", default="", help="结果另存")
    ap.add_argument("--level", action="store_true", help="只输出等级，便于脚本判断")
    a = ap.parse_args()

    try:
        data = load_input(a.infile or None)
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"输入解析失败: {e}"}, ensure_ascii=False))
        return 2

    content = data.get("content") or data.get("md") or ""
    if not content:
        print(json.dumps({"ok": False, "error": "缺 content 字段"}, ensure_ascii=False))
        return 2

    r = scan(content)

    if a.level:
        print(r["grade"])
        return 0 if r["summary"]["passed"] else 1

    out = json.dumps(r, ensure_ascii=False, indent=2)
    if a.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(a.json_out)), exist_ok=True)
        with open(a.json_out, "w", encoding="utf-8") as f:
            f.write(out)
    print(out)
    return 0 if r["summary"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
