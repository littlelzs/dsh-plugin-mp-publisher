#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GPU 服务管理器 —— ComfyUI / GPT-SoVITS 的按需启停与空闲回收
=============================================================
为什么需要这个：两个服务常驻要吃 4.7 GB 显存（本机 8 GB 卡）。
  ComfyUI    ≈ 3.3 GB
  GPT-SoVITS ≈ 1.4 GB
写文章只用 ComfyUI 出封面，聊天只用 GPT-SoVITS 配音，两者通常不同时需要。

设计要点（为什么不是「用完就杀」）：
  · ComfyUI 冷启动 ~30 秒，GPT-SoVITS 模型加载 ~45 秒。
    每次用完立刻杀，下次要多等半分钟，体验很差。
  · 所以采用「空闲超时回收」：最后一次使用后 N 分钟没人碰，才关。
    使用中的调用会续期（touch），不会在干活时被杀。

三个子命令的分工：
  ensure <svc>   要用之前调：没起就起，起了就续期。返回 ok 才继续。
  gc             定时清道夫：把所有超时闲置的服务关掉。用 Windows 计划任务跑。
  status         看当前状态和剩余闲置时间。

配置在 config.json 的「GPU服务」组，不写死。
"""

import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime

import config

CST_OFFSET = 8

# 本脚本会被计划任务用 pythonw.exe 在后台调用。
# pythonw 自己不建控制台，但它拉起的任何控制台子进程
# （powershell / taskkill）都会被 Windows 分配一个新控制台 → 在屏幕上闪一个黑窗。
# 所有子进程一律带这个标志。
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- 服务定义
# 端口、启动命令、超时，全部从 config.json 读，这里只放「怎么判断活着」

def _svc_cfg(name):
    return config.cfg(f"GPU服务.{name}", {}) or {}


def _cfg_flag(path, default=False):
    v = config.cfg(path, default)
    return bool(v)


def _port_open(port, host="127.0.0.1", timeout=1.0):
    """端口探测。比 HTTP 请求快，且能容忍服务还没 ready 的情况。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def _state_file():
    return os.path.join(config.PROJECT, "out", ".gpu-services.json")


def _gc_log_path():
    return os.path.join(config.PROJECT, "out", "gpu-gc.log")


def _append_gc_log(text):
    """
    自己写日志，不靠 shell 重定向。

    为什么：计划任务用 pythonw.exe 跑（无控制台窗口），
    pythonw 下 sys.stdout 是 None，`>>` 重定向拿不到内容。
    所以 gc 的结果必须由脚本自己落盘。
    """
    try:
        p = _gc_log_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        # 超过 512 KB 就砍掉前半，避免无限增长
        if os.path.exists(p) and os.path.getsize(p) > 512 * 1024:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-2000:]
            with open(p, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with open(p, "a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")
    except Exception:
        pass  # 日志写不进去不该影响回收本身


def _read_state():
    try:
        with open(_state_file(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _write_state(state):
    os.makedirs(os.path.dirname(_state_file()), exist_ok=True)
    tmp = _state_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _state_file())


# ---------------------------------------------------------------- 三个服务

SERVICES = ("comfyui", "gptsovits")


def _spec(name):
    """返回 {port, proc_match, launch, workdir, idle_minutes, enabled}"""
    s = _svc_cfg(name)
    return {
        "port": int(s.get("端口", 0) or 0),
        "proc_match": s.get("进程匹配", ""),
        "launch_exe": s.get("启动程序", ""),
        "launch_args": s.get("启动参数", []),
        "workdir": s.get("工作目录", ""),
        "idle_minutes": int(s.get("空闲回收分钟", 20) or 20),
        "enabled": bool(s.get("启用", True)),
    }


def _find_pids(spec):
    """按命令行匹配找进程。用 CIM 而不是 tasklist，因为要匹配参数。"""
    if not spec["proc_match"]:
        return []
    ps = (
        "Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like '*{spec['proc_match']}*' }} | "
        "Select-Object -ExpandProperty ProcessId"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=25,
                           creationflags=_NO_WINDOW)
        return [int(x.strip()) for x in r.stdout.split() if x.strip().isdigit()]
    except Exception:
        return []


def _is_up(name):
    spec = _spec(name)
    if not spec["port"]:
        return False
    return _port_open(spec["port"])


def cmd_status():
    state = _read_state()
    now = time.time()
    out = {}
    for name in SERVICES:
        spec = _spec(name)
        up = _is_up(name)
        last = float(state.get(name, {}).get("last_used", 0) or 0)
        idle = (now - last) / 60.0 if last else None
        remain = None
        if up and last and spec["idle_minutes"] > 0:
            remain = max(0.0, spec["idle_minutes"] - idle)
        out[name] = {
            "在跑": up,
            "端口": spec["port"],
            "空闲分钟": round(idle, 1) if idle is not None else None,
            "剩余分钟": round(remain, 1) if remain is not None else None,
            "回收阈值": spec["idle_minutes"],
            "pids": _find_pids(spec),
            "启用": spec["enabled"],
        }
    return {"ok": True, "services": out}


def cmd_ensure(name, wait_seconds=90):
    """
    要用之前调。已经在线 → 只续期；没在线 → 启动并等到端口通则返回。
    这是「自动启动」的入口，publish.py 和 aurabot 调它即可。
    """
    spec = _spec(name)
    if not spec["enabled"]:
        return {"ok": False, "reason": "该服务在 config.json 里被禁用", "service": name}

    state = _read_state()
    state.setdefault(name, {})

    if _is_up(name):
        state[name]["last_used"] = time.time()
        _write_state(state)
        return {"ok": True, "already_running": True, "port": spec["port"], "service": name}

    if not spec["launch_exe"] or not os.path.exists(spec["launch_exe"]):
        return {"ok": False, "reason": f"启动程序不存在：{spec['launch_exe']}", "service": name}

    state[name]["last_used"] = time.time()
    state[name]["started_at"] = time.time()
    _write_state(state)

    args = spec["launch_args"]
    if isinstance(args, str):
        args = [args]
    try:
        subprocess.Popen(
            [spec["launch_exe"]] + list(args),
            cwd=spec["workdir"] or None,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:
        return {"ok": False, "reason": f"启动失败：{e}", "service": name}

    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if _is_up(name):
            return {"ok": True, "started": True, "waited_seconds": round(wait_seconds - (deadline - time.time()), 1),
                    "port": spec["port"], "service": name}
        time.sleep(2)
    return {"ok": False, "reason": f"启动后 {wait_seconds} 秒内端口 {spec['port']} 仍未就绪",
            "service": name, "port": spec["port"]}


def cmd_touch(name):
    """只续期不启动。给「已经在用」的调用方用。"""
    state = _read_state()
    state.setdefault(name, {})["last_used"] = time.time()
    _write_state(state)
    return {"ok": True, "service": name, "touched": True}


def cmd_stop(name, force=False):
    """关掉一个服务。先按进程匹配杀，再兜底按端口占用的 PID 杀。"""
    spec = _spec(name)
    killed = []
    for pid in _find_pids(spec):
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=15,
                           creationflags=_NO_WINDOW)
            killed.append(pid)
        except Exception:
            pass

    # 兜底：端口还占着就找占用者
    if _is_up(name) and spec["port"]:
        ps = (
            f"(Get-NetTCPConnection -LocalPort {spec['port']} -State Listen "
            "-ErrorAction SilentlyContinue).OwningProcess"
        )
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                               capture_output=True, text=True, timeout=20,
                               creationflags=_NO_WINDOW)
            for x in r.stdout.split():
                if x.strip().isdigit():
                    pid = int(x.strip())
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                   capture_output=True, timeout=15,
                                   creationflags=_NO_WINDOW)
                    killed.append(pid)
        except Exception:
            pass

    state = _read_state()
    if name in state:
        state[name]["last_used"] = 0
        _write_state(state)
    return {"ok": True, "service": name, "killed": killed, "still_up": _is_up(name)}


