"""抓包快速通道原生执行点击型与滑动目标型主动策略技能的单元测试。"""
from __future__ import annotations

from types import SimpleNamespace as NS
from unittest.mock import Mock
import pytest

import agent.packet_fast as pf_mod
from agent.alphaark_policy import Choice
from agent.main import StrongholdAgentController
from agent.packet_fast import BackgroundPacketBridge, PacketEvent
from agent.strategy_skills import SKILLS
from agent.stronghold_proto import CommandToken as ProtoCommandToken, StrongholdBinaryDecoder
from test_packet_fast import _ScriptedPacketSource
from test_skill_gestures import catalog, scene  # noqa: F401


def _scene_payload_units(seat):
    units = [
        {
            "col": int(row["cell"][0]),
            "row": int(row["cell"][1]),
            "name": row["name"],
            "elite": bool(row.get("elite", False)),
            "items": list(row.get("items", ())),
            "entity_id": int(row["uid"]),
        }
        for row in seat.state.get("board", ())
    ]
    bench = [
        {
            "slot": int(row["slot"]),
            "name": row["name"],
            "elite": bool(row.get("elite", False)),
            "items": list(row.get("items", ())),
            "entity_id": int(row["uid"]),
        }
        for row in seat.state.get("bench", ())
    ]
    return units, bench


def _scene_payload_shop(st):
    return [
        {
            "slot": int(slot),
            "kind": card.kind,
            "name": card.name,
            "bought": bool(getattr(card, "bought", False)),
            "price": int(getattr(card, "price", 2) or 2),
        }
        for slot, card in sorted((st.shop_cards or {}).items())
    ]


def _build_packet_bridge(
    sid: str,
    decisions,
    tmp_path,
    scene,
    catalog,
    monkeypatch,
    *,
    auto_commander_skill: bool = True,
    roster_known: bool = True,
    money: int = 10,
    cid_index: int = 0,
):
    seat, st = scene
    owner = StrongholdAgentController(preview_path=tmp_path / "preview.png")
    owner.match_strategy_id = sid
    owner.match_map_id = "m10"
    owner._perception_mode = "packet_fast"
    owner.read_manual_control = lambda: {
        "paused": False,
        "pending_commands": [],
        "auto_commander_skill": auto_commander_skill,
        "control_unavailable": False,
    }

    it_dec = iter(decisions)
    last_choice = decisions[-1]

    def _decide(*args, **kwargs):
        return next(it_dec, last_choice)

    src = _ScriptedPacketSource([])
    src.source_kind = "fixture_live"
    status_msgs: list[str] = []
    brain = NS(
        is_alphaark=True,
        env=NS(strategy_id=sid, catalog=catalog),
        sync_live_state=Mock(),
        observe=Mock(return_value=seat),
        decide=Mock(side_effect=_decide),
        record=Mock(),
        last_decision=dict(reason="offline", rank=1, logit=3.5),
    )
    bridge = BackgroundPacketBridge(
        src, owner=owner, brain=brain, round_entry_settle_sec=0, on_status=status_msgs.append
    )
    bridge.pf.ack_timeout_sec = 0.08
    bridge.pf.poll_interval_sec = 0.01
    owner._packet_bridge = bridge
    p = bridge.pf.state

    spec = SKILLS[sid]
    cid = spec.command_ids[cid_index]
    charges = spec.charges(st.round_num, cid)
    command = StrongholdBinaryDecoder()._build_command_info(
        [ProtoCommandToken(cid, 0, spec.cost, 0, charges)]
    )
    units, bench = _scene_payload_units(seat)
    shop_cards = _scene_payload_shop(st)
    payload = dict(
        round_num=9, is_rest_phase=True, strategy_id=sid, mode_id="mode_single_20",
        money=money, level=5, refresh_cost=1, free_refreshes=0, seat=1, my_seat=1,
        roster_known=roster_known, inventory_observed=roster_known,
        units=units if roster_known else [],
        bench=bench if roster_known else [],
        shop_cards=shop_cards if roster_known else [],
        command=command,
    )
    p.apply_event(PacketEvent(seq=1, ts=1.0, kind="round_sync", payload=payload))
    p.roster_known = roster_known
    p.shop_expanded = bool(st.shop_expanded)

    st.money = money
    seat.state["money"] = money
    monkeypatch.setattr(bridge.pf, "project_to_controller", lambda **kw: st)
    monkeypatch.setattr(bridge.pf, "_prepare_live_action_view", lambda *a, **kw: True)
    return owner, brain, bridge, src, p, st, cid, charges, status_msgs


