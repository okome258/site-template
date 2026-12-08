"""疑問に答えるコラムを1日1本書く(Gemini API 無料枠)。

使い方:
    python scripts/write_column.py furusato            # 今日まだ書いていなければ、次の話題を1本書いて保存
    python scripts/write_column.py furusato --dry-run  # 次の話題と、渡す事実だけ表示(APIを呼ばない)

失敗してもサイトの更新は止めない(Actions 側は continue-on-error)。点検に通らない文章は保存しない。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.build import load_site, now_jst  # noqa: E402
from core import gemini  # noqa: E402


def notify(text: str) -> None:
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not url:
        return
    try:
        requests.post(url, json={"content": text[:1900]}, timeout=15)
    except requests.RequestException:
        pass


def next_topic(cfg: dict, mod, data: dict, cdir: Path):
    import columns  # sites/<slug>/columns.py(load_site がサイトのフォルダを sys.path に入れている)
    allc = cfg["categories"]
    byid = {c["id"]: c for c in allc}
    order = [byid[i] for i in cfg.get("top", []) if i in byid] + [c for c in allc if c["id"] not in cfg.get("top", [])]
    done = {p.stem for p in cdir.glob("*.json")} if cdir.exists() else set()
    changes = mod._changes(cfg, data, order)
    for t in columns.topic_list(order):
        if t["id"] in done:
            continue
        made = columns.build_facts(t, byid[t["cat"]], data, changes, mod, cfg.get("history_start", "2026-10-10"))
        if made:
            return columns, t, made
    return columns, None, None


def ask(prompt: str, models: list[str], first: str, deadline: float):
    """混雑(429/503)なら次のモデルで書く。無料枠の回数はモデルごとに別なので、1つ使い切っても書ける。"""
    order = [first] + [m for m in models if m != first]
    errs = []
    for m in order:
        try:
            out = gemini.generate_json(prompt, model=m, deadline=deadline)
            print(f"モデル: {m}")
            return out, m
        except gemini.GeminiError as e:
            errs.append(str(e))
            print(f"{m} で失敗: {e}")
            if not any(c in str(e) for c in ("HTTP 429", "HTTP 503", "HTTP 500")):
                break
    raise gemini.GeminiError(" / ".join(errs))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="今日すでに書いていても書く")
    a = ap.parse_args(argv)

    cfg, mod = load_site(a.slug)
    cdir = cfg["_dir"] / "columns"
    today = now_jst().date().isoformat()
    if not a.force and cdir.exists():
        for p in cdir.glob("*.json"):
            if json.loads(p.read_text(encoding="utf-8")).get("date") == today:
                print(f"今日({today})は書き済み: {p.name}")
                return 0
    data = json.loads((cfg["_dir"] / "data" / "latest.json").read_text(encoding="utf-8"))
    columns, topic, made = next_topic(cfg, mod, data, cdir)
    if not topic:
        print("書ける話題が残っていません")
        return 0
    print(f"話題: {topic['id']} / {topic['title']}")
    if a.dry_run:
        print(json.dumps(made["facts"], ensure_ascii=False, indent=1))
        return 0

    deadline = time.monotonic() + 480  # ステップの上限10分より前に必ず終える(失敗の通知を出すため)
    models = gemini.model_names()
    print(f"モデル候補: {models}")
    model = models[0]
    base = columns.prompt(topic, made["facts"])
    p, probs = base, []
    for i in range(2):  # 点検に落ちたら1回だけ書き直し(ステップの10分の上限に収める)
        out, model = ask(p, models, model, deadline)
        probs = columns.check(out, topic, made["facts"], made.get("labels"))
        if not probs:
            path = columns.save(cdir, topic, made, out, model, today)
            url = f"{cfg['site']['base_url']}/column/{topic['id']}/"
            print(f"保存: {path.relative_to(cfg['_dir'])}")
            notify(f"📝 {cfg['site']['name']} 今日のコラムを保存(このあとの更新で公開)\n{topic['title']}\n{url}")
            return 0
        print(f"{i + 1}回目の点検で不合格: {probs}")
        p = base + "\n前回の答えには次の問題がありました。直して書き直してください: " + " / ".join(probs)
    notify(f"⚠️ {cfg['site']['name']} コラムを書けませんでした（{topic['id']}）: {' / '.join(probs)[:300]}")
    return 1


def run(argv=None) -> int:
    """API の失敗(キー未登録・429が続く等)も Discord に出す。ステップは continue-on-error なので気づけるように。"""
    try:
        return main(argv)
    except Exception as e:  # noqa: BLE001
        print(f"::error::コラムを書けませんでした: {type(e).__name__}: {e}")
        notify(f"⚠️ コラムを書けませんでした: {type(e).__name__}: {str(e)[:300]}")
        return 1


if __name__ == "__main__":
    sys.exit(run())
