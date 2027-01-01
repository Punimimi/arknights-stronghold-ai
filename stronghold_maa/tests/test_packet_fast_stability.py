"""回归测试：PR 包 A（抓包准备前复核不污染权威状态、联机信标避让多装备列、召唤物回执可重试、抓包指令边界修复）。"""
from __future__ import annotations

from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from agent.alphaark_policy import Choice
from agent.commander_skills import NoTargetSkillTracker
from agent.packet_capture import PacketEvent, PacketIngestStatus
from agent.packet_fast import (
    ACT_BUY_START,
    ACT_REFRESH,
    PacketFastController,
    PacketMatchState,
)
from agent.packet_receipts import PendingReceipt
from agent.strategy_skills import SKILLS
from agent.vision import LiveScreenState
from test_coop_beacon_and_emotes import _find_op, _live_data_dir, analyze_teammates, load_coop_bond_catalog
from test_packet_commander_skills import (
    _build_packet_bridge,
    _push_ack,
    _scene_payload_shop,
    _scene_payload_units,
    catalog,
    scene,
)
from test_summon_deploy_and_pre_ready import _make_packet_fast_harness, _real_data_dir


# ---------------------------------------------------------------------------
# 1. _pre_ready_expanded_shop_check：不污染权威抓包状态 + 透传屏蔽集合
# ---------------------------------------------------------------------------


def test_pre_ready_check_never_mutates_authoritative_packet_state_from_single_ocr():
    data_dir = _real_data_dir()
    pf, live_st, actor, _ = _make_packet_fast_harness(data_dir=data_dir, shop_expanded=True)
    pf._receipt_context = object()
    pf.state.round_num = 7
    pf.state.money = 1
    pf.state.free_refreshes = 0
    pf.state.in_promo_pick = False
    pf.state.shop_cards = {0: {"name": "银灰", "bought": True}}

    img = np.ones((720, 1280, 3), dtype=np.uint8)
    job = Mock(succeeded=True)
    job.get.return_value = img
    actor.ctrl = Mock()
    actor.ctrl.post_screencap.return_value.wait.return_value = job
    pf._actor_scale = Mock(return_value=1.0)

    # (a) 单帧 OCR 误报更高金币与免费刷新 -> 返回 recheck，但绝不能改写权威 PacketMatchState
    pf.owner.vision.read_state = Mock(return_value=LiveScreenState(
        width=1280, height=720, is_rest_phase=True, shop_expanded=True,
        round_num=7, money=9, free_refreshes=2, in_promo_pick=False,
        shop_cards={0: NS(slot=0, name="银灰", kind="operator", bought=True, uncertain=False)},
    ))
    _, v1 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
    )
    assert v1 == "recheck"
    assert pf.state.money == 1
    assert pf.state.free_refreshes == 0
    assert pf.state.in_promo_pick is False

    # (b) 单帧 OCR 误报三选一弹窗 -> 返回 recheck，但绝不能把 self.state.in_promo_pick 置为 True
    pf.owner.vision.read_state = Mock(return_value=LiveScreenState(
        width=1280, height=720, is_rest_phase=True, shop_expanded=True,
        round_num=7, money=1, free_refreshes=0, in_promo_pick=True,
    ))
    _, v2 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
    )
    assert v2 == "recheck"
    assert pf.state.in_promo_pick is False


def test_pre_ready_check_ignores_invalid_or_teammate_ocr_frame():
    data_dir = _real_data_dir()
    pf, live_st, actor, _ = _make_packet_fast_harness(data_dir=data_dir, shop_expanded=True)
    pf._receipt_context = object()
    pf.state.round_num = 7
    img = np.ones((720, 1280, 3), dtype=np.uint8)
    job = Mock(succeeded=True)
    job.get.return_value = img
    actor.ctrl = Mock()
    actor.ctrl.post_screencap.return_value.wait.return_value = job
    pf._actor_scale = Mock(return_value=1.0)

    # (a) 正在看队友画面时直接跳过 OCR，不得误判 stop/recheck
    pf.owner.vision.read_state = Mock()
    pf.owner._watching_teammate = Mock(return_value=True)
    _, verdict = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
    )
    assert verdict == "ready"
    pf.owner.vision.read_state.assert_not_called()

    # (b) 切回本机但 OCR 读到错回合/布局冲突/刷新读数不全帧 -> 不得误触发重判或停就绪
    pf.owner._watching_teammate = Mock(return_value=False)
    for bad_screen in (
        LiveScreenState(width=1280, height=720, is_rest_phase=True, shop_expanded=True, round_num=6, money=99),
        LiveScreenState(width=1280, height=720, is_rest_phase=True, shop_expanded=True, round_num=7,
                        shop_layout_conflict="count_mismatch", money=99),
        LiveScreenState(width=1280, height=720, is_rest_phase=True, shop_expanded=True, round_num=7,
                        refresh_read_incomplete=True, money=99, free_refreshes=3),
    ):
        pf._pre_ready_shop_sig = None
        pf._pre_ready_shop_checks = 0
        pf.owner.vision.read_state = Mock(return_value=bad_screen)
        _, v = pf._pre_ready_expanded_shop_check(
            live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
        )
        assert v == "ready"


