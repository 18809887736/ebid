"""P0 配置与退出码测试:正常加载、错误定位(RR-09)、红线凭据断言、退出码严重度。"""

from __future__ import annotations

from pathlib import Path

import pytest

from bidwatch import exitcodes
from bidwatch.config import ConfigError, find_credential_violations, load_config


def test_load_real_repo_config():
    cfg = load_config(Path(__file__).resolve().parents[2] / "config.yaml")
    assert "AVC" in cfg.include and "二次设备" in cfg.batch_penetrate and "保洁" in cfg.exclude
    assert cfg.schedule_runs == ["08:30", "14:30"]
    assert cfg.pub_date_span_days == 30
    # 上线态:一期 5 站(D-18)+ 2026-12-11 以灰度接入的三站(W07 国能e购、W08 华能(ego 节点)、W09 电工专区),
    # 三站于 2026-12-15 灰度转正——八站全部正常通知,没有灰度站;国电投(espic)不自动化
    notifying = {"chnenergy", "cweme", "chdtp", "sgcc", "cdt_portal", "sgcc_etp", "neep", "chng"}
    assert {s.key for s in cfg.enabled_sites()} == notifying
    assert {s.key for s in cfg.enabled_sites() if s.gray} == set()
    assert cfg.sites["espic"].enabled is False
    assert cfg.sites["chng"].node == "ego"
    # 2026-12-11 上线:agently 过渡通道实测送达,notify 已开;SMTP 授权码就位后叠加为第二通道
    assert cfg.notify_enabled is True
    assert set(cfg.sites) >= {"chnenergy", "cweme", "chdtp", "sgcc", "sgcc_etp", "cdt_portal"}
    assert cfg.sites["cdt_portal"].node == "ego"
    assert find_credential_violations(cfg.raw) == []   # 红线:配置无凭据


def test_missing_file_reports_path(tmp_path: Path):
    with pytest.raises(ConfigError) as ei:
        load_config(tmp_path / "nope.yaml")
    assert "nope.yaml" in str(ei.value)


def test_bad_schedule_reports_field(tmp_path: Path):
    p = tmp_path / "config.yaml"
    p.write_text("schedule:\n  runs:\n    - '8:30x'\nkeywords:\n  include: [AVC]\n", encoding="utf-8")
    with pytest.raises(ConfigError) as ei:
        load_config(p)
    assert "schedule.runs" in str(ei.value)


def test_credential_violation_detected():
    raw = {"notify": {"smtp_primary": {"host": "smtp.qq.com", "password": "secret123"}}}
    assert find_credential_violations(raw) == ["notify.smtp_primary.password"]
    assert find_credential_violations({"notify": {"smtp_primary": {"host": "x", "password": ""}}}) == []


def test_exitcode_severity():
    assert exitcodes.worst(0, 2) == 2
    assert exitcodes.worst(2, 4) == 2
    assert exitcodes.worst(2, 3) == 3      # FR-40:并存取最严重(3>2>4)
    assert exitcodes.worst(0, 4) == 4
    assert exitcodes.worst(0) == 0


def test_doctor_returns_exit_code_and_list(capsys):
    """bw doctor 必须打印并返回退出码;collect_checks 只返回清单、不打印。"""
    from bidwatch import doctor

    checks = doctor.collect_checks()
    assert isinstance(checks, list) and checks and all(len(c) == 3 for c in checks)
    assert all(c[0] in ("PASS", "FAIL", "WARN") for c in checks)
    assert capsys.readouterr().out == ""            # collect_checks 不打印
    code = doctor.run_doctor()
    assert code in (0, 2) and isinstance(code, int)
    out = capsys.readouterr().out
    assert "bidwatch doctor" in out and "结论:" in out
