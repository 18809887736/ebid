"""词库预演(OPS-11、Q-11):对最近扫描到的全部标题判定,含未命中的;支持临时传词。"""

import pytest

import bidwatch.paths as paths
import bidwatch.storage.db as db
import bidwatch.storage.repo as repo
from bidwatch import history


@pytest.fixture()
def titles_db(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CONFIG_PATH", tmp_path / "missing.yaml")   # 不依赖真实配置
    return paths.DB_PATH


def test_preview_vocab_covers_unmatched_titles(titles_db, capsys, monkeypatch):
    conn = db.connect(titles_db)
    db.init_schema(conn)
    repo.seen_titles_record(conn, "fake", [
        ("某电厂 AVC 系统改造招标公告", "n1", "http://x/1", "2026-12-10", "列表页"),
        ("办公楼保洁服务招标", "n2", "http://x/2", "2026-12-10", "列表页"),
        ("二次设备框架采购公告", "n3", "http://x/3", "2026-12-10", "列表页"),
        ("钢材采购公告", "n4", "http://x/4", "2026-12-10", "列表页"),
    ])
    conn.close()

    assert history.preview_vocab(db_path=titles_db, include=["avc"], batch_penetrate=["二次设备"],
                               exclude=["保洁"], show=10) == 0
    out = capsys.readouterr().out
    assert "扫描到的 4 条公告" in out
    assert "标题命中 1 | 待穿透 1 | 被排除 1 | 未命中 1" in out
    assert "某电厂 AVC 系统改造招标公告" in out and "钢材采购公告" not in out

    # 临时加一个核心词:原本未命中的标题现在被列出(这正是「改词库前预演」要回答的问题)
    capsys.readouterr()
    history.preview_vocab(db_path=titles_db, include=["avc", "钢材"], show=10)
    out = capsys.readouterr().out
    assert "标题命中 2" in out and "[钢材] fake | 钢材采购公告" in out


def test_preview_vocab_without_data_or_words(titles_db, capsys):
    conn = db.connect(titles_db)
    db.init_schema(conn)
    conn.close()
    assert history.preview_vocab(db_path=titles_db, include=["avc"]) == 2
    assert "还没有扫描记录" in capsys.readouterr().out
    assert history.preview_vocab(db_path=titles_db, include=[]) == 2
    assert "include 为空" in capsys.readouterr().out
