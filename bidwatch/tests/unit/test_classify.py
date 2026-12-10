"""P1 分类测试(SITE-G7:blocked 永不算真空窗)与噪音过滤。"""

from bidwatch.classify import classify_page, is_notice_noise


def test_blocked_slider():
    kind, reason = classify_page("安全验证", "请按住滑块完成安全验证", "https://x/")
    assert kind == "blocked" and "未作为正常空结果" in reason


def test_blocked_short_page_signature():
    kind, _ = classify_page("首页", "访问过于频繁,请稍后再试", "https://x/")
    assert kind == "blocked"


def test_site_error_and_empty():
    assert classify_page("502 Bad Gateway", "x" * 100, "")[0] == "site_error"
    assert classify_page("", "", "")[0] == "empty_page"


def test_normal_page_none():
    assert classify_page("招标公告列表", "正文" * 500, "") is None


def test_noise_membership():
    assert is_notice_noise("平台升级维护公告")
    assert is_notice_noise("关于注册会员服务的通知")
    assert not is_notice_noise("某电厂 AVC 系统改造招标公告")
    assert is_notice_noise("", "")
