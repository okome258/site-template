import importlib.util
from pathlib import Path

_p = Path(__file__).resolve().parent.parent / "sites" / "kome" / "fetch.py"
_s = importlib.util.spec_from_file_location("kome_fetch", _p)
kome = importlib.util.module_from_spec(_s)
_s.loader.exec_module(kome)


def _it(per_kg, brand="", blend=False):
    return {"per_kg": per_kg, "brand": brand, "blend": blend}


def _band(*rows):
    return {"id": "10", "label": "10kg前後", "all": list(rows)}


def test_mochi_without_the_word_mochigome():
    assert kome.kind_of("【業務用】佐賀県 もち白米 30kg（10kg×3）精米済")[0] == "mochi"
    assert kome.kind_of("白米 10kg もちもち食感")[0] == "hakumai"


def test_named_best_skips_blend_and_unnamed():
    b = _band(_it(348, blend=True), _it(358), _it(380, "コシヒカリ", True), _it(394, "ひとめぼれ"))
    n = kome.named_best([b])[0]
    assert (n["item"]["brand"], n["rank"], n["diff"]) == ("ひとめぼれ", 4, 46)
    assert kome.named_best([_band(_it(348, blend=True))]) == []


def test_brand_market_needs_three_items_and_two_brands():
    a = [_it(v, "A") for v in (400, 500, 600)]
    c = [_it(v, "C") for v in (300, 310, 450)]
    m = kome.brand_market([_band(*a, *c, _it(1, "D"), _it(2, "A", True))])
    assert [(r["brand"], r["min"], r["median"], r["count"]) for r in m["rows"]] == [("C", 300, 310, 3), ("A", 400, 500, 3)]
    assert kome.brand_market([_band(*a)]) is None