def _push_ack(src, sid, cid, cost, used, limit, *, seq, money=10, units=None, bench=None, shop_cards=None):
    spent_cmd = StrongholdBinaryDecoder()._build_command_info(
        [ProtoCommandToken(cid, 0, cost, used, limit)]
    )
    payload = dict(
        round_num=9, is_rest_phase=True, strategy_id=sid, mode_id="mode_single_20",
        money=money, level=5, refresh_cost=1, free_refreshes=0, seat=1, my_seat=1,
        roster_known=True, inventory_observed=True, command=spent_cmd,
    )
    if units is not None:
        payload["units"] = units
    if bench is not None:
        payload["bench"] = bench
    if shop_cards is not None:
        payload["shop_cards"] = shop_cards
    src._batches.append([PacketEvent(seq=seq, ts=1.0 + seq * 0.1, kind="round_sync", payload=payload)])


def test_packet_fast_executes_click_skill_natively(tmp_path, scene, catalog, monkeypatch):
    """点击型主动策略技能（如杜遥夜）在抓包权威态下直接点击并等回执，不退回 OCR。"""
    _, brain, bridge, src, p, _, cid, charges, msgs = _build_packet_bridge(
        "band_yan",
        [Choice("refresh", "刷新商店", {}), Choice("end", "结束采购", {})],
        tmp_path, scene, catalog, monkeypatch,
    )
    actor = Mock(dry_run=False)
    seq_box = {"n": 1}

    def _click_ack(*args, **kwargs):
        seq_box["n"] += 1
        used = seq_box["n"] - 1
        _push_ack(
            src, "band_yan", cid, SKILLS["band_yan"].cost, used, charges, seq=seq_box["n"], money=10 - used,
            shop_cards=[{"slot": 1, "kind": "operator", "name": f"陈{used}", "bought": False, "price": 4}],
        )

    actor.click_active_strategy.side_effect = _click_ack
    monkeypatch.setattr(
        bridge.pf, "_execute_alphaark_choice",
        lambda choice, *a, **kw: (False, None) if choice.kind == "end" else (True, None),
    )

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not res.get("ocr_turn"), res
    actor.click_active_strategy.assert_called_once()
    brain.record.assert_any_call("refresh")
    assert p.strategy_command_used == 1 and p.strategy_command_left == charges - 1
    assert any("抓包主动指令" in m and "广交豪杰" in m for m in msgs), msgs


@pytest.mark.parametrize("sale_uid,method,expected_new", [
    (100, "drag_active_strategy_to_bench_slot", "承曦格雷伊"),
    (201, "drag_active_strategy_to_board_cell", "迷迭香"),
])
def test_packet_fast_executes_replaces_sale_drag_natively(
    sale_uid, method, expected_new, tmp_path, scene, catalog, monkeypatch
):
    """替代出售类滑动技能（如昆图斯）在抓包权威态下直接拖拽并等回执，不退回 OCR。"""
    seat, _ = scene
    units0, bench0 = _scene_payload_units(seat)
    _, brain, bridge, src, p, _, cid, charges, msgs = _build_packet_bridge(
        "band_mess",
        [Choice("sell", "卖出目标", {"uid": sale_uid}), Choice("end", "结束采购", {})],
        tmp_path, scene, catalog, monkeypatch,
    )
    actor = Mock(dry_run=False)

    def _drag_ack(*args, **kwargs):
        if sale_uid == 100:
            new_units = units0
            new_bench = [
                {"slot": 0, "name": expected_new, "elite": False, "items": [], "entity_id": 900},
                *[b for b in bench0 if b["slot"] != 0],
            ]
        else:
            new_units = [u for u in units0 if u["entity_id"] != 201]
            new_bench = [
                *bench0,
                {"slot": 2, "name": expected_new, "elite": False, "items": [], "entity_id": 901},
            ]
        _push_ack(src, "band_mess", cid, 0, 1, charges, seq=2, units=new_units, bench=new_bench)

    getattr(actor, method).side_effect = _drag_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not res.get("ocr_turn"), res
    getattr(actor, method).assert_called_once()
    brain.record.assert_called_once_with("strategy_skill", uid=sale_uid)
    assert p.strategy_command_used == 1 and p.strategy_command_left == 0
    assert any("抓包主动指令" in m and expected_new in m for m in msgs), msgs


