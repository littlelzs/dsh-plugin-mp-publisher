#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自动出稿编排器 —— 一条命令从选题池跑到草稿箱
================================================
给插件「直接生成」的自动模式用：不需要人填题材，自己从池里取一条没用的，
全自动跑到草稿箱，成功后把那条标记为已用。

为什么不把这个逻辑塞进 publish.py：
  publish.py 是「给我题材，我写一篇」的纯执行器，不该管选题池的状态。
  这条编排逻辑只服务「自动模式」，放独立文件，两边职责清楚。

和手动模式的区别：
  手动：插件传 --topic 进来，不碰 topics.json
  自动：本脚本自己选题、跑完标记 used；池子空了直接报错退出，不瞎编

用法：
    python scripts/auto_publish.py                    # 取一条未用的，跑到草稿箱
    python scripts/auto_publish.py --dry-run          # 演练，不真建草稿、不标记
    python scripts/auto_publish.py --stop-at render   # 只跑到排版
    python scripts/auto_publish.py --peek             # 只看下一条会写什么，不执行

退出码：
    0 成功
    2 池子没有可用题材（这是「停下来提示补料」的信号，不是崩溃）
    其他 = publish.py 的失败码
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

# 由插件在无控制台父进程里调用，子进程默认会闪黑窗
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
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
        log(f"[auto] topics.json 解析失败：{e}")
        return []


def save_topics(items):
    """原子写入，保留原文件的其他条目"""
    tmp = TOPICS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, TOPICS)


def pick_next(topics):
    """
    选下一条要写的。

    排序规则（为什么不按池子顺序）：
      · 优先没用的（used == false）
      · 没用过的里面，按 score 从高到低 —— 分数高的更相关、更新、更具体
      · 同分按 added_at 早的优先（先入先出，避免老题材永远压着）
    """
    fresh = [t for t in topics if not t.get("used")]
    if not fresh:
        return None
    fresh.sort(key=lambda t: (-float(t.get("score") or 0), str(t.get("added_at") or "")))
    return fresh[0]


def mark_used(topic_id, draft_title, media_id):
    topics = load_topics()
    for t in topics:
        if t.get("id") == topic_id:
            t["used"] = True
            t["used_at"] = datetime.now(CST).isoformat()
            if draft_title:
                t["draft_title"] = draft_title
            if media_id:
                t["draft_media_id"] = media_id
            break
    save_topics(topics)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="自动出稿：从选题池取一条，跑到草稿箱")
    ap.add_argument("--dry-run", action="store_true", help="演练：不真建草稿，不标记已用")
    ap.add_argument("--stop-at", default="draft", choices=["render", "cover", "draft"])
    ap.add_argument("--peek", action="store_true", help="只显示下一条会写什么，不执行")
    ap.add_argument("--no-ai-cover", action="store_true")
    ap.add_argument("--words", type=int, default=0, help="不传则读 config.json")
    ap.add_argument("--angle", default="", help="覆盖题材自带的角度")
    a = ap.parse_args()

    topics = load_topics()
    pending = [t for t in topics if not t.get("used")]
    pick = pick_next(topics)

    if not pick:
        # 这是正常业务状态，不是故障：告诉插件「该补料了」
        print(json.dumps({
            "ok": False,
            "reason": "empty_pool",
            "message": f"选题池没有待用的题材了（共 {len(topics)} 条，全部已用）。先补料再点自动。",
            "pool_total": len(topics),
            "pool_pending": 0,
        }, ensure_ascii=False, indent=2))
        return 2

    topic = (pick.get("topic") or "").strip()
    angle = a.angle.strip() or (pick.get("angle") or "").strip()

    if a.peek:
        print(json.dumps({
            "ok": True,
            "peek": True,
            "will_write": {"id": pick.get("id"), "topic": topic, "angle": angle,
                           "score": pick.get("score"), "source": pick.get("source")},
            "pool_total": len(topics),
            "pool_pending": len(pending),
        }, ensure_ascii=False, indent=2))
        return 0

    log(f"[auto] 选中 {pick.get('id')}（score={pick.get('score')}, 待用 {len(pending)} 条）")
    log(f"[auto] 题材：{topic}")

    # 拼 publish.py 的命令行。注意：不传 --set，让 config.json 的默认值生效，
    # 这样「自动模式」用的是你长期调好的参数。
    cmd = [sys.executable, os.path.join(HERE, "publish.py"), "--topic", topic]
    if angle:
        cmd += ["--angle", angle]
    if a.words:
        cmd += ["--words", str(a.words)]
    if a.no_ai_cover:
        cmd.append("--no-ai-cover")
    if a.stop_at != "draft":
        cmd += ["--stop-at", a.stop_at]
    if a.dry_run:
        cmd.append("--dry-run")

    log(f"[auto] 执行：{' '.join(cmd[1:])}")
    r = subprocess.run(cmd, cwd=PROJECT, capture_output=True, text=True, timeout=900,
                       creationflags=_NO_WINDOW)
    out = r.stdout or ""
    err = r.stderr or ""

    # publish.py 的日志走 stderr，最终 JSON 走 stdout
    for line in err.splitlines():
        log(line)

    result = {}
    try:
        result = json.loads(out) if out.strip().startswith("{") else {}
    except Exception:
        result = {}

    ok = bool(result.get("ok"))
    title = result.get("title") or ""

    # 只有真成功、且不是演练、且真的进了草稿箱，才标记已用。
    # 为什么不成功后立即标记：如果只跑到 render，题材还没消耗掉，下次应该继续用它。
    if ok and not a.dry_run and a.stop_at == "draft":
        mark_used(pick.get("id"), title, result.get("media_id"))
        log(f"[auto] 已标记 {pick.get('id')} 为已用")
    elif ok:
        log(f"[auto] 未到草稿箱或演练模式，不标记已用（{pick.get('id')} 仍是待用）")

    # 把编排信息合并进结果，插件那边能显示「这条是哪来的」
    result.setdefault("auto", {})
    result["auto"] = {
        "topic_id": pick.get("id"),
        "topic": topic,
        "angle": angle,
        "score": pick.get("score"),
        "source": pick.get("source"),
        "pool_pending_after": len(pending) - (1 if (ok and not a.dry_run and a.stop_at == "draft") else 0),
        "marked_used": bool(ok and not a.dry_run and a.stop_at == "draft"),
    }

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else (r.returncode or 1)


if __name__ == "__main__":
    sys.exit(main())
