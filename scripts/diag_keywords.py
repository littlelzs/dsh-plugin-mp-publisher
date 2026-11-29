#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断：关键词表跟实际抓到的标题有多少交集"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect

print("=" * 70)
print("当前关键词表（来自 config.json 选题采集.关键词）")
print("=" * 70)
for k, v in collect.KEYWORDS.items():
    print(f"  {k:10s} w={v}")

print()
print("=" * 70)
print("实测：这些词在真实标题里命中几个")
print("=" * 70)

titles = [
    "论文作图不求人，用 ChatGPT 和 Keynote 免费搞定机理图",
    "我用AI做了一张两千年的中国历史地图",
    "App+1｜Yab：开源、AI 友好的双内核浏览器",
    "Auto-mode: 一个提示词让 Claude Code 自己干活",
    "动手学大模型：从零实现一个推理引擎",
    "我怎么用 AI 三分钟写完一份周报",
    "实测五个 AI 写作工具，只有两个不废话",
]

hit_any = 0
for t in titles:
    hits = [(k, v) for k, v in collect.KEYWORDS.items() if k.lower() in t.lower()]
    if hits:
        hit_any += 1
        print(f"  [命中] {t[:40]}")
        print(f"         -> {[h[0] for h in hits]}")
    else:
        print(f"  [全空] {t[:40]}")

print()
print("=" * 70)
print(f"结果：{len(titles)} 条标题里只有 {hit_any} 条命中关键词表")
print("=" * 70)
print()
print("结论：关键词表（公众号/订阅号/自媒体/排版/n8n/涨粉…）")
print("      是「公众号运营」视角的词，")
print("      而 RSS 源（少数派/阮一峰/掘金）产出的是技术文章，")
print("      两边词汇几乎零交集 → 相关度恒为 0 → 全被过滤。")
