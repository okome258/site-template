"""疑問に答えるコラム(2026-12-04 追加)。

ねらい: 店名・サイト名を知らない人が実際に検索する疑問(「ふるさと納税 米 1万円 何キロ」など)に、
このサイトだけが持っているデータ(1万円あたりの量・値上げ/減量の記録・お店の値段との比較)で答える。
参考: Google「有用で信頼性の高い、ユーザー第一のコンテンツ」「生成AIコンテンツについての考え方」。
大量生成スパムにならないよう、1日1本・データが足りない話題は書かない・数字はデータにあるものだけ。

流れ:
  scripts/write_column.py furusato  … 毎朝1本、次の話題を選んで Gemini に文章を書かせ columns/<id>.json に保存
  fetch.pages()                      … 保存済みのコラムからページを作る(書いた後は作り直さない=内容が日々変わらない)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from core.japan import pref_of

KINDS = ["per10k", "pick", "store", "changes"]  # 4つの切り口を順番に回す
MIN_RANKED = 15        # 比較できた返礼品がこれ未満のカテゴリは書かない(カテゴリページの検索掲載基準と同じ)
MIN_MARKET = 5         # 「お店で買うと」の比較ができる返礼品がこれ未満なら store は書かない
MIN_CHANGES = 3        # 値上げ・減量の記録がこれ未満なら changes は書かない
BANNED = ["口コミ", "食べてみ", "食べた感想", "おいしかった", "美味しかった", "私が", "筆者", "絶対", "控除",
          "確定申告", "ワンストップ", "期限", "締め切り", "締切", "http", "<", ">", "当店", "弊社"]
UNIT_WORD = {"kg": "キロ", "g": "グラム", "L": "リットル"}


def _d(cat: dict) -> int:
    """1万円あたりの量の小数桁(カテゴリページと同じ)。"""
    return 1 if (cat.get("unit_kind") != "count" and "scale" not in cat) else 0


def _q(v: float, d: int) -> str:
    return f"{v:,.{d}f}"


def _sw(cat: dict) -> str:
    return cat.get("search_word") or cat["name"]


def topic_list(cats: list[dict]) -> list[dict]:
    """書く話題の順番。カテゴリの並び(定番→その他)と4つの切り口を混ぜて、同じ切り口が続かないようにする。"""
    out = []
    for i, c in enumerate(cats):
        uw = UNIT_WORD.get(c["unit"], c["unit"])
        for j, k in enumerate(KINDS):
            t = {
                "per10k": (f"ふるさと納税の{c['name']}は1万円で何{uw}届く？量の多い返礼品を比べた結果",
                           f"ふるさと納税 {_sw(c)} 1万円 何{uw}"),
                "pick": (f"ふるさと納税の{c['name']}で失敗しない選び方｜量が多い返礼品の注意表記を数えました",
                         f"ふるさと納税 {_sw(c)} 失敗 選び方"),
                "store": (f"ふるさと納税の{c['name']}はお店で買うといくら分？寄付額と比べた結果",
                          f"ふるさと納税 {_sw(c)} いくら分 お得"),
                "changes": (f"ふるさと納税の{c['name']}は値上がりしてる？寄付額と量の変化を記録した結果",
                            f"ふるさと納税 {_sw(c)} 値上げ"),
            }[k]
            out.append({"id": f"{c['id']}-{k}", "cat": c["id"], "kind": k, "title": t[0], "keyword": t[1],
                        "_order": (i + j * 3, j)})
    out.sort(key=lambda t: t["_order"])
    for t in out:
        t.pop("_order")
    return out


def _row(it: dict, rank: int, cat: dict) -> dict:
    d = _d(cat)
    return {"順位": rank, "自治体": it.get("town") or it.get("shop", ""), "都道府県": pref_of(it.get("shop")) or "",
            "寄付額": f"{it['price']:,}円", "内容量": f"{it['qty']:g}{cat['unit']}",
            "1万円あたり": f"{_q(it['per10k'], d)}{cat['unit']}",
            "レビュー": (f"★{it['review_avg']:.2f}（{it['review_count']:,}件）" if it.get("review_count") else "なし"),
            "訳あり": "はい" if it.get("wakeari") else "いいえ"}


def build_facts(topic: dict, cat: dict, data: dict, changes: list[dict], helpers, hist_start: str = "2026-10-10") -> dict | None:
    """話題ごとに、文章に使ってよい事実(このサイトのデータ)をまとめる。足りなければ None(書かない)。"""
    r = data.get("categories", {}).get(cat["id"]) or {}
    items = r.get("items") or []
    if r.get("ranked", 0) < MIN_RANKED or len(items) < 5:
        return None
    d = _d(cat)
    unit = cat["unit"]
    date = (data.get("fetched_at") or "")[:10]
    base = {"データの日付": date, "カテゴリ": cat["name"], "単位": unit,
            "比較できた返礼品の数": f"{r['ranked']}件", "データの出どころ": "楽天ふるさと納税(楽天ウェブサービスAPI)",
            "1万円あたりの量の計算": "商品名に書かれた総量 ÷ 寄付額 × 10,000"}
    k = topic["kind"]
    table: list[dict] = []
    labels: dict[str, str] = {}
    if k == "per10k":
        s = r.get("summary") or {}
        prefs: dict[str, int] = {}
        for it in items:
            p = pref_of(it.get("shop"))
            if p:
                prefs[p] = prefs.get(p, 0) + 1
        top_prefs = sorted(prefs.items(), key=lambda x: -x[1])[:3]
        table = [_row(it, i + 1, cat) for i, it in enumerate(items[:5])]
        bands = [{"寄付額の帯": b["label"], "自治体": b["item"].get("town") or b["item"].get("shop", ""),
                  "寄付額": f"{b['item']['price']:,}円", "内容量": f"{b['item']['qty']:g}{unit}",
                  "1万円あたり": f"{_q(b['item']['per10k'], d)}{unit}"} for b in helpers._bands(items)]
        labels = {"1位|最大|いちばん多": f"{_q(items[0]['per10k'], d)}{unit}"}
        if s.get("median_per10k"):
            labels["中央値|真ん中|平均"] = f"{_q(s['median_per10k'], d)}{unit}"
        facts = {**base, "1万円あたりの量 1位": f"{_q(items[0]['per10k'], d)}{unit}",
                 "1万円あたりの量 中央値": (f"{_q(s['median_per10k'], d)}{unit}" if s.get("median_per10k") else "不明"),
                 f"上位{len(items)}件に多い都道府県": [f"{p}{n}件" for p, n in top_prefs],
                 "量が多い順の上位5件": table, "寄付額の帯ごとの1位": bands}
    elif k == "pick":
        year = int(date[:4]) if date else 2026
        counts: dict[str, int] = {}
        for it in items:
            for why in helpers._risks(cat, it["name"], year):
                counts[why] = counts.get(why, 0) + 1
        if not counts:
            return None
        pk = helpers._pick(cat, items, data, {})
        reviewed = [it for it in items if (it.get("review_count") or 0) >= 10]
        table = [_row(it, i + 1, cat) for i, it in enumerate(items[:5])]
        facts = {**base, "調べた返礼品(量が多い順の上位)": f"{len(items)}件",
                 "商品名に見つかった注意表記と件数": [f"{w}: {n}件" for w, n in sorted(counts.items(), key=lambda x: -x[1])],
                 "訳あり品の件数": f"{sum(1 for it in items if it.get('wakeari'))}件",
                 "レビュー10件以上の返礼品": f"{len(reviewed)}件",
                 "このサイトの選び方": "注意表記が無く、レビュー平均4.0以上・10件以上のものから、1万円あたりの量が多いものを選ぶ",
                 "その選び方で選ばれた返礼品": (_row(pk["item"], pk["item"]["rank"], cat) if pk else "該当なし"),
                 "量が多い順の上位5件": table}
    elif k == "store":
        mk = (data.get("market") or {}).get("items", {}).get(cat["id"])
        rows = [(i + 1, it) for i, it in enumerate(items) if it.get("market_yen")]
        if not mk or len(rows) < MIN_MARKET:
            return None
        pcts = sorted(it["market_pct"] for _, it in rows if it.get("market_pct"))
        table = [{**_row(it, rk, cat), "お店で買うと": f"約{int(it['market_yen']):,}円",
                  "寄付額に対して": f"{it['market_pct']}%分"} for rk, it in rows[:5]]
        labels = {"いちばん高|最大|最も高": f"{pcts[-1]}%分", "真ん中|中央値|平均": f"{pcts[len(pcts) // 2]}%分"}
        facts = {**base, "お店の値段の出どころ": f"総務省 小売物価統計調査({(data.get('market') or {}).get('area', '')}・{mk.get('ym', '')})の「{mk.get('name', '')}」",
                 "お店の平均価格": f"{int(mk['yen']):,}円／{mk.get('per', '')}",
                 "比べられた返礼品の数": f"{len(rows)}件",
                 "寄付額に対するお店の値段の割合 いちばん高い": f"{pcts[-1]}%分",
                 "寄付額に対するお店の値段の割合 真ん中": f"{pcts[len(pcts) // 2]}%分",
                 "量が多い順の上位(お店の値段つき)": table,
                 "注意": "品種・部位・等級が返礼品と同じとは限らない目安"}
    else:  # changes
        rows = [x for x in changes if x["cat"]["id"] == cat["id"]]
        if len(rows) < MIN_CHANGES:
            return None
        bad = sum(1 for x in rows if x["tone"] == "bad")
        good = sum(1 for x in rows if x["tone"] == "good")
        table = [{"自治体": x["town"], "変わった日": x["date"], "変化": x["kind"],
                  "変更前": f"{x['p0']:,}円で{x['q0']:g}{unit}", "変更後": f"{x['p1']:,}円で{x['q1']:g}{unit}",
                  "1万円あたりの量": (f"{x['pct']:+d}%" if x["pct"] is not None else "不明")} for x in rows[:6]]
        facts = {**base, "記録を始めた日": hist_start, "寄付額か量が変わった返礼品": f"{len(rows)}件",
                 "実質値上げ(1万円あたりの量が減った)": f"{bad}件", "お得になった(1万円あたりの量が増えた)": f"{good}件",
                 "新しい順の変更": table}
    return {"facts": facts, "table": table, "labels": labels}


def prompt(topic: dict, facts: dict) -> str:
    return f"""あなたは「ふるさと納税 量くらべ」というデータサイトの編集者です。
