"""回归测试：PR 包 D（OCR 召唤物不中断暂停、白铁归属/近战退化与 deployLimit、AlphaArk 准备前防误关商店、联机表情 assist 与跨回合护栏）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from agent.alphaark_live import AlphaArkError, AlphaArkTurn
from agent.coop_emotes import EmoteTracker, emote_settings
from agent.main import StrongholdAgentController, _BoardDeployment
from agent.onnx_brain import resolve_data_dir
from agent.packet_capture import PacketEvent
from agent.packet_fast import PacketMatchState
from agent.vision import CardNameMatcher
from test_coop_beacon_and_emotes import _FakePanel


# ---------------------------------------------------------------------------
# 1. _BoardDeployment.place(..., summon=True)：立绘溢出/抖动/多充能绝不触发 self.pause
# ---------------------------------------------------------------------------


def _make_board_deployment(*, frames_seq, after_bench_slots):
    pause_mock = Mock(side_effect=AssertionError("召唤物部署绝不能调用 pause 中断回合"))
    ctrl = Mock()
    frame_img = np.zeros((720, 1280, 3), dtype=np.uint8)
    job = Mock(succeeded=True)
    job.get.return_value = frame_img
    ctrl.post_screencap.return_value.wait.return_value = job

    bench_calls = {"n": 0}

    def _scan_bench(*_a, **_kw):
        bench_calls["n"] += 1
        return [9] if bench_calls["n"] == 1 else list(after_bench_slots)

    geo_mock = Mock()
    geo_mock.deploy_drag_target.return_value = NS(x=640, y=360)

    owner = NS(
        board_unit_records={},
        occupied_board_cells=set(),
        summon_board_cells={},
        live_bench_summon_slots={9: {}},
        match_map_id="m04",
        geo=geo_mock,
        _check_auto_input=lambda *_a, **_kw: None,
        _pause_for_verification=pause_mock,
        _scan_bench_slots_safe=_scan_bench,
        vision=NS(
            has_detail_panel=lambda _img: False,
            detect_occupied_bench_slots=lambda _img, **_kw: list(after_bench_slots),
            is_shop_expanded=lambda *_a, **_kw: False,
            find_bench_card_grip=lambda *_a, **_kw: NS(x=900, y=470),
            bench_grip_point=lambda *_a, **_kw: NS(x=900, y=470),
            is_summon_owner=lambda _n: False,
        ),
        read_manual_control=lambda: {"click_inspect_uncertain": True},
    )
    actor = Mock(dry_run=False, ctrl=ctrl, w=1280, h=720)
    st = NS(round_num=6, is_question_round=False, shop_expanded=False)
    brain_mock = Mock()
    brain_mock.env.map_data.tiles = {
        (c, r): NS(is_high=False) for c in range(7) for r in range(4)
    }
    dep = _BoardDeployment(
        owner=owner,
        context=object(),
        controller=ctrl,
        actor=actor,
        brain=brain_mock,
        state=st,
        ui_scale=1.0,
        locked=set(),
        same_rest=lambda _s: True,
    )
    dep.wait_expanded = Mock(return_value=frame_img)
    dep.frame = Mock(return_value=frame_img)
    dep.scan = Mock(return_value=(frame_img, list(after_bench_slots)))
    dep._allowed = Mock(return_value=True)
    dep._remaining = Mock(return_value=3)
    dep._panel_state = Mock(return_value=(True, False, True))
    dep._wait_board_settled = Mock(return_value=(frame_img, list(after_bench_slots)))
    dep._scan_slots_after_action = Mock(return_value=list(after_bench_slots))
    dep.vision.read_state = lambda *_a, **_kw: NS(
        is_rest_phase=True, is_ready=False, is_battle=False,
        in_promo_pick=False, round_num=6, shop_expanded=False, remaining_deploy=3,
    )
    dep.vision.diff_board = lambda b, a: (
        set(a.scores) - set(b.scores),
        set(b.scores) - set(a.scores),
    )

    seq_iter = iter(frames_seq)

    def _grid(_img, **_kw):
        return next(seq_iter)

    dep._grid_frame = Mock(side_effect=_grid)
    dep._scan_board = Mock(side_effect=_grid)
    return dep, pause_mock


class _FakeScan:
    def __init__(self, scores, patches, conflict=False):
        self.scores = dict(scores)
        self.patches = patches
        self.conflict = conflict

    def arrivals(self, after, **_kw):
        return set(after.scores) - set(self.scores)

    def vacated(self, after):
        return set(self.scores) - set(after.scores)


def test_board_deployment_summon_tall_sprite_and_multi_arrival_never_pause():
    patch_map = {(c, r): np.zeros((8, 8, 3), dtype=np.uint8) for c in range(7) for r in range(4)}
    before = _FakeScan({(0, 1): 0.9}, patch_map)
    # (a) 大型召唤物 (2, 2) 落地向上溢出 (2, 1)，且多充能保留原槽 9 -> 必须成功返回 (2, 2) 而不 pause
    after_tall = _FakeScan({(0, 1): 0.9, (2, 2): 0.92, (2, 1): 0.65}, patch_map)
    dep, pause_mock = _make_board_deployment(frames_seq=[before, after_tall, after_tall], after_bench_slots=[9])
    landed, after_occ, _ = dep.place(9, "结构性原理", (2, 2), "right", summon=True)
    assert landed == (2, 2)
    assert after_occ == [9]
    pause_mock.assert_not_called()

    # (b) 召唤物落地产生无关多格变化 {(2, 2), (4, 1)} -> 静默返回 None 由上层跳过，绝不 pause
    after_multi = _FakeScan({(0, 1): 0.9, (2, 2): 0.9, (4, 1): 0.8}, patch_map)
    dep2, pause_mock2 = _make_board_deployment(frames_seq=[before, after_multi, after_multi], after_bench_slots=[])
    landed2, _, _ = dep2.place(9, "结构性原理", (2, 2), "right", summon=True)
    assert landed2 is None
    pause_mock2.assert_not_called()

    # (c) 6 帧抖动无法稳定 -> 静默返回 None 绝不 pause
    flicker_frames = [
        before,
        _FakeScan({(0, 1): 0.9, (2, 2): 0.9}, patch_map),
        _FakeScan({(0, 1): 0.9, (3, 2): 0.9}, patch_map),
        _FakeScan({(0, 1): 0.9, (2, 2): 0.9}, patch_map),
        _FakeScan({(0, 1): 0.9, (3, 2): 0.9}, patch_map),
        _FakeScan({(0, 1): 0.9, (2, 2): 0.9}, patch_map),
        _FakeScan({(0, 1): 0.9, (3, 2): 0.9}, patch_map),
    ]
    dep3, pause_mock3 = _make_board_deployment(frames_seq=flicker_frames, after_bench_slots=[])
    landed3, _, _ = dep3.place(9, "结构性原理", (2, 2), "right", summon=True)
    assert landed3 is None
    pause_mock3.assert_not_called()


# ---------------------------------------------------------------------------
# 2. OCR 白铁保留归属与 MELEE 退化 + _deploy_bench_summons 支持 deployLimit 与多充能循环
# ---------------------------------------------------------------------------


def test_ocr_consume_deployed_stainless_preserves_owner_and_melee_position():
    data_dir = resolve_data_dir()
    matcher = CardNameMatcher(data_dir)
    ctrl = object.__new__(StrongholdAgentController)
    ctrl.data_dir = data_dir
    ctrl.vision = NS(matcher=matcher, get_summon_meta=lambda n: matcher.summon_meta.get(n))
    ctrl.live_bench_slots = [(8, "白铁")]
    ctrl.live_bench_meta = {8: {"name": "白铁", "elite": False, "equips": []}}
    ctrl.live_bench_summon_slots = {}
    ctrl._deferred_deploy_slots = set()
    ctrl._last_detected_bench_occ = [8]
    ctrl._last_bench_readings = []

    ctrl._consume_deployed_operator(8, "白铁", spawn_slot=8)
    assert 8 in ctrl.live_bench_summon_slots
    smeta = ctrl.live_bench_summon_slots[8]
    assert "白铁" in smeta.get("owners", ())
    assert smeta.get("position") == "MELEE"
    assert int(smeta.get("deployLimit") or 0) == 2


def test_ocr_deploy_bench_summons_respects_deploy_limit_and_loops_stacked_charges():
    ctrl = object.__new__(StrongholdAgentController)
    ctrl.occupied_board_cells = set()
    ctrl.summon_board_cells = {}
    ctrl.live_bench_slots = []
    ctrl.live_bench_meta = {}
    ctrl.live_bench_summon_slots = {
        9: {"name": "鸟笼", "owners": ["夜莺"], "position": "ALL", "deployLimit": 2},
    }

    # 3 个候选格，夜莺鸟笼 deployLimit=2 且保留在槽 9（多充能）
    cands = [(1, 1, "right"), (2, 1, "right"), (3, 1, "right")]
    ctrl._build_summon_candidate_cells = Mock(
        side_effect=lambda _b, _m, _u, _f: [
            c for c in cands if (c[0], c[1]) not in ctrl.summon_board_cells
        ]
    )
    dep = Mock(expanded=False)
    dep.visual_blocks.return_value = set()
    # 始终保留槽 9（模拟多充能装置），验证会在达到 deployLimit=2 时准确停手
    dep.place.side_effect = lambda slot, name, cell, facing, summon=False: (cell, [9], None)

    cnt, _, _ = ctrl._deploy_bench_summons(
        Mock(dry_run=False),
        Mock(),
        safe_fallback_cells=[],
        cur_occ=[9],
        shop_expanded=False,
        max_summons=3,
        deployment=dep,
    )
    assert cnt == 2
    assert len(ctrl.summon_board_cells) == 2
    assert dep.place.call_count == 2


# ---------------------------------------------------------------------------
# 3. AlphaArkTurn._finish_purchase：详情栏/报错不反手关店 + 叠层召唤物复核
# ---------------------------------------------------------------------------


def test_alphaark_finish_purchase_dismisses_detail_instead_of_toggling_open_shop_and_rechecks_after_summon():
    owner = NS(live_bench_summon_slots={}, summon_board_cells={}, _last_detected_bench_occ=[])
    brain = NS(active_engine_name="alphaark_test", is_alphaark=True)
    seat = NS(unknown_board=[], state={"round": 8, "board": [{"uid": 1, "name": "银灰"}]})

    # (a) 商店本身展开，但弹出详情栏 (_wait_blocker="detail_panel") -> 关详情栏，绝不点 ensure_shop_open(False) 误关店
    turn = AlphaArkTurn(owner, brain, context=object(), controller=Mock(), scale=1.0, actions=[])
    turn.actor = Mock(dry_run=False)
    turn.st = NS(shop_expanded=True)
    turn._try_reposition = Mock()
    turn._snapshot = Mock()

    def _detail_blocked(wait_expand=False):
        turn._wait_blocker = "detail_panel"
        return None

    turn.current = Mock(side_effect=_detail_blocked)
    turn._finish_purchase(seat, "结束回合")
    assert turn.ended is False
    turn.actor.dismiss_detail_safe.assert_called_once_with(shop_expanded=True)
    turn.actor.ensure_shop_open.assert_not_called()

    # (b) current(wait_expand=True) 抛 AlphaArkError（如弹出晋升三选一）-> 直接回退重扫，绝不盲点开关商店
    turn_err = AlphaArkTurn(owner, brain, context=object(), controller=Mock(), scale=1.0, actions=[])
    turn_err.actor = Mock(dry_run=False)
    turn_err.st = NS(shop_expanded=True)
    turn_err._try_reposition = Mock()
    turn_err._snapshot = Mock()
    turn_err.current = Mock(side_effect=AlphaArkError("阶段变化"))
    turn_err._finish_purchase(seat, "结束回合")
    assert turn_err.ended is False
    assert turn_err._layout_review_pending is True
    turn_err.actor.ensure_shop_open.assert_not_called()

    # (c) 已做过一次展开复核，但再次触发部署第 2 个召唤物 (dep_sum_cnt=1) -> 必须重置 _pre_ready_shop_verified 再次复核
    turn_s2 = AlphaArkTurn(owner, brain, context=object(), controller=Mock(), scale=1.0, actions=[])
    turn_s2.actor = Mock(dry_run=False)
    turn_s2.st = NS(shop_expanded=False)
    turn_s2._pre_ready_shop_verified = True
    turn_s2._pre_ready_shop_rechecks = 1
    turn_s2._try_reposition = Mock()
    turn_s2._snapshot = Mock()
    turn_s2._deploy_live_bench_summons = Mock(return_value=1)
    turn_s2.current = Mock(return_value=None)
    turn_s2._finish_purchase(seat, "结束回合")
    assert turn_s2.ended is False
    assert turn_s2._pre_ready_shop_rechecks == 2


# ---------------------------------------------------------------------------
# 4. 联机自动表情：assist 阶段不提前庆祝，跨回合未消退旧 HUD 不误触发 Block 3
# ---------------------------------------------------------------------------


def test_coop_emotes_waits_for_assist_and_ignores_stale_hud_after_round_advance():
    # (a) 自己漏怪后进入联机 assist 阶段 -> assist_active=True，不得提前判 self_leak_saved 或 mate_held
    s = PacketMatchState()
    s.mode_id = "mode_multi_abyss"
    s.my_seat = 1
    s.apply_event(PacketEvent(seq=1, ts=1.0, kind="round_sync", payload={
        "round_num": 6, "my_seat": 1, "hp": 20, "mode_id": "mode_multi_abyss",
        "team_states": [{"seat": 1, "hp": 20, "level": 4}, {"seat": 2, "hp": 20, "level": 4}],
    }))
    s.apply_event(PacketEvent(seq=2, ts=2.0, kind="battle_start", payload={"round_num": 6, "my_seat": 1}))
    s.apply_event(PacketEvent(seq=3, ts=3.0, kind="battle_result", payload={
        "round_num": 6, "my_seat": 1, "survivors": 2, "leaks": 2, "hp": 20, "source_msg": 311,
    }))
    # 进入联防 assist 阶段
    s.apply_event(PacketEvent(seq=4, ts=4.0, kind="battle_start", payload={
        "round_num": 6, "my_seat": 1, "phase": "assist",
    }))
    out_assist = s.coop_round_outcome(6)
    assert out_assist["assist_active"] is True
    assert out_assist["battle_settled"] is False
    assert out_assist["self_leak_saved"] is False
    assert out_assist["mate_held"] is False

    slots = emote_settings({
        "opening": 0, "win": 2, "loss": 3, "mate_hp_drop": 4, "mate_hp_hold": 5, "self_leak_saved": 6,
    })
    tr = EmoteTracker()
    em = tr.observe(
        _FakePanel(ev="loss", counter="complete", damage=False, leak=True),
        6,
        slots,
        team_outcome=out_assist,
    )
    # assist 进行中绝不提前抢发 self_leak_saved
    assert em is None or em.event != "self_leak_saved"

    # (b) 回合 R6 刚结束 (last_result=6, awaiting_battle=True)，rd 推进到 7 但 R6 的 complete+leak 横幅尚未淡出
    tr2 = EmoteTracker()
    tr2.last_result = 6
    tr2.awaiting_battle = True
    stale_outcome_r7 = {
        "has_teammates": True,
        "mate_dropped": False,
        "mate_held": False,
        "self_leaked": False,
        "self_hp_dropped": False,
        "self_leak_saved": False,
        "battle_settled": False,
        "assist_active": False,
    }
    em_stale = tr2.observe(
        _FakePanel(ev="loss", counter="complete", damage=False, leak=True),
        7,
        slots,
        team_outcome=stale_outcome_r7,
    )
    assert em_stale is None
