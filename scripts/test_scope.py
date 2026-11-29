#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""范围过滤单元测试：喂几条已知跑题/对口的假数据，看拦不拦得住"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect

# 强制开启范围（不依赖 config.json 当前状态）
collect.SCOPE.update({
    "enabled": True,
    "direction": "面向普通人的 AI 工具实用教程",
    "must": ["教程", "怎么", "实测", "上手", "技巧", "踩坑"],
    "deny": ["源码", "JVM", "算法", "面试", "Kubernetes", "LangChain", "编译"],
    "min_rel": 25.0,
})

cases = [
    ("Full GC频繁接口卡顿？JVM排查到调优实战", "JVM 调优，黑名单命中", False),
    ("04-LangChain Message 与提示词模板学习笔记", "LangChain 黑名单", False),
    ("LeetCode 算法题精讲：两数之和", "算法黑名单", False),
    ("Kubernetes 源码阅读：调度器原理", "源码+K8s 黑名单", False),
    ("我用 AI 写周报，实测三个工具哪个不废话", "命中实测，无黑名单", True),
    ("普通人怎么用 AI 整理会议录音：完整教程", "命中教程+怎么", True),
    ("我的 AI 工具清单：五个上手就能用的技巧", "命中上手+技巧", True),
    ("这家公司发布了新模型", "没命中必含词", False),
]

print("=" * 72)
print("范围过滤单元测试")
print("=" * 72)
ok_cnt = 0
for title, why, expect in cases:
    item = {"title": title, "summary": ""}
    passed, reason = collect.scope_check(item)
    mark = "PASS" if passed == expect else "FAIL"
    if passed == expect:
        ok_cnt += 1
    verdict = "通过" if passed else f"拦下（{reason}）"
    print(f"[{mark}] 期望{'通过' if expect else '拦下'} | 实际{verdict}")
    print(f"        {title}")
    print(f"        理由: {why}")
    print()

print("=" * 72)
print(f"结果：{ok_cnt}/{len(cases)} 通过")

# 再测相关分门槛
print()
print("=" * 72)
print("相关分门槛测试（min_rel=25）")
print("=" * 72)
scored = [
    {"title": "AI 工具实测：三个写作助手对比", "score": 60, "breakdown": {"rel": 30.0}},
    {"title": "AI 工具实测：另一个", "score": 55, "breakdown": {"rel": 12.0}},
    {"title": "JVM 调优实战", "score": 65, "breakdown": {"rel": 35.0}},
]
kept, dropped = collect.apply_scored_scope(scored)
print(f"保留 {len(kept)} 条，丢弃 {len(dropped)} 条")
for k in kept:
    print(f"  ✓ {k['title']} (rel={k['breakdown']['rel']})")
for d in dropped:
    print(f"  ✗ {d['title']} — {d['reason']}")
