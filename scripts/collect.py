#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RSS 选题采集 —— 自动给选题池补货
=================================
作用：从公开 RSS 抓取内容，按相关度打分，把高分条目写进 topics.json。

打分逻辑（实测过的版本，见 dsh AGENTS.md「选题打分」）：
    相关度(0-40) + 时效性(0-20) + 具体性(0-20) + 差异度(0-20)
但**有相关性门控**：相关度 < 10 时总分乘以 relevance/20 压分。
原因：无关内容能靠「时效性 20 + 差异度 20」白拿 40 分，混进池子。

用法：
    python scripts/collect.py                 # 抓一次，补 3 条进池
    python scripts/collect.py --dry-run       # 只看候选，不写池
    python scripts/collect.py --max-add 5     # 最多加 5 条
    python scripts/collect.py --min-score 45  # 提高门槛

配了 cron/定时后可以每天跑。默认源在 DEFAULT_FEEDS，可自行增删。
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from difflib import SequenceMatcher

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
TOPICS = os.path.join(PROJECT, "topics.json")

# 配置读取（config.json → 选题采集 组）
try:
    sys.path.insert(0, HERE)
    from config import cfg as _cfg
except Exception:
    def _cfg(p, d=None):
        return d

# 关键词表：公众号运营 + 自动化 + AI 工具。
# 标题命中权重 ×2，摘要命中 ×0.5（见 score_item 注释）。
#
# 权重设计原则（2026-11-22 实测调整）：
#   公众号运营类 > 自动化类 > AI工具类 > 通用技术类
#   实测教训：把 agent 设成 10 时，掘金的「Agent开发」系列霸榜占 9/10 条，
#   因为该系列每篇标题都含 agent + 数字。降到 4 后恢复正常分布。
KEYWORDS = {
    # 公众号/自媒体运营（核心，最高权重）
    "公众号": 20, "订阅号": 18, "服务号": 14, "自媒体": 16, "私域": 14,
    "排版": 16, "涨粉": 14, "粉丝": 10, "群发": 14, "留言": 10,
    "内容创作": 12, "创作者": 8, "选题": 12, "标题党": 10,
    # 自动化/工作流（次高）
    "自动化": 15, "工作流": 14, "n8n": 20, "zapier": 12, "低代码": 12,
    "定时任务": 12, "脚本": 8, "爬虫": 6,
    # 接口/开发相关
    "接口": 12, "权限": 10, "白名单": 8, "微信": 10,
    "api": 8, "token": 6, "小程序": 8,
    # AI 工具（中等，别让它霸榜）
    "提示词": 12, "prompt": 10, "ai写作": 14, "deepseek": 8,
    "chatgpt": 8, "大模型": 6, "llm": 5, "agent": 4, "claude": 5,
    # 通用技术（低权重，只作辅助）
    "教程": 6, "踩坑": 8, "实测": 8, "复盘": 6,
    "效率": 8, "工具": 5, "开源": 5, "python": 5,
}

# 明确排除的主题词 —— 标题命中直接丢弃，不进入打分。
# 原因：Hacker News / Solidot 等综合源会推荐大量科研、政治、娱乐圈内容，
# 靠调关键词权重挡不住，必须黑名单硬过滤。
EXCLUDE_PATTERNS = [
    r"发现.{0,10}(星系|行星|光年|黑洞|恒星)",
    r"(物理学|量子|粒子|引力波|天文)",
    r"(医院|患者|临床|药物|疾病|癌)",
    r"(裁员|失业率|罢工|选举|总统|议会|政府|法院|判决)",
    r"(股票|股价|财报|市值|融资|估值|IPO)",
    r"(足球|篮球|世界杯|奥运|冠军赛)",
    r"(电影|票房|明星|综艺|演唱会)",
    r"(旅游|徒步|自驾|餐厅|美食|菜谱|酒店|民宿)",
    r"(游戏|手游|电竞|Steam|主机)",
]

