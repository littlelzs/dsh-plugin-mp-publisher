#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
封面生成器：ComfyUI 出背景图 + Pillow 叠加标题
================================================
替代原来「纯色块」封面（用户反馈「好像没有图」）。

流程：
  1. 根据文章标题/题材，用 LLM 或规则拼一个英文 prompt
  2. 调本机 ComfyUI（SDXL + Lightning 4 步）出 1024×576 背景
  3. Pillow 叠加中文标题（带深色遮罩保证可读）
  4. 裁剪为 900×383（微信封面推荐 2.35:1）

设计约束：
  · ComfyUI 不可用时**自动降级**为纯色 + 标题文字，不阻断主流程
  · 单张耗时实测约 50 秒（首次含模型加载），因此草稿阶段可接受
  · 中文字体用 msyhbd.ttc（微软雅黑粗体），缺失时降级 simhei

用法：
    python scripts/cover.py --title "文章标题" --out out/cover.png
    python scripts/cover.py --title "..." --prompt "custom english prompt"
    python scripts/cover.py --title "..." --no-ai        # 强制纯色
    python scripts/cover.py --title "..." --seed 123     # 复现同一张
"""

import argparse
import json
import os
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
OUT = os.path.join(PROJECT, "out")

# 全部参数来自 config.json，改配置即可，不用改代码
try:
    sys.path.insert(0, HERE)
    from config import cfg
except Exception:
    def cfg(p, d=None):
        return d

COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")

# 目标尺寸：微信封面推荐 2.35:1（config.json → 封面.宽度/高度）
TARGET_W = int(cfg("封面.宽度", 900))
TARGET_H = int(cfg("封面.高度", 383))
# ComfyUI 出图尺寸（config.json → 封面.生成宽度/生成高度）
GEN_W = int(cfg("封面.生成宽度", 1024))
GEN_H = int(cfg("封面.生成高度", 576))
# 采样参数（config.json → 封面.采样步数/CFG）
STEPS = int(cfg("封面.采样步数", 4))
CFG_SCALE = float(cfg("封面.CFG", 1.5))
# 文字遮罩深度（config.json → 封面.遮罩深度）
MASK_ALPHA = int(cfg("封面.遮罩深度", 232))

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",   # 微软雅黑 粗体
    r"C:\Windows\Fonts\msyh.ttc",     # 微软雅黑
    r"C:\Windows\Fonts\simhei.ttf",   # 黑体
    r"C:\Windows\Fonts\simsun.ttc",   # 宋体
]

# 题材关键词 → 英文画面元素。只做风格映射，不描述具体内容，避免模型画出无关具象物。
STYLE_KEYWORDS = {
    "自动化": "abstract automation workflow nodes connected by thin lines",
    "接口": "abstract api connection diagram geometric",
    "权限": "abstract keyhole and barrier geometric shapes",
    "排版": "abstract typography grid layout composition",
    "脚本": "abstract code lines flowing pattern",
    "n8n": "abstract workflow nodes graph",
    "公众号": "abstract article card layout minimalist",
    "AI": "abstract neural network nodes minimal",
    "工具": "abstract tool shapes minimal flat design",
}

BASE_PROMPT = (
    "minimalist tech blog cover illustration, {subject}, "
    "dark green and cream color palette, flat design, "
    "clean geometric shapes, professional editorial illustration, "
    "wide banner composition, subtle paper grain, no text, no letters, no words"
)


def log(m):
    print(f"[cover] {m}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------ ComfyUI
def comfy_alive(timeout=3):
    try:
        with urllib.request.urlopen(f"{COMFY}/system_stats", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def build_prompt(title, custom=None):
    """根据标题拼英文 prompt。标题是中文，所以按关键词映射画面元素。"""
    if custom:
        return custom
    hits = [v for k, v in STYLE_KEYWORDS.items() if k in title]
    subject = ", ".join(hits[:3]) if hits else "abstract geometric shapes suggesting workflow and connection"
    return BASE_PROMPT.format(subject=subject)


def gen_comfy(prompt, seed=-1, timeout=180):
    """
    调 ComfyUI 出图。返回 (图片本地路径, 耗时秒) 或抛异常。

    用最简 SDXL + Lightning 工作流：
    CheckpointLoader → KSampler(4步,cfg1.5) → VAEDecode → SaveImage
    """
    import time
    if seed is None or seed < 0:
        seed = random.randint(1, 2**31 - 1)

    # ComfyUI 的 /prompt 接口只接受节点图；这里用官方默认节点组合
    wf = {
        "3": {"class_type": "KSampler", "inputs": {
            "seed": seed, "steps": STEPS, "cfg": CFG_SCALE,
            "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0,
            "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
            "latent_image": ["5", 0]}},
        "4": {"class_type": "CheckpointLoaderSimple",
              "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"}},
        "5": {"class_type": "EmptyLatentImage",
              "inputs": {"width": GEN_W, "height": GEN_H, "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {
            "text": "text, letters, words, watermark, signature, low quality, blurry, messy",
            "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage",
              "inputs": {"filename_prefix": f"mp_cover_{int(time.time())}", "images": ["8", 0]}},
        # Lightning LoRA
        "10": {"class_type": "LoraLoader", "inputs": {
            "lora_name": "sdxl_lightning_4step_lora.safetensors",
            "strength_model": 1.0, "strength_clip": 1.0,
            "model": ["4", 0], "clip": ["4", 1]}},
    }
    # 把 KSampler/CLIP 接到 LoRA 输出
    wf["3"]["inputs"]["model"] = ["10", 0]
    wf["6"]["inputs"]["clip"] = ["10", 1]
    wf["7"]["inputs"]["clip"] = ["10", 1]

    t0 = time.time()
    payload = json.dumps({"prompt": wf}).encode()
    req = urllib.request.Request(f"{COMFY}/prompt", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        pid = json.loads(r.read())["prompt_id"]

    # 轮询 /history 直到出图
    deadline = t0 + timeout
    while time.time() < deadline:
        time.sleep(2)
        try:
            with urllib.request.urlopen(f"{COMFY}/history/{pid}", timeout=10) as r:
                hist = json.loads(r.read())
        except Exception:
            continue
        if pid in hist:
            outs = hist[pid].get("outputs", {})
            for node_out in outs.values():
                for img in node_out.get("images", []):
                    p = os.path.join(
                        os.environ.get("COMFY_OUTPUT", r"D:\ComfyUI\ComfyUI\output"),
                        img.get("subfolder", ""), img["filename"])
                    if os.path.exists(p):
                        return p, round(time.time() - t0, 1)
    raise TimeoutError(f"ComfyUI {timeout} 秒内没出图")


# ------------------------------------------------------------------ Pillow 合成
def load_font(size):
    from PIL import ImageFont
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def wrap_title(text, font, max_width, draw):
    """按像素宽度折行，中文按字符切"""
    lines, cur = [], ""
    for ch in text:
        test = cur + ch
        if draw.textlength(test, font=font) <= max_width:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def wrap_balanced(text, font, max_width, draw, max_lines=3):
    """
    平衡折行：避免末行只剩一两个字。

    实测问题（2026-11-23）：「个人号自动化该停在哪一步」按宽度切成了
    「个人号自动化该停在哪」+「一步」，末行 2 字，视觉上很别扭。
    做法：先按宽度切，若行数 >1 且末行明显短，就从上一行末尾挪字下来，
    让各行长度尽量均衡。
    """
    lines = wrap_title(text, font, max_width, draw)
    if len(lines) <= 1 or len(lines) > max_lines:
        return lines

    # 尝试把字数平均分配，取能塞进 max_width 的最均衡方案
    n = len(lines)
    total = len(text)
    best = lines
    best_gap = max(len(l) for l in lines) - min(len(l) for l in lines)

    for _ in range(6):   # 最多尝试 6 次微调
        target = (total + n - 1) // n
        cand, cur = [], ""
        for ch in text:
            if len(cur) < target or draw.textlength(cur + ch, font=font) <= max_width and len(cand) == n - 1:
                if draw.textlength(cur + ch, font=font) <= max_width:
                    cur += ch
                    continue
            cand.append(cur)
            cur = ch
        if cur:
            cand.append(cur)
        if len(cand) != n:
            break
        gap = max(len(l) for l in cand) - min(len(l) for l in cand)
        if gap < best_gap:
            best_gap, best = gap, cand
        if gap <= 2:
            break

    return best


def compose(bg_path, title, out_path, accent=(26, 109, 60)):
    """
    合成封面：背景图 → 加暗角遮罩 → 叠标题 → 裁剪 900×383

    可读性做法：在文字区域铺一层半透明深色，保证白字在任何背景上都清楚。
    实测纯靠描边在浅色背景上会糊。
    """
    from PIL import Image, ImageDraw, ImageFilter

    # 1) 背景：铺满目标尺寸（居中裁切，保持比例）
    bg = Image.open(bg_path).convert("RGB")
    scale = max(TARGET_W / bg.width, TARGET_H / bg.height)
    nw, nh = int(bg.width * scale + 0.5), int(bg.height * scale + 0.5)
    bg = bg.resize((nw, nh), Image.LANCZOS)
    left = (nw - TARGET_W) // 2
    top = (nh - TARGET_H) // 2
    canvas = bg.crop((left, top, left + TARGET_W, top + TARGET_H))

    # 2) 左侧渐变遮罩：文字放左边，右侧留画面
    #    实测（2026-11-23）：原来最深处 198/255 不够，文字压在浅色图案上仍糊。
    #    加深到 232，并把渐变起点延后，让左侧彻底黑下去。
    overlay = Image.new("RGBA", (TARGET_W, TARGET_H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    mask_w = int(TARGET_W * 0.72)
    for x in range(mask_w):
        t = x / mask_w
        # 前 35% 保持接近全不透明，之后快速衰减（深度由 config.json 封面.遮罩深度 控制）
        if t < 0.35:
            alpha = MASK_ALPHA
        else:
            alpha = int(MASK_ALPHA * (1 - (t - 0.35) / 0.65) ** 1.6)
        od.line([(x, 0), (x, TARGET_H)], fill=(6, 18, 10, max(0, alpha)))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")

    # 3) 标题文字
    draw = ImageDraw.Draw(canvas)
    margin_x, margin_y = 46, 44
    max_text_w = int(TARGET_W * 0.62)

    # 字号自适应：标题越长字越小，保证最多 3 行且末行不太短
    for size in (52, 46, 40, 34, 30, 28, 26, 22):
        font = load_font(size)
        lines = wrap_balanced(title, font, max_text_w, draw, max_lines=3)
        if len(lines) <= 3:
            break

    line_h = int(size * 1.42)
    total_h = line_h * len(lines)
    y = (TARGET_H - total_h) // 2 + 4

    # 标题下方加一条主题色短横
    bar_h = 4
    bar_w = 56

    for line in lines:
        # 描边提升可读性（细描边，不糊）
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            draw.text((margin_x + dx, y + dy), line, font=font, fill=(0, 0, 0))
        draw.text((margin_x, y), line, font=font, fill=(255, 255, 255))
        y += line_h

    # 底部主题色条
    draw.rectangle([margin_x, min(y + 10, TARGET_H - 30),
                    margin_x + bar_w, min(y + 10 + bar_h, TARGET_H - 26)],
                   fill=accent)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    canvas.save(out_path, "PNG", optimize=True)
    return {"ok": True, "path": os.path.abspath(out_path),
            "width": TARGET_W, "height": TARGET_H,
            "lines": len(lines), "font_size": size,
            "bytes": os.path.getsize(out_path)}


def fallback_solid(title, out_path, rgb=(26, 109, 60)):
    """ComfyUI 不可用时的降级：纯色底 + 标题（比原来的纯色块多了字）"""
    from PIL import Image
    tmp = out_path + ".solid.png"
    Image.new("RGB", (GEN_W, GEN_H), rgb).save(tmp)
    r = compose(tmp, title, out_path, accent=(255, 255, 255))
    try:
        os.remove(tmp)
    except Exception:
        pass
    r["fallback"] = True
    return r


def main():
    ap = argparse.ArgumentParser(description="封面生成（AI 背景 + 标题文字）")
    ap.add_argument("--title", required=True, help="文章标题（会印在封面上）")
    ap.add_argument("--out", default=os.path.join(OUT, "cover.png"))
    ap.add_argument("--prompt", default="", help="自定义英文画面描述")
    ap.add_argument("--seed", type=int, default=-1)
    ap.add_argument("--no-ai", action="store_true", help="不调 ComfyUI，直接纯色+文字")
    ap.add_argument("--accent", default="#1a6d3c")
    a = ap.parse_args()

    accent = tuple(int(a.accent[i:i + 2], 16) for i in (1, 3, 5))

    if a.no_ai or not comfy_alive():
        if not a.no_ai:
            log("ComfyUI 不可用，降级为纯色+标题")
        r = fallback_solid(a.title, a.out, accent)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0

    prompt = build_prompt(a.title, a.prompt or None)
    log(f"prompt: {prompt[:90]}…")
    try:
        bg, secs = gen_comfy(prompt, a.seed)
        log(f"ComfyUI 出图 {secs}s → {bg}")
        r = compose(bg, a.title, a.out, accent)
        r["ai_generated"] = True
        r["gen_seconds"] = secs
        r["prompt"] = prompt
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:
        log(f"AI 出图失败（{type(e).__name__}: {e}），降级为纯色+标题")
        r = fallback_solid(a.title, a.out, accent)
        r["ai_error"] = f"{type(e).__name__}: {e}"
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0


if __name__ == "__main__":
    sys.exit(main())
