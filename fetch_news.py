#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
亚洲新闻中文速览 - 每日抓取脚本
抓取 13 家国际媒体 RSS -> 过滤亚洲新闻 -> 翻译成中文 -> 生成 data/YYYY-MM-DD.json
纯标准库，无第三方依赖，适合 cron 每日运行。
"""
import urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET
import json, re, os, sys, time, hashlib, html
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
CACHE_FILE = os.path.join(DATA_DIR, ".translate_cache.json")
TZ_SH = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

SOURCES = [
    ("CNN", "CNN", "http://rss.cnn.com/rss/edition.rss"),
    ("The New York Times", "纽约时报", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml"),
    ("The Washington Post", "华盛顿邮报", "https://feeds.washingtonpost.com/rss/world"),
    ("The Wall Street Journal", "华尔街日报", "https://feeds.a.dj.com/rss/RSSWorldNews.xml"),
    ("Fox News", "福克斯新闻", "https://moxie.foxnews.com/google-publisher/world.xml"),
    ("NBC News", "NBC新闻", "https://feeds.nbcnews.com/nbcnews/public/world"),
    ("ABC News", "ABC新闻", "https://abcnews.com/abcnews/internationalheadlines"),
    ("CBS News", "CBS新闻", "https://www.cbsnews.com/latest/rss/world"),
    ("NPR", "NPR", "https://feeds.npr.org/1004/rss.xml"),
    ("BBC News", "BBC", "https://feeds.bbci.co.uk/news/world/asia/rss.xml"),
    ("The Guardian", "卫报", "https://www.theguardian.com/world/rss"),
    ("Financial Times", "金融时报", "https://www.ft.com/rss/world"),
    ("Euronews", "欧洲新闻", "https://www.euronews.com/rss?level=theme&name=news"),
]

# 不再收录的条目（2026-11-16 用户要求删除）：CNN 这条购物应用恶意软件报道
# 会被源站每天重新推送，去重只认当日文件所以每天都会回到顶部
BLOCKED_URLS = {"https://cnn.it/40OSomK"}
BLOCKED_TITLE_SUBSTRS = ("Chinese shopping app malware",)

# 亚洲关键词（标题+摘要命中其一即收录）
ASIA_KW = [
    "china", "chinese", "beijing", "shanghai", "shenzhen", "guangzhou", "wuhan",
    "taiwan", "taipei", "hong kong", "macau", "xinjiang", "tibet", "xi jinping",
    "japan", "japanese", "tokyo", "osaka", "kyoto",
    "korea", "seoul", "pyongyang", "busan", "kim jong",
    "india", "indian", "delhi", "mumbai", "modi", "kolkata", "bangalore",
    "pakistan", "islamabad", "karachi", "bangladesh", "dhaka",
    "vietnam", "hanoi", "ho chi minh", "thailand", "bangkok",
    "philippines", "manila", "indonesia", "jakarta", "bali",
    "malaysia", "kuala lumpur", "singapore", "myanmar", "burma", "yangon",
    "cambodia", "phnom penh", "laos", "mongolia", "ulaanbaatar",
    "nepal", "kathmandu", "sri lanka", "colombo", "bhutan", "maldives",
    "kazakhstan", "uzbekistan", "central asia",
    "asia", "asian", "asean", "apec", "indo-pacific", "pacific",
    "south china sea", "east china sea", "taiwan strait",
    "everest", "himalaya",
]

VIDEO_HINTS = ["/video", "/videos/", "watch:", "| video", "(video)", "video:"]


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def strip_html(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def truncate_at_sentence(text, limit=600):
    """Truncate to at most `limit` chars, ending at a sentence boundary.

    Prefer the last sentence end (. ! ?) inside the first `limit` chars.
    Fall back to the last space (if the result stays >400 chars).
    Hard-cut at `limit` only as a last resort.
    """
    if len(text) < limit:
        return text
    head = text[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", head)]
    if ends:
        return head[:ends[-1]].rstrip()
    sp = head.rfind(" ")
    if sp > 400:
        return head[:sp].rstrip()
    return head.rstrip()


def is_video(title, desc, link):
    blob = f"{title} {desc} {link}".lower()
    return any(h in blob for h in VIDEO_HINTS)


def is_asia(title, desc):
    blob = f"{title} {desc}".lower()
    return any(k in blob for k in ASIA_KW)


def find_image(item):
    """按优先级提取图片 URL"""
    ns = {"media": "http://search.yahoo.com/mrss/"}
    for mc in item.findall("media:content", ns):
        t = (mc.get("type") or "") + (mc.get("medium") or "")
        if "video" in t:
            continue
        u = mc.get("url")
        if u:
            return u
    for mt in item.findall("media:thumbnail", ns):
        u = mt.get("url")
        if u:
            return u
    for enc in item.findall("enclosure"):
        t = enc.get("type") or ""
        u = enc.get("url") or ""
        if t.startswith("image") or re.search(r"\.(jpe?g|png|webp)(\?|$)", u, re.I):
            return u
    return ""


def parse_pubdate(s):
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s.strip()[:25], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            continue
    return None


def parse_feed(xml_bytes, src_en, src_zh):
    """解析 RSS2.0 / Atom，返回条目列表"""
    items = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception as e:
        print(f"  [parse fail] {src_en}: {e}", flush=True)
        return items
    tag = root.tag.lower()
    if tag.endswith("rss") or root.find("channel") is not None:
        for it in root.findall("./channel/item"):
            title = strip_html(it.findtext("title") or "")
            desc = strip_html(it.findtext("description") or "")
            link = (it.findtext("link") or "").strip()
            pub = parse_pubdate(it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date") or "")
            items.append((title, desc, link, pub, find_image(it)))
    elif tag.endswith("feed"):  # Atom
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in root.findall("a:entry", ns):
            title = strip_html(e.findtext("a:title", "", ns))
            desc = strip_html(e.findtext("a:summary", "", ns) or e.findtext("a:content", "", ns))
            link = ""
            for l in e.findall("a:link", ns):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href") or ""
                    break
            pub = parse_pubdate(e.findtext("a:updated", "", ns) or e.findtext("a:published", "", ns))
            img = ""
            for l in e.findall("a:link", ns):
                if (l.get("rel") == "enclosure") and (l.get("type") or "").startswith("image"):
                    img = l.get("href") or ""
            items.append((title, desc, link, pub, img))
    out = []
    for title, desc, link, pub, img in items:
        if not title or not link:
            continue
        if is_video(title, desc, link):
            continue
        if not is_asia(title, desc):
            continue
        out.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "source_en": src_en, "source_zh": src_zh,
            "title_en": title, "summary_en": truncate_at_sentence(desc),
            "url": link, "image": img,
            "published": (pub or datetime.now(timezone.utc)).isoformat(),
        })
    return out


# ---------- 翻译 ----------
def load_cache():
    try:
        return json.load(open(CACHE_FILE, encoding="utf-8"))
    except Exception:
        return {}


def save_cache(c):
    os.makedirs(DATA_DIR, exist_ok=True)
    json.dump(c, open(CACHE_FILE, "w", encoding="utf-8"), ensure_ascii=False)


# ---------- Hy-MT3 本地翻译（6ix9ine llama-server） ----------
# 试跑结论（2026-11-29，59 条，见 hymt3_trial_report_2026-11-29.md）：可用，但不能裸接。
# 接入方式：Hy-MT3 → Google → 英文原文。默认只用 Google（07:19 抓取保持快速）；
# 补译脚本用 backends=("hymt3", "google")。
HYMT3_MODEL = "Hy-MT3-1.8B"
HYMT3_PROMPT = "将以下文本翻译成中文,注意只需要输出翻译后的结果,不要额外解释:\n\n{text}"
HYMT3_TIMEOUT = 180

# 已知人名/机构名正确译法（试跑发现 Hy-MT3 译错的）。英文名 -> {"zh": 正确中文, "wrong": [已知的错误译法]}
NAME_DICT = {
    "Puma Shen": {"zh": "沈伯洋", "wrong": ["普玛·申", "普马·申", "普玛", "普马"]},
    "Rui Takahashi": {"zh": "高桥蓝", "wrong": ["高桥瑞"]},
    "China Renaissance": {"zh": "华兴资本", "wrong": ["中国复兴"]},
    "Bangkok": {"zh": "曼谷", "wrong": ["巴吞巴机场", "巴吞巴"]},
}

# 英文原文末尾的套话（翻之前去掉；Google 也受益）。只去结尾的。
BOILERPLATE_EN = [
    r"\s*Continue reading\.+\s*$",
    r"\s*Continue reading\s*$",
    r"\s*Read more\.+\s*$",
    r"\s*Read more\s*$",
]
# 中文输出末尾的套话残留（翻之后再清一道）
BOILERPLATE_ZH = [
    r"\s*继续阅读\.+\s*$",
    r"\s*继续阅读\s*$",
    r"\s*阅读更多\.+\s*$",
    r"\s*阅读更多\s*$",
]


def strip_boilerplate_en(text):
    s = text or ""
    for pat in BOILERPLATE_EN:
        s = re.sub(pat, "", s, flags=re.I)
    return s.strip()


def strip_boilerplate_zh(text):
    s = text or ""
    for pat in BOILERPLATE_ZH:
        s = re.sub(pat, "", s)
    return s.strip()


def apply_name_corrections(source_en, zh_out):
    """把输出里已知的人名/机构名错误译法换成正确译法（只在原文含该英文名时动手）。"""
    out = zh_out
    for en_name, info in NAME_DICT.items():
        if en_name in (source_en or ""):
            for wrong in sorted(info["wrong"], key=len, reverse=True):
                if wrong and wrong in out:
                    out = out.replace(wrong, info["zh"])
    return out


def hymt3_qa(source_en, zh_out):
    """质检 Hy-MT3 输出。返回 (ok, reason)；ok=False 表示回退到 Google。
    残留英文单词只记日志、不回退：Google 目前被封，回退等于直接变英文原文，
    不如留着带一个英文词的中文译文。"""
    if not zh_out or not zh_out.strip():
        return False, "empty"
    s = zh_out.strip()
    if s.endswith(("…", "...")):
        return False, "truncated"
    en_words = len((source_en or "").split())
    if en_words and len(s) < 0.8 * en_words:
        return False, "too_short"
    if "继续阅读" in s or "阅读更多" in s:
        return False, "boilerplate"
    for en_name, info in NAME_DICT.items():
        if en_name in (source_en or "") and info["zh"] not in s:
            return False, "name_missing:" + en_name
    return True, ""


def hymt3_translate_one(text, base_url, timeout=HYMT3_TIMEOUT):
    """调一次 llama-server 的 /v1/chat/completions。成功返回中文 str，失败返回 None。"""
    payload = {
        "model": HYMT3_MODEL,
        "messages": [{"role": "user", "content": HYMT3_PROMPT.format(text=text)}],
        "temperature": 0.7, "top_p": 0.6, "top_k": 20,
        "repeat_penalty": 1.05, "max_tokens": 1024, "stream": False,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(base_url.rstrip("/") + "/v1/chat/completions",
                                 data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.load(resp)
        content = body["choices"][0]["message"]["content"]
        return (content or "").strip() or None
    except Exception as e:
        print(f"  [hymt3 fail] {e}", flush=True)
        return None


def translate_batch(texts, backends=("google",), hymt3_url=None):
    """批量翻译 en->zh-CN，带缓存。backends 按优先级，如 ("hymt3", "google")。
    顺序：Hy-MT3（带人名纠正+质检，不合格回退）→ Google → 英文原文。
    默认只用 Google（07:19 抓取保持快速）；补译脚本用 ("hymt3", "google")。
    hymt3_url 为 None 时 Hy-MT3 不可用，直接走 Google。"""
    cache = load_cache()
    # 先去套话，再查缓存（缓存键用去套话后的文本）
    clean = [strip_boilerplate_en(t) for t in texts]
    results, todo, todo_idx = {}, [], []
    for i, t in enumerate(clean):
        if not t.strip():
            results[i] = ""
            continue
        key = hashlib.md5(("en|zh|" + t).encode()).hexdigest()
        if key in cache:
            results[i] = cache[key]
        else:
            todo.append(t)
            todo_idx.append((i, key))
    # Hy-MT3 先跑一遍（逐条；连续失败两次则认为后端不可用，剩余直接走 Google）
    google_todo, google_idx = [], []
    if "hymt3" in backends and hymt3_url and todo:
        fails = 0
        for (i, key), t in zip(todo_idx, todo):
            if fails >= 2:
                google_todo.append(t)
                google_idx.append((i, key))
                continue
            raw = hymt3_translate_one(t, hymt3_url)
            if raw is None:
                fails += 1
                if fails >= 2:
                    print("  [hymt3] 后端连续失败，剩余走 Google", flush=True)
                google_todo.append(t)
                google_idx.append((i, key))
                continue
            fails = 0
            out = strip_boilerplate_zh(raw)
            out = apply_name_corrections(t, out)
            ok, reason = hymt3_qa(t, out)
            if not ok:
                print(f"  [hymt3 qa] {reason}，回退 Google：{t[:40]}", flush=True)
                google_todo.append(t)
                google_idx.append((i, key))
                continue
            results[i] = out
            cache[key] = out
    else:
        google_todo, google_idx = todo, todo_idx
    # Google 分批请求，每批最多 8 条
    for b in range(0, len(google_todo), 8):
        chunk = google_todo[b:b + 8]
        params = [("client", "gtx"), ("sl", "en"), ("tl", "zh-CN"), ("dt", "t")]
        qs = urllib.parse.urlencode(params) + "".join("&" + urllib.parse.urlencode({"q": t}) for t in chunk)
        url = "https://translate.googleapis.com/translate_a/single?" + qs
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers=UA)
                d = json.load(urllib.request.urlopen(req, timeout=20))
                # d[0] 是句子列表，按 q 顺序
                sents = ["".join(x[0] for x in s) for s in d[0]]
                # d[0] 结构是 [[ [译文,原文,...], ... ], ...] 每条q对应一段；简单起见按段切分
                # 实际返回：d[0] 为 list of segments，每个 segment 是 list of [trans, orig]
                # 多 q 时 google 会合并，稳妥做法：逐条单独请求回退
                if len(sents) == len(chunk):
                    trans_list = sents
                else:
                    raise ValueError("segment mismatch")
                for (i, key), tr in zip(google_idx[b:b + 8], trans_list):
                    results[i] = tr
                    cache[key] = tr
                break
            except Exception as e:
                if attempt == 2:
                    # 回退：逐条请求
                    for (i, key), t in zip(google_idx[b:b + 8], chunk):
                        try:
                            q2 = urllib.parse.urlencode({"q": t})
                            url2 = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-CN&dt=t&{q2}"
                            req2 = urllib.request.Request(url2, headers=UA)
                            d2 = json.load(urllib.request.urlopen(req2, timeout=20))
                            tr = "".join(x[0] for x in d2[0])
                            results[i] = tr
                            cache[key] = tr
                            time.sleep(0.4)
                        except Exception:
                            results[i] = clean[i]
                        time.sleep(0.3)
                else:
                    time.sleep(2)
        time.sleep(1)
    save_cache(cache)
    return [results.get(i, clean[i]) for i in range(len(texts))]


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    today = datetime.now(TZ_SH).strftime("%Y-%m-%d")
    day_file = os.path.join(DATA_DIR, f"{today}.json")

    # 读入今日已有（多次运行累积去重）
    existing = {}
    if os.path.exists(day_file):
        try:
            for a in json.load(open(day_file, encoding="utf-8")):
                existing[a["id"]] = a
        except Exception:
            pass

    all_new = []
    for src_en, src_zh, url in SOURCES:
        print(f"fetch {src_en} ...", flush=True)
        try:
            xml = fetch(url)
            items = parse_feed(xml, src_en, src_zh)
            print(f"  -> {len(items)} asia items", flush=True)
            all_new.extend(items)
        except Exception as e:
            print(f"  [fetch fail] {src_en}: {e}", flush=True)
        time.sleep(1)

    # 拦截不再收录的条目（链接与标题双重判定）
    all_new = [a for a in all_new
               if a["url"] not in BLOCKED_URLS
               and not any(s.lower() in a["title_en"].lower() for s in BLOCKED_TITLE_SUBSTRS)]

    # 去重
    fresh = [a for a in all_new if a["id"] not in existing]
    print(f"total new: {len(fresh)} (existing {len(existing)})", flush=True)

    # 翻译标题+摘要
    if fresh:
        texts = []
        for a in fresh:
            texts.append(a["title_en"])
            texts.append(a["summary_en"])
        print(f"translating {len(texts)} texts ...", flush=True)
        tr = translate_batch(texts)
        for a, t_zh, s_zh in zip(fresh, tr[0::2], tr[1::2]):
            a["title_zh"] = t_zh
            a["summary_zh"] = s_zh
            existing[a["id"]] = a

    articles = sorted(existing.values(), key=lambda x: x["published"], reverse=True)
    # 站内阅读不跳转外站：入库时去掉原文链接（去重用的 id 已在抓取时算好，不受影响）
    for a in articles:
        a.pop("url", None)
    json.dump(articles, open(day_file, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # 更新日期索引（新日期在前）
    idx_file = os.path.join(DATA_DIR, "index.json")
    idx = []
    if os.path.exists(idx_file):
        try:
            idx = json.load(open(idx_file, encoding="utf-8"))
        except Exception:
            pass
    dates = {d["date"]: d for d in idx}
    dates[today] = {"date": today, "count": len(articles)}
    idx = sorted(dates.values(), key=lambda d: d["date"], reverse=True)
    json.dump(idx, open(idx_file, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"done: {today} 共 {len(articles)} 条", flush=True)


if __name__ == "__main__":
    main()