# 公开 RSS 源。已实测可用性（2026-11-22）：
#   少数派 ✓10条  阮一峰 ✓3条  掘金 ✓20条  GitHub Trending ✓16条
#   36氪 ✗XML损坏  V2EX ✗  InfoQ ✗403  虎嗅 ✗超时
DEFAULT_FEEDS = [
    {"name": "少数派", "url": "https://sspai.com/feed", "weight": 1.0},
    {"name": "阮一峰周刊", "url": "https://www.ruanyifeng.com/blog/atom.xml", "weight": 1.2},
    {"name": "掘金", "url": "https://juejin.cn/rss", "weight": 0.9},
    {"name": "GitHub趋势", "url": "https://mshibanami.github.io/GitHubTrendingRSS/daily/all.xml", "weight": 0.8},
]

# ---------- 用 config.json 覆盖上面的默认值 ----------
# 你改 config.json 的「选题采集.源」和「选题采集.关键词」即可，
# 不用碰这里的代码。配置里没写的项，会沿用上面的内置默认。
_cfg_feeds = _cfg("选题采集.源", None)
if isinstance(_cfg_feeds, list) and _cfg_feeds:
    _converted = []
    for f in _cfg_feeds:
        if not isinstance(f, dict):
            continue
        url = f.get("地址") or f.get("url")
        if not url:
            continue
        _converted.append({
            "name": f.get("名称") or f.get("name") or url,
            "url": url,
            "weight": float(f.get("权重") or f.get("weight") or 1.0),
        })
    if _converted:
        DEFAULT_FEEDS = _converted

_cfg_kw = _cfg("选题采集.关键词", None)
if isinstance(_cfg_kw, dict) and _cfg_kw:
    # 配置里有词就完全替换内置关键词表，避免权重被代码里的旧值干扰
    KEYWORDS = {str(k): float(v) for k, v in _cfg_kw.items()}

# ---------- 选题范围：人填的「这个号写什么方向」 ----------
# 为什么单独一组而不是往「关键词」里塞：
#   关键词是打分用的权重表（越多越杂），范围是硬约束（不在范围内直接丢）。
#   两者语义不同，混在一起会被权重计算稀释掉。
SCOPE = {
    "enabled": bool(_cfg("选题范围.启用", False)),
    "direction": str(_cfg("选题范围.方向", "") or "").strip(),
    "must": [str(x).strip() for x in (_cfg("选题范围.必须要有的词", []) or []) if str(x).strip()],
    "deny": [str(x).strip() for x in (_cfg("选题范围.不要的词", []) or []) if str(x).strip()],
    "min_rel": float(_cfg("选题范围.最低相关分", 25) or 25),
}


def scope_check(item):
    """
    范围过滤。返回 (是否通过, 原因)。

    顺序很重要：先看黑名单（命中就丢，不给解释机会），再看白名单，
    最后看相关分。这样一个明显跑题的题不会因为措辞凑巧而混进来。
    """
    if not SCOPE["enabled"]:
        return True, ""

    title = (item.get("title") or "")
    summary = (item.get("summary") or "")
    text = title + " " + summary
    text_l = text.lower()

    # 1) 不要的词：标题命中优先判死（摘要里出现可能只是顺带提到）
    for w in SCOPE["deny"]:
        if w.lower() in title.lower():
            return False, f"标题含「{w}」"
    for w in SCOPE["deny"]:
        if w.lower() in text_l:
            return False, f"含「{w}」"

    # 2) 必须要有的词：至少命中一个
    if SCOPE["must"]:
        hit = [w for w in SCOPE["must"] if w.lower() in text_l]
        if not hit:
            return False, "没命中必含词（" + "/".join(SCOPE["must"][:4]) + "）"

    return True, ""


def apply_scored_scope(scored):
    """对已打分的候选做范围过滤 + 相关分硬门槛"""
    kept, dropped = [], []
    for it in scored:
        ok, why = scope_check(it)
        if not ok:
            dropped.append({"title": it["title"], "reason": why})
            continue
        rel = float((it.get("breakdown") or {}).get("rel") or 0)
        if SCOPE["enabled"] and rel < SCOPE["min_rel"]:
            dropped.append({"title": it["title"], "reason": f"相关度 {rel} < 门槛 {SCOPE['min_rel']}"})
            continue
        kept.append(it)
    return kept, dropped


