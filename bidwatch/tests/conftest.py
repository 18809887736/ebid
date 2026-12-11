"""单测公共夹具(NFR-26、NFR-27):任何测试都不碰生产数据,也不向真实邮箱发信。"""

import pytest

import bidwatch.notify.desktop as desktop
import bidwatch.notify.mailer as mailer
import bidwatch.paths as paths
import bidwatch.secrets as secrets

_REAL_LOAD_PASSWORD = secrets.load_password


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    """端到端测试强制使用临时数据目录:运行时路径(库、锁、日志、备份、待发落盘)一律指向临时目录。"""
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(paths, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(paths, "DB_PATH", runtime / "bidwatch.db")
    monkeypatch.setattr(paths, "LOCK_PATH", runtime / "lock")
    monkeypatch.setattr(paths, "LOG_DIR", runtime / "logs")
    monkeypatch.setattr(paths, "BACKUP_DIR", runtime / "backup")
    monkeypatch.setattr(paths, "SPOOL_DIR", runtime / "spool")


@pytest.fixture(autouse=True)
def no_real_toast(monkeypatch):
    """不弹真实桌面通知,只记录。"""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(desktop, "notify", lambda title, body: calls.append((title, body)) or True)
    return calls


@pytest.fixture(autouse=True)
def no_real_mail_or_credentials(monkeypatch):
    """测试不向真实邮箱发信:读不到真实凭据,真实发送函数被调用即报错。
    需要验证凭据读写本身的测试可以把 secrets.real_load_password 换回去。"""
    monkeypatch.setattr(secrets, "load_password", lambda channel: None)
    monkeypatch.setattr(secrets, "real_load_password", _REAL_LOAD_PASSWORD, raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("测试里不允许真实发信(NFR-26)")

    monkeypatch.setattr(mailer, "smtp_send", forbidden)
    monkeypatch.setattr(mailer, "agently_send", forbidden)