def test_packet_fast_executes_model_native_band_gain_even_when_rule_toggle_off(tmp_path, scene, catalog, monkeypatch):
    """模型原生策略技能（铃兰 band_gain）在默认关闭纯规则兜底时仍可在抓包通道直接施放。"""
    _, brain, bridge, src, p, _, cid, charges, _ = _build_packet_bridge(
        "band_gain",
        [Choice("strategy_skill", "御守之力", {"target_uid": 100}), Choice("end", "结束采购", {})],
        tmp_path, scene, catalog, monkeypatch,
        auto_commander_skill=False,
    )
    actor = Mock(dry_run=False)

    def _gain_ack(*args, **kwargs):
        _push_ack(src, "band_gain", cid, 0, 1, charges, seq=2, money=12)

    actor.drag_active_strategy_to_bench_slot.side_effect = _gain_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not res.get("ocr_turn"), res
    actor.drag_active_strategy_to_bench_slot.assert_called_once()
    assert p.strategy_command_used == 1
    assert getattr(brain, "_strategy_skill_blocked_round", None) == 9


@pytest.mark.parametrize("sid,method,cid_index", [
    ("band_shield", "drag_active_strategy_to_board_cell", -1),
    ("band_pudd", "drag_active_strategy_to_shop_slot", 0),
    ("band_dance", "drag_active_strategy_to_board_cell", 2),
    ("band_treasure", "drag_active_strategy_to_board_cell", 0),
])
def test_packet_fast_executes_general_drag_scopes_natively(sid, method, cid_index, tmp_path, scene, catalog, monkeypatch):
    """干员/商店/通行路线/空地等各类滑动目标技能均可在抓包权威态下原生执行。"""
    seat, st0 = scene
    units0, bench0 = _scene_payload_units(seat)
    shop0 = _scene_payload_shop(st0)
    owner, _, bridge, src, p, _, cid, charges, _ = _build_packet_bridge(
        sid,
        [Choice("end", "结束采购", {})],
        tmp_path, scene, catalog, monkeypatch,
        cid_index=cid_index,
    )
    actor = Mock(dry_run=False)
    seq_box = {"n": 1}

    def _drag_ack(*args, **kwargs):
        seq_box["n"] += 1
        used = seq_box["n"] - 1
        _push_ack(
            src, sid, cid, SKILLS[sid].cost, used, charges, seq=seq_box["n"],
            money=max(0, 10 - used), units=units0, bench=bench0, shop_cards=shop0,
        )

    getattr(actor, method).side_effect = _drag_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not res.get("ocr_turn"), res
    assert getattr(actor, method).call_count == charges
    assert p.strategy_command_used == charges and p.strategy_command_left == 0
    if sid == "band_treasure":
        assert len(owner._no_target_skill_tracker.treasures) == 1
    if sid in ("band_dance", "band_treasure"):
        assert len(owner._no_target_skill_tracker.acted_tiles) == charges


