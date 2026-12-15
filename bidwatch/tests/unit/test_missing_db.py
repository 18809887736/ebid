"""只读工具在库文件还不存在时(新装、换机器、WSL 副本)给出下一步提示,不抛 Traceback,也不顺手建库。"""

import pytest

import bidwatch.paths as paths
from bidwatch import cli, exitcodes, history


@pytest.fixture()
def no_db(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CONFIG_PATH", tmp_path / "missing.yaml")   # 不依赖真实配置
    assert not paths.DB_PATH.exists()
    return paths.DB_PATH


def test_ro_conn_raises_friendly_error(no_db):
    with pytest.raises(history.DatabaseMissing) as ei:
        history._ro_conn()
    assert "bw run" in str(ei.value)
    assert not no_db.exists()


@pytest.mark.parametrize("argv", [
    ["status"],
    ["history"],
    ["history", "--status", "gray"],
])
def test_cli_readonly_commands_without_db(no_db, capsys, argv):
    assert cli.main(argv) == exitcodes.ALERT
    out = capsys.readouterr().out
    assert "还没有数据库" in out and "bw run" in out
    assert not no_db.exists(), "只读工具不应建库"


def test_vocab_without_db(no_db, capsys):
    assert history.preview_vocab(include=["avc"]) == 2
    assert "还没有数据库" in capsys.readouterr().out
    assert not no_db.exists()
