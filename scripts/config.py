#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
配置读取模块 —— 让 config.json 成为唯一可调入口
=================================================
设计目标：用户只需要改 config.json 一个文件，不用碰任何 .py 代码。

用法（在其它脚本里）：
    from config import cfg
    words = cfg("写作.字数", 1200)
    theme = cfg("排版.主题", "grace")
    kw    = cfg("选题采集.关键词", {})

规则：
  · 键用「点」分隔，如 "封面.采样步数"
  · 找不到就用默认值，并在 stderr 打一行提示（不崩）
  · config.json 语法错误时，自动备份坏文件、用纯默认值继续跑
  · 以 __ 开头的键会被忽略（那是给用户看的注释）
"""

import json
import os
import shutil
import sys
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
CONFIG_PATH = os.path.join(PROJECT, "config.json")

_cache = {"loaded": False, "data": {}}


def _strip_comments(obj):
    """递归去掉以 __ 开头的说明键"""
    if isinstance(obj, dict):
        return {k: _strip_comments(v) for k, v in obj.items()
                if not str(k).startswith("__")}
    if isinstance(obj, list):
        return [_strip_comments(v) for v in obj]
    return obj


def load(force=False):
    """读 config.json。坏文件会备份后返回空配置，绝不因配置问题搞挂主流程。"""
    if _cache["loaded"] and not force:
        return _cache["data"]

    if not os.path.exists(CONFIG_PATH):
        print("[config] 没找到 config.json，使用内置默认值", file=sys.stderr, flush=True)
        _cache.update(loaded=True, data={})
        return {}

    try:
        # 用 utf-8-sig 读：Windows 记事本 / PowerShell Set-Content -Encoding UTF8
        # 都会在文件开头写 BOM（EF BB BF），普通 utf-8 解析会直接报错。
        # 实测（2026-11-23）：用 PowerShell 改一次配置就踩到了这个坑，
        # 保护机制虽然备份了坏文件，但配置会全部退回默认值，等于白改。
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        _cache.update(loaded=True, data=_strip_comments(raw))
        return _cache["data"]
    except json.JSONDecodeError as e:
        # 备份坏文件，避免用户改错后彻底丢失
        stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S")
        bad = CONFIG_PATH + f".坏-{stamp}.bak"
        try:
            shutil.copy2(CONFIG_PATH, bad)
            print(f"[config] config.json 格式错误（第 {e.lineno} 行 {e.msg}），"
                  f"已备份到 {os.path.basename(bad)}，本次用默认值", file=sys.stderr, flush=True)
        except Exception:
            print(f"[config] config.json 格式错误：{e}", file=sys.stderr, flush=True)
        _cache.update(loaded=True, data={})
        return {}


def cfg(path, default=None):
    """
    按点路径取值。
        cfg("写作.字数", 1500)
    嵌套里任何一层缺失都返回 default，不会抛异常。
    """
    data = load()
    cur = data
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def all_config():
    """返回完整配置（已去注释），用于调试打印"""
    return dict(load())


# ---------------------------------------------------------------- 覆盖机制
# 为什么需要：DSH 面板（右抽屉）要在「本次运行」里改参数，又不想每次改盘上的
# config.json。于是约定命令行可以带 --set / --add，脚本内部改成内存覆盖。
#
#   --set 写作.温度=0.85          → 标量（值先用 JSON 解析，true/false/数字/数组都认）
#   --add 降AI味.容忍等级=中度     → 列表追加一项（去重）
#
# 两个都在 argparse 读默认值之前执行，所以 cfg("写作.温度", 0.8) 拿到的就是 0.85。


def _coerce(raw):
    """命令行字符串 → 配置值。能当 JSON 解析就用解析结果，否则原样当字符串。"""
    s = str(raw).strip()
    if s == "":
        return ""
    try:
        return json.loads(s)
    except Exception:
        return s


def parse_set_args(items):
    """["写作.温度=0.85"] → [("写作.温度", 0.85)]；格式不对直接退出并说清怎么写。"""
    out = []
    for item in items or []:
        text = str(item)
        if "=" not in text:
            raise SystemExit(f"[config] 覆盖参数要写成 key=value，收到的是：{text!r}")
        k, v = text.split("=", 1)
        k = k.strip()
        if not k:
            raise SystemExit(f"[config] 覆盖参数的键不能为空：{text!r}")
        out.append((k, _coerce(v)))
    return out


def _ensure_parent(root, parts):
    """按点路径走到父级，缺的层级自动建 dict。"""
    cur = root
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    return cur


def _apply_into(root, sets, adds):
    for path, value in parse_set_args(sets):
        parts = path.split(".")
        _ensure_parent(root, parts)[parts[-1]] = value
    for path, value in parse_set_args(adds):
        parts = path.split(".")
        parent = _ensure_parent(root, parts)
        cur = parent.get(parts[-1])
        if not isinstance(cur, list):
            cur = []
            parent[parts[-1]] = cur
        if value not in cur:
            cur.append(value)
    return root


def apply_overrides(sets=None, adds=None):
    """
    本次运行生效，不落盘。改的是 load() 的缓存，所以之后所有 cfg() 都看得到。
    返回覆盖后的完整配置（已去注释）。
    """
    data = load()
    _apply_into(data, sets, adds)
    return data


def _dump_grouped(raw):
    """按顶层分组序列化，保留原文件「组与组之间空一行」的排版。"""
    groups = []
    for k, v in raw.items():
        body = json.dumps({k: v}, ensure_ascii=False, indent=2)
        groups.append("\n".join(body.split("\n")[1:-1]))
    return "{\n" + ",\n\n".join(groups) + "\n}\n"


def save_overrides(sets=None, adds=None):
    """
    把覆盖写回 config.json（改默认值）。返回备份文件路径。
    写之前先备份、先自检能解析回来，再原子替换，绝不留下半截文件。
    """
    raw = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
    _apply_into(raw, sets, adds)

    text = _dump_grouped(raw)
    json.loads(text)  # 自检：写盘前先证明写出去的东西能被解析回来

    stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S")
    backup = ""
    if os.path.exists(CONFIG_PATH):
        backup = CONFIG_PATH + f".bak-{stamp}"
        shutil.copy2(CONFIG_PATH, backup)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, CONFIG_PATH)

    _cache.update(loaded=False, data={})  # 下次 cfg() 重新读盘
    return backup


if __name__ == "__main__":
    # 直接运行本文件 = 自检配置
    print("配置路径:", CONFIG_PATH)
    print()
    d = all_config()
    if not d:
        print("⚠ 配置为空（文件缺失或格式错误）")
        sys.exit(1)
    print("读取成功，顶层分组:", ", ".join(d.keys()))
    print()
    checks = [
        ("写作.字数", 1200),
        ("写作.文风", "mixed"),
        ("质检.段落最长", 55),
        ("排版.主题", "grace"),
        ("封面.启用AI配图", True),
        ("封面.采样步数", 4),
        ("选题采集.每次最多加几条", 3),
        ("微信.作者名", ""),
    ]
    for k, dv in checks:
        v = cfg(k, dv)
        print(f"  {k:24s} = {v!r}")
