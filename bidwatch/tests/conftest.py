"""单测公共夹具:不弹真实桌面通知,只记录。"""

import pytest

import bidwatch.notify.desktop as desktop


@pytest.fixture(autouse=True)
def no_real_toast(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(desktop, "notify", lambda title, body: calls.append((title, body)) or True)
    return calls
