"""内容安全(NFR-16、NFR-17、NFR-19,红线):公告内容一律视为不可信数据。"""

from bidwatch.sites.safety import allowed_hosts, clean_block, clean_text, is_private_host, url_allowed


def test_clean_text_strips_control_and_limits():
    assert clean_text("AVC\u200b 系统\x00招标\u202e公告") == "AVC 系统招标公告"
    assert clean_text("  多   空白\t换行\n标题  ") == "多 空白 换行 标题"
    assert len(clean_text("字" * 1000)) == 300
    assert clean_text(None) == "" and clean_text(123) == "123"


def test_clean_block_keeps_newlines():
    assert clean_block("第一段\x07正文\n\n\n\n第二段 ") == "第一段正文\n\n第二段"
    assert len(clean_block("x" * 100, 10)) == 10


def test_private_host():
    for host in ("127.0.0.1", "10.0.0.9", "192.168.1.1", "169.254.1.1", "172.16.0.1",
                 "0.0.0.0", "localhost", "a.localhost", "::1", "[::1]"):
        assert is_private_host(host), host
    assert not is_private_host("www.neep.shop")
    assert not is_private_host("8.8.8.8")
    assert not is_private_host("")


def test_url_allowed_whitelist():
    base = "https://www.neep.shop"
    assert url_allowed("https://www.neep.shop/html/x.html", base)
    assert url_allowed("http://www.neep.shop/x", base)
    assert url_allowed("HTTPS://WWW.NEEP.SHOP/x", base)
    assert not url_allowed("https://evil.example/x", base)
    assert url_allowed("https://gd-prod.oss-cn-beijing.aliyuncs.com/a.html", base,
                       ("gd-prod.oss-cn-beijing.aliyuncs.com",))
    assert not url_allowed("javascript:alert(1)", base)
    assert not url_allowed("file:///C:/x", base)
    assert not url_allowed("data:text/html,x", base)
    # 本机与内网地址即使被写进入口也不放行:生产白名单不得含本机地址
    assert not url_allowed("http://127.0.0.1:8000/x", base)
    assert not url_allowed("http://127.0.0.1:8000/x", "http://127.0.0.1:8000")
    assert not url_allowed("http://10.0.0.9/x", "http://10.0.0.9")
    assert not url_allowed("http://[::1]/x", base)
    assert not url_allowed("", base) and not url_allowed(None, base)
    assert allowed_hosts("http://10.0.0.9", ("a.example", "localhost")) == {"a.example"}
