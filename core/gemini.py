"""Gemini API(Google AI Studio の無料枠)の最小クライアント。

キーは環境変数 GEMINI_API_KEY(GitHub Secrets)。コード・ログには出さない。
モデル名は変わるので固定しない: GEMINI_MODEL があればそれ、無ければ models.list から
generateContent に対応した「flash」系の新しいものを選ぶ(lite・プレビュー・実験版は避ける)。
"""

from __future__ import annotations

import json
import os
import re
import time

import requests

API = "https://generativelanguage.googleapis.com/v1beta"


class GeminiError(Exception):
    pass


def _key() -> str:
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    if not k:
        raise GeminiError("GEMINI_API_KEY がありません")
    return k


def _version(name: str) -> tuple:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return (float(m.group(1)) if m else 0.0,)


def rank_models(models: list[dict]) -> list[str]:
    """models.list の結果から、使ってよいモデル名を優先順に並べる。

    1番手は新しい flash(lite 等は除く)。2番手以降は古い flash、最後に lite。
    無料枠の回数はモデルごとに別なので、1つが 429(使い切り)でも次のモデルで書ける(2026-12-09)。
    """
    main, lite = [], []
    for m in models:
        name = m.get("name", "").removeprefix("models/")
        if "generateContent" not in (m.get("supportedGenerationMethods") or []) or "flash" not in name:
            continue
        if any(w in name for w in ("preview", "exp", "image", "tts", "live", "audio", "thinking")):
            continue
        (lite if "lite" in name else main).append(name)
    key = lambda n: (_version(n), -len(n))  # noqa: E731
    return sorted(main, key=key, reverse=True) + sorted(lite, key=key, reverse=True)


def pick_model(models: list[dict]) -> str:
    """models.list の結果から使うモデル名(models/... の後ろ)を選ぶ。"""
    ok = []
    for m in models:
        name = m.get("name", "").removeprefix("models/")
        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        if "flash" not in name or any(w in name for w in ("lite", "preview", "exp", "image", "tts", "live", "audio", "thinking")):
            continue
        ok.append(name)
    if not ok:
        raise GeminiError("使える flash 系モデルが見つかりません(GEMINI_MODEL で指定してください)")
    # 新しい版を優先。同じ版なら名前の短いもの(gemini-x.y-flash を gemini-x.y-flash-002 より先に)
    ok.sort(key=lambda n: (_version(n), -len(n)), reverse=True)
    return ok[0]


def model_name() -> str:
    env = os.environ.get("GEMINI_MODEL", "").strip()
    if env:
        return env.removeprefix("models/")
    r = requests.get(f"{API}/models", params={"pageSize": 200}, headers={"x-goog-api-key": _key()}, timeout=30)
    if r.status_code != 200:
        raise GeminiError(f"models.list が HTTP {r.status_code}")
    return pick_model(r.json().get("models", []))


def model_names(limit: int = 3) -> list[str]:
    """使うモデルを優先順に最大 limit 個。GEMINI_MODEL があればそれを先頭にする。"""
    env = os.environ.get("GEMINI_MODEL", "").strip().removeprefix("models/")
    try:
        r = requests.get(f"{API}/models", params={"pageSize": 200}, headers={"x-goog-api-key": _key()}, timeout=30)
        ranked = rank_models(r.json().get("models", [])) if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        ranked = []
    names = ([env] if env else []) + [n for n in ranked if n != env]
    if not names:
        names = [model_name()]  # 理由つきの例外を出す
    return names[:limit]


def _reason(r) -> str:
    """エラー応答から、原因が分かる短い説明(1日の上限か1分の上限か等)を取り出す。キーは含まれない。"""
    try:
        err = r.json().get("error", {})
    except ValueError:
        return ""
    ids = [v.get("quotaId", "") for d in err.get("details", []) for v in d.get("violations", []) if v.get("quotaId")]
    if ids:
        return ids[0]
    return (err.get("status") or "")[:60]


def generate_json(prompt: str, model: str | None = None, temperature: float = 0.6, retries: int = 1,
                  timeout: int = 200, deadline: float | None = None) -> dict:
    """プロンプトを送り、JSONとして返ってきた答えを dict で返す。

    時間切れ・接続エラー・429/500/503 は待ってやり直す。考える量(thinking)は少なめを頼む
    (新しい flash は考える時間が長く、2分で切れたことがある 2026-12-04)。その指定が通らない
    モデル(HTTP 400)なら、指定を外してやり直す。
    deadline(time.monotonic() の値)を渡すと、それまでに終わるよう待ち時間を縮め、間に合わなければ諦めて例外にする
    (Actions のステップ上限で強制終了されると失敗の通知も出ないため)。
    """
    model = model or model_name()
    gen = {"temperature": temperature, "responseMimeType": "application/json",
           "thinkingConfig": {"thinkingLevel": "low"}}
    last = ""
    i = 0
    while i <= retries:
        left = (deadline - time.monotonic()) if deadline else timeout
        if left < 30:
            last = last or "持ち時間切れ"
            break
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gen}
        try:
            r = requests.post(f"{API}/models/{model}:generateContent", json=body,
                              headers={"x-goog-api-key": _key()}, timeout=min(timeout, left))
        except requests.RequestException as e:
            last = type(e).__name__
        else:
            if r.status_code == 200:
                try:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                    return json.loads(text)
                except (KeyError, IndexError, ValueError) as e:
                    last = f"答えを読めませんでした({type(e).__name__})"
            elif r.status_code == 400 and "thinkingConfig" in gen:
                gen = {k: v for k, v in gen.items() if k != "thinkingConfig"}  # 回数に数えずにやり直す
                print("thinkingConfig を外して再試行します(HTTP 400)")
                last = "HTTP 400(thinkingConfig を外して再試行)"
                continue
            else:
                why = _reason(r)
                last = f"HTTP {r.status_code}" + (f" {why}" if why else "")
                if r.status_code not in (429, 500, 503):
                    break
                if r.status_code == 429 and "PerDay" in why:
                    break  # 1日の上限を使い切った。待っても戻らないので次のモデルへ
        if i < retries:
            wait = 20 * (i + 1)
            if deadline and deadline - time.monotonic() - wait < 30:
                break
            time.sleep(wait)
        i += 1
    raise GeminiError(f"Gemini 呼び出し失敗: {last}(model={model})")
