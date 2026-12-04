"""ふるさと納税 量くらべ: 楽天市場から返礼品を集め、寄付1万円あたりの量でランキングする。"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from core.qty import parse_quantity
from core.rakuten import Rakuten, RakutenError

TAX_TABLE_YEAR = 2026  # シミュレーターの税制(国税庁 No.1199/No.1410)を確認した年

# 楽天ふるさと納税の公式ジャンル別ランキング(総合ページの「通常ランキング」枠に並べる)
GENRE_RANKINGS = [("meat", "肉"), ("seafood", "海鮮"), ("rice", "お米"), ("fruit", "フルーツ"),
                  ("sweet", "スイーツ"), ("beer", "ビール"), ("sake", "お酒"), ("daily", "日用品"),
                  ("appliance", "家電"), ("travel-coupon", "旅行")]
FURUSATO_SHOP = re.compile(r"^f\d{6}")
PREF = re.compile(r"^(北海道|東京都|京都府|大阪府|.{2,3}県)")


from core.japan import SLUGS, TILES, pref_of  # noqa: E402

def _town(shop: str) -> str:
    """ショップ名「福井県小浜市」→「小浜市」(他サイト検索用)。形が違えばそのまま。"""
    s = re.sub(r"[\(（].*$", "", shop).strip()
    s2 = PREF.sub("", s)
    m = re.match(r"(.{1,8}?[市町村区])(?:$|[\s　_\-])", s2)
    return m.group(1) if m else s  # 楽天ふるさと納税の自治体ショップ(f + 自治体コード)


def _image(it: dict) -> str:
    urls = it.get("mediumImageUrls") or []
    u = urls[0] if urls else ""
    if isinstance(u, dict):  # formatVersion=1 の形でも動くように
        u = u.get("imageUrl", "")
    return re.sub(r"\?_ex=\d+x\d+", "?_ex=240x240", u)


def _is_furusato(it: dict) -> bool:
    return bool(FURUSATO_SHOP.match(it.get("shopCode", ""))) or "ふるさと納税" in it.get("itemName", "")


def rank_category(cat: dict, raw: list[dict], top_n: int) -> dict:
    lo, hi = cat["range"]
    seen, rows, dropped = set(), [], {}

    def drop(reason):
        dropped[reason] = dropped.get(reason, 0) + 1

    for it in raw:
        code = it.get("itemCode")
        if not code or code in seen:
            continue
        seen.add(code)
        name, price = it.get("itemName", ""), it.get("itemPrice") or 0
        if not _is_furusato(it):
            drop("ふるさと納税以外"); continue
        if it.get("availability", 1) != 1:
            drop("在庫なし"); continue
        if any(w in name for w in cat.get("exclude", [])):
            drop("対象外の商品"); continue
        if cat.get("require") and not any(w in name for w in cat["require"]):
            drop("対象外の商品"); continue  # 商品名にカテゴリの言葉が無いもの(別の品)
        if price <= 0:
            continue
        q, evidence = parse_quantity(name, cat["unit_kind"], cat.get("count_units"))
        if q is None:
            drop(evidence); continue
        q *= cat.get("scale", 1)  # 表示単位へ(いくら: kg → g)
        if not (lo <= q <= hi):
            drop("量が範囲外"); continue
        rows.append({
            "code": code,
            "name": re.sub(r"^【ふるさと納税】\s*", "", name).strip(),
            "price": price,
            "qty": round(q, 3),
            "evidence": evidence,
            "per10k": round(q / price * 10000, 3),
            "unit_price": round(price / q),  # 1単位あたりの寄付額
            "shop": it.get("shopName", ""),
            "url": it.get("affiliateUrl") or it.get("itemUrl", ""),
            "portal": "楽天ふるさと納税",
            "town": _town(it.get("shopName", "")),
            "image": _image(it),
            "review_avg": it.get("reviewAverage") or 0,
            "review_count": it.get("reviewCount") or 0,
            "wakeari": "訳あり" in name or "訳アリ" in name,
        })
    rows.sort(key=lambda r: (-r["per10k"], -r["review_count"]))
    # 相場(比較対象すべての中央値)。各商品が相場の何倍の量かを出して「比較サイト」として読めるように
    summary = {}
    if rows:
        per = sorted(r["per10k"] for r in rows)
        up = sorted(r["unit_price"] for r in rows)
        med = per[len(per) // 2]
        summary = {"median_per10k": med, "median_unit_price": up[len(up) // 2],
                   "min_unit_price": up[0], "max_unit_price": up[-1],
                   "towns": len({r["shop"] for r in rows})}
        for r in rows:
            r["vs_median"] = round(r["per10k"] / med, 2) if med else None
    # 人気度 = 比較対象のレビュー件数の合計(カテゴリの並び順に使う)
    popularity = sum(r["review_count"] for r in rows)
    return {"items": rows[:top_n], "candidates": len(seen), "ranked": len(rows), "dropped": dropped,
            "summary": summary, "popularity": popularity}


HISTORY_KEEP_DAYS = 400  # この日数見かけなかった返礼品は履歴から消す(ファイルを太らせない)


def update_history(path: Path, out: dict, today: str) -> None:
    """返礼品ごとに寄付額と内容量の記録を残し、前回から変わったものに印をつける。

    履歴は値が変わった日だけ追記する(毎日同じ値なら増えない)。
    item["change"] = {"price": 旧寄付額, "qty": 旧内容量, "since": 変わる前の記録日, "per10k_pct": 1万円あたりの量の増減%}
    """
    hist = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for cid, r in out.items():
        for it in r.get("items", []):
            h = hist.setdefault(it["code"], {"cat": cid, "first": today, "h": []})
            h["cat"], h["name"], h["last"] = cid, it["name"][:80], today
            h["url"], h["town"] = it["url"], it.get("town") or it.get("shop", "")
            rec = [today, it["price"], it["qty"]]
            if not h["h"] or h["h"][-1][1:] != rec[1:]:
                h["h"].append(rec)
            if len(h["h"]) >= 2:
                d0, p0, q0 = h["h"][-2]
                old = q0 / p0 * 10000 if p0 else 0
                it["change"] = {"price": p0, "qty": q0, "since": d0, "changed": h["h"][-1][0],
                                "per10k_pct": round((it["per10k"] / old - 1) * 100) if old else None}
    cut = (datetime.fromisoformat(today) - timedelta(days=HISTORY_KEEP_DAYS)).date().isoformat()
    hist = {k: v for k, v in hist.items() if v.get("last", today) >= cut}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(hist, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def fetch(cfg: dict) -> dict:
    f = cfg["fetch"]
    api = Rakuten(referer=cfg["site"]["rakuten_referer"])
    if not api.ready:
        raise RakutenError("RAKUTEN_APP_ID / RAKUTEN_ACCESS_KEY が未設定です")
    out, errors = {}, []
    for cat in cfg["categories"]:
        raw = []
        for kw in cat["keywords"]:
            for sort in f["sorts"]:
                for page in range(1, f["pages"] + 1):
                    params = {"hits": f["hits"], "page": page, "sort": sort,
                              "minPrice": f["min_price"], "maxPrice": f["max_price"],
                              "availability": 1}
                    if f.get("ng_keyword"):
                        params["NGKeyword"] = f["ng_keyword"]
                    try:
                        raw += api.search_items(kw, **params)
                    except RakutenError as e:
                        errors.append(f"{cat['id']} / {kw}: {e}")
                        print("::warning::", errors[-1])
                        break
        out[cat["id"]] = rank_category(cat, raw, f["top_n"])
        r = out[cat["id"]]
        print(f"[{cat['id']}] 候補{r['candidates']}件 → ランキング{r['ranked']}件 除外{r['dropped']}")
    if all(not v["items"] for v in out.values()):
        # 全カテゴリ空=取得失敗とみなし、前回データで生成させる
        raise RakutenError("全カテゴリで0件でした: " + " / ".join(errors[:3]))
    today = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    update_history(cfg["_dir"] / "data" / "history.json", out, today)
    mk = {}
    try:  # 市販価格(e-Stat)。失敗してもランキングは出す
        import market
        mk = market.fetch(cfg["_dir"] / "data", today)
        market.apply(out, mk)
    except Exception as e:  # noqa: BLE001
        print(f"::warning::市販価格の反映に失敗: {type(e).__name__}")
    # 量ではない「通常の人気ランキング」(楽天公式)への入口。アフィリエイトリンクにしておく
    rk = "https://event.rakuten.co.jp/furusato/ranking/"
    links = {"_total": api.affiliate_link(rk)}
    for cat in cfg["categories"]:
        slug = cat.get("rakuten_ranking")
        if slug:
            links[cat["id"]] = api.affiliate_link(f"{rk}{slug}/")
    for slug, label in GENRE_RANKINGS:
        links["g_" + slug] = api.affiliate_link(f"{rk}{slug}/")
    return {"categories": out, "errors": errors[:10], "ranking_links": links, "market": mk}


def _ym(data: dict) -> str:
    s = data.get("fetched_at", "")
    return f"{int(s[:4])}年{int(s[5:7])}月最新" if len(s) >= 7 else "最新"


def _fmt(v: float) -> str:
    return f"{v:g}"


def _per(c: dict, v: float) -> str:
    """1万円あたりの量をページ内の表示(num フィルタ)と同じ桁で。kg・L は小数1桁、個数・g は整数。"""
    d = 1 if (c.get("unit_kind") != "count" and "scale" not in c) else 0
    return f"{v:,.{d}f}"


def furusato_limit(income: int, y: int, spouse: int = 0, k1: int = 0, k2: int = 0) -> int:
    """控除上限額の目安(円)。simulator.html の JS calc() と同じ式(社会保険料は年収の15%)。
    どちらかを直したら両方そろえること。"""
    def kyuyo_it(x):
        if y >= 2026:
            if x <= 2_200_000:
                return min(x, 740_000)
        elif x <= 1_900_000:
            return min(x, 650_000)
        return kyuyo_common(x)

    def kyuyo_rt(x):
        return min(x, 650_000) if x <= 1_900_000 else kyuyo_common(x)

    def kyuyo_common(x):
        if x <= 3_600_000: return x * 0.3 + 80_000
        if x <= 6_600_000: return x * 0.2 + 440_000
        if x <= 8_500_000: return x * 0.1 + 1_100_000
        return 1_950_000

    def kiso_it(g):
        t = ([(1_320_000, 1_040_000), (3_360_000, 1_040_000), (4_890_000, 1_040_000), (6_550_000, 670_000), (23_500_000, 620_000)]
             if y >= 2026 else
             [(1_320_000, 950_000), (3_360_000, 880_000), (4_890_000, 680_000), (6_550_000, 630_000), (23_500_000, 580_000)])
        for lim, v in t:
            if g <= lim:
                return v
        return 480_000 if g <= 24_000_000 else 320_000 if g <= 24_500_000 else 160_000 if g <= 25_000_000 else 0

    def rate(ti):
        if ti <= 0:
            return 0
        for lim, r in [(1_950_000, .05), (3_300_000, .10), (6_950_000, .20), (9_000_000, .23), (18_000_000, .33), (40_000_000, .40)]:
            if ti <= lim:
                return r
        return .45

    si = income * 0.15
    g_it = max(0, income - kyuyo_it(income))
    g_rt = max(0, income - kyuyo_rt(income))
    ti_rt = max(0, g_rt - si - 430_000 - spouse * 330_000 - k1 * 330_000 - k2 * 450_000)
    ti_it = max(0, g_it - si - kiso_it(g_it) - spouse * 380_000 - k1 * 380_000 - k2 * 630_000)
    ti_rt = math.floor(ti_rt / 1000) * 1000
    ti_it = math.floor(ti_it / 1000) * 1000
    sw = ti_rt * 0.10
    lim = sw * 0.2 / (0.9 - rate(ti_it) * 1.021) + 2000 if sw > 0 else 0
    lim = math.floor(lim / 1000) * 1000
    return int(lim) if lim > 2000 else 0


# 年収別早見表の家族パターン(配偶者控除, 16〜18歳・23歳以上の扶養, 19〜22歳の扶養)
HAYAMI_FAMILIES = [
    ("独身・共働き", 0, 0, 0),
    ("夫婦（配偶者控除あり）", 1, 0, 0),
    ("共働き＋高校生1人", 0, 1, 0),
    ("夫婦＋大学生1人", 1, 0, 1),
]


def _simulator_page(cfg: dict, data: dict, cats: list) -> dict:
    """控除上限額シミュレーター。税制の年は寄付する年(取得日の年)。"""
    year = int((data.get("fetched_at") or "2026")[:4])
    # 税制の表を確認済みの最新年。新しい年の表を入れたらここを上げる(毎年1月に要確認)
    table_year = TAX_TABLE_YEAR
    picks = []
    for c in cats:
        r = data["categories"].get(c["id"], {})
        d = 0 if (c["unit_kind"] == "count" or c.get("scale")) else 1
        items = [{"name": it["name"][:60], "price": it["price"], "per10k": it["per10k"],
                  "per10k_s": f"{it['per10k']:,.{d}f}", "qty_s": f"{it['qty']:g}",
                  "town": it.get("town") or it["shop"], "url": it["url"]}
                 for it in r.get("items", [])]
        # 上限額ごとの1位だけ分かればよいので「より安くて1万円あたりの量が多い品が無いもの」だけ残す(ページを軽く)
        front, best = [], -1.0
        for it in sorted(items, key=lambda x: (x["price"], -x["per10k"])):
            if it["per10k"] > best:
                front.append(it); best = it["per10k"]
        items = front
        if items:
            picks.append({"name": c["name"], "emoji": c["emoji"], "unit": c["unit"], "items": items})
    qa = [
        ("控除上限額とは何ですか？", "自己負担2,000円だけで、残りが所得税・住民税から控除される寄付額の上限です。超えた分は自己負担になります。"),
        ("年収はいつの分で計算しますか？", f"寄付する年（{year}年）の1月〜12月の給与収入で決まります。見込みで計算し、年末に近づいたら源泉徴収票の金額で確認すると安全です。"),
        ("共働きの場合はどうなりますか？", "配偶者の年収が123万円を超える場合は「配偶者控除なし」を選んでください。夫婦それぞれが自分の年収で上限額を計算します。"),
        ("住宅ローン控除があると上限は下がりますか？", "住宅ローン控除が所得税から引ききれない場合などは、上限額が下がることがあります。このシミュレーターでは考慮していないので、目安として使ってください。"),
        ("ワンストップ特例と確定申告で上限額は変わりますか？", "上限額そのものは変わりません。寄付先が5自治体以内で確定申告が不要な会社員なら、ワンストップ特例で手続きできます。"),
    ]
    calc_year = min(year, table_year)
    hayami = [{"income": man, "limits": [furusato_limit(man * 10_000, calc_year, sp, k1, k2)
                                         for _, sp, k1, k2 in HAYAMI_FAMILIES]}
              for man in list(range(300, 1000, 50)) + list(range(1000, 1600, 100)) + [1800, 2000]]
    l500 = next(r["limits"][0] for r in hayami if r["income"] == 500)
    qa.insert(1, ("年収500万円だと上限はいくらですか？",
                  f"独身または共働き（社会保険料を年収の15%とした場合）で約{l500:,}円が目安です。"
                  "配偶者控除や扶養があると下がります。ページ内の年収別早見表も参考にしてください。"))
    faq = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in qa]}
    return {"path": "simulator/index.html", "template": "simulator.html",
            "title": f"ふるさと納税 控除上限額シミュレーター【{year}年版】年収別の早見表つき",
            "description": f"{year}年の税制(基礎控除・給与所得控除の改正)に対応。年収と家族構成を入れるだけで、ふるさと納税の控除上限額の目安を計算。年収300万〜2,000万円・家族構成別の早見表と、上限内で量が一番多い返礼品も表示します。",
            "context": {"cats": cats, "tax_year": year, "table_year": table_year, "picks": picks, "faq": faq,
                        "hayami": hayami, "hayami_families": [f[0] for f in HAYAMI_FAMILIES]}}


AUPAY_A8 = "https://px.a8.net/svt/ejp?a8mat=4BECH2+BOC3EQ+54OC+5YJRM"
AUPAY_A8_IMG = "https://www15.a8.net/0.gif?a8mat=4BECH2+BOC3EQ+54OC+5YJRM"
# VCのLinkSwitch・A8のリンクマネージャーで自動的にアフィリンクに変わる(または承認後に変わる)サイト。
# 承認された瞬間にPR表記なしの広告にならないよう、提携待ちのものも先にPR表記をつけておく
LINKSWITCH_PORTALS = {"furulab", "honpo", "furunavi", "choice", "yahoo", "satofull"}


def _portals_page(data: dict) -> dict:
    """ポイント禁止後に各ポータルがやっていること(sites/furusato/portals.yaml を手で更新する)。"""
    src = yaml.safe_load((Path(__file__).parent / "portals.yaml").read_text(encoding="utf-8"))
    portals = []
    for p in src.get("portals", []):
        p = dict(p)
        if p["id"] == "rakuten":
            p["aff"] = (data.get("ranking_links") or {}).get("_total")
        elif p["id"] == "aupay":
            p["aff"], p["aff_img"] = AUPAY_A8, AUPAY_A8_IMG
        elif p["id"] in LINKSWITCH_PORTALS:
            p["aff"] = p["url"]
        portals.append(p)
    checked = max((str(p.get("checked", "")) for p in portals), default="")
    return {"path": "portals/index.html", "template": "portals.html",
            "title": "ふるさと納税サイト比較｜ポイント禁止後の代わりの特典とメリット・デメリット",
            "description": "2025年10月のポイント禁止後、楽天・ふるなび・au PAY・Yahoo!・ふるさとチョイス・さとふる・Amazon・ふるラボ・ふるさと本舗がポイントの代わりにやっていること(決済の増量・カードのポイントなど)を、メリット・デメリット付きで比較。",
            "context": {"portals": portals, "checked": checked}, "changefreq": "weekly"}


def _kind(p0: int, q0: float, p1: int, q1: float) -> tuple[str, str]:
    """変更の種類と、受け取る側にとって良い/悪いか(1万円あたりの量で判定)。"""
    parts = []
    if p1 != p0:
        parts.append("値上げ" if p1 > p0 else "値下げ")
    if q1 != q0:
        parts.append("増量" if q1 > q0 else "減量")
    old = q0 / p0 if p0 else 0
    new = q1 / p1 if p1 else 0
    tone = "good" if new > old else ("bad" if new < old else "same")
    return "・".join(parts) or "変更", tone


def _changes(cfg: dict, data: dict, cats: list) -> list[dict]:
    """history.json から、寄付額か内容量が変わった返礼品を新しい順に。"""
    path = cfg["_dir"] / "data" / "history.json"
    if not path.exists():
        return []
    hist = json.loads(path.read_text(encoding="utf-8"))
    byid = {c["id"]: c for c in cats}
    cur = {it["code"]: it for r in data.get("categories", {}).values() for it in r.get("items", []) if it.get("code")}
    rows = []
    for code, h in hist.items():
        c = byid.get(h.get("cat"))
        if not c or len(h.get("h", [])) < 2:
            continue
        (d0, p0, q0), (d1, p1, q1) = h["h"][-2], h["h"][-1]
        kind, tone = _kind(p0, q0, p1, q1)
        old = q0 / p0 * 10000 if p0 else 0
        new = q1 / p1 * 10000 if p1 else 0
        it = cur.get(code, {})
        rows.append({"cat": c, "name": h.get("name", ""), "town": it.get("town") or h.get("town") or "",
                     "url": it.get("url") or h.get("url"), "image": it.get("image"), "date": d1, "since": d0,
                     "p0": p0, "q0": q0, "p1": p1, "q1": q1, "kind": kind, "tone": tone,
                     "pct": round((new / old - 1) * 100) if old else None})
    rows.sort(key=lambda r: (r["date"], abs(r["pct"] or 0)), reverse=True)
    return rows


def _changes_page(cfg: dict, data: dict, cats: list, rows: list[dict]) -> dict:
    up = sum(1 for r in rows if r["tone"] == "bad")
    down = sum(1 for r in rows if r["tone"] == "good")
    hist_start = cfg.get("history_start", "2026-10-10")
    desc = (f"ふるさと納税の返礼品で、寄付額の値上げ・内容量の減量(実質値上げ)があったものを毎日自動で記録。"
            f"{_ym(data)}時点で実質値上げ{up}件・お得になった{down}件。寄付前に変更前後の量と寄付額を確認できます。")
    return {"path": "changes/index.html", "template": "changes.html",
            "title": f"ふるさと納税の値上げ・減量まとめ｜返礼品の寄付額と内容量の変更履歴【{_ym(data)}】",
            "description": desc,
            "context": {"rows": rows, "up": up, "down": down, "hist_start": hist_start}, "changefreq": "daily"}


def _season(cfg: dict, data: dict) -> dict | None:
    month = int((data.get("fetched_at") or "2026-10")[5:7])
    for s in cfg.get("seasons", []):
        if month in s["months"]:
            return s
    return None



# ---- 「迷ったらこれ」: 量だけで推すと外れるので、外れやすい表記を弾いた中から選ぶ ----
# (商品名の言葉, 表示する理由)。カテゴリ固有の分は config.yaml の risk に足す
RISK_COMMON = [("訳あり", "訳あり品"), ("訳アリ", "訳あり品"), ("規格外", "規格外品"), ("不揃い", "大きさ・形が不揃い"),
               ("B級", "B級品"), ("打ち身", "見た目に傷あり"), ("色飛び", "見た目に傷あり"), ("キズ", "見た目に傷あり"),
               ("割れ", "割れ・欠けあり"), ("欠け", "割れ・欠けあり"), ("切れ子", "形くずれ品"), ("端材", "端材")]
PICK_MIN_AVG = 4.0     # レビュー平均がこれ以上
PICK_MIN_COUNT = 10    # レビュー件数がこれ以上(少ないと平均があてにならない)
SHIP = re.compile(r"年内[^\s　】]{0,4}発送|最短[^\s　】]{0,6}発送|(?:20\d\d年)?\d{1,2}月(?:上旬|中旬|下旬)?(?:以降|より|から|～)?[^\s　】]{0,4}発送|20\d\d年[^\s　】]{0,6}発送")


def _risks(cat: dict, name: str, year: int) -> list[str]:
    out = []
    for w, why in RISK_COMMON + [tuple(x) for x in cat.get("risk", [])]:
        if w in name and why not in out:
            out.append(why)
    if cat.get("need_fresh"):  # お米: 今年の米だと分かる表記があるか
        ry = year - 2018
        if not any(w in name for w in ("新米", f"令和{ry}年", f"令和{ry}", f"R{ry}", f"{year}年産")):
            out.append("今年の新米という表記なし")
    return out


def _ship(name: str, today: str) -> dict | None:
    """商品名から発送時期を読む。来年以降の発送なら late=True。"""
    m = SHIP.search(name)
    if not m:
        return None
    t = m.group(0)
    y, mo = int(today[:4]), int(today[5:7])
    late = False
    my = re.search(r"(20\d\d)年", t)
    mm = re.search(r"(\d{1,2})月", t)
    if my and int(my.group(1)) > y:
        late = True
    elif not my and mm and int(mm.group(1)) < mo - 1:  # 年の書いていない「2月以降」は来年の話
        late = True
    return {"text": t, "late": late, "fast": t.startswith("最短") or t.startswith("年内")}


def _pick(cat: dict, items: list[dict], data: dict, cfg: dict) -> dict | None:
    """量・評判・外れやすさで1品に決める。items は量の多い順。"""
    if not items:
        return None
    today = (data.get("fetched_at") or "2026-01-01")[:10]
    year = int(today[:4])
    rows = []
    for i, it in enumerate(items):
        rows.append({**it, "rank": i + 1, "risks": _risks(cat, it["name"], year), "ship": _ship(it["name"], today)})
    pick = None
    for need in (PICK_MIN_COUNT, 3):  # 条件に合うものが無いカテゴリだけ、件数の条件をゆるめる
        ok = [r for r in rows if not r["risks"] and (r["review_avg"] or 0) >= PICK_MIN_AVG and (r["review_count"] or 0) >= need]
        if ok:
            # 来年以降の発送になるものは、すぐ届くものが無いときだけ選ぶ
            pick = next((r for r in ok if not (r["ship"] and r["ship"]["late"])), ok[0])
            break
    if not pick:
        return None
    top = rows[0]
    # いちばんレビューが多い返礼品 = よく選ばれている人気品の目安
    popular = max(rows, key=lambda r: r["review_count"] or 0)
    res = {"item": pick, "top": top if top["code"] != pick["code"] else None,
           "popular": popular if popular["code"] != pick["code"] and popular["per10k"] < pick["per10k"] else None}
    if res["popular"]:
        res["popular_more_pct"] = round((pick["per10k"] / popular["per10k"] - 1) * 100) if popular["per10k"] else None
    b = (cfg.get("portal_bonus") or {})
    if b.get("rate"):
        res["bonus"] = {**b, "yen": int(pick["price"] * b["rate"])}
    return res


# 県ページは検索に出さない(2026-11-23)。中身がカテゴリページの返礼品の再掲だけで、
# 上位入りが9件ある県(兵庫・福岡・静岡など)まで「クロール済み - インデックス未登録」だったため、
# 薄い重複ページとしてサイト全体の評価を下げないよう全県 noindex・sitemap 除外にする。
# 地図からの移動用にページ自体は残す。中身を厚くしたら件数で出し分ける形に戻せる
PREF_INDEX_MIN = None  # 数値にすると、上位TOP_N_MAP位に入った数がこれ以上の県だけ検索に出す
TOP_N_MAP = 10  # 地図で数える順位(各カテゴリの上位何位まで)


def _by_pref(data: dict, cats: list) -> dict:
    """都道府県 → そのカテゴリで最上位の返礼品の一覧(順位つき)"""
    out: dict[str, list] = {}
    for c in cats:
        seen = set()
        for i, it in enumerate(data["categories"].get(c["id"], {}).get("items", [])):
            p = pref_of(it.get("shop"))
            if p and p not in seen:
                seen.add(p)
                out.setdefault(p, []).append({"cat": c, "it": it, "rank": i + 1})
    for rows in out.values():
        rows.sort(key=lambda r: (r["rank"], -r["it"].get("vs_median", 0) or 0))
    return out


# 2026-11-28 検索対策: Googleが「クロール済み - インデックス未登録」でサイトを載せていないため、
# 検索に載せるのは中身の厚いページだけにする。比較できた返礼品がこの件数未満のカテゴリは noindex・サイトマップ除外
CAT_INDEX_MIN = 15

# 2026-11-30 検索対策(独自データを厚くする): 「ふるさと納税 米 1万円」のように寄付額で探す人向けに、
# 寄付額の帯ごとに1万円あたりの量がいちばん多い返礼品を出す。items は量が多い順なので、帯の最初の1件がその帯の1位
PRICE_BANDS = [(0, 10_000, "1万円以下"), (10_001, 20_000, "1万円超〜2万円"),
               (20_001, 30_000, "2万円超〜3万円"), (30_001, None, "3万円超")]


def _bands(items: list[dict]) -> list[dict]:
    out = []
    for lo, hi, label in PRICE_BANDS:
        for i, it in enumerate(items, 1):
            if it.get("price", 0) >= lo and (hi is None or it["price"] <= hi):
                out.append({"label": label, "rank": i, "item": it})
                break
    # 帯が1つしかないと表にする意味がない
    return out if len(out) >= 2 else []


def pages(cfg: dict, data: dict) -> list[dict]:
    allc = cfg["categories"]
    byid = {c["id"]: c for c in allc}
    top_ids = [i for i in cfg.get("top", []) if i in byid]
    # 並び: 定番トップ → 残りは設定順(グループごとに見せる)
    cats = [byid[i] for i in top_ids] + [c for c in allc if c["id"] not in top_ids]
    tops = [byid[i] for i in top_ids]
    others = [c for c in allc if c["id"] not in top_ids]
    groups = {}
    for c in others:
        groups.setdefault(c.get("group", "その他"), []).append(c)
    season = _season(cfg, data)
    if season:
        season = {**season, "cats": [byid[i] for i in season["cats"] if i in byid]}
    bp = _by_pref(data, cats)
    pref_counts = {p: sum(1 for r in rows if r["rank"] <= TOP_N_MAP) for p, rows in bp.items()}
    changes = _changes(cfg, data, cats)
    nav = {"tops": tops, "others": others, "groups": list(groups.items()), "season": season,
           "pref_counts": pref_counts, "top_n_map": TOP_N_MAP,
           "changes_n": len(changes), "changes_recent": changes[:5],
           "changes_up": sum(1 for x in changes if x["tone"] == "bad"),
           "changes_down": sum(1 for x in changes if x["tone"] == "good"),
           "ranked_total": sum(r.get("ranked", 0) for r in data.get("categories", {}).values())}
    ps = [{"path": "index.html", "template": "index.html", "context": {"cats": cats, "nav": nav, "genres": GENRE_RANKINGS},
           "title": f"ふるさと納税 量くらべ｜コスパ最強の返礼品を寄付1万円あたりの量でランキング【{_ym(data)}】"}]
    for c in cats:
        r = data["categories"].get(c["id"], {"items": []})
        ym = _ym(data)
        top = r["items"][0] if r.get("items") else None
        desc = f"量が多い・コスパの良い{c['name']}の返礼品はどれ？楽天ふるさと納税の{c['name']}{r.get('ranked', 0)}件を「寄付1万円あたりの量」で比較。"
        if top:
            desc += f"1位は{top['town'] or top['shop']}の{_fmt(top['qty'])}{c['unit']}・寄付{top['price']:,}円。"
        desc += "毎日自動更新。"
        # タイトルは実際に検索される言葉(ふるさと納税 ○○ コスパ/量)を先頭に。1位の量を入れてクリックされやすく
        best = f"｜1万円で最大{_per(c, top['per10k'])}{c['unit']}" if top else ""
        ps.append({
            "path": f"c/{c['id']}/index.html",
            "template": "category.html",
            # 2026-11-28 検索対策: 比較できた件数が少ないカテゴリは薄いページとして検索に載せない(ページは残す)
            "noindex": r.get("ranked", 0) < CAT_INDEX_MIN,
            "title": f"ふるさと納税 {c['name']}のコスパ・量ランキング{best}【{ym}】",
            "description": desc,
            "context": {"cats": cats, "nav": nav, "cat": c, "rank": r, "ym": ym,
                        "pick": _pick(c, r.get("items", []), data, cfg),
                        "bands": _bands(r.get("items", [])),
                        "cat_changes": [x for x in changes if x["cat"]["id"] == c["id"]][:5], "jsonld": {
                "@context": "https://schema.org", "@type": "ItemList",
                "name": f"{c['name']}のふるさと納税 内容量ランキング",
                "itemListElement": [
                    {"@type": "ListItem", "position": i + 1, "name": it["name"][:100], "url": it["url"]}
                    for i, it in enumerate(r.get("items", [])[:10])]}},
        })
    sim = _simulator_page(cfg, data, cats)
    sim["context"]["nav"] = nav
    ps.append(sim)
    cp = _changes_page(cfg, data, cats, changes)
    cp["context"].update({"cats": cats, "nav": nav})
    ps.append(cp)
    pt = _portals_page(data)
    pt["context"].update({"cats": cats, "nav": nav})
    ps.append(pt)
    ps.append({"path": "other/index.html", "template": "other.html", "title": "その他のカテゴリ", "noindex": True,
               "description": "日用品・果物・麺・飲み物など、定番以外のふるさと納税の返礼品も寄付1万円あたりの量で比較。",
               "context": {"cats": cats, "nav": nav}})
    for p in TILES:
        # 全47県のページを常に作る(日によってページが消えないように)
        n = pref_counts.get(p, 0)
        allrows = bp.get(p, [])
        rows = [r for r in allrows if r["rank"] <= TOP_N_MAP]
        near = [] if rows else allrows[:5]  # 上位に無い県は、順位が良い順に最大5件
        if rows:
            names = "・".join(dict.fromkeys(r["cat"]["name"] for r in rows[:5]))
            desc = f"楽天ふるさと納税で{p}の返礼品が内容量ランキング上位{TOP_N_MAP}位に入ったカテゴリは{n}つ({names}など)。"
        else:
            desc = f"楽天ふるさと納税の{p}の返礼品を、寄付1万円あたりの量で比べたときの順位。"
        ps.append({"path": f"pref/{SLUGS[p]}/index.html", "template": "pref.html",
                   "title": f"{p}のふるさと納税 コスパの良い返礼品(量が多い順)【{_ym(data)}】",
                   "description": desc + "毎日自動更新。",
                   "context": {"cats": cats, "nav": nav, "pref": p, "rows": rows, "near": near},
                   # 検索に出さない県ページは sitemap からも外れる(PREF_INDEX_MIN の説明参照)
                   "noindex": PREF_INDEX_MIN is None or n < PREF_INDEX_MIN})
    ps.append({"path": "about/index.html", "template": "about.html", "title": "このサイトについて・計算方法",
               "context": {"cats": cats, "nav": nav}, "changefreq": "monthly"})
    ps += _column_pages(cfg, cats, nav, byid)
    return ps


def _column_pages(cfg: dict, cats: list, nav: dict, byid: dict) -> list[dict]:
    """疑問に答えるコラム(columns.py)。書いた日の内容のまま出す(毎日作り直さない)。"""
    import columns
    docs = [x for x in columns.load(cfg["_dir"] / "columns") if x.get("cat") in byid]
    nav["columns"] = docs
    if not docs:
        return []
    site = cfg["site"]
    ps = [{"path": "column/index.html", "template": "column_index.html",
           "title": "ふるさと納税の疑問にデータで答えるコラム",
           "description": "「ふるさと納税の米は1万円で何キロ？」のような疑問に、毎日集めている返礼品の量・寄付額・値上げの記録で答えるコラムの一覧。",
           "context": {"cats": cats, "nav": nav, "docs": docs}}]
    for x in docs:
        c = byid[x["cat"]]
        jsonld = {"@context": "https://schema.org", "@type": "Article", "headline": x["title"][:110],
                  "datePublished": x["date"], "dateModified": x["date"], "description": x["summary"],
                  "author": {"@type": "Organization", "name": site.get("operator") or site["name"], "url": site["base_url"] + "/about/"},
                  "publisher": {"@type": "Organization", "name": site["name"]}}
        ps.append({"path": f"column/{x['id']}/index.html", "template": "column.html", "title": x["title"],
                   "description": x["summary"], "changefreq": "monthly",
                   "context": {"cats": cats, "nav": nav, "doc": x, "ccat": c, "jsonld": jsonld,
                               "related": [y for y in docs if y["cat"] == x["cat"] and y["id"] != x["id"]][:4]}})
    return ps