UA = "MPTopicCollector/1.0 (+personal automation; respects robots.txt)"


def log(m):
    print(f"[collect] {m}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------ 抓取
def fetch(url, timeout=20, retries=2):
    """抓 RSS。失败不抛，返回 None 让上层跳过这个源。"""
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            if attempt == retries:
                log(f"  抓取失败 {url}: {type(e).__name__}")
                return None
            time.sleep(2 ** attempt)


def parse_feed(raw, source, weight):
    """
    兼容 RSS 2.0 与 Atom。

    实测（2026-11-22）：36氪等站的 RSS 含 XML 非法字符（控制字符 / 未转义 &），
    标准解析器直接抛 not well-formed。这里先清洗再解析，失败则用正则兜底。
    """
    items = []

    # 清洗：去掉 XML 1.0 不允许的控制字符
    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    # 修未转义的 & （已经被转义的 &amp; 不动）
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)

    root = None
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        # 兜底：按 <item> 或 <entry> 块用正则抠
        log(f"  {source} 标准解析失败({e})，尝试正则兜底")
        return _parse_fallback(text, source, weight)

    def txt(el, tag):
        n = el.find(tag)
        return (n.text or "").strip() if n is not None and n.text else ""

    # RSS 2.0
    for it in root.iter("item"):
        items.append({
            "title": txt(it, "title"),
            "link": txt(it, "link"),
            "summary": re.sub(r"<[^>]+>", "", txt(it, "description"))[:500],
            "published": txt(it, "pubDate"),
            "source": source,
            "source_weight": weight,
        })

    # Atom
    A = "{http://www.w3.org/2005/Atom}"
    for it in root.iter(f"{A}entry"):
        link = ""
        for ln in it.findall(f"{A}link"):
            if ln.get("rel") in (None, "alternate"):
                link = ln.get("href", "")
                break
        items.append({
            "title": txt(it, f"{A}title"),
            "link": link,
            "summary": re.sub(r"<[^>]+>", "", txt(it, f"{A}summary"))[:500],
            "published": txt(it, f"{A}updated"),
            "source": source,
            "source_weight": weight,
        })

    return [i for i in items if i["title"] and len(i["title"]) > 5]


def _parse_fallback(text, source, weight):
    """正则兜底解析：适用于结构损坏但仍含 title/link 的 feed"""
    items = []
    blocks = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", text, re.S | re.I)
    for b in blocks:
        tm = re.search(r"<title[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", b, re.S | re.I)
        lm = re.search(r"<link[^>]*href=[\"']([^\"']+)[\"']", b, re.I) or \
             re.search(r"<link[^>]*>(.*?)</link>", b, re.S | re.I)
        dm = re.search(r"<(?:description|summary)[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</(?:description|summary)>",
                       b, re.S | re.I)
        pm = re.search(r"<(?:pubDate|published|updated)[^>]*>(.*?)</", b, re.S | re.I)
        title = re.sub(r"<[^>]+>", "", tm.group(1)).strip() if tm else ""
        if not title or len(title) <= 5:
            continue
        items.append({
            "title": title,
            "link": (lm.group(1) if lm else "").strip(),
            "summary": re.sub(r"<[^>]+>", "", dm.group(1))[:500] if dm else "",
            "published": (pm.group(1) if pm else "").strip(),
            "source": source,
            "source_weight": weight,
        })
    log(f"    兜底解析出 {len(items)} 条")
    return items


def parse_date(s):
    if not s:
        return None
    for f in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z",
              "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ",
              "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.strptime(s.strip(), f)
            return d if d.tzinfo else d.replace(tzinfo=CST)
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ 打分
def is_excluded(title):
    """黑名单过滤：标题命中排除模式就整个丢弃，不给打分机会"""
    for pat in EXCLUDE_PATTERNS:
        if re.search(pat, title, re.I):
            return pat
    return None