def test_pre_ready_check_forwards_blocked_rejected_and_honors_price_finish():
    data_dir = _real_data_dir()
    pf, live_st, _, _ = _make_packet_fast_harness(data_dir=data_dir, shop_expanded=True)
    pf._requires_live_camera = Mock(return_value=True)
    pf._ensure_live_shop_open_if_needed = Mock(return_value=False)
    pf.brain.is_alphaark = True
    pf.brain.observe = Mock(return_value=NS(state={"round": 7}))
    captured = {}

    def _fake_decide(seat, st, **kw):
        captured.clear()
        captured.update(kw)
        if ACT_BUY_START in kw.get("blocked", ()) and (0, 101) in kw.get("rejected_equips", ()) and "strategy_skill" in kw.get("blocked", ()):
            return Choice("end", "结束采购", {})
        return Choice("buy", "买卡", {"slot": 0}, slot=0)

    pf.brain.decide = Mock(side_effect=_fake_decide)
    live_st.strategy_skill_ready = True

    _, v1 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=True, stop_event=None, on_status=None,
        blocked={ACT_BUY_START}, rejected_equips={(0, 101)}, price_finish=None, review_command=False,
    )
    assert v1 == "ready"
    assert ACT_BUY_START in captured["blocked"]
    assert "strategy_skill" in captured["blocked"]
    assert (0, 101) in captured["rejected_equips"]

    # price_finish 已生效时不再重跑模型采购建议
    pf._pre_ready_shop_sig = None
    pf.brain.decide.reset_mock()
    _, v2 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=True, stop_event=None, on_status=None,
        price_finish=(1, 7),
    )
    assert v2 == "ready"
    pf.brain.decide.assert_not_called()


# ---------------------------------------------------------------------------
# 2. _maybe_coop_beacon_choice：多装备列争议与 rejected_equips 护栏
# ---------------------------------------------------------------------------


def _make_coop_beacon_pf():
    data_dir = _live_data_dir()
    _, _, op_info, _ = load_coop_bond_catalog(data_dir)
    kaz_op, _ = _find_op(op_info, bond_id="kazimierzShip", min_tier=5)

    src = Mock()
    src.status.return_value = PacketIngestStatus("active_plaintext", "passive_sniffer")
    brain = Mock(is_alphaark=True, variant="alphaark_v040")
    brain.decide.return_value = Choice("buy", "买常规干员", {"kind": "buy", "slot": 1, "idx": 0}, slot=1)
    owner = NS(data_dir=data_dir)
    pf = PacketFastController(src, owner=owner, brain=brain, actor=Mock())
    pf._read_manual_control_safe = Mock(return_value={"auto_coop_beacon_gift": True, "coop_beacon_min_tier": 5})

    s = pf.state
    s.mode_id = "mode_multi_abyss"
    s.my_seat = 1
    s.round_num = 10
    s.level = 5
    s.hp = 22
    s.money = 8
    s.is_rest_phase = True
    s.roster_known = True
    s.equip_bag = {2: {"name": "信标", "elite": False}}
    s.bench_units = {4: {"name": kaz_op, "elite": False, "equips": []}}
    s.teammates_summary = analyze_teammates(
        [{
            "seat": 2, "nick": "卡西米尔队友", "hp": 25, "level": 5, "round": 10,
            "board": [], "bond_counts": {"kazimierzShip": 5}, "layers": {"kazimierzShip": 55},
            "active_bonds": ["kazimierzShip"],
        }],
        {},
        my_seat=1,
        data_dir=data_dir,
    )
    return pf, kaz_op


