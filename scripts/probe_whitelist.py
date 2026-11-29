#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
微信白名单 IP 探测 —— 让微信自己告诉我们它看到的出口 IP
=========================================================
背景（实测）：本机在校园网，存在策略路由，同时有 3 个出口 IP：
    222.205.120.74 / 222.205.120.202 / 183.157.163.27
靠外部服务查 IP 只能看到「某些站点」的出口，**不能保证**微信看到的是哪个。
而微信 40164 错误会原样返回它看到的 IP，这才是唯一可信的判据。

本脚本：
  1. 直连（绕过本机代理）调 stable_token
  2. 从 40164/61004 错误里提取微信看到的 IP
  3. 输出「该往白名单里填什么」的明确结论
  4. 已能取到 token 时直接进入能力探测

用法：
    python probe_whitelist.py            # 只探 IP
    python probe_whitelist.py --full     # 探完 IP 继续跑完整能力探测
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

# 关键：微信 API 必须直连
os.environ.pop("HTTP_PROXY", None)
os.environ.pop("HTTPS_PROXY", None)
os.environ.pop("http_proxy", None)
os.environ.pop("https_proxy", None)
os.environ["NO_PROXY"] = "*"

API = "https://api.weixin.qq.com"
HERE = os.path.dirname(os.path.abspath(__file__))


def load_env():
    """从 .env 读取凭据（不依赖 python-dotenv，减少依赖）"""
    env = {}
    for p in [os.path.join(HERE, "..", ".env"), os.path.join(HERE, ".env")]:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
            break
    return env


def build_opener():
    """禁用代理的 opener —— 校园网里 Clash 是系统代理，urllib 会自动吃进去"""
    handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


def post(url, payload, timeout=15):
    opener = build_opener()
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {"errcode": -1, "errmsg": f"HTTP {e.code}"}
    except Exception as e:
        return 0, {"errcode": -1, "errmsg": f"{type(e).__name__}: {e}"}


IP_PATTERNS = [
    r"invalid ip\s+([0-9a-fA-F:.]+)",
    r"not in whitelist[^\d]*([0-9]{1,3}(?:\.[0-9]{1,3}){3})",
    r"([0-9]{1,3}(?:\.[0-9]{1,3}){3})",
    r"([0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{0,4}){2,7})",
]


def extract_ips(errmsg):
    """从错误信息里抠出微信看到的 IP"""
    found = []
    for pat in IP_PATTERNS:
        for m in re.finditer(pat, errmsg or ""):
            ip = m.group(1).strip(".,;")
            if ip and ip not in found:
                found.append(ip)
    return found


def main():
    ap = argparse.ArgumentParser(description="探测微信看到的出口 IP")
    ap.add_argument("--full", action="store_true", help="探到 token 后继续跑能力探测")
    args = ap.parse_args()

    env = load_env()
    appid = env.get("WX_APPID", "").strip()
    secret = env.get("WX_SECRET", "").strip()

    print("=" * 70)
    print("微信白名单 IP 探测")
    print("=" * 70)

    if not appid or not secret:
        print("\n❌ .env 里 WX_APPID / WX_SECRET 还没填")
        print(f"   位置：{os.path.abspath(os.path.join(HERE, '..', '.env'))}")
        print("\n   填完后重新运行本脚本。")
        return 2

    print(f"\nAppID: {appid[:6]}...{appid[-4:]}  (长度 {len(appid)})")
    print(f"Secret: {'已填' if secret else '缺失'} (长度 {len(secret)})")

    print("\n[1] 直连请求 stable_token（已禁用本机代理）")
    status, body = post(f"{API}/cgi-bin/stable_token", {
        "grant_type": "client_credential",
        "appid": appid,
        "secret": secret,
        "force_refresh": False,
    })

    errcode = body.get("errcode", 0)
    errmsg = body.get("errmsg", "")

    if errcode == 0 and body.get("access_token"):
        print("   ✅ 取到 token —— 说明当前 IP 已在白名单内")
        print(f"   token: {body['access_token'][:12]}...{body['access_token'][-6:]}")
        print(f"   有效期: {body.get('expires_in')} 秒")
        print("\n   → 无需再加白名单，直接可用")
        if args.full:
            print("\n[3] 继续跑完整能力探测…")
            os.environ["WX_APPID"] = appid
            os.environ["WX_SECRET"] = secret
            import subprocess
            r = subprocess.run([sys.executable, os.path.join(HERE, "probe_capability.py"),
                               "--appid", appid, "--secret", secret])
            return r.returncode
        return 0

    print(f"   ❌ errcode={errcode}")
    print(f"   errmsg: {errmsg}")

    if errcode in (40164, 61004):
        ips = extract_ips(errmsg)
        print("\n[2] 微信看到的出口 IP")
        if ips:
            for ip in ips:
                kind = "IPv6" if ":" in ip else "IPv4"
                print(f"   → {ip}   ({kind})")
            print("\n   请把这些 IP 加到：")
            print("   mp.weixin.qq.com → 设置与开发 → 基本配置 → IP白名单")
            print("\n   注意：")
            print("   · 微信白名单一行一个 IP，不支持网段通配")
            print("   · 若出现 IPv6，优先只加 IPv4（IPv6 在校园网更易变）")
            print("   · 加完保存后立即重跑本脚本验证")
        else:
            print("   ⚠️ 没能从错误信息里提取到 IP，请把上面 errmsg 原文贴给我")
    elif errcode == 40125:
        print("\n   → AppSecret 不正确。到「基本配置」里重置 Secret 后重填 .env")
    elif errcode == 40013:
        print("\n   → AppID 不正确。检查是否复制完整（通常 wx 开头 18 位）")
    elif errcode == -1:
        print("\n   → 网络层失败。检查是否能直连 api.weixin.qq.com")
        print("     可临时关掉 Clash 再试；本脚本已主动绕过代理")
    else:
        print("\n   → 未预期的错误，请把 errcode 与 errmsg 贴给我")

    print("\n" + "=" * 70)
    return 1


if __name__ == "__main__":
    sys.exit(main())
