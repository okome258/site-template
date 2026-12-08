"""コラム(sites/furusato/columns.py)の点検ロジックのテスト。APIは呼ばない。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sites" / "furusato"))

import columns  # noqa: E402
from core.gemini import pick_model  # noqa: E402

TOPIC = {"id": "rice-per10k", "cat": "rice", "kind": "per10k", "title": "ふるさと納税のお米は1万円で何キロ届く？",
         "keyword": "ふるさと納税 米 1万円 何キロ"}
FACTS = {"1万円あたりの量 1位": "10.5kg", "中央値": "5.9kg", "表": [{"寄付額": "19,000円", "内容量": "20kg"}]}


def _out(extra=""):
    body = "寄付19,000円で20kgの返礼品が、1万円あたり10.5kgでいちばん多い結果でした。真ん中は5.9kgです。" * 4
    return {"lead": "1万円で届くお米は、量の多いもので10.5kgです。" + extra, "summary": "お米は1万円で最大10.5kg。",
            "sections": [{"h2": f"疑問{c}？", "body": body} for c in "あいう"]}


def test_ok():
    assert columns.check(_out(), TOPIC, FACTS) == []


def test_made_up_number_rejected():
    probs = columns.check(_out("平均は7.2kgです。"), TOPIC, FACTS)
    assert any("7.2" in p for p in probs)


def test_banned_words_rejected():
    probs = columns.check(_out("口コミでも人気です。"), TOPIC, FACTS)
    assert any("口コミ" in p for p in probs)


def test_shape():
    assert columns.check({"lead": "x"}, TOPIC, FACTS) == ["形が違う"]
    o = _out()
    o["sections"] = o["sections"][:2]
    assert any("見出し" in p for p in columns.check(o, TOPIC, FACTS))


def test_topics_mixed_and_unique():
    cats = [{"id": f"c{i}", "name": f"品{i}", "unit": "kg"} for i in range(5)]
    ts = columns.topic_list(cats)
    ids = [t["id"] for t in ts]
    assert len(ids) == len(set(ids)) == 20
    assert ts[0]["kind"] == "per10k" and ts[1]["kind"] == "per10k"
    assert len({t["kind"] for t in ts[:6]}) >= 2  # 同じ切り口ばかり続かない


def test_pick_model():
    ms = [{"name": "models/gemini-9.0-flash-lite", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-4.0-flash-preview", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-3.8-pro", "supportedGenerationMethods": ["generateContent"]}]
    assert pick_model(ms) == "gemini-3.8-flash"


def test_mixup_rejected():
    labels = {"1位|最大|いちばん多": "10.5kg", "中央値|真ん中|平均": "5.9kg"}
    o = _out("真ん中は10.5kgです。")
    assert any("別の値" in p for p in columns.check(o, TOPIC, FACTS, labels))
    assert columns.check(_out(), TOPIC, FACTS, labels) == []  # 1位=10.5、真ん中=5.9 と正しく書いた文は通る


def test_load_skips_broken(tmp_path):
    (tmp_path / "bad.json").write_text('{"id": "x"}', encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    ok = {"id": "a", "cat": "rice", "title": "t", "date": "2026-12-05", "lead": "l", "summary": "s",
          "sections": [{"h2": "h", "body": "b1\nb2"}]}
    (tmp_path / "a.json").write_text(json.dumps(ok, ensure_ascii=False), encoding="utf-8")
    docs = columns.load(tmp_path)
    assert [d["id"] for d in docs] == ["a"] and docs[0]["paras"][0]["ps"] == ["b1", "b2"]


def test_generate_retries_timeout_and_drops_thinking(monkeypatch):
    import requests
    from core import gemini
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    calls = []

    class R:
        def __init__(self, code, body=None):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    def fake_post(url, json, headers, timeout):
        calls.append("thinkingConfig" in json["generationConfig"])
        if len(calls) == 1:
            raise requests.ReadTimeout()
        if len(calls) == 2:
            return R(400)
        return R(200, {"candidates": [{"content": {"parts": [{"text": '{"thinking": 1}', "thought": True},
                                                                {"text": '{"ok": 1}'}]}}]})

    monkeypatch.setattr(gemini.requests, "post", fake_post)
    assert gemini.generate_json("p", model="m") == {"ok": 1}
    assert calls == [True, True, False]


def test_generate_gives_up_before_deadline(monkeypatch):
    import time as _t
    import pytest
    from core import gemini
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(gemini.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("呼ばない")))
    with pytest.raises(gemini.GeminiError):
        gemini.generate_json("p", model="m", deadline=_t.monotonic() + 10)


def test_rank_models_fallback_order():
    from core.gemini import rank_models
    ms = [{"name": "models/gemini-9.0-flash-lite", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
          {"name": "models/gemini-4.0-flash-preview", "supportedGenerationMethods": ["generateContent"]}]
    assert rank_models(ms) == ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-9.0-flash-lite"]


def test_429_per_day_switches_model(monkeypatch):
    """1日の上限(429 PerDay)なら待たずに次のモデルで書く。"""
    import importlib.util
    import time as _t
    from core import gemini
    from pathlib import Path as _P
    spec = importlib.util.spec_from_file_location("wc", _P(__file__).resolve().parent.parent / "scripts" / "write_column.py")
    wc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wc)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    slept = []
    monkeypatch.setattr(gemini.time, "sleep", lambda s: slept.append(s))

    class R:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    def fake_post(url, **k):
        if "/models/a:" in url:
            return R(429, {"error": {"status": "RESOURCE_EXHAUSTED", "details": [
                {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})
        return R(200, {"candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}]})
    monkeypatch.setattr(gemini.requests, "post", fake_post)
    out, m = wc.ask("p", ["a", "b"], "a", _t.monotonic() + 300)
    assert out == {"ok": 1} and m == "b" and slept == []
