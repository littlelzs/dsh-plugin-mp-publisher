#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把参数写回 config.json（改默认值）
=================================
给「设为默认」用：面板里调好的参数，勾了「设为默认」就走这里落盘。

为什么单独写一个脚本，而不是让 Agent 直接编辑 config.json：
  · 直接编辑要保住 __说明 注释键、要保住分组空行，Agent 手改容易改坏；
  · 这里走 python 的 json 解析，写盘前先自检能解析回来，再原子替换；
  · 每次写之前自动备份成 config.json.bak-时间戳，改废了能找回。

用法（在 mp-automation 目录下）：
    python scripts\\set_config.py --set "写作.温度=0.85" --set "排版.主题=simple"
    python scripts\\set_config.py --add "降AI味.容忍等级=重度"
    python scripts\\set_config.py --set "封面.启用AI配图=false" --dry-run

  --set  key=value   标量。值先用 JSON 解析：true / false / 数字 / 数组都认，
                     解析不了就当字符串（如 --set 排版.主色=#1a6d3c）
  --add  key=value   往列表里追加一项（已存在就不重复加）
  --dry-run          只打印改完长什么样，不写盘
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: E402


def main():
    import argparse

    ap = argparse.ArgumentParser(
        description="把 --set / --add 的参数写回 config.json（自动备份）")
    ap.add_argument("--set", action="append", default=[], dest="sets",
                    help='如 "写作.温度=0.85"，可重复')
    ap.add_argument("--add", action="append", default=[], dest="adds",
                    help='如 "降AI味.容忍等级=轻度"，可重复')
    ap.add_argument("--dry-run", action="store_true", help="只看结果，不写盘")
    a = ap.parse_args()

    if not a.sets and not a.adds:
        print(json.dumps({"ok": False, "error": "没有要改的项，用 --set / --add 指定"},
                         ensure_ascii=False))
        return 2

    if a.dry_run:
        data = config.apply_overrides(a.sets, a.adds)
        print(json.dumps({"ok": True, "dry_run": True,
                          "config": config._strip_comments(data)},
                         ensure_ascii=False, indent=2))
        return 0

    changed = [k for k, _ in config.parse_set_args(a.sets)]
    added = [f"{k}+={v}" for k, v in config.parse_set_args(a.adds)]
    backup = config.save_overrides(a.sets, a.adds)

    print(json.dumps({
        "ok": True,
        "set": changed,
        "add": added,
        "config": config.CONFIG_PATH,
        "backup": backup,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
