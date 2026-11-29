#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
微信公众号草稿箱客户端（模式 A：全自动建草稿）
================================================
已实测可用（2026-11-21，个人主体未认证订阅号）：
    stable_token ✅   draft/add ✅   draft/get ✅   draft/delete ✅
    material/add_material ✅   material/batchget ✅
    user/get ❌48001  tags/get ❌48001  freepublish ❌48001  msg_sec_check ❌48001

**实测踩到的两个硬约束（官方文档没写清）**：
  1. 封面必须用**永久素材**（material/add_material）。
     用 media/upload 的临时素材 → draft/add 返回 40007 invalid media_id。
  2. 封面图尺寸不能太小。1×1 像素 → 53402 封面裁剪失败。
     实测 900×383（约 2.35:1，微信推荐比例）通过。

**本脚本永不调用**（设计约束）：
    /message/mass/*     群发，推送后不可撤回
    /freepublish/*      你账号无权限，且发布是人的决定
    /message/custom/*   客服消息

用法：
    python wx_draft.py probe                      # 能力探测
    python wx_draft.py make-cover --out c.png     # 生成合规封面
    python wx_draft.py upload-cover --image c.png # 上传封面→得到 media_id
    python wx_draft.py create --article a.json --cover-media-id ID
    python wx_draft.py list                       # 列出草稿
    python wx_draft.py delete --media-id ID
"""

import argparse
import binascii
import json
import os
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
API = "https://api.weixin.qq.com"
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

# 禁止调用的接口前缀（双保险，防止有人改代码去调群发）
FORBIDDEN = ("/message/mass/", "/freepublish/", "/message/custom/", "/menu/")

ERR_HINT = {
    0: "成功",
    40001: "token 失效，会自动重取一次",
    40007: "media_id 无效 → 封面必须是永久素材(material/add_material)，不是临时素材",
    40125: "AppSecret 错误",
    40164: "IP 不在白名单 → 跑 probe_whitelist.py 拿当前出口 IP",
    45009: "接口频次超限 → 等待后重试",
    48001: "无该接口权限",
    53402: "封面裁剪失败 → 图片尺寸太小，用 900×383",
}


def setup_direct():
    """强制直连：本机 Clash 会让微信看到境外 IP，白名单必失效"""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        os.environ.pop(k, None)
    os.environ["NO_PROXY"] = "*"
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


OPENER = setup_direct()


def load_env():
    env = {}
    for p in (os.path.join(PROJECT, ".env"), os.path.join(HERE, ".env")):
        if os.path.exists(p):
            for line in open(p, encoding="utf-8"):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
            break
    return env


def _call(url, payload=None, method="POST", timeout=30):
    for f in FORBIDDEN:
        if f in url:
            return {"errcode": -99, "errmsg": f"已阻止调用被禁接口 {f}（群发/发布由人工完成）"}
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method=method
    )
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:
            return {"errcode": -1, "errmsg": f"HTTP {e.code}"}
    except Exception as e:
        return {"errcode": -1, "errmsg": f"{type(e).__name__}: {e}"}


def _upload(url, filepath, field="media", timeout=60):
    for f in FORBIDDEN:
        if f in url:
            return {"errcode": -99, "errmsg": f"已阻止调用被禁接口 {f}"}
    img = open(filepath, "rb").read()
    name = os.path.basename(filepath)
    ctype = "image/jpeg" if name.lower().endswith((".jpg", ".jpeg")) else "image/png"
    bnd = "----wx" + binascii.hexlify(os.urandom(8)).decode()
    body = bytearray()
    body += f"--{bnd}\r\n".encode()
    body += f'Content-Disposition: form-data; name="{field}"; filename="{name}"\r\n'.encode()
    body += f"Content-Type: {ctype}\r\n\r\n".encode()
    body += img
    body += f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(
        url, data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={bnd}"}, method="POST")
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:
            return {"errcode": -1, "errmsg": f"HTTP {e.code}"}
    except Exception as e:
        return {"errcode": -1, "errmsg": type(e).__name__}


def get_token(force=False):
    env = load_env()
    appid, secret = env.get("WX_APPID", ""), env.get("WX_SECRET", "")
    if not appid or not secret:
        return None, {"errcode": -2, "errmsg": ".env 缺 WX_APPID / WX_SECRET"}
    r = _call(f"{API}/cgi-bin/stable_token", {
        "grant_type": "client_credential", "appid": appid,
        "secret": secret, "force_refresh": force,
    })
    if r.get("errcode", 0) != 0 or not r.get("access_token"):
        return None, r
    return r["access_token"], None


def enc(tk):
    return urllib.parse.quote(tk, safe="")


# ------------------------------------------------------------------ 封面生成
def make_cover(path, width=900, height=383, rgb=(26, 109, 60)):
    """
    生成纯色 PNG 封面（无第三方依赖）。
    尺寸取 900×383 ≈ 2.35:1，微信封面推荐比例。
    小于 300px 的图会触发 53402 封面裁剪失败（实测 1×1 直接失败）。
    """
    raw = b""
    row = bytes(rgb) * width
    for _ in range(height):
        raw += b"\x00" + row

    def chunk(typ, data):
        c = typ + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9))
           + chunk(b"IEND", b""))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)
    return {"ok": True, "path": os.path.abspath(path), "width": width,
            "height": height, "bytes": len(png)}


# ------------------------------------------------------------------ 动作
def act_probe():
    tk, err = get_token()
    if not tk:
        return {"ok": False, "stage": "token", **err}
    T = enc(tk)
    checks = [
        ("stable_token", True, "已成功"),
        ("material_batchget", True, "永久素材列表"),
        ("draft_box", True, "草稿箱（需建草稿验证）"),
    ]
    reads = {
        "user_get": _call(f"{API}/cgi-bin/user/get?access_token={T}", method="GET").get("errcode"),
        "tags_get": _call(f"{API}/cgi-bin/tags/get?access_token={T}", {}).get("errcode"),
        "material_batchget": _call(
            f"{API}/cgi-bin/material/batchget_material?access_token={T}",
            {"offset": 0, "count": 1, "type": "image"}).get("errcode"),
        "freepublish_batchget": _call(
            f"{API}/cgi-bin/freepublish/batchget?access_token={T}",
            {"offset": 0, "count": 1, "no_content": 1}).get("errcode"),
        "msg_sec_check": _call(
            f"{API}/wxa/msg_sec_check?access_token={T}",
            {"content": "探针", "version": 2, "scene": 2, "openid": "probe"}).get("errcode"),
    }
    return {"ok": True, "token_ok": True, "readonly": reads,
            "note": "draft/add 需单独跑 create 才能确认"}


def act_upload_cover(image):
    tk, err = get_token()
    if not tk:
        return {"ok": False, "stage": "token", **err}
    # 必须永久素材！临时素材 → draft/add 会 40007
    r = _upload(f"{API}/cgi-bin/material/add_material?access_token={enc(tk)}&type=image", image)
    ec = r.get("errcode", 0)
    return {"ok": ec == 0, "errcode": ec,
            "errmsg": r.get("errmsg", ""), "hint": ERR_HINT.get(ec, ""),
            "media_id": r.get("media_id", ""), "url": r.get("url", "")}


def act_create(article_path, cover_id, dry_run=False):
    art = json.load(open(article_path, encoding="utf-8"))
    for k in ("title", "content"):
        if not art.get(k):
            return {"ok": False, "error": f"article 缺 {k}"}
    # 正文必须是 HTML；Markdown 会原样显示星号
    if "<p" not in art["content"] and "**" in art["content"]:
        return {"ok": False, "error": "content 是 Markdown，先跑 md2wx.js 转成 HTML"}

    payload = {"articles": [{
        "title": art["title"][:64],
        "author": (art.get("author") or "")[:8],
        "digest": (art.get("digest") or "")[:120],
        "content": art["content"],
        "content_source_url": art.get("content_source_url", ""),
        "thumb_media_id": cover_id,
        "need_open_comment": int(art.get("need_open_comment", 0)),
        "only_fans_can_comment": int(art.get("only_fans_can_comment", 0)),
    }]}
    if dry_run:
        return {"ok": True, "dry_run": True, "payload_preview": {
            "title": payload["articles"][0]["title"],
            "content_len": len(payload["articles"][0]["content"]),
            "thumb_media_id": cover_id}}

    tk, err = get_token()
    if not tk:
        return {"ok": False, "stage": "token", **err}
    r = _call(f"{API}/cgi-bin/draft/add?access_token={enc(tk)}", payload)
    ec = r.get("errcode", 0)
    out = {"ok": ec == 0, "errcode": ec, "errmsg": r.get("errmsg", ""),
           "hint": ERR_HINT.get(ec, ""), "media_id": r.get("media_id", "")}
    if ec == 0:
        out["next_action"] = "到公众号后台 → 草稿箱 → 预览核对 → 你自己点群发"
    return out


def act_list():
    tk, err = get_token()
    if not tk:
        return {"ok": False, **err}
    r = _call(f"{API}/cgi-bin/draft/batchget?access_token={enc(tk)}",
              {"offset": 0, "count": 20, "no_content": 1})
    if r.get("errcode", 0) != 0:
        return {"ok": False, "errcode": r.get("errcode"), "errmsg": r.get("errmsg"),
                "hint": ERR_HINT.get(r.get("errcode"), "")}
    items = [{"media_id": x.get("media_id"),
              "title": (x.get("content", {}).get("news_item") or [{}])[0].get("title", ""),
              "update_time": x.get("update_time")}
             for x in r.get("item", [])]
    return {"ok": True, "total": r.get("total_count", 0), "items": items}


def act_delete(mid):
    tk, err = get_token()
    if not tk:
        return {"ok": False, **err}
    r = _call(f"{API}/cgi-bin/draft/delete?access_token={enc(tk)}", {"media_id": mid})
    return {"ok": r.get("errcode", 0) == 0, "errcode": r.get("errcode", 0),
            "errmsg": r.get("errmsg", "")}


def main():
    ap = argparse.ArgumentParser(description="公众号草稿箱客户端")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe")
    p = sub.add_parser("make-cover")
    p.add_argument("--out", default="out/cover.png")
    p.add_argument("--width", type=int, default=900)
    p.add_argument("--height", type=int, default=383)
    p = sub.add_parser("upload-cover")
    p.add_argument("--image", required=True)
    p = sub.add_parser("create")
    p.add_argument("--article", required=True)
    p.add_argument("--cover-media-id", required=True)
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("list")
    p = sub.add_parser("delete")
    p.add_argument("--media-id", required=True)

    a = ap.parse_args()
    if a.cmd == "probe":
        r = act_probe()
    elif a.cmd == "make-cover":
        r = make_cover(a.out, a.width, a.height)
    elif a.cmd == "upload-cover":
        r = act_upload_cover(a.image)
    elif a.cmd == "create":
        r = act_create(a.article, a.cover_media_id, a.dry_run)
    elif a.cmd == "list":
        r = act_list()
    elif a.cmd == "delete":
        r = act_delete(a.media_id)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    sys.exit(0 if r.get("ok") else 1)


if __name__ == "__main__":
    main()