次の検索をした人の疑問に答える、短いコラムを日本語で書いてください。

検索された言葉: {topic['keyword']}
記事のタイトル: {topic['title']}

使ってよい事実(このサイトが集めたデータ。これ以外の事実・数字は書かない):
{json.dumps(facts, ensure_ascii=False, indent=1)}

守ること:
- 最初の「lead」で、疑問への答えを2〜3文で先に言い切る。
- 数字は上の事実にある数字だけを、書いてある形のまま使う(計算して新しい数字を作らない。「約」も付け足さない)。
- 味・品質・感想・口コミ・体験談は書かない(食べていないので)。「おいしい」などの評価もしない。
- 税金・控除・上限額・申込みの期限の話はしない。
- 特定の自治体や商品を「絶対」「最強」とあおらない。量以外(味・配送時期)は比べていないことを1回だけ正直に書く。
- 寄付額と内容量は変わるので、寄付前にリンク先で確認するよう1回だけ書く。
- URL・HTML・記号の装飾(**など)は書かない。です・ます調。専門用語は避けて、やさしい言葉で。
- sections は3〜4個。h2 は読者の疑問の形(〜？)にする。body は2〜4段落、段落の区切りは改行1つ。全体で800〜1400字。
- summary は検索結果に出る説明文。100字前後で、答えの要点を入れる。