def test_packet_fast_degrades_safely_when_roster_unknown_or_ack_times_out(tmp_path, scene, catalog, monkeypatch):
    """缺少权威名册或回执超时时，必须无损降级回原有 commander_review OCR 兜底且不重发。"""
    # 1. roster_known=False -> 抓包直发直接返回 degrade 且不发手势
    owner1, _, bridge1, _, _, st1, _, _, _ = _build_packet_bridge(
        "band_yan",
        [Choice("refresh", "刷新商店", {})],
        tmp_path, scene, catalog, monkeypatch,
        roster_known=False,
    )
    actor1 = Mock(dry_run=False)
    bridge1.pf.actor = actor1
    status1, _ = bridge1.pf._try_packet_commander_skill(
        st1, "refresh", scene[0], Choice("refresh", "刷新商店", {}), set(),
        control=owner1.read_manual_control(), dry_run=False,
    )
    assert status1 == "degrade"
    assert not actor1.method_calls

    # 2. 发送手势但未收到回执 -> 降级回 commander_review 且本地已记录尝试次数防止重放
    owner2, _, bridge2, _, _, _, _, _, _ = _build_packet_bridge(
        "band_mess",
        [Choice("sell", "卖出目标", {"uid": 100})],
        tmp_path, scene, catalog, monkeypatch,
        roster_known=True,
    )
    real_mono = pf_mod.time.monotonic
    t0 = real_mono()
    ticks = {"n": 0}

    def _fast_mono():
        ticks["n"] += 1
        return t0 + ticks["n"] * 1.0

    monkeypatch.setattr(pf_mod.time, "monotonic", _fast_mono)
    actor2 = Mock(dry_run=False)
    res2 = bridge2.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor2, ocr_context=object()
    )
    assert res2.get("degraded_reason") == "commander_review"
    actor2.drag_active_strategy_to_bench_slot.assert_called_once()
    assert owner2._no_target_skill_tracker.round_attempts == 1


@pytest.mark.parametrize("sid,choice", [
    ("band_yan", Choice("refresh", "刷新商店", {})),
    ("band_mess", Choice("sell", "卖出角峰", {"uid": 100})),
])
def test_packet_fast_respects_default_off_rule_toggle(sid, choice, tmp_path, scene, catalog, monkeypatch):
    """V0.8.43 默认关闭纯规则兜底开关时，非原生策略技能不触发也不退回 commander_review。"""
    _, _, bridge, _, _, _, _, _, _ = _build_packet_bridge(
        sid,
        [choice, Choice("end", "结束采购", {})],
        tmp_path, scene, catalog, monkeypatch,
        auto_commander_skill=False,
    )
    actor = Mock(dry_run=False)
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))
    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not actor.method_calls


def test_packet_fast_rejects_equipped_target_for_destructive_skill(tmp_path, scene, catalog, monkeypatch):
    """抓包名册中持装（equips）单位在破坏性替代出售技能（REPLACES_SALE）下必须安全退回核验。"""
    owner, _, bridge, _, p, st, _, _, _ = _build_packet_bridge(
        "band_mess",
        [Choice("sell", "卖出角峰", {"uid": 100})],
        tmp_path, scene, catalog, monkeypatch,
        auto_commander_skill=True,
    )
    # 模拟 seat 尚未同步装备、但权威抓包名册已记录 equips 的分歧态
    p.bench_units[0]["equips"] = ["随身身份牌"]
    p.bench_units[0]["equip_items"] = [{"name": "随身身份牌", "elite": False}]
    actor = Mock(dry_run=False)
    bridge.pf.actor = actor
    status, _ = bridge.pf._try_packet_commander_skill(
        st, "sell", scene[0], Choice("sell", "卖出角峰", {"uid": 100}), set(),
        control=owner.read_manual_control(), dry_run=False,
    )
    assert status == "degrade"
    assert not actor.method_calls


_ALL_DRAG_SIDS = tuple(sorted(sid for sid, spec in SKILLS.items() if spec.interaction == "drag_target"))


