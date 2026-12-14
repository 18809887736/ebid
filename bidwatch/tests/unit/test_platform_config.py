"""config.yaml 按平台取值(windows / linux / darwin / posix / default)。"""

from __future__ import annotations

import os

import bidwatch.paths as paths
from bidwatch.config import load_config, resolve_platform_values

RAW = {
    "nodes": {"ego": {"exe": {"windows": r"C:\ego.exe"}, "timeout_s": 240}},
    "notify": {"agently_exe": {"windows": r"C:\a.CMD", "linux": "/usr/local/bin/agently-cli"}},
    "x": {"posix": "/p", "default": "d"},
    "lst": [{"default": 1}, {"windows": 2}, 3],
    "sites": {"chng": {"name": "华能", "enabled": True}},
}


def test_windows_picks_windows_then_default():
    r = resolve_platform_values(RAW, platform="windows")
    assert r["nodes"]["ego"]["exe"] == r"C:\ego.exe"
    assert r["notify"]["agently_exe"] == r"C:\a.CMD"
    assert r["x"] == "d"                         # Windows 不取 posix
    assert r["lst"] == [1, 2, 3]


def test_linux_picks_linux_then_posix_then_default_and_drops_missing():
    r = resolve_platform_values(RAW, platform="linux")
    assert "exe" not in r["nodes"]["ego"]        # 没配 linux:去掉键,代码回落到默认值(按 PATH 找)
    assert r["nodes"]["ego"]["timeout_s"] == 240
    assert r["notify"]["agently_exe"] == "/usr/local/bin/agently-cli"
    assert r["x"] == "/p"
    assert r["lst"] == [1, 3]


def test_ordinary_mappings_untouched_and_input_not_mutated():
    r = resolve_platform_values(RAW, platform="darwin")
    assert r["sites"] == RAW["sites"]
    assert RAW["nodes"]["ego"]["exe"] == {"windows": r"C:\ego.exe"}


def test_repo_config_gives_platform_appropriate_paths():
    raw = load_config(paths.CONFIG_PATH).raw
    ego_exe = ((raw.get("nodes") or {}).get("ego") or {}).get("exe", "ego-browser")
    agently = (raw.get("notify") or {}).get("agently_exe") or "agently-cli"
    if os.name == "nt":
        assert ego_exe.lower().endswith("ego-browser.exe")
        assert agently.lower().endswith(".cmd")
    else:
        assert "\\" not in ego_exe and "\\" not in agently   # Linux/WSL 不会拿到 Windows 路径
