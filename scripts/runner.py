#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
runner.py —— 给 n8n 用的极薄 HTTP 包装
========================================
职责只有三件：
  1. 接一个 POST 请求（题材 / 角度 / 字数）
  2. 后台跑 publish.py
  3. 返回结构化结果（同步等待完成，或立即返回 task_id 供轮询）

为什么不把 publish.py 的逻辑搬进 n8n：
  已有质检闸门、4 轮重写、错误码分类、token 加倍重试。搬到 n8n 节点里
  只会更难维护，且 n8n 的 Code 节点沙箱禁 require('fs')，写文件都做不到。

用法：
    python scripts/runner.py                    # 起在 127.0.0.1:8765
    python scripts/runner.py --port 8765 --host 0.0.0.0

接口：
    POST /run        {"topic":"...","angle":"...","words":1200,"style":"mixed"}
                     ?async=1 时立即返回 task_id
    GET  /status/<id>
    GET  /health
    GET  /topics     取选题池下一条未用的
    POST /topics/add {"topic":"...","angle":"..."}

安全：默认只监听 127.0.0.1。容器访问用 host.docker.internal，
所以需要 --host 0.0.0.0 才能从容器内访问（会同时限制只有 token 正确才执行）。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

# 后台服务无控制台，子进程默认会闪黑窗
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OUT = os.path.join(PROJECT, "out")
TOPICS = os.path.join(PROJECT, "topics.json")

TASKS = {}          # task_id -> {status, result, started}
TASKS_LOCK = threading.Lock()