def score_item(item, existing_titles):
    """
    打分。

    实测教训（2026-11-22）：RSS 摘要里常混站点通用模板文字
    （如少数派每条都带「Matrix是少数派的写作社区」），
    导致「写作」「个人」被误命中，相关度凑到 10 刚好过门控，
    结果把「徒步旅行指南」收进了选题池。

    修法：
      1. 标题命中的权重 ×2，摘要命中的权重 ×0.5
         —— 标题才代表内容主题，摘要是噪声重灾区
      2. 门控阈值从 10 提到 15
      3. 相关度上限仍是 40
    """
    title_l = item["title"].lower()
    summary_l = (item.get("summary") or "").lower()

    # 相关度：标题命中加权，摘要命中减权
    rel = 0.0
    for kw, w in KEYWORDS.items():
        k = kw.lower()
        if k in title_l:
            rel += w * 2.0      # 标题命中，权重加倍
        elif k in summary_l:
            rel += w * 0.5      # 摘要命中，权重减半
    relevance = min(40.0, rel * item.get("source_weight", 1.0))

    # 时效性：7 天内满分，30 天外归零
    dt = parse_date(item.get("published", ""))
    if dt:
        age = (datetime.now(CST) - dt).total_seconds() / 86400
        freshness = max(0.0, min(20.0, 20.0 * (30 - age) / 23))
    else:
        freshness = 5.0

    # 具体性：有数字/版本号/可写性词
    full = title_l + " " + summary_l
    spec = 0.0
    if re.search(r"\d", item["title"]):
        spec += 8
    if re.search(r"v?\d+\.\d+", full):
        spec += 6
    if any(t in full for t in ("教程", "踩坑", "实测", "对比", "复盘", "方案", "指南")):
        spec += 6
    specificity = min(20.0, spec)

    # 差异度：与池里已有选题越不像越高
    max_sim = 0.0
    for t in existing_titles:
        max_sim = max(max_sim, SequenceMatcher(None, item["title"], t).ratio())
    diversity = max(0.0, 20.0 * (1 - max_sim))

    total = relevance + freshness + specificity + diversity

    # 相关性门控：阈值 15（原 10 太低，模板文字就能凑到）
    #
    # 2026-11-26 改：开了「选题范围」时，这道门交出去。
    # 原问题是两道硬门串联：
    #   第一道 rel<15 直接判 gated → 第 451 行被丢弃
    #   第二道 score>=40 → 又被丢弃
    # 结果范围过滤根本看不到候选，用户填了范围也没效果。
    # 所以范围启用时这里只标记不压制，让范围做真正的筛选。
    gated = relevance < 15
    if gated and not SCOPE["enabled"]:
        total *= relevance / 25.0

    return {
        "score": round(total, 1),
        "breakdown": {"rel": round(relevance, 1), "fresh": round(freshness, 1),
                      "spec": round(specificity, 1), "div": round(diversity, 1)},
        "gated": gated,
    }


# ------------------------------------------------------------------ 选题池
def load_topics():
    if not os.path.exists(TOPICS):
        return []
    try:
        with open(TOPICS, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log(f"topics.json 解析失败：{e}，按空池处理（不覆盖原文件）")
        return []


def save_topics(items):
    tmp = TOPICS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, TOPICS)


def next_id(items):
    nums = [int(m.group(1)) for t in items
            if (m := re.match(r"t(\d+)$", str(t.get("id", ""))))]
    return f"t{(max(nums) + 1) if nums else 1:03d}"


