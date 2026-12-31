"""原生混合托管等待与中断。不连接设备，不启动抓包。"""
from pathlib import Path
import sys
from unittest.mock import Mock, call

import pytest
from maa.define import MaaStatusEnum as State
from maa.job import Job

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_live


@pytest.mark.parametrize("kind, states, expected", [
    ("native", [State.pending, State.running, State.succeeded], 0),
    ("native", [State.running, State.failed], 6),
    ("native", [State.invalid], 6),
    ("interrupt", [State.running], 0),
    ("ocr", [State.succeeded], 0),
])
def test_hybrid_wait(monkeypatch, kind, states, expected):
    core = Mock(_mcp_bridge=None, loop_stop_requested=False)
    core._get_brain.return_value.avoid_covenants = set()
    monkeypatch.setattr(run_live, "StrongholdAgentController", lambda: core)
    monkeypatch.setattr(run_live, "cleanup_debug_cache", lambda: {"freed_mb": 0})
    monkeypatch.setattr(run_live, "_CLEANUP_EXIT_REGISTERED", True)
    monkeypatch.setattr(run_live, "_discover_targets", lambda: ([], []))
    monkeypatch.setattr(run_live, "_connect_target", lambda *a: ("win32", Mock(), None))
    monkeypatch.setattr(run_live, "_register_local_resource", lambda core: Mock())
    monkeypatch.setattr("agent.packet_capture.create_packet_source", Mock())
    bridge = Mock()
    monkeypatch.setattr("agent.packet_fast.BackgroundPacketBridge", Mock(return_value=bridge))
    tasker = Mock(inited=True)
    monkeypatch.setattr("maa.tasker.Tasker", lambda: tasker)
    clock = Mock()
    monkeypatch.setattr(run_live, "time", clock)
    if kind == "interrupt":
        clock.sleep.side_effect = KeyboardInterrupt
    # 终态后 succeeded 会再读取一次状态。OCR 路径直接 wait，不轮询。
    statuses = states if kind in ("ocr", "interrupt") else states + states[-1:]
    status, wait = Mock(side_effect=statuses), Mock()
    tasker.post_task.return_value = Job(1, status, wait)
    mode = "ocr" if kind == "ocr" else "packet_fast"
    assert run_live.run_task.__wrapped__(
        "auto", perception_mode=mode, packet_engine="native", brain_mode="rule",
    ) == expected
    tasker.post_task.assert_called_once()
    assert status.call_count == len(statuses)
    assert clock.sleep.call_args_list == [call(.25) for s in states if s in (State.pending, State.running)]
    if kind == "interrupt":
        wait.assert_not_called()
        tasker.post_stop.assert_called_once_with()
        tasker.post_stop.return_value.wait.assert_called_once_with()
    else:
        wait.assert_called_once_with(1)
        tasker.post_stop.assert_not_called()
    if kind != "ocr":
        bridge.start.assert_called_once_with()
        bridge.close.assert_called_once_with()
        assert core._packet_bridge is None
