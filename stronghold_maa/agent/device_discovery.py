"""Discover devices for the desktop and task process without starting inference."""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from . import ldplayer14, mumu_nx
from .debug_cache import cleanup_debug_cache
from .runtime import debug_dir

_ROOT = Path(__file__).resolve().parents[1]
_TOOLKIT_INITED = False


def _is_maa_root_writable(root: Path, *, need_config_write: bool = False) -> bool:
    """探测 MaaFramework 运行根目录的 debug/maafw.log 与 config/maa_option.json 是否可安全读写与轮转。"""
    dbg = root / "debug"
    cfg_dir = root / "config"
    cfg_file = cfg_dir / "maa_option.json"
    log_file = dbg / "maafw.log"
    try:
        dbg.mkdir(parents=True, exist_ok=True)
        # 1. 校验已有 maa_option.json 可读（否则 MaaToolkitConfigInitOption 读取配置可能抛 C++ 异常）
        if os.path.lexists(cfg_file):
            with cfg_file.open("rb") as fh:
                fh.read(16)
        elif need_config_write:
            cfg_dir.mkdir(parents=True, exist_ok=True)
            cfg_probe = cfg_dir / f".maa_cfg_probe_{os.getpid()}.tmp"
            cfg_probe.write_bytes(b"")
            cfg_probe.unlink(missing_ok=True)

        # 2. 校验 debug/ 目录可创建并删除文件
        dbg_probe = dbg / f".maa_dbg_probe_{os.getpid()}.tmp"
        dbg_probe.write_bytes(b"")
        dbg_probe.unlink(missing_ok=True)

        # 3. 若 maafw.log 已存在，验证可读写且可原子重命名（防管理员残留 ACL 或句柄占用触发 C++ 0xC0000409）
        if os.path.lexists(log_file):
            with log_file.open("r+b"):
                pass
            rename_probe = dbg / f".maafw_rotate_probe_{os.getpid()}.tmp"
            try:
                os.replace(log_file, rename_probe)
            finally:
                if os.path.lexists(rename_probe) and not os.path.lexists(log_file):
                    os.replace(rename_probe, log_file)
        return True
    except OSError:
        return False


def safe_init_maa_toolkit(root: Path, default_config: dict[str, Any] | None = None) -> Path:
    """
    安全调用 Toolkit.init_option：
      - 先探测原目录 debug/maafw.log 是否可读写与轮转；
      - 若因管理员残留 ACL（错误 5）或他进程占用（错误 32）导致不可轮转，自动回退到隔离的临时可写目录，
        杜绝 MaaFramework C++ Logger 抛出未捕获 std::filesystem::filesystem_error 导致的 0xC0000409 闪退。
    """
    from maa.toolkit import Toolkit

    target = Path(root)
    if _is_maa_root_writable(target, need_config_write=(default_config is not None)):
        if default_config is None:
            Toolkit.init_option(str(target))
        else:
            Toolkit.init_option(str(target), default_config)
        return target

    fallback = Path(tempfile.mkdtemp(prefix=f"stronghold_maa_rt_{os.getpid()}_"))
    (fallback / "debug").mkdir(parents=True, exist_ok=True)
    (fallback / "config").mkdir(parents=True, exist_ok=True)
    orig_cfg = target / "config" / "maa_option.json"
    if default_config is None and os.path.lexists(orig_cfg):
        try:
            shutil.copy2(orig_cfg, fallback / "config" / "maa_option.json")
        except OSError:
            pass
    atexit.register(shutil.rmtree, str(fallback), True)
    print(
        "⚠️ [MaaFramework 日志回退] 原目录 debug/maafw.log 无读写或轮转权限"
        "（常见于此前曾以管理员模式运行），已自动切换至临时可写目录以防止底层 0xC0000409 闪退。",
        flush=True,
    )
    if default_config is None:
        Toolkit.init_option(str(fallback))
    else:
        Toolkit.init_option(str(fallback), default_config)
    return fallback


def discover_targets(*, init_toolkit: bool = True) -> tuple[list[Any], list[Any]]:
    global _TOOLKIT_INITED
    # find_adb_devices 会启动 MuMuManager 等外部 Qt 程序，它们不支持测试用的 offscreen 平台。
    if os.environ.get("STRONGHOLD_TEST_NO_DEVICES") == "1":
        return [], []
    from maa.toolkit import Toolkit

    if init_toolkit and not _TOOLKIT_INITED:
        safe_init_maa_toolkit(debug_dir(_ROOT).parent)
        _TOOLKIT_INITED = True
        # Toolkit.init_option 刚把旧 maafw.log 轮转为 maafw.bak.*.log，立刻清理超限历史轮转日志防止堆积上百 MB
        cleanup_debug_cache(debug_dir(_ROOT))
    windows = []
    try:
        all_wins = Toolkit.find_desktop_windows()
        _non_game_classes = ("Chrome_WidgetWin", "MozillaWindowClass", "CabinetWClass", "Notepad", "ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")
        for w in all_wins:
            title = getattr(w, "window_name", "") or ""
            cls = getattr(w, "class_name", "") or ""
            # 仅匹配真正的 PC 官服《明日方舟》Unity 窗口，绝不把 MuMu/雷电外层壳或浏览器标签页误当游戏抓屏！
            if any(emu in title for emu in ("MuMu", "雷电", "LDPlayer", "BlueStacks", "夜神")):
                continue
            if any(ng in cls for ng in _non_game_classes):
                continue
            is_unity = "UnityWndClass" in cls
            is_ark_title = ("明日方舟" in title) or ("Arknights" in title)
            if is_unity and is_ark_title:
                windows.insert(0, w)
    except Exception:
        pass

    adb_devices = []
    try:
        adb_devices = list(Toolkit.find_adb_devices() or [])
    except Exception:
        pass
    return windows, mumu_nx.supplement(ldplayer14.supplement(adb_devices))
