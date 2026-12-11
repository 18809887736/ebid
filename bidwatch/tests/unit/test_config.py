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
    # 上线态(D-18 灰度配置):一期 5 站启用,sgcc_etp/二期站停用
    assert {s.key for s in cfg.enabled_sites()} == {"chnenergy", "cweme", "chdtp", "sgcc", "cdt_portal"}
    # notify 暂关:无人值守发信只有 SMTP 授权码一条路(agently 两阶段确认已被实测否决),
    # 用户生成授权码 auth set 后置 true(D-20)
    assert cfg.notify_enabled is False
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
