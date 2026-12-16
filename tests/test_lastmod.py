from core.build import page_lastmod


def test_same_hash_keeps_old_date():
    prev = {"index.html": {"hash": "abc", "lastmod": "2026-12-01"}}
    assert page_lastmod(prev, "index.html", "abc", "2026-12-14")["lastmod"] == "2026-12-01"


def test_changed_or_new_page_gets_today():
    prev = {"index.html": {"hash": "abc", "lastmod": "2026-12-01"}}
    assert page_lastmod(prev, "index.html", "xyz", "2026-12-14") == {"hash": "xyz", "lastmod": "2026-12-14"}
    assert page_lastmod(prev, "about/index.html", "abc", "2026-12-14")["lastmod"] == "2026-12-14"
    assert page_lastmod({"index.html": "broken"}, "index.html", "abc", "2026-12-14")["lastmod"] == "2026-12-14"
