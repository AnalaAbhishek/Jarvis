from jarvis_brain.tools.web import is_public_host, page_text, parse_results

PAGE = """
<div class="result"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=x">Example <b>Title</b></a>
<a class="result__snippet" href="x">A &amp; B snippet</a></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ad</a><a class="result__snippet">ad</a></div>
<div class="result"><a class="result__a" href="https://second.org/page">Second</a><a class="result__snippet">two</a></div>
"""


def test_parse_results_unwraps_urls_and_skips_ads():
    r = parse_results(PAGE)
    assert [x["url"] for x in r] == ["https://example.com/a", "https://second.org/page"]
    assert r[0]["title"] == "Example Title" and r[0]["snippet"] == "A & B snippet"


def test_page_text_strips_scripts():
    t = page_text("<html><head><title>x</title></head><body><script>alert(1)</script><p>Hello &amp; <b>world</b></p></body></html>")
    assert t == "Hello & world"


def test_private_hosts_refused():
    assert not is_public_host("127.0.0.1")
    assert not is_public_host("localhost")
    assert not is_public_host("192.168.1.10")
    assert not is_public_host("169.254.169.254")
