"""P1 第二批解析测试:chdtp 列表行/直链/截止时间/正文截取、sgcc 拦截 JSON 提取(全部离线)。"""

from bidwatch.sites.chdtp import detail_deadline, extract_body_text, parse_list_rows
from bidwatch.sites.normalize import norm_date, norm_time
from bidwatch.sites.sgcc_ecp import detail_url, extract_rows

_CHDTP_HTML = """
<table>
<tr style="height: 33px;"><td>货物</td>
<td><a href="javascript:toGetContent('zhaobiaogg/2026/12/10/zhaobiaogg_3952361_40926.html')"
       title="包头东华热电有限公司2号机组循环水冷却塔内部综合治理项目招标公告">包头东华热电…项目招标公告</a></td>
<td>[2026-12-10]</td></tr>
<tr style="height: 33px;"><td>服务</td>
<td><a href="javascript:gotoInfo('rmit/2026/12/09/rmit_3952305_17549.html')"
       title="黑龙江华电齐齐哈尔热电有限公司询比采购公告">黑龙江华电齐齐哈尔…询比采购公告</a></td>
<td>[2026-12- 9]</td></tr>
<tr style="height: 33px;"><td><a href="javascript:toGetContentCg('HEX','某公司')" title="某公司">某公司</a></td><td>[2026-12-01]</td></tr>
</table>
"""


def test_chdtp_parse_rows():
    rows = parse_list_rows(_CHDTP_HTML)
    assert len(rows) == 2   # toGetContentCg(招标人链接)被排除
    title, date_str, path = rows[0]
    assert title.startswith("包头东华热电")
    assert path == "zhaobiaogg/2026/12/10/zhaobiaogg_3952361_40926.html"
    assert rows[1][2].startswith("rmit/")


def test_chdtp_deadline_and_body():
    body = ("包头东华热电项目公告 正文 4.1 获取招标文件时间：2026-12-10 08:30到2026-12-16 17:00。 "
            "5.1 递交截止时间：2026-12-31 09:00。 六、开标时间 关于我们 联系方式")
    assert detail_deadline(body) == "2026-12-31 09:00"
    assert detail_deadline("没有截止时间") is None
    seg = extract_body_text(body)
    assert seg.startswith("正文") is False and "开标时间" in seg and "关于我们" not in seg


def test_normalize_paths_dates():
    assert norm_date("20261210") == "2026-12-10"
    assert norm_date("2026-12-9") == "2026-12-09"
    assert norm_time(1765300000000).startswith("2025-12-")   # 毫秒时间戳
    assert norm_time("") is None


def test_chdtp_path_date_fallback():
    # 配方 3:行内无日期时由 URL 路径兜底(引擎/适配器侧逻辑,这里验证正则)
    import re
    m = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})", "zhaobiaogg/2026/12/10/x.html")
    assert f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" == "2026-12-10"


def test_sgcc_extract_rows_both_shapes():
    shape_a = {"data": {"noteList": [{"id": "1", "title": "国网某批次物资招标公告", "doctype": "doczbcg",
                                      "firstPageMenuId": "2018060501171111", "bidEndTime": 1767138000000}]}}
    shape_b = {"resultValue": {"data": {"rows": [{"noticeId": "2", "noticeTitle": "国网 another",
                                                  "doctype": "doczbcg", "noticePublishTime": "2026-12-09 10:00:00"}]}}}
    rows = extract_rows([shape_a, shape_b, {"data": {"noteList": []}}, "junk"])
    assert len(rows) == 2
    r0 = rows[0]
    assert detail_url(r0) == "https://ecp.sgcc.com.cn/ecp2.0/portal/#/doc/doczbcg/1_2018060501171111"
    assert norm_time(r0["bidEndTime"]) is not None
    assert norm_date(shape_b["resultValue"]["data"]["rows"][0]["noticePublishTime"]) == "2026-12-09"


def test_sgcc_dedup_and_requires_fields():
    dup = {"data": {"noteList": [{"id": "9", "title": "t"}, {"id": "9", "title": "t"}]}}
    assert len(extract_rows([dup])) == 1
    assert extract_rows([{"data": {"noteList": [{"title": "no id"}]}}]) == []