# ------------------------------------------------------------------ 主流程
def main():
    ap = argparse.ArgumentParser(description="RSS 选题采集")
    ap.add_argument("--max-add", type=int,
                    default=int(_cfg("选题采集.每次最多加几条", 3)),
                    help="本次最多加几条（默认读 config.json 选题采集.每次最多加几条）")
    ap.add_argument("--min-score", type=float,
                    default=float(_cfg("选题采集.最低分数", 40)),
                    help="分数门槛（默认读 config.json 选题采集.最低分数）")
    ap.add_argument("--dry-run", action="store_true", help="只看不写")
    ap.add_argument("--feeds", default="", help="自定义 RSS 列表文件(JSON)")
    a = ap.parse_args()

    feeds = DEFAULT_FEEDS
    if a.feeds and os.path.exists(a.feeds):
        feeds = json.load(open(a.feeds, encoding="utf-8"))

    topics = load_topics()
    existing = [t.get("topic", "") for t in topics]
    used_urls = {t.get("source_url") for t in topics if t.get("source_url")}

    log(f"池内现有 {len(topics)} 条，抓取 {len(feeds)} 个源…")

    candidates = []
    excluded = 0
    for f in feeds:
        log(f"  {f['name']} …")
        raw = fetch(f["url"])
        if not raw:
            continue
        items = parse_feed(raw, f["name"], f.get("weight", 1.0))
        log(f"    {len(items)} 条")
        for it in items:
            if it.get("link") and it["link"] in used_urls:
                continue   # 已在池里
            # 黑名单先过：命中直接丢，不进打分
            if is_excluded(it["title"]):
                excluded += 1
                continue
            s = score_item(it, existing)
            # 开范围时：不按 gated 一票否决，也不要求 score 够高 ——
            # 让候选进到 apply_scored_scope() 由范围规则决定去留。
            # 否则范围过滤形同虚设（前面就被砍光了）。
            if SCOPE["enabled"]:
                it.update(s)
                candidates.append(it)
            elif s["score"] >= a.min_score and not s["gated"]:
                it.update(s)
                candidates.append(it)
        time.sleep(1)   # 频控，别把人家站打死

    if excluded:
        log(f"黑名单过滤掉 {excluded} 条（科研/时政/娱乐/旅游等无关主题）")

    # 选题范围过滤（人填的方向约束）
    scope_dropped = []
    if SCOPE["enabled"]:
        before = len(candidates)
        candidates, scope_dropped = apply_scored_scope(candidates)
        log(f"选题范围过滤掉 {before - len(candidates)} 条"
            + (f"（方向：{SCOPE['direction']}）" if SCOPE["direction"] else ""))

    # 去重 + 排序，并做来源分散
    # 实测教训（2026-11-22）：单一来源的系列文章会霸榜
    # （掘金「Agent开发」系列一次占了 10 条里的 9 条）。
    # 这里限制「同源最多 2 条」，让池子保持多样性。
    seen, uniq = set(), []
    per_source = {}
    MAX_PER_SOURCE = 2

    for c in sorted(candidates, key=lambda x: -x["score"]):
        k = c["title"].strip()
        if k in seen:
            continue
        src = c.get("source", "")
        if per_source.get(src, 0) >= MAX_PER_SOURCE:
            continue
        seen.add(k)
        per_source[src] = per_source.get(src, 0) + 1
        uniq.append(c)

    log(f"合格候选 {len(uniq)} 条（>={a.min_score} 分，同源最多 {MAX_PER_SOURCE} 条）")

    if a.dry_run:
        print(json.dumps({
            "ok": True, "dry_run": True,
            "candidates": [{"title": c["title"], "score": c["score"],
                            "breakdown": c["breakdown"], "source": c["source"]}
                           for c in uniq[:10]],
            "would_add": min(len(uniq), a.max_add),
            "scope": {
                "enabled": SCOPE["enabled"],
                "direction": SCOPE["direction"],
                "min_rel": SCOPE["min_rel"],
                "dropped": scope_dropped[:8],
            },
        }, ensure_ascii=False, indent=2))
        return 0

    added = []
    for c in uniq[:a.max_add]:
        tid = next_id(topics)
        topics.append({
            "id": tid,
            "topic": c["title"],
            "angle": "",                    # 故意留空，逼你填自己的角度
            "used": False,
            "source": c.get("source", ""),
            "source_url": c.get("link", ""),
            "score": c["score"],
            "ref_notes": (c.get("summary") or "")[:300],
            "added_at": datetime.now(CST).isoformat(),
            "origin": "rss",
        })
        added.append({"id": tid, "title": c["title"], "score": c["score"]})

    if added:
        save_topics(topics)

    print(json.dumps({
        "ok": True,
        "candidates_found": len(uniq),
        "added": added,
        "pool_total": len(topics),
        "pool_pending": len([t for t in topics if not t.get("used")]),
        "note": "angle 字段留空是故意的：必须人工填「我的角度」，否则写出来是大路货",
        "top5": [{"title": c["title"], "score": c["score"]} for c in uniq[:5]],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
