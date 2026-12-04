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


def generate_json(prompt: str, model: str | None = None, temperature: float = 0.6, retries: int = 2) -> dict:
    """プロンプトを送り、JSONとして返ってきた答えを dict で返す。"""
    model = model or model_name()
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    last = ""
    for i in range(retries + 1):
        r = requests.post(f"{API}/models/{model}:generateContent", json=body,
                          headers={"x-goog-api-key": _key()}, timeout=120)
        if r.status_code == 200:
            try:
                parts = r.json()["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts)
                return json.loads(text)
            except (KeyError, IndexError, ValueError) as e:
                last = f"答えを読めませんでした({type(e).__name__})"
        else:
            last = f"HTTP {r.status_code}"
            if r.status_code not in (429, 500, 503):
                break
        if i < retries:
            time.sleep(20 * (i + 1))
    raise GeminiError(f"Gemini 呼び出し失敗: {last}(model={model})")