@pytest.mark.parametrize("sid", _ALL_DRAG_SIDS)
def test_packet_fast_executes_all_18_drag_skills_natively(sid, tmp_path, scene, catalog, monkeypatch):
    """全量矩阵验证：全部 18 个滑动目标型策略技能在抓包权威态下均可原生执行且不退回 OCR。"""
    from agent.skill_targets import REPLACES_SALE

    assert len(_ALL_DRAG_SIDS) == 18
    seat, st0 = scene
    mp = catalog.maps["m10"]
    # 把一个低费在场单位放上可通行路线格，确保 band_breakaway / band_survive 均能命中有效目标。
    route_cell = next(
        cell for cell, tile in sorted(mp.tiles.items())
        if tile.on_route and not tile.is_high and cell not in {tuple(r["cell"]) for r in seat.state["board"]}
    )
    seat.add("board", dict(uid=299, cell=list(route_cell), name="芬", elite=False, items=[]))

    spec = SKILLS[sid]
    if sid in REPLACES_SALE:
        decisions = [Choice("sell", "卖出角峰", {"uid": 100}), Choice("end", "结束采购", {})]
    else:
        decisions = [Choice("end", "结束采购", {})]

    units0, bench0 = _scene_payload_units(seat)
    shop0 = _scene_payload_shop(st0)
    owner, _, bridge, src, p, _, cid, charges, _ = _build_packet_bridge(
        sid, decisions, tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
        cid_index=0,
    )
    # 给全员单测配齐快速等待时钟（buff/tile 类技能无需真等 0.35s）。
    actor = Mock(dry_run=False)
    seq_box = {"n": 1}

    def _ack_any(*args, **kwargs):
        seq_box["n"] += 1
        used = seq_box["n"] - 1
        new_units = list(units0)
        new_bench = list(bench0)
        new_shop = list(shop0)
        if sid in REPLACES_SALE:
            new_bench = [dict(b, name="能天使", entity_id=900 + used) if b["slot"] == 0 else b for b in new_bench]
        elif spec.target_scope == "shop_char":
            new_shop = [dict(c, name=f"替换干员{used}") if c["slot"] == kwargs.get("slot", args[0]) else c for c in new_shop]
        elif spec.target_scope == "shop_equip":
            new_shop = [dict(c, name="精确瞄准镜") if c["slot"] == 0 else c for c in new_shop]
        elif sid in ("band_upgrade", "band_evolve"):
            new_units = [dict(u, elite=True) for u in new_units]
        elif sid == "band_copy":
            new_bench.append({"slot": 2, "name": "黑键", "elite": False, "items": [], "entity_id": 990})
        else:
            # 触发一个状态推进或由 0.35s 尾窗确认
            pass
        _push_ack(
            src, sid, cid, spec.cost, used, charges, seq=seq_box["n"],
            money=max(0, 10 - used * spec.cost), units=new_units, bench=new_bench, shop_cards=new_shop,
        )

    for m in (
        "drag_active_strategy_to_board_cell",
        "drag_active_strategy_to_bench_slot",
        "drag_active_strategy_to_shop_slot",
    ):
        getattr(actor, m).side_effect = _ack_any
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", f"{sid}: {res}"
    assert not res.get("ocr_turn"), f"{sid}: {res}"
    total_drags = (
        actor.drag_active_strategy_to_board_cell.call_count
        + actor.drag_active_strategy_to_bench_slot.call_count
        + actor.drag_active_strategy_to_shop_slot.call_count
    )
    expected_calls = 1 if sid in REPLACES_SALE else charges
    assert total_drags == expected_calls, f"{sid}: drags={total_drags} expected={expected_calls}"
    assert p.strategy_command_used == expected_calls