def cmd_gc():
    """
    清道夫：把所有「在线 且 闲置超过阈值」的服务关掉。
    阈值 0 表示不自动回收（常驻）。这个是给计划任务定时调的。
    """
    state = _read_state()
    now = time.time()
    actions = []
    for name in SERVICES:
        spec = _spec(name)
        if not spec["enabled"] or spec["idle_minutes"] <= 0:
            continue
        if not _is_up(name):
            continue
        last = float(state.get(name, {}).get("last_used", 0) or 0)
        if not last:
            # 没记录过使用时间：记成现在，给一个完整周期，别一上来就杀
            state.setdefault(name, {})["last_used"] = now
            _write_state(state)
            actions.append({"service": name, "action": "初始化计时", "idle_min": 0})
            continue
        idle_min = (now - last) / 60.0
        if idle_min >= spec["idle_minutes"]:
            r = cmd_stop(name)
            actions.append({"service": name, "action": "已回收",
                            "idle_min": round(idle_min, 1), "killed": r["killed"]})
        else:
            actions.append({"service": name, "action": "保留",
                            "idle_min": round(idle_min, 1),
                            "remain_min": round(spec["idle_minutes"] - idle_min, 1)})
    return {"ok": True, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "actions": actions}


# ---------------------------------------------------------------- 命令行

def main():
    import argparse
    ap = argparse.ArgumentParser(description="GPU 服务管理（ComfyUI / GPT-SoVITS 按需启停）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查看状态与剩余闲置时间")
    sub.add_parser("gc", help="回收所有超时闲置的服务（给计划任务用）")

    p = sub.add_parser("ensure", help="确保服务在线（不在线就启动），并续期")
    p.add_argument("service", choices=SERVICES)
    p.add_argument("--wait", type=int, default=90, help="启动后最多等几秒就绪")

    p = sub.add_parser("touch", help="只续期，不启动")
    p.add_argument("service", choices=SERVICES)

    p = sub.add_parser("stop", help="立即停止")
    p.add_argument("service", choices=SERVICES)
    p.add_argument("--force", action="store_true")

    a = ap.parse_args()

    if a.cmd == "status":
        r = cmd_status()
    elif a.cmd == "gc":
        r = cmd_gc()
        # 计划任务用 pythonw 跑，没有 stdout，结果自己落盘
        _append_gc_log(json.dumps(r, ensure_ascii=False))
    elif a.cmd == "ensure":
        r = cmd_ensure(a.service, a.wait)
    elif a.cmd == "touch":
        r = cmd_touch(a.service)
    elif a.cmd == "stop":
        r = cmd_stop(a.service, a.force)
    else:
        r = {"ok": False, "reason": "未知命令"}

    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
