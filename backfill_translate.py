"""专项补译脚本：补翻已有条目的 title_zh/summary_zh（translate_a 被封时回退为英文原文的）。
用法: python3 backfill_translate.py [--hymt3] [日期，默认今天]
按内容判断是否未译：英文原文非空且译文里无中文字符即需补翻。
教训（2026-12-01）：不要用 zh == en 判断——fetch_news 会先去掉 "Continue reading..." 尾巴，
回退的英文译文与原文对不上，相等判断会把 5 条漏掉（见 _needs_translation）。
复用 fetch_news.translate_batch（带缓存），不会改动其他字段和条目顺序。
--hymt3：先用 6ix9ine 的本地 Hy-MT3 翻译（经 SSH 隧道），再用 Google 兜底；
         隧道建不起来时自动只用 Google，不会比今天差。
输出末尾打印 BACKFILL_RESULT changed|unchanged，供定时任务判断是否需要二次推送。
"""
import json, os, re, sys, datetime, subprocess, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_news import translate_batch, strip_boilerplate_en

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
HYMT3_TUNNEL_PORT = 18080


def start_hymt3_tunnel(port=HYMT3_TUNNEL_PORT):
    """启动到 6ix9ine llama-server 的 SSH 隧道。成功返回 (proc, base_url)，失败返回 (None, None)。"""
    proc = subprocess.Popen(
        ["ssh", "-F", "/home/hatch/.ssh/config", "-N", "-L",
         f"{port}:127.0.0.1:8080", "muse@6ix9ine"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(30):
        try:
            with urllib.request.urlopen(base + "/health", timeout=2) as r:
                if b'"status":"ok"' in r.read():
                    return proc, base
        except Exception:
            pass
        time.sleep(1)
    proc.kill()
    return None, None


def _is_translated(it, field_en, field_zh):
    en = it.get(field_en) or ""
    zh = it.get(field_zh) or ""
    return bool(zh) and zh != en and zh != strip_boilerplate_en(en)


def _needs_translation(it, field_en, field_zh):
    """按内容判断是否需补翻：英文原文非空且译文里无中文字符。
    不用 zh == en——fetch_news 的套话清理会改动回退值（2026-12-01 漏 5 条的教训）。"""
    en = it.get(field_en) or ""
    zh = it.get(field_zh) or ""
    return bool(en) and not re.search(r"[\u4e00-\u9fff]", zh)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    use_hymt3 = "--hymt3" in sys.argv[1:]
    day = args[0] if args else datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    path = os.path.join(DATA_DIR, f"{day}.json")
    items = json.load(open(path, encoding="utf-8"))
    if isinstance(items, dict):
        items = items.get("items", [])

    todo_titles = [(i, it) for i, it in enumerate(items) if _needs_translation(it, "title_en", "title_zh")]
    todo_summ = [(i, it) for i, it in enumerate(items) if _needs_translation(it, "summary_en", "summary_zh")]

    print(f"{day}: items={len(items)} untranslated_titles={len(todo_titles)} untranslated_summaries={len(todo_summ)}")
    if not todo_titles and not todo_summ:
        print("nothing to do")
        print("BACKFILL_RESULT unchanged")
        return

    backends = ("google",)
    hymt3_url = None
    tunnel = None
    if use_hymt3:
        tunnel, hymt3_url = start_hymt3_tunnel()
        if hymt3_url:
            backends = ("hymt3", "google")
            print(f"hymt3 tunnel up: {hymt3_url}")
        else:
            print("hymt3 tunnel failed, google only")

    try:
        if todo_titles:
            zh_titles = translate_batch([it["title_en"] for _, it in todo_titles],
                                        backends=backends, hymt3_url=hymt3_url)
            for (i, _), zh in zip(todo_titles, zh_titles):
                items[i]["title_zh"] = zh
        if todo_summ:
            zh_summ = translate_batch([it["summary_en"] for _, it in todo_summ],
                                      backends=backends, hymt3_url=hymt3_url)
            for (i, _), zh in zip(todo_summ, zh_summ):
                items[i]["summary_zh"] = zh
    finally:
        if tunnel is not None:
            tunnel.kill()

    real_t = sum(1 for i, _ in todo_titles if _is_translated(items[i], "title_en", "title_zh"))
    real_s = sum(1 for i, _ in todo_summ if _is_translated(items[i], "summary_en", "summary_zh"))
    json.dump(items, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    print("saved", path)
    print(f"translated: {real_t} titles, {real_s} summaries")
    print("BACKFILL_RESULT", "changed" if (real_t or real_s) else "unchanged")

    # 快速自检：仍未翻译的（API 又被封时）
    left_t = sum(1 for it in items if _needs_translation(it, "title_en", "title_zh"))
    left_s = sum(1 for it in items if _needs_translation(it, "summary_en", "summary_zh"))
    print("still untranslated titles:", left_t)
    print("still untranslated summaries:", left_s)


if __name__ == "__main__":
    main()