出力はJSONのみ:
{{"lead": "...", "sections": [{{"h2": "...", "body": "..."}}], "summary": "..."}}
"""


NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _nums(text: str) -> set[str]:
    out = set()
    for m in NUM.findall(text):
        v = m.replace(",", "")
        try:
            f = float(v)
        except ValueError:
            continue
        out.add(f"{f:g}")
    return out


def _mixups(text: str, labels: dict[str, str]) -> list[str]:
    """「1位」「中央値」などの言葉と数字の取り違え。ある言葉を含む文に、別の言葉の値(同じ単位)だけが出ていたら不合格。"""
    if len(labels) < 2:
        return []
    out = []
    for sent in re.split(r"[。\n！？]", text):
        for words, val in labels.items():
            if not re.search(words, sent) or val in sent:
                continue
            for w2, v2 in labels.items():
                if w2 != words and v2 != val and v2 in sent and not re.search(w2, sent):
                    out.append(f"「{words.split('|')[0]}」の文に別の値 {v2}")
    return out


def check(out: dict, topic: dict, facts: dict, labels: dict[str, str] | None = None) -> list[str]:
    """書かれた文章の点検。問題があれば理由のリスト(空なら合格)。"""
    probs = []
    if not isinstance(out, dict) or not isinstance(out.get("sections"), list):
        return ["形が違う"]
    lead, summary = str(out.get("lead", "")), str(out.get("summary", ""))
    secs = [s for s in out["sections"] if isinstance(s, dict) and s.get("h2") and s.get("body")]
    # 指示(見出し3〜4・800〜1400字)より少しゆるく見る。指示どおりでないだけで毎日落ちるのを避け、明らかな外れだけ弾く
    if not (3 <= len(secs) <= 5):
        probs.append(f"見出しの数が{len(secs)}個")
    text = "\n".join([lead, summary] + [f"{s['h2']}\n{s['body']}" for s in secs])
    body_len = len(text)
    if body_len < 600 or body_len > 2200:
        probs.append(f"長さが{body_len}字")
    if not lead or len(lead) > 250:
        probs.append("leadが空か長すぎる")
    for w in BANNED:
        if w in text:
            probs.append(f"使わない言葉「{w}」")
    allowed = _nums(json.dumps(facts, ensure_ascii=False)) | _nums(topic["title"] + topic["keyword"]) | {"1", "10000"}
    extra = sorted(_nums(text) - allowed)
    if extra:
        probs.append("データに無い数字: " + ", ".join(extra[:8]))
    probs += _mixups(text, labels or {})
    return probs


def save(cdir: Path, topic: dict, made: dict, out: dict, model: str, date: str) -> Path:
    cdir.mkdir(parents=True, exist_ok=True)
    doc = {"id": topic["id"], "cat": topic["cat"], "kind": topic["kind"], "title": topic["title"],
           "keyword": topic["keyword"], "date": date, "model": model, "facts_date": made["facts"].get("データの日付"),
           "lead": out["lead"].strip(), "summary": out["summary"].strip(),
           "sections": [{"h2": s["h2"].strip(), "body": s["body"].strip()} for s in out["sections"]
                        if isinstance(s, dict) and s.get("h2") and s.get("body")],
           "table": made["table"]}
    p = cdir / f"{topic['id']}.json"
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def load(cdir: Path) -> list[dict]:
    """保存済みのコラム(新しい順)。"""
    if not cdir.exists():
        return []
    docs = []
    for p in cdir.glob("*.json"):
        # 1本が壊れていてもサイト全体の生成は止めない(その1本だけ飛ばす)
        try:
            x = json.loads(p.read_text(encoding="utf-8"))
            x["paras"] = [{"h2": str(s["h2"]), "ps": [t for t in str(s["body"]).split("\n") if t.strip()]}
                          for s in x["sections"]]
            for k in ("id", "cat", "title", "date", "lead", "summary"):
                if not isinstance(x.get(k), str) or not x[k]:
                    raise KeyError(k)
            x.setdefault("table", [])
            docs.append(x)
        except (ValueError, KeyError, TypeError) as e:
            print(f"::warning::コラム {p.name} を読めないので飛ばしました({type(e).__name__}: {e})")
    docs.sort(key=lambda x: (x.get("date", ""), x.get("id", "")), reverse=True)
    return docs
