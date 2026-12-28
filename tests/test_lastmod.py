from core.build import content_digest, page_lastmod


def test_same_hash_keeps_old_date():
    prev = {"index.html": {"hash": "abc", "lastmod": "2026-12-01"}}
    assert page_lastmod(prev, "index.html", "abc", "2026-12-14")["lastmod"] == "2026-12-01"


def test_changed_or_new_page_gets_today():
    prev = {"index.html": {"hash": "abc", "lastmod": "2026-12-01"}}
    assert page_lastmod(prev, "index.html", "xyz", "2026-12-14") == {"hash": "xyz", "lastmod": "2026-12-14"}
    assert page_lastmod(prev, "about/index.html", "abc", "2026-12-14")["lastmod"] == "2026-12-14"
    assert page_lastmod({"index.html": "broken"}, "index.html", "abc", "2026-12-14")["lastmod"] == "2026-12-14"


def _html(title="t", desc="d", nav="1.0kg", main="本文", foot="f"):
    return (f'<head><title>{title}</title>\n<meta name="description" content="{desc}"></head>'
            f"<aside>{nav}</aside><main>\n{main}\n</main><footer>{foot}</footer>")


def test_digest_ignores_shared_menu_and_footer():
    assert content_digest(_html()) == content_digest(_html(nav="0.9kg", foot="g"))


def test_digest_follows_page_content():
    base = content_digest(_html())
    assert base not in {content_digest(_html(title="x")), content_digest(_html(desc="x")), content_digest(_html(main="x"))}
    assert content_digest("<p>a</p>") != content_digest("<p>b</p>")