def test_coop_beacon_skips_when_shop_has_ambiguous_equipment_and_respects_rejected_equips():
    pf, _ = _make_coop_beacon_pf()
    st = NS(round_num=10, is_rest_phase=True, in_promo_pick=False)

    # (a) 商店出现 >=2 列装备（seat.ambiguous_equipment 非空）时绝不劫持购买，防止撞 _guard_wait 死锁
    disputed_seat = NS(
        ambiguous_equipment=(0, 1),
        slots={0: 1},
        state={"bag": [{"uid": 302, "slot": 2}], "bench": [{"uid": 104, "slot": 4}]},
    )
    chosen = pf._decide_packet_choice(disputed_seat, st, blocked=set(), on_status=None, auto_equip=True)
    assert chosen.kind == "buy" and chosen.slot == 1

    # (b) 正常商店但 (slot=2, target_uid=104) 已在 rejected_equips 中 -> 不得反复重选同一失败装备
    clean_seat = NS(
        ambiguous_equipment=(),
        slots={0: 1},
        state={"bag": [{"uid": 302, "slot": 2}], "bench": [{"uid": 104, "slot": 4}]},
    )
    chosen_rej = pf._decide_packet_choice(
        clean_seat, st, blocked=set(), on_status=None, auto_equip=True, rejected_equips={(2, 104)},
    )
    assert chosen_rej.kind == "buy" and chosen_rej.slot == 1

    # (c) (slot=2, None) 全局封禁同槽位装备时同样跳过
    chosen_rej_all = pf._decide_packet_choice(
        clean_seat, st, blocked=set(), on_status=None, auto_equip=True, rejected_equips={(2, None)},
    )
    assert chosen_rej_all.kind == "buy" and chosen_rej_all.slot == 1


# ---------------------------------------------------------------------------
# 3. PendingReceipt.can_retry：修复 deploy_summon NameError 及语义反置
# ---------------------------------------------------------------------------


def test_pending_receipt_can_retry_deploy_summon_no_name_error_and_correct_semantics():
    st = PacketMatchState()
    st.match_epoch = 1
    st.round_num = 6
    st.my_seat = 1
    st.roster_known = True
    st.is_rest_phase = True
    st.board_units = {(0, 1): {"name": "夜莺", "facing": "right", "elite": False}}
    st.board_entity_ids = {(0, 1): 10}
    st.bench_units = {9: {"name": "夜莺·召唤物", "is_summon": True}}
    st.bench_entity_ids = {9: 10}
    st.summon_board_cells = {}

    rcpt = PendingReceipt(st, "deploy_summon", slot=9, target=(1, 1), facing="right", name="夜莺·召唤物")
    # 尚未落地且状态未变 -> 可重试
    assert rcpt.can_retry(st) is True

    # 召唤物已落地 -> 不可重试（防止重复拖）
    st.summon_board_cells = {(1, 1): "夜莺·召唤物"}
    assert rcpt.can_retry(st) is False

    # 即使未落地，若目标格被干员占掉 -> 不可重试
    st.summon_board_cells = {}
    st.board_units = {
        (0, 1): {"name": "夜莺", "facing": "right", "elite": False},
        (1, 1): {"name": "拜松", "facing": "right", "elite": False},
    }
    assert rcpt.can_retry(st) is False


# ---------------------------------------------------------------------------
# 4. PR #131 边界修复：纯抓包/单回合支持、band_equipment 屏蔽、preview 保护、跨局重置
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode,ocr_ctx", [("auto", None), ("single", None)])
def test_packet_fast_commander_skill_runs_without_ocr_context_and_in_single_mode(
    mode, ocr_ctx, tmp_path, scene, catalog, monkeypatch
):
    """纯 packet_fast（无 ocr_context）与单回合模式（mode='single'）均应原生执行抓包主动指令。"""
    seat, st0 = scene
    units0, bench0 = _scene_payload_units(seat)
    _, _, bridge, src, p, _, cid, charges, msgs = _build_packet_bridge(
        "band_mess",
        [Choice("sell", "卖出角峰", {"uid": 100}), Choice("end", "结束采购", {})],
        tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
    )
    actor = Mock(dry_run=False)

    def _mess_ack(*args, **kwargs):
        new_bench = [dict(b, name="拜松", entity_id=777) if b["slot"] == 0 else b for b in bench0]
        _push_ack(src, "band_mess", cid, 0, 1, charges, seq=2, money=10, units=units0, bench=new_bench)

    actor.drag_active_strategy_to_bench_slot.side_effect = _mess_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode=mode, model_path="alphaark", auto_ready=False), actor=actor, ocr_context=ocr_ctx
    )
    assert res.get("degraded_reason") != "commander_review", res
    actor.drag_active_strategy_to_bench_slot.assert_called_once()
    assert p.strategy_command_used == 1
    assert any("昆图斯" in m and "保持抓包快速通道" in m for m in msgs), msgs