@pytest.mark.parametrize("sid", ("band_transfer", "band_iberia", "band_pudd"))
def test_packet_fast_shop_drag_reopens_collapsed_shop_and_syncs_closure_theme(sid, tmp_path, scene, catalog, monkeypatch):
    """先前棋盘操作收起商店后，风丸/引星棘刺/布丁仍能触发、自动重展商店并同步可露希尔主题坐标。"""
    seat, st0 = scene
    st0.shop_expanded = False
    units0, bench0 = _scene_payload_units(seat)
    shop0 = _scene_payload_shop(st0)
    _, _, bridge, src, p, _, cid, charges, _ = _build_packet_bridge(
        sid, [Choice("end", "结束采购", {})], tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
    )
    p.shop_expanded = False
    p.theme = "terminal"
    reopen_calls: list[bool] = []

    def _reopen_and_calibrate(st_arg, *, shop=False, **kw):
        reopen_calls.append(bool(shop))
        if shop:
            p.shop_expanded = st_arg.shop_expanded = True
            p.theme = st_arg.theme = "closure"
        return True

    monkeypatch.setattr(bridge.pf, "_prepare_live_action_view", _reopen_and_calibrate)
    actor = Mock(dry_run=False)
    seq_box = {"n": 1}

    def _shop_ack(slot, **kwargs):
        seq_box["n"] += 1
        used = seq_box["n"] - 1
        new_shop = [dict(c, name=f"新卡{used}") if c["slot"] == slot else c for c in shop0]
        _push_ack(
            src, sid, cid, SKILLS[sid].cost, used, charges, seq=seq_box["n"],
            money=max(0, 10 - used * SKILLS[sid].cost), units=units0, bench=bench0, shop_cards=new_shop,
        )

    actor.drag_active_strategy_to_shop_slot.side_effect = _shop_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert reopen_calls and all(reopen_calls)
    assert actor.drag_active_strategy_to_shop_slot.call_count == charges
    for call in actor.drag_active_strategy_to_shop_slot.call_args_list:
        assert call.kwargs.get("theme") == "closure"
        assert call.kwargs.get("shop_expanded") is True


def test_packet_fast_waits_for_split_shop_update_after_paid_skill_ack(tmp_path, scene, catalog, monkeypatch):
    """收费商店技能（引星棘刺 1 金）若先收扣费+次数包、后收新商店卡包，不应因仅扣费而提前退出。"""
    seat, st0 = scene
    units0, bench0 = _scene_payload_units(seat)
    shop0 = _scene_payload_shop(st0)
    _, _, bridge, src, p, _, cid, charges, _ = _build_packet_bridge(
        "band_iberia", [Choice("end", "结束采购", {})], tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
    )
    actor = Mock(dry_run=False)
    polls = {"n": 0}
    orig_poll = src.poll_events

    def _delayed_poll(timeout=0.0):
        ev = orig_poll(timeout=timeout)
        polls["n"] += 1
        if polls["n"] == 2 and p.strategy_command_used == 1:
            # 第二次轮询才吐出更新后的商店卡片尾包
            new_shop = [dict(c, name="海沫") if c["slot"] == 5 else c for c in shop0]
            ev.append(PacketEvent(seq=3, ts=3.0, kind="action_ack", payload={"round_num": 9, "shop_cards": new_shop}))
        return ev

    monkeypatch.setattr(src, "poll_events", _delayed_poll)

    def _split_ack(slot, **kwargs):
        if p.strategy_command_used == 0:
            # 首包只扣 1 金并减少次数，尚未更新 shop_cards
            _push_ack(src, "band_iberia", cid, 1, 1, charges, seq=2, money=9, units=units0, bench=bench0, shop_cards=shop0)
        else:
            new_shop = [dict(c, name="归溟幽灵鲨") if c["slot"] == slot else c for c in shop0]
            _push_ack(src, "band_iberia", cid, 1, 2, charges, seq=4, money=8, units=units0, bench=bench0, shop_cards=new_shop)

    actor.drag_active_strategy_to_shop_slot.side_effect = _split_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert actor.drag_active_strategy_to_shop_slot.call_count == 2
    assert p.shop_cards[5]["name"] == "海沫" or any(c.get("name") == "归溟幽灵鲨" for c in p.shop_cards.values())


def test_packet_fast_band_random_executes_resolved_drag_skill_natively(tmp_path, scene, catalog, monkeypatch):
    """追随者们（band_random）按本回合已选定的具体滑动指令在抓包快速通道原生执行。"""
    seat, st0 = scene
    units0, bench0 = _scene_payload_units(seat)
    owner, _, bridge, src, p, st, _, _, _ = _build_packet_bridge(
        "band_mess",
        [Choice("sell", "卖出角峰", {"uid": 100}), Choice("end", "结束采购", {})],
        tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
    )
    owner.match_strategy_id = "band_random"
    p.strategy_id = "band_random"
    p.strategy_command_strategy_id = "band_mess"
    actor = Mock(dry_run=False)
    cid = SKILLS["band_mess"].command_ids[0]

    def _rand_ack(*args, **kwargs):
        new_bench = [dict(b, name="承曦格雷伊", entity_id=888) if b["slot"] == 0 else b for b in bench0]
        _push_ack(src, "band_random", cid, 0, 1, 1, seq=2, money=10, units=units0, bench=new_bench)

    actor.drag_active_strategy_to_bench_slot.side_effect = _rand_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    actor.drag_active_strategy_to_bench_slot.assert_called_once()
    assert p.strategy_command_used == 1


