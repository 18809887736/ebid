"""标定回归(P4/SITE-G5,设计稿 §13):夹具离线判定 + --live 真站冒烟。

用法:python -m bidwatch selftest --site chdtp [--live]
- 夹具模式(默认):tests/fixtures/<site>/ 录制的真实样本过适配器解析函数,
  对照 tests/calibration/<site>.json 的期望(已知公告 native_id/最小条数/字段)。
- 毒夹具:文件名前缀 challenge_(须判 blocked)/ empty_(须判 empty_page),失败模式回归。
- --live:走生产同一路径真站采集一次,只做最小条数与无挑战检查(只读,SITE-G3)。
适配器改动后必跑(SITE-G5);不通过不得发布。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import classify, exitcodes, paths
from .sites import registry

ROOT = Path(__file__).resolve().parent.parent / "tests"


def _load_calibration(site: str) -> dict:
    p = ROOT / "calibration" / f"{site}.json"
    if not p.exists():
        raise FileNotFoundError(f"标定文件缺失: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def run_selftest(site: str, live: bool = False) -> int:
    registry.auto_discover()
    results: list[tuple[str, str, str]] = []   # (PASS/FAIL, 检查, 详情)
    try:
        calib = _load_calibration(site)
    except FileNotFoundError as e:
        print(f"[FAIL] {e}")
        return exitcodes.ALERT
    try:
        adapter_cls = registry.get_adapter(site)
    except registry.SiteNotImplemented as e:
        print(f"[FAIL] {e}")
        return exitcodes.ALERT

    import importlib
    module_names = {"sgcc": "sgcc_ecp"}   # 站点代号 → 模块名(其余同名)
    mod = importlib.import_module(
        f".sites.{module_names.get(site, site)}", package=__package__.rsplit(".", 1)[0])

    fix_dir = ROOT / "fixtures" / site
    for check in calib.get("fixture_checks", []):
        name, parser_name = check.get("file"), check.get("parser")
        path = fix_dir / name
        if not path.exists():
            results.append(("FAIL", f"夹具 {name}", "文件缺失"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        parser = getattr(mod, parser_name, None)
        if parser is None:
            results.append(("FAIL", f"解析器 {parser_name}", "模块中不存在"))
            continue
        parsed = parser(text)
        detail = f"{len(parsed)} 条"
        ok = True
        min_items = check.get("min_items")
        if min_items is not None and len(parsed) < min_items:
            ok, detail = False, f"仅 {len(parsed)} 条(<{min_items})"
        expect_ids = check.get("expect_native_ids") or []
        if expect_ids and ok:
            blob = json.dumps(parsed, ensure_ascii=False, default=str)   # 兼容 tuple/dict/str 解析形态
            for want in expect_ids:
                if want not in blob:
                    ok, detail = False, f"缺少期望 native_id: {want}"
        value_check = check.get("expect_value")
        if value_check is not None and ok:
            ok = parsed == value_check
            detail = "值一致" if ok else f"得到 {str(parsed)[:60]!r}"
        results.append(("PASS" if ok else "FAIL", f"夹具 {name} × {parser_name}", detail))

    # 毒夹具(失败模式回归):challenge_ 原始源码直接判(_$luasec 标志,§classify);
    # empty_ 模拟可见文本提取:去 head/script/style 与标签后应判 empty_page。
    import re as _re
    for path in sorted(fix_dir.glob("challenge_*")):
        raw = path.read_text(encoding="utf-8", errors="replace")[:3000]
        kind, _ = classify.classify_page("x", raw, "")
        results.append(("PASS" if kind == "blocked" else "FAIL",
                        f"毒夹具 {path.name}", f"判为 {kind}(期望 blocked)"))
    for path in sorted(fix_dir.glob("empty_*")):
        raw = path.read_text(encoding="utf-8", errors="replace")[:3000]
        plain = _re.sub(r"<(script|style|head)\b.*?</\1>", " ", raw,
                        flags=_re.DOTALL | _re.IGNORECASE)
        plain = _re.sub(r"<[^>]+>", " ", plain)
        kind, _ = classify.classify_page("", plain, "")
        results.append(("PASS" if kind == "empty_page" else "FAIL",
                        f"毒夹具 {path.name}", f"判为 {kind}(期望 empty_page)"))

    if live:
        live_expect = calib.get("live") or {}
        try:
            import asyncio

            from .windows import compute_window
            # 真站模式按生产同一路径:逐词查询类适配器(cdt_portal/neep)需要当前词库
            try:
                from .config import load_config
                live_cfg = load_config(paths.CONFIG_PATH)
            except Exception:
                from .config import AppConfig
                live_cfg = AppConfig()
            nodes = live_cfg.raw.get("nodes") or {}
            adapter = adapter_cls({
                "keywords": list(live_cfg.include),
                "ego_exe": (nodes.get("ego") or {}).get("exe", "ego-browser"),
                "timeout_s": int((nodes.get("ego") or {}).get("timeout_s", 240)),
            })
            w = compute_window(None)

            async def _collect():
                out = []
                async for it in adapter.scrape_list(ctx=None, window=w):
                    out.append(it)
                    if len(out) >= 500:
                        break
                return out
            items = asyncio.run(_collect())
            min_live = live_expect.get("min_items", 1)
            ok = len(items) >= min_live
            results.append(("PASS" if ok else "FAIL", "live 真站采集",
                            f"{len(items)} 条(≥{min_live})"))
            # ACC-02:已知的历史公告用同样方式仍能取回(站点改版或链接失效时会在这里暴露)
            # 逐词查询类站点(大唐门户)没有详情接口:改查「已知公告仍出现在采集结果里」
            for known in live_expect.get("known_in_list", []):
                hit = any(known["title_contains"] in it.title for it in items)
                results.append(("PASS" if hit else "FAIL",
                                f"live 已知公告仍在结果中 {known['title_contains'][:16]}…",
                                "在" if hit else "不在(站点可能改版,或该公告已不再返回)"))
            for known in live_expect.get("known", []):
                try:
                    text = asyncio.run(adapter.scrape_detail(ctx=None, url=known["url"]))
                except Exception:
                    text = None
                hit = bool(text) and known["title_contains"] in text
                results.append(("PASS" if hit else "FAIL",
                                f"live 已知公告 {known['title_contains'][:16]}…",
                                "仍能取回" if hit else "取不到或标题对不上(站点可能改版)"))
        except Exception as e:
            results.append(("FAIL", "live 真站采集", f"{type(e).__name__}: {str(e)[:100]}"))

    n_fail = sum(1 for s, _, _ in results if s == "FAIL")
    print(f"selftest {site}:")
    for s, name, detail in results:
        print(f"  [{s}] {name}: {detail}")
    print(f"结论: {n_fail} FAIL / {len(results) - n_fail} PASS"
          + ("(适配器改动未过标定,不得发布——SITE-G5)" if n_fail else ""))
    return exitcodes.OK if n_fail == 0 else exitcodes.ALERT
