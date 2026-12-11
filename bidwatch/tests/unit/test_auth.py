"""auth 文件通道测试:不经终端输入写入 DPAPI 凭据库(输出与落盘文件里都不出现授权码明文)。"""

from __future__ import annotations

from pathlib import Path

import pytest

import bidwatch.paths as paths
from bidwatch import cli, secrets


@pytest.fixture(autouse=True)
def real_credential_store(monkeypatch):
    """本文件验证的就是凭据读写:换回真实读取函数(仍只写临时目录)。"""
    monkeypatch.setattr(secrets, "load_password", secrets.real_load_password)


def test_parse_code_file_formats(tmp_path: Path):
    f = tmp_path / "qq_code.txt"
    f.write_text("QQ账号: someone@qq.com\n授权码:abcdefghijklmnop\n", encoding="utf-8")
    assert cli._parse_code_file(str(f)) == ("someone@qq.com", "abcdefghijklmnop")
    f.write_text("\n1783602@qq.com\nabcdefghijklmnop\n\n", encoding="utf-8-sig")
    assert cli._parse_code_file(str(f)) == ("1783602@qq.com", "abcdefghijklmnop")
    f.write_text("abcdefghijklmnop\n", encoding="utf-8")   # 只有授权码
    assert cli._parse_code_file(str(f)) == (None, "abcdefghijklmnop")


def test_auth_set_from_code_file(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME_DIR", tmp_path)
    f = tmp_path / "qq_code.txt"
    f.write_text("someone@qq.com\nabcdefghijklmnop\n", encoding="utf-8")
    rc = cli.main(["auth", "set", "smtp_primary", "--code-file", str(f)])
    assert rc == 0
    assert not f.exists()                                            # 明文文件用完即删
    assert secrets.load_password("smtp_primary") == ("someone@qq.com", "abcdefghijklmnop")
    stored = (tmp_path / "secrets.json").read_text(encoding="utf-8")
    assert "abcdefghijklmnop" not in stored                          # 落盘的是 DPAPI 密文


def test_auth_set_rejects_malformed_code(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME_DIR", tmp_path)
    f = tmp_path / "qq_code.txt"
    f.write_text("someone@qq.com\nshort\n", encoding="utf-8")
    rc = cli.main(["auth", "set", "smtp_primary", "--code-file", str(f)])
    assert rc == 2
    assert secrets.load_password("smtp_primary") is None
    assert f.exists()                                                # 未写入成功不删文件
