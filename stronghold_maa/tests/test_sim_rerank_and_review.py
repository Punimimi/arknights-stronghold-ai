"""回归测试：PR 包 B（R1-13 叠层不被 q['boss'] 误杀、R15 隐秘核心不被 R14 覆盖、Rust 管道清理与复盘防脑裂、Boss 口径与反事实判定）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import os

import pytest

from agent import alphaark_sim_rerank as asr
from agent import layout_review as lr
from agent import rust_sim_search as rss
from agent.alphaark_policy import AlphaArkBrain
from agent.onnx_brain import resolve_data_dir


# ---------------------------------------------------------------------------
# 1. R1-R13 不得因 state["boss"]（局内已知 R14 Boss）被误判为 Boss 终局而关停叠层
# ---------------------------------------------------------------------------


def test_evaluate_positional_stacking_does_not_treat_match_boss_id_as_r1_to_r13_boss_wave():
    data_dir = resolve_data_dir()
    p_warfarin = NS(
        uid=1, col=1, row=1, facing="right",
        unit=NS(name="华法琳", elite=False, all_covenants=("精准",), covenants=("精准",), is_summon=False),
    )
    p_ally = NS(
        uid=2, col=2, row=1, facing="right",
        unit=NS(name="帕拉斯", elite=False, all_covenants=("精准",), covenants=("精准",), is_summon=False),
    )
    plan = [
        {"uid": 1, "cell": [1, 1], "dir": "right"},
        {"uid": 2, "cell": [2, 1], "dir": "right"},
    ]
    placed = [p_warfarin, p_ally]
    pred = NS(round_num=5)

    res_no_boss = asr.evaluate_positional_stacking(
        plan, placed, pred, state={"round": 5}, round_num=5, data_root=data_dir,
    )
    res_with_match_boss = asr.evaluate_positional_stacking(
        plan, placed, pred, state={"round": 5, "boss": "boss_1"}, round_num=5, data_root=data_dir,
    )
    assert res_no_boss["final_boss"] is False
    assert res_with_match_boss["final_boss"] is False
    assert res_with_match_boss["score"] == res_no_boss["score"]
    assert res_with_match_boss["score"] > 0.0

    # R14 或显式 is_boss_wave=True 仍正常切回终局战斗模式
    res_r14 = asr.evaluate_positional_stacking(
        plan, placed, NS(round_num=14), state={"round": 14, "boss": "boss_1"}, round_num=14, data_root=data_dir,
    )
    assert res_r14["final_boss"] is True and res_r14["score"] == 0.0

    res_explicit = asr.evaluate_positional_stacking(
        plan, placed, NS(round_num=10), state={"round": 10, "is_boss_wave": True}, round_num=10, data_root=data_dir,
    )
    assert res_explicit["final_boss"] is True and res_explicit["score"] == 0.0


# ---------------------------------------------------------------------------
# 2. R14 boss_override 不得在 R15 覆盖自动识别的隐秘核心 auto_hidden
# ---------------------------------------------------------------------------


def test_r15_auto_hidden_boss_takes_precedence_over_r14_manual_boss_override():
    brain = object.__new__(AlphaArkBrain)
    owner = NS(match_boss_id="boss_1", match_hidden_boss_id="boss_14")

    # R14 手动覆盖 boss_1，R15 留空自动 -> R14 用 boss_1，R15 必须用自动识别的 boss_14
    prefs = {"boss_override": "boss_1", "hidden_boss_override": ""}
    assert brain._resolve_effective_boss_id(14, owner=owner, prefs=prefs) == ("boss_1", True)
    assert brain._resolve_effective_boss_id(15, owner=owner, prefs=prefs) == ("boss_14", False)

    # R15 显式手动覆盖 boss_15 -> 优先使用手动 boss_15
    prefs_r15 = {"boss_override": "boss_1", "hidden_boss_override": "boss_15"}
    assert brain._resolve_effective_boss_id(15, owner=owner, prefs=prefs_r15) == ("boss_15", True)

    # R15 未识别到隐秘核心时才兜底回退到 R14 手动覆盖
    owner_no_hidden = NS(match_boss_id="boss_1", match_hidden_boss_id="")
    assert brain._resolve_effective_boss_id(15, owner=owner_no_hidden, prefs=prefs) == ("boss_1", True)


def test_rust_sim_observation_keeps_r15_hidden_boss_when_only_r14_override_set():
    assert rss._active_manual_boss_override(15, boss_override="boss_1", hidden_boss_override="") == ""
    assert rss._active_manual_boss_override(15, boss_override="boss_1", hidden_boss_override="boss_15") == "boss_15"
    assert rss._active_manual_boss_override(14, boss_override="boss_1", hidden_boss_override="") == "boss_1"

    state = NS(
        round_num=15, live_effects=(), enemy_effects=(), live_bounties=(),
        wave_enemy_key="", boss_id="boss_1", hidden_boss_id="boss_14",
        is_coop_mode=False, live_mates=(), team_lp=None,
    )
    q = {"round": 15}
    rss.observation(q, state, boss_override="boss_1", hidden_boss_override="")
    assert q["boss"] == "boss_14"
    assert not q.get("_boss_override")


# ---------------------------------------------------------------------------
# 3. Worker._stop() 死管道容错与 close_all() 异常隔离
# ---------------------------------------------------------------------------


def test_worker_stop_handles_broken_stdin_and_still_closes_stdout():
    w = rss.Worker()
    stdin_mock = Mock()
    stdin_mock.close.side_effect = OSError(22, "Invalid argument")
    stdout_mock = Mock()
    proc = Mock()
    proc.poll.return_value = 1
    proc.wait.return_value = 1
    proc.stdin = stdin_mock
    proc.stdout = stdout_mock
    w.proc = proc

    # 绝不能因 stdin.close() 抛 OSError(22) 而中断，且必须继续关闭 stdout
    w._stop()
    assert w.proc is None
    stdin_mock.close.assert_called_once()
    stdout_mock.close.assert_called_once()


def test_close_all_continues_when_one_worker_raises(monkeypatch):
    w1 = Mock()
    w1.close.side_effect = OSError(22, "Invalid argument")
    w2 = Mock()
    monkeypatch.setattr(rss, "_workers", [w1, w2])

    rss.close_all()
    w1.close.assert_called_once()
    w2.close.assert_called_once()


# ---------------------------------------------------------------------------
# 4. LayoutReviewStore：Windows 瞬时锁冲突不得永久脑裂到 %TEMP%
# ---------------------------------------------------------------------------


def test_layout_review_store_transient_permission_error_does_not_split_brain(tmp_path: Path, monkeypatch):
    primary = tmp_path / "debug" / "layout_reviews" / "history.jsonl"
    fallback = tmp_path / "temp_fb" / "history.jsonl"
    store = lr.LayoutReviewStore(path=primary, fallback_path=fallback)

    # 先正常写入 1 条
    store.append_or_upsert({"match_id": "m1", "round": 1, "run_mode": "auto"})
    assert primary.is_file()
    assert store._using_fallback is False

    # 模拟一次瞬时 Windows 共享冲突（主目录实际可写），应抛错但不永久切换到 fallback
    orig_replace = os.replace
    monkeypatch.setattr(os, "replace", Mock(side_effect=PermissionError("sharing violation")))
    with pytest.raises(PermissionError):
        store.append_or_upsert({"match_id": "m1", "round": 2, "run_mode": "auto"})
    assert store._using_fallback is False
    assert store.path == primary
    assert not fallback.exists()

    # 恢复 os.replace 后，后续回合仍正常写入主文件，WebUI 可见
    monkeypatch.setattr(os, "replace", orig_replace)
    store.append_or_upsert({"match_id": "m1", "round": 2, "run_mode": "auto"})
    hist = store.list_history()
    assert [r["round"] for r in hist["records"]] == [2, 1]


def test_layout_review_store_switches_to_fallback_only_on_true_acl_denial(tmp_path: Path, monkeypatch):
    primary = tmp_path / "readonly_dir" / "history.jsonl"
    fallback = tmp_path / "temp_fb" / "history.jsonl"
    store = lr.LayoutReviewStore(path=primary, fallback_path=fallback)

    real_atomic = store._atomic_write_file

    def _fail_primary(target: Path, payload: str):
        if target == primary:
            raise PermissionError("ACL denied")
        return real_atomic(target, payload)

    monkeypatch.setattr(store, "_atomic_write_file", _fail_primary)
    monkeypatch.setattr(lr, "_probe_dir_writable", lambda _p: False)

    store.append_or_upsert({"match_id": "m1", "round": 3, "run_mode": "auto"})
    assert store._using_fallback is True
    assert fallback.is_file()


def test_web_controller_reuses_layout_review_store_instance(tmp_path: Path):
    import web_ui

    ctrl = web_ui.StrongholdWebController(root_dir=tmp_path)
    s1 = ctrl._get_layout_review_store()
    s2 = ctrl._get_layout_review_store()
    assert s1 is s2


# ---------------------------------------------------------------------------
# 5. Rust team_boss / solo_boss 口径修正与反事实词典序判定
# ---------------------------------------------------------------------------


def test_rust_team_boss_and_solo_boss_metrics_not_inverted_or_mislabeled():
    # (a) team_boss: damage=[0.24, 0.29] 是本席伤害占比，不是首领剩血 76% -> 71%
    team_meta = asr.normalize_layout_rerank_summary(
        {
            "used": True,
            "reason": "rust_search",
            "mode": "team_boss",
            "changed": True,
            "elapsed_ms": 500,
            "total_evals": 256,
            "search": {"kill": [1.0, 1.0], "damage": [0.24, 0.29]},
        },
        backend="rust",
        requested_backend="rust",
        is_boss_wave=True,
    )
    assert team_meta["boss_hp_remaining"] is None
    assert team_meta["boss_damage_share"] == 0.29

    before_m, after_m, _, _, _ = lr._extract_backend_metrics(
        "rust",
        {"mode": "team_boss", "search": {"kill": [1.0, 1.0], "damage": [0.24, 0.29]}},
        {},
        is_boss_wave=True,
    )
    assert before_m["boss_hp_pct"] is None and after_m["boss_hp_pct"] is None
    assert before_m["boss_damage_share"] == 0.24 and after_m["boss_damage_share"] == 0.29
    sentence = lr._format_global_sim_delta_text("rust", before_m, after_m, is_boss_wave=True)
    assert "本席首领伤害占比 24% → 29%" in sentence
    assert "首领剩血" not in sentence

    # (b) solo_boss: lp=[1.0, 0.0] 是击败失败率，不能写进 expected_hp_loss
    solo_meta = asr.normalize_layout_rerank_summary(
        {
            "used": True,
            "reason": "rust_search",
            "mode": "solo_boss",
            "changed": True,
            "elapsed_ms": 400,
            "total_evals": 128,
            "search": {"win": [0.0, 1.0], "lp": [1.0, 0.0]},
        },
        backend="rust",
        requested_backend="rust",
        is_boss_wave=True,
    )
    assert solo_meta["expected_hp_loss"] is None
    b_solo, a_solo, _, _, _ = lr._extract_backend_metrics(
        "rust",
        {"mode": "solo_boss", "search": {"win": [0.0, 1.0], "lp": [1.0, 0.0]}},
        {},
        is_boss_wave=True,
    )
    assert b_solo["expected_hp_loss"] is None and a_solo["expected_hp_loss"] is None


def test_counterfactual_verdict_and_summary_use_lexicographic_priority():
    # 胜率暴涨 +30% 但预计多漏 0.30 只怪、少掉血 0.3 -> 必须判「更优」而不是「更差」
    v = lr._format_variant_verdict(
        baseline={"win_prob": 0.0, "expected_leaks": 2.0, "expected_hp_loss": 2.0, "boss_hp_remaining": 0.0, "stack_score": 0.0},
        metrics={"win_prob": 0.30, "expected_leaks": 2.30, "expected_hp_loss": 1.70, "boss_hp_remaining": 0.0, "stack_score": 0.0},
        delta_win=0.30,
        delta_leaks=0.30,
        delta_hp=-0.30,
        delta_boss=0.0,
        delta_stack=0.0,
    )
    assert v.startswith("更优："), v

    # 存在显著更优备选时，summary 必须提示该更优备选，而不是被最差变体盖住误报“当前明显占优”
    target_row = {"col": 3, "row": 3, "dir": "left"}
    variants = [
        {
            "label": "原地转朝下",
            "legal": True,
            "metrics": {"win_prob": 0.0},
            "delta_win_prob": -0.20,
            "delta_leaks": 1.0,
            "delta_hp_loss": 1.0,
            "delta_boss_hp": 0.0,
            "delta_stack": 0.0,
            "verdict": "更差：胜率 20% → 0%",
        },
        {
            "label": "回到原位",
            "legal": True,
            "metrics": {"win_prob": 0.50},
            "delta_win_prob": 0.30,
            "delta_leaks": -2.30,
            "delta_hp_loss": -2.0,
            "delta_boss_hp": 0.0,
            "delta_stack": 0.0,
            "verdict": "更优：胜率 20% → 50%",
        },
    ]
    summary = lr._summarize_counterfactual(target_row, {"win_prob": 0.20}, variants)
    assert "回到原位" in summary and "略优" in summary
    assert "明显占优" not in summary
