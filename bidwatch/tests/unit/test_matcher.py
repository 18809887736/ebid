"""P1 匹配器测试(FR-17~25 语义)。"""

from bidwatch.matcher import KeywordMatcher

M = KeywordMatcher(
    include=["avc", "agc", "自动电压"],
    batch_penetrate=["二次设备", "监控系统"],
    exclude=["保洁", "物业", "食堂"],
)


def test_exclude_first():
    r = M.classify_title("食堂保洁服务招标")
    assert not r.matched and r.excluded_by == "保洁"


def test_include_hit_case_insensitive():
    r = M.classify_title("某电厂 AVc 系统改造招标公告")
    assert r.matched and r.matched_by == "avc|标题"


def test_penetrate_trigger():
    r = M.classify_title("二次设备框架采购招标公告")
    assert not r.matched and r.need_penetration and r.penetrate_trigger == "二次设备"


def test_miss():
    r = M.classify_title("办公楼物业管理招标")
    assert not r.matched and not r.need_penetration and r.excluded_by == "物业"


def test_content_penetration_hit_and_miss():
    assert M.match_with_content("二次设备采购", "本项目含 AVC 自动电压控制系统").matched_by == "avc|正文"
    r = M.match_with_content("二次设备采购", "本项目为继电保护屏柜采购")
    assert not r.matched and r.need_penetration is False


def test_exclude_beats_content():
    r = M.match_with_content("二次设备采购(含食堂配套)", "含 AVC 系统")
    assert not r.matched and r.excluded_by == "食堂"


def test_empty_title_safe():
    assert not M.classify_title("").matched


def test_fullwidth_and_halfwidth_are_equivalent():
    """FR-25:全角字母数字与半角等价——「ＡＶＣ」「ＡＧＣ」要能命中词库里的「AVC」「AGC」。"""
    assert M.classify_title("某电厂ＡＶＣ系统改造招标公告").matched_by == "avc|标题"
    wide = KeywordMatcher(include=["ＡＧＣ"])   # 词库本身写成全角也一样
    assert wide.classify_title("AGC 调节系统采购").matched
    assert M.classify_title("ＡＢＣ 普通公告").matched is False