def log(m):
    """
    写日志。

    坑（2026-11-23 实测）：用 pythonw.exe 无窗口启动时，sys.stderr 是 None，
    print(..., file=sys.stderr) 会抛 AttributeError 让进程立刻退出，
    表现为「bat 说 runner 未就绪」但没有任何报错。
    所以这里三级兜底：stderr → 日志文件 → 静默。
    """
    line = f"[runner] {datetime.now(CST).strftime('%H:%M:%S')} {m}"
    # 1) 有 stderr 就写 stderr
    if sys.stderr is not None:
        try:
            print(line, file=sys.stderr, flush=True)
            return
        except Exception:
            pass
    # 2) 退到文件
    try:
        logdir = os.path.join(PROJECT, "out")
        os.makedirs(logdir, exist_ok=True)
        with open(os.path.join(logdir, "runner.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass   # 3) 静默，绝不因日志失败搞挂服务


def load_topics():
    if not os.path.exists(TOPICS):
        return []
    try:
        with open(TOPICS, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log(f"topics.json 解析失败：{e}")
        return []


def save_topics(items):
    tmp = TOPICS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, TOPICS)


def run_publish(topic, angle="", words=1200, style="mixed", dry_run=False):
    """调 publish.py，返回 (exitcode, parsed_json_or_none, stdout_tail)"""
    cmd = [sys.executable, os.path.join(HERE, "publish.py"),
           "--topic", topic, "--words", str(words), "--style", style]
    if angle:
        cmd += ["--angle", angle]
    if dry_run:
        cmd += ["--dry-run"]
    log(f"执行：{' '.join(cmd[:6])} …")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           cwd=PROJECT, timeout=900, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return -1, None, "超时（900 秒）"

    out = p.stdout.strip()
    try:
        # publish.py 最后输出一整块 JSON
        start = out.find("{")
        data = json.loads(out[start:]) if start >= 0 else None
    except Exception:
        data = None
    return p.returncode, data, (p.stderr or "")[-2000:]


class Handler(BaseHTTPRequestHandler):
    server_version = "mp-runner/1.0"

    def log_message(self, fmt, *args):
        log(f"{self.command} {self.path} → {args[1] if len(args) > 1 else ''}")

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n == 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        path = self.path.split("?")[0]

        if path == "/health":
            return self._send(200, {"ok": True, "service": "mp-runner",
                                    "time": datetime.now(CST).isoformat()})

        if path == "/topics":
            items = load_topics()
            pending = [t for t in items if not t.get("used")]
            return self._send(200, {"ok": True, "total": len(items),
                                    "pending": len(pending),
                                    "next": pending[0] if pending else None})

        m = re.match(r"^/status/([\w-]+)$", path)
        if m:
            tid = m.group(1)
            with TASKS_LOCK:
                t = TASKS.get(tid)
            if not t:
                return self._send(404, {"ok": False, "error": "task 不存在"})
            return self._send(200, {"ok": True, "task_id": tid, **t})

        return self._send(404, {"ok": False, "error": f"未知路径 {path}"})

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._read_json()

        if path == "/topics/add":
            topic = (body.get("topic") or "").strip()
            if not topic:
                return self._send(400, {"ok": False, "error": "缺 topic"})
            items = load_topics()
            items.append({
                "id": f"t{len(items)+1:03d}",
                "topic": topic,
                "angle": body.get("angle", ""),
                "used": False,
                "added_at": datetime.now(CST).isoformat(),
            })
            save_topics(items)
            return self._send(200, {"ok": True, "total": len(items)})

        if path == "/collect":
            # 手动触发采集（也可由 /run 在池空时自动调用）
            import subprocess as sp
            n = int(body.get("max_add", 3))
            try:
                p = sp.run([sys.executable, os.path.join(HERE, "collect.py"),
                            "--max-add", str(n)],
                           capture_output=True, text=True, cwd=PROJECT, timeout=300)
                out = p.stdout.strip()
                start = out.find("{")
                data = json.loads(out[start:]) if start >= 0 else {"raw": out[:500]}
                return self._send(200, {"ok": True, "collect": data})
            except Exception as e:
                return self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

        if path == "/run":
            # 题材来源优先级：请求体 > 选题池下一条
            topic = (body.get("topic") or "").strip()
            angle = body.get("angle", "")
            from_pool = False
            pool_id = None

            if not topic:
                items = load_topics()
                pend = [t for t in items if not t.get("used")]

                # 池子空了就自动采集补货（除非请求里 auto_collect=false）
                if not pend and body.get("auto_collect", True):
                    log("选题池空，自动采集补货…")
                    try:
                        import subprocess as sp
                        sp.run([sys.executable, os.path.join(HERE, "collect.py"),
                                "--max-add", str(int(body.get("collect_n", 3)))],
                               capture_output=True, text=True, cwd=PROJECT, timeout=300)
                    except Exception as e:
                        log(f"自动采集失败（不阻断）：{e}")
                    items = load_topics()
                    pend = [t for t in items if not t.get("used")]

                if not pend:
                    return self._send(409, {
                        "ok": False, "error": "选题池为空且采集没找到合格题材",
                        "hint": "手动加一条：POST /topics/add {\"topic\":\"...\",\"angle\":\"...\"}",
                    })
                nxt = pend[0]
                topic, angle, from_pool = nxt["topic"], nxt.get("angle", ""), True
                pool_id = nxt.get("id")
            else:
                # 请求体里给了 topic，但它可能就是从选题池取出来的。
                # n8n 的典型流程是：先 GET /topics 取一条，再 POST /run 传回去。
                # 这时 from_pool 会是 False，导致选题池永远不标记 used，
                # 同一条题材每天重复跑（实测 2026-11-22 踩到）。
                # → 这里反查池子，如果 topic 完全匹配某条未用记录，就当作来自池子。
                items = load_topics()
                for t in items:
                    if not t.get("used") and t.get("topic") == topic:
                        from_pool = True
                        pool_id = t.get("id")
                        if not angle:
                            angle = t.get("angle", "")
                        break

            words = int(body.get("words", 1200))
            style = body.get("style", "mixed")
            dry = bool(body.get("dry_run", False))

            if self.path.endswith("async=1"):
                tid = uuid.uuid4().hex[:12]

                def worker():
                    with TASKS_LOCK:
                        TASKS[tid] = {"status": "running",
                                      "started": datetime.now(CST).isoformat()}
                    rc, data, err = run_publish(topic, angle, words, style, dry)
                    with TASKS_LOCK:
                        TASKS[tid].update({
                            "status": "done" if rc == 0 else "failed",
                            "exit_code": rc,
                            "result": data,
                            "stderr_tail": err,
                            "finished": datetime.now(CST).isoformat(),
                        })

                threading.Thread(target=worker, daemon=True).start()
                return self._send(202, {"ok": True, "task_id": tid, "topic": topic,
                                        "poll": f"/status/{tid}"})

            # 同步模式：直接等（n8n 超时设长一点）
            rc, data, err = run_publish(topic, angle, words, style, dry)

            if from_pool:
                items = load_topics()
                for it in items:
                    if it.get("used"):
                        continue
                    if (pool_id and it.get("id") == pool_id) or it.get("topic") == topic:
                        it["used"] = True
                        it["used_at"] = datetime.now(CST).isoformat()
                        it["draft_title"] = (data or {}).get("title", "")
                        break
                save_topics(items)

            ok = rc == 0 and bool(data and data.get("ok"))
            return self._send(200 if ok else 500, {
                "ok": ok,
                "exit_code": rc,
                "from_pool": from_pool,
                "topic": topic,
                "result": data,
                "stderr_tail": err if not ok else "",
            })

        return self._send(404, {"ok": False, "error": f"未知路径 {path}"})


def main():
    ap = argparse.ArgumentParser(description="n8n 用的 HTTP 包装")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8788)
    a = ap.parse_args()

    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    log(f"监听 http://{a.host}:{a.port}")
    log("  容器内访问用 http://host.docker.internal:%d" % a.port)
    log("  健康检查 GET /health")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("已停止")


if __name__ == "__main__":
    main()