def test_cweme_uses_time_window_only_on_catchup(monkeypatch):
    """U2:停摆补漏轮带 startDate/endDate;常规轮次不带(保持已验证的首页+增量停止路径)。"""
    import asyncio
    from datetime import datetime, timedelta

    import bidwatch.sites.cweme as cw
    from bidwatch.windows import Window

    calls: list[dict] = []

    class _Resp:
        status_code = 200
        text = '{"data": [], "count": 0}'

    monkeypatch.setattr(cw.http, "http_get", lambda session, url, **kw: _Resp())
    monkeypatch.setattr(cw.http, "http_post",
                        lambda session, url, data=None, **kw: (calls.append(dict(data)), _Resp())[1])

    async def collect(adapter, window):
        return [it async for it in adapter.scrape_list(None, window)]

    now = datetime(2026, 12, 11, 9, 0)
    adapter = cw.CwemeAdapter()
    catchup = Window(start=now - timedelta(days=3), end=now, max_pages=20, missed_days=3,
                     deep_paging=False, is_catchup=True)
    asyncio.run(collect(adapter, catchup))
    assert len(calls) == 3 and all(c["startDate"] == "2026-12-08 09:00:00" and c["endDate"] == "2026-12-11 09:00:00"
                                   for c in calls)
    calls.clear()
    normal = Window(start=now - timedelta(hours=24), end=now, max_pages=5, missed_days=0,
                    deep_paging=False, is_catchup=False)
    asyncio.run(collect(adapter, normal))
    assert calls and all(c["startDate"] == "" and c["endDate"] == "" for c in calls)


def test_neep_truncation_rule_and_jsonp():
    from bidwatch.sites.neep import parse_list_jsonp, title_looks_truncated
    assert title_looks_truncated("国家能源集团天津电力有限公司-天津国能盘山发电有限责任公司-")
    assert not title_looks_truncated("国电电力秦皇岛发电有限责任公司自动消防系统外委维护询价采购")
    rows = parse_list_jsonp('bwc({"respCode":"0000","data":{"rows":[{"inquireName":"AVC 采购","inquireCode":"X1"}]}})')
    assert rows and rows[0]["inquireCode"] == "X1"
    assert parse_list_jsonp('bwc({"respCode":"9999","data":null})') == []
    assert parse_list_jsonp("<html>400</html>") == []


def test_ego_build_code_embeds_params():
    """ego 脚本环境不反映后续调用的环境变量,参数必须写进代码串(曾导致门户站每轮只查第一个关键词)。"""
    from bidwatch.nodes.ego import build_code
    code = build_code("chng", ["A&B", "自动电压"], pages=3)
    assert code.startswith("globalThis.__BW = {" + '"task": "chng"')
    assert '"keywords": ["A&B", "自动电压"]' in code and '"pages": 3' in code
    assert "await import('file:///" in code and "ego_bridge.mjs" in code


def test_cweme_uses_numeric_id_for_detail():
    """犀维详情接口只认数字 id(传 gg_id 返回空):标识与链接都必须用数字 id。"""
    from bidwatch.sites.cweme import detail_text, detail_url, native_id_of, pdf_obj_id
    item = {"id": 1925693, "gg_id": "8af894dda1fb770401a25fd6ebf113d0", "message_title": "【某电厂】招标公告"}
    assert native_id_of(item) == "1925693"
    assert detail_url("1925693", "招标公告").endswith("/zbggDetail.jsp?id=1925693")
    assert detail_url("1925693", "非招标公告").endswith("/fzbggDetail.jsp?id=1925693")
    assert native_id_of({"gg_id": "abc"}) == "abc"
    assert pdf_obj_id("http://bid.cdt-ec.com/dtdzzb/cgUploadController.do?downLoadFileOut&extend=pdf&objId=8af894dda1fb") == "8af894dda1fb"
    assert pdf_obj_id("") is None and pdf_obj_id(None) is None
    data = {"message_title": "【某电厂】招标公告", "pro_overvier": "<p>本项目含&nbsp;AVC 系统</p>",
            "bid_tenderer": "某电厂", "message_content": "无文本内容", "deadline": ""}
    text = detail_text(data, "招标公告 全文")
    assert text.startswith("【某电厂】招标公告")
    assert "项目概况:本项目含 AVC 系统" in text and "招标人:某电厂" in text and "正文:招标公告 全文" in text
    assert "无文本内容" not in text and "截止时间" not in text
    assert detail_text(None) is None and detail_text({"message_title": ""}) is None
    assert detail_text({"message_title": "只有标题"}) == "只有标题"


def test_pdf_text_extraction_keeps_raw_and_compact():
    from bidwatch.sites.pdf_text import _fitz, extract_pdf_text

    fitz = _fitz()
    assert extract_pdf_text(b"not a pdf") is None and extract_pdf_text(b"") is None
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "AVC auto", fontname="helv")
    try:
        page.insert_text((72, 130), "自动电压控制装置 采购", fontname="china-s")
    except Exception:
        pass
    data = doc.tobytes()
    doc.close()
    text = extract_pdf_text(data)
    assert text is not None and "AVC" in text
    raw, compact = text.split("\n[无空白版]\n")
    assert " " not in compact            # 去空白版:跨空格的关键词也能子串命中
    if "自动电压" in raw:
        assert "自动电压控制装置采购" in compact
