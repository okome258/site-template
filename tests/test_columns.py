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