@pytest.mark.parametrize("cid_index,expected_grants", [
    (0, 1),  # aceffect_band_54（消费>=60）：随机抓取商店 1 名干员
    (1, 2),  # aceffect_band_55（消费>=120）：随机抓取商店 2 名干员
])
def test_packet_fast_executes_band_rich_click_and_syncs_shop_and_bench(
    cid_index, expected_grants, tmp_path, scene, catalog, monkeypatch
):
    """琳琅诗怀雅（band_rich「最佳品味」）两阶段点击抓取在抓包快速通道原生执行，并同步商店已购与整备新卡。"""
    seat, st0 = scene
    units0, bench0 = _scene_payload_units(seat)
    shop0 = _scene_payload_shop(st0)
    _, _, bridge, src, p, _, cid, charges, msgs = _build_packet_bridge(
        "band_rich",
        [Choice("end", "结束采购", {})],
        tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
        cid_index=cid_index,
    )
    actor = Mock(dry_run=False)

    def _rich_ack(*args, **kwargs):
        grabbed = list(range(1, 1 + expected_grants))
        new_shop = [dict(c, bought=True) if c["slot"] in grabbed else c for c in shop0]
        new_bench = list(bench0)
        for i, s_idx in enumerate(grabbed):
            new_bench.append({"slot": 2 + i, "name": shop0[s_idx]["name"], "elite": False, "items": [], "entity_id": 950 + i})
        _push_ack(src, "band_rich", cid, 0, 1, charges, seq=2, money=10, units=units0, bench=new_bench, shop_cards=new_shop)

    actor.click_active_strategy.side_effect = _rich_ack
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))

    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not res.get("ocr_turn"), res
    actor.click_active_strategy.assert_called_once_with(label="最佳品味")
    assert p.strategy_command_used == 1 and p.strategy_command_left == 0
    assert sum(1 for c in p.shop_cards.values() if c.get("bought")) == expected_grants
    assert len(p.bench_units) == len(bench0) + expected_grants
    assert any("琳琅诗怀雅" in m and "点击已确认消耗" in m for m in msgs), msgs


def test_packet_fast_band_rich_stage2_holds_when_only_one_bench_slot_free(tmp_path, scene, catalog, monkeypatch):
    """琳琅诗怀雅 2 阶（抓 2 人）在整备区仅剩 1 格空位时不误点也不退 OCR。"""
    seat, st0 = scene
    # 填满 9 个整备槽，只剩 1 格空位（1 阶够用，2 阶必须暂缓防溢出）
    for slot in range(1, 9):
        if not any(b["slot"] == slot for b in seat.state["bench"]):
            seat.add("bench", dict(uid=300 + slot, slot=slot, name="芬", elite=False, items=[]))
    _, _, bridge, _, _, _, _, _, _ = _build_packet_bridge(
        "band_rich",
        [Choice("end", "结束采购", {})],
        tmp_path, (seat, st0), catalog, monkeypatch,
        auto_commander_skill=True,
        cid_index=1,  # aceffect_band_55（需 2 格空位）
    )
    actor = Mock(dry_run=False)
    monkeypatch.setattr(bridge.pf, "_execute_alphaark_choice", lambda *a, **kw: (False, None))
    res = bridge.execute_rest_turn(
        None, dict(mode="auto", model_path="alphaark", auto_ready=False), actor=actor, ocr_context=object()
    )
    assert res.get("degraded_reason") != "commander_review", res
    assert not actor.method_calls