def test_packet_fast_click_skill_respects_band_equipment_refresh_block_and_dismisses_detail(
    tmp_path, scene, catalog, monkeypatch
):
    """band_equipment 在 ACT_REFRESH 被屏蔽时不得触发；实机点击型技能前必须清理详情面板。"""
    seat, st0 = scene
    units0, bench0 = _scene_payload_units(seat)
    shop0 = _scene_payload_shop(st0)
    _, _, bridge, src, p, st, cid, charges, _ = _build_packet_bridge(
        "band_equipment",
        [Choice("end", "结束采购", {})],
        tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
    )
    actor = Mock(dry_run=False)
    bridge.pf.actor = actor

    # (a) ACT_REFRESH 被屏蔽时直接拒绝 band_equipment
    status, _ = bridge.pf._try_packet_commander_skill(
        st, "end", seat, Choice("end", "结束采购", {}), {ACT_REFRESH},
        control={"auto_commander_skill": True}, dry_run=False, on_status=None, stop_event=None,
    )
    assert status == "degrade"
    actor.click_active_strategy.assert_not_called()

    # (b) 实机在线摄像头下点击技能前，必须调用 _dismiss_live_detail_if_open 清理残留详情栏
    dismiss_mock = Mock()
    monkeypatch.setattr(bridge.pf, "_requires_live_camera", lambda: True)
    monkeypatch.setattr(bridge.pf, "_dismiss_live_detail_if_open", dismiss_mock)

    def _eq_ack(*args, **kwargs):
        new_shop = [dict(c, name="精准狙击镜") if c["slot"] == 0 else c for c in shop0]
        _push_ack(src, "band_equipment", cid, 0, 1, charges, seq=2, money=10, units=units0, bench=bench0, shop_cards=new_shop)

    actor.click_active_strategy.side_effect = _eq_ack
    status2, _ = bridge.pf._try_packet_commander_skill(
        st, "end", seat, Choice("end", "结束采购", {}), set(),
        control={"auto_commander_skill": True}, dry_run=False, on_status=None, stop_event=None,
    )
    assert status2 == "ok"
    dismiss_mock.assert_called_once()
    actor.click_active_strategy.assert_called_once()


def test_packet_fast_preview_rejection_does_not_poison_skill_tracker(tmp_path, scene, catalog, monkeypatch):
    """若 perform(..., preview=True) 返回 False（零触控发出），绝不能提前污染 tracker.last_packet_left。"""
    seat, st0 = scene
    owner, _, bridge, _, p, st, _, _, _ = _build_packet_bridge(
        "band_mess",
        [Choice("sell", "卖出角峰", {"uid": 100})],
        tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
    )
    actor = Mock(dry_run=False)
    bridge.pf.actor = actor
    import agent.strategy_skills as ss
    monkeypatch.setattr(ss, "perform", Mock(return_value=False))

    status, _ = bridge.pf._try_packet_commander_skill(
        st, "sell", seat, Choice("sell", "卖出角峰", {"uid": 100}), set(),
        control={"auto_commander_skill": True}, dry_run=False, on_status=None, stop_event=None,
    )
    assert status == "degrade"
    tracker = owner._no_target_skill_tracker
    assert tracker.round_attempts == 0
    assert tracker.last_packet_left is None


def test_project_to_controller_resets_skill_tracker_on_new_match_epoch():
    """跨局（match_epoch 递增）时必须重置 _no_target_skill_tracker，避免第 2 局限次/冷却技能永久失效。"""
    src = Mock()
    src.status.return_value = PacketIngestStatus("active_plaintext", "passive_sniffer")
    tracker = NoTargetSkillTracker()
    tracker.bind("band_copy")
    tracker.record_attempt((14, False), packet_left=1)
    tracker.record_success((14, False), 14)
    tracker.treasures = ((2, 1),)
    assert tracker.total_uses == 1 and tracker.last_used_round == 14

    owner = NS(_no_target_skill_tracker=tracker)
    pf = PacketFastController(src, owner=owner, brain=None, actor=None)
    pf._projected_match_epoch = 1
    pf.state.match_epoch = 2
    pf.state.round_num = 1
    pf.state.is_rest_phase = True
    pf.project_to_controller(phase="新对局同步", save_snapshot=False, refresh_advisor=False)

    assert tracker.total_uses == 0
    assert tracker.last_used_round is None
    assert tracker.treasures == ()
    assert tracker.last_packet_left is None
