"""联机队友阵营透视、主动买信标送队友主盟约高本卡与自动表情新增 3 项触发 TDD 验收测试。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agent.coop_emotes import BASE_EVENTS, EVENTS, TEAM_EVENTS, EmoteTracker, emote_settings
from agent.coop_teammates import (
    analyze_teammates,
    load_coop_bond_catalog,
    plan_coop_beacon_action,
)
from agent.diy_slots import LocalDiySlots
from agent.manual_control import manual_settings
from agent.packet_capture import PacketEvent
from agent.packet_fast import PacketFastController, PacketIngestStatus, PacketMatchState


def _live_data_dir() -> Path:
    for p in (
        Path(__file__).resolve().parents[1] / "data",
    ):
        if (p.parent / "models" / "uabq_gf_split" / "data" / "chess.json").is_file():
            return p
    pytest.skip("未找到本地 chess.json / bonds.json 数据源")


def _find_op(op_info: dict, *, bond_id: str, min_tier: int, exclude_diy: bool = True) -> tuple[str, int]:
    for nm, info in sorted(op_info.items()):
        if exclude_diy and info.get("is_diy"):
            continue
        if int(info.get("tier") or 0) >= min_tier and bond_id in (info.get("core_bonds") or ()):
            return nm, int(info["tier"])
    raise AssertionError(f"未找到满足条件的干员: bond={bond_id}, min_tier={min_tier}")


# ---------------------------------------------------------------------------
# 1. 队友阵营实时透视与主盟约领跑判定
# ---------------------------------------------------------------------------


def test_analyze_teammates_detects_primary_bonds_and_beacon_leaders():
    data_dir = _live_data_dir()
    raw_mates = [
        {
            "seat": 2,
            "nick": "卡西米尔大腿",
            "hp": 24,
            "level": 5,
            "round": 9,
            "board": [{"name": "玛恩纳", "elite": False}, {"name": "耀骑士临光", "elite": True}],
            "bond_counts": {"kazimierzShip": 5, "yanShip": 1},
            "layers": {"kazimierzShip": 72},
            "active_bonds": ["kazimierzShip"],
        },
        {
            "seat": 3,
            "nick": "叙拉古队友",
            "hp": 19,
            "level": 4,
            "round": 9,
            "board": [{"name": "缄默德克萨斯", "elite": False}],
            "bond_counts": {"siracusaShip": 4, "kazimierzShip": 2},
            "layers": {"siracusaShip": 45},
            "active_bonds": ["siracusaShip"],
        },
        {
            "seat": 4,
            "nick": "已淘汰队友",
            "hp": 0,
            "level": 4,
            "round": 9,
            "board": [],
            "bond_counts": {"yanShip": 6},
            "layers": {"yanShip": 99},
            "active_bonds": ["yanShip"],
        },
    ]
    res = analyze_teammates(raw_mates, {}, my_seat=1, banned_core=["ursusShip"], data_dir=data_dir)
    by_seat = {m["seat"]: m for m in res["teammates"]}
    assert by_seat[2]["primary_bond_id"] == "kazimierzShip"
    assert by_seat[2]["primary_bond_name"] == "卡西米尔"
    assert by_seat[2]["primary_bond_count"] == 5
    assert by_seat[2]["primary_confident"] is True
    assert by_seat[3]["primary_bond_id"] == "siracusaShip"
    assert by_seat[4]["alive"] is False

    # 卡西米尔领跑者应精准指向 seat 2（5 > 2），叙拉古领跑者指向 seat 3，已淘汰 seat 4 不入选
    leaders = res["bond_leaders"]
    assert leaders["kazimierzShip"]["seat"] == 2
    assert leaders["kazimierzShip"]["unique"] is True
    assert leaders["siracusaShip"]["seat"] == 3
    assert "yanShip" not in leaders


# ---------------------------------------------------------------------------
# 2. 主动买信标 & 送队友主盟约高本卡三步闭环与全部安全红线
# ---------------------------------------------------------------------------


def test_plan_coop_beacon_three_step_loop_and_guardrails():
    data_dir = _live_data_dir()
    _, _, op_info, cid_map = load_coop_bond_catalog(data_dir)
    kaz_op, kaz_tier = _find_op(op_info, bond_id="kazimierzShip", min_tier=5)
    # 找 3 个炎干员作为己方主盟约，验证绝不误送炎大哥
    yan_ops = [
        nm for nm, info in sorted(op_info.items())
        if not info.get("is_diy") and "yanShip" in (info.get("core_bonds") or ()) and "kazimierzShip" not in (info.get("core_bonds") or ())
    ]
    assert len(yan_ops) >= 3
    yan_high = next(nm for nm in yan_ops if int(op_info[nm]["tier"]) >= 5)

    mates = analyze_teammates(
        [{
            "seat": 2,
            "nick": "阿米娅队友",
            "hp": 22,
            "level": 5,
            "round": 10,
            "board": [],
            "bond_counts": {"kazimierzShip": 5, "yanShip": 4},
            "layers": {"kazimierzShip": 60},
            "active_bonds": ["kazimierzShip"],
        }],
        {},
        my_seat=1,
        data_dir=data_dir,
    )
    own_board = {
        (1, 1): {"name": yan_ops[0]},
        (2, 1): {"name": yan_ops[1]},
        (3, 1): {"name": yan_ops[2]},
    }

    # 步骤 3：无信标 + 商店同时有信标(3金)与队友主盟约高本卡(5金)，钱够(10金) -> 先买信标
    p_buy_beacon = plan_coop_beacon_action(
        is_coop_mode=True,
        enabled=True,
        min_tier=5,
        hp=20,
        money=10,
        level=5,
        round_num=10,
        coop_remaining_sec=25.0,
        shop_cards={
            0: {"name": "信标", "kind": "equipment", "price": 3, "bought": False},
            1: {"name": kaz_op, "kind": "operator", "price": 5, "bought": False},
        },
        bench_units={},
        board_units=own_board,
        equip_bag={},
        teammates_analysis=mates,
        data_dir=data_dir,
    )
    assert p_buy_beacon is not None
    assert p_buy_beacon.kind == "buy_beacon"
    assert p_buy_beacon.slot == 0

    # 步骤 2：背包已有信标 + 商店有队友主盟约高本卡 -> 主动买入该高本卡
    p_buy_op = plan_coop_beacon_action(
        is_coop_mode=True,
        enabled=True,
        min_tier=5,
        hp=20,
        money=7,
        level=5,
        round_num=10,
        coop_remaining_sec=24.0,
        shop_cards={
            1: {"name": kaz_op, "kind": "operator", "price": 5, "bought": False},
        },
        bench_units={},
        board_units=own_board,
        equip_bag={0: {"name": "信标", "elite": False}},
        teammates_analysis=mates,
        data_dir=data_dir,
    )
    assert p_buy_op is not None
    assert p_buy_op.kind == "buy_target_op"
    assert p_buy_op.slot == 1
    assert p_buy_op.op_name == kaz_op

    # 步骤 1：背包已有信标 + 整备区已有队友主盟约高本卡 -> 立刻套信标送给队友
    p_equip = plan_coop_beacon_action(
        is_coop_mode=True,
        enabled=True,
        min_tier=5,
        hp=20,
        money=2,
        level=5,
        round_num=10,
        coop_remaining_sec=22.0,
        shop_cards={},
        bench_units={7: {"name": kaz_op, "elite": False, "equips": []}},
        board_units=own_board,
        equip_bag={0: {"name": "信标", "elite": False}},
        teammates_analysis=mates,
        data_dir=data_dir,
    )
    assert p_equip is not None
    assert p_equip.kind == "equip_beacon"
    assert p_equip.slot == 0
    assert p_equip.target_bench_slot == 7
    assert p_equip.teammate_seat == 2

    # 红线 1：自编干员（通过 LocalDiySlots 标记）绝对禁止作为信标目标
    diy_cid = next((cid for cid, nm in cid_map.items() if nm == kaz_op), None)
    if diy_cid is not None:
        diy_slots = LocalDiySlots(epoch=1, seat=1, entries=(("6:1", diy_cid),))
        assert plan_coop_beacon_action(
            is_coop_mode=True,
            enabled=True,
            min_tier=5,
            hp=20,
            money=10,
            level=5,
            round_num=10,
            coop_remaining_sec=25.0,
            shop_cards={},
            bench_units={7: {"name": kaz_op, "elite": False, "equips": []}},
            board_units=own_board,
            equip_bag={0: {"name": "信标", "elite": False}},
            teammates_analysis=mates,
            local_diy_slots=diy_slots,
            data_dir=data_dir,
        ) is None

    # 红线 2：命中己方主盟约（炎 3 人）的干员绝不送走，精锐/穿装卡绝不送走
    assert plan_coop_beacon_action(
        is_coop_mode=True,
        enabled=True,
        min_tier=5,
        hp=20,
        money=10,
        level=5,
        round_num=10,
        coop_remaining_sec=25.0,
        shop_cards={},
        bench_units={
            6: {"name": yan_high, "elite": False, "equips": []},
            7: {"name": kaz_op, "elite": True, "equips": []},
            8: {"name": kaz_op, "elite": False, "equips": ["维式重锤"]},
        },
        board_units=own_board,
        equip_bag={0: {"name": "信标", "elite": False}},
        teammates_analysis=mates,
        data_dir=data_dir,
    ) is None

    # 红线 3：低血 (hp<=10)、残局 (<12s)、单人模式、本回合已送满 1 次、开关关闭 -> 全拦截
    for overrides in (
        {"is_coop_mode": False},
        {"enabled": False},
        {"hp": 10},
        {"coop_remaining_sec": 11.5},
        {"gifts_sent_this_turn": 1},
    ):
        kw = dict(
            is_coop_mode=True,
            enabled=True,
            min_tier=5,
            hp=20,
            money=10,
            level=5,
            round_num=10,
            coop_remaining_sec=25.0,
            shop_cards={},
            bench_units={7: {"name": kaz_op, "elite": False, "equips": []}},
            board_units=own_board,
            equip_bag={0: {"name": "信标", "elite": False}},
            teammates_analysis=mates,
            data_dir=data_dir,
        )
        kw.update(overrides)
        assert plan_coop_beacon_action(**kw) is None, f"护栏未生效: {overrides}"


def test_packet_fast_decide_choice_injects_coop_beacon_equip():
    data_dir = _live_data_dir()
    _, _, op_info, _ = load_coop_bond_catalog(data_dir)
    kaz_op, _ = _find_op(op_info, bond_id="kazimierzShip", min_tier=5)

    src = Mock()
    src.status.return_value = PacketIngestStatus("active_plaintext", "passive_sniffer")
    brain = Mock(is_alphaark=True, variant="uabq_gf_split")
    brain.decide.return_value = NS(kind="end", label="结束回合", raw={}, slot=None)
    owner = NS(data_dir=data_dir)
    pf = PacketFastController(src, owner=owner, brain=brain, actor=Mock())
    pf._read_manual_control_safe = Mock(return_value={"auto_coop_beacon_gift": True, "coop_beacon_min_tier": 5})

    s = pf.state
    s.mode_id = "mode_multi_abyss"
    s.my_seat = 1
    s.round_num = 10
    s.level = 5
    s.hp = 22
    s.money = 6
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
    seat = NS(state={"bag": [{"uid": 302, "slot": 2}], "bench": [{"uid": 104, "slot": 4}]})
    st = NS(round_num=10, is_rest_phase=True, in_promo_pick=False)

    chosen = pf._decide_packet_choice(seat, st, blocked=set(), on_status=None, auto_equip=True)
    assert chosen.kind == "equip"
    assert chosen.slot == 2
    assert chosen.raw["item"] == 302
    assert chosen.raw["target"] == 104


# ---------------------------------------------------------------------------
# 3. 自动表情新增 3 项联机队友联动触发项
# ---------------------------------------------------------------------------


def test_emote_settings_backward_compatible_and_validates_6_events():
    assert set(EVENTS.keys()) == set(BASE_EVENTS.keys()) | set(TEAM_EVENTS.keys())
    # 老版本 3 键配置自动补 0，不丢失老用户配置
    legacy = emote_settings({"opening": 1, "win": 2, "loss": 3}, strict=True)
    assert legacy == {
        "opening": 1,
        "win": 2,
        "loss": 3,
        "mate_hp_drop": 0,
        "mate_hp_hold": 0,
        "self_leak_saved": 0,
    }
    full = emote_settings(
        {"opening": 1, "win": 2, "loss": 3, "mate_hp_drop": 4, "mate_hp_hold": 5, "self_leak_saved": 6},
        strict=True,
    )
    assert full["mate_hp_drop"] == 4
    assert full["mate_hp_hold"] == 5
    assert full["self_leak_saved"] == 6
    with pytest.raises(ValueError):
        emote_settings({"opening": 7, "win": 0, "loss": 0}, strict=True)
    # manual_control 默认包含新信标开关与 6 键表情
    mc = manual_settings({}, board_default="full")
    assert mc["auto_coop_beacon_gift"] is True
    assert mc["coop_beacon_min_tier"] == 5
    assert set(mc["coop_emotes"].keys()) == set(EVENTS.keys())


class _FakePanel:
    def __init__(self, *, ev: str | None, counter: str = "active", damage: bool = False, leak: bool = False):
        self._ev = ev
        self._counter = counter
        self.damage = damage
        self._leak = leak

    def event(self):
        return self._ev

    def counter(self):
        return self._counter

    def is_open(self):
        return False

    def has_leak_indicator(self):
        return self._leak


def test_coop_round_outcome_and_emote_triggers_drop_hold_and_leak_saved():
    # (a) 队友掉血触发
    s = PacketMatchState()
    s.mode_id = "mode_multi_abyss"
    s.my_seat = 1
    s.apply_event(PacketEvent(seq=1, ts=1.0, kind="round_sync", payload={
        "round_num": 5, "my_seat": 1, "hp": 20, "mode_id": "mode_multi_abyss",
        "team_states": [{"seat": 1, "hp": 20, "level": 3}, {"seat": 2, "hp": 22, "level": 3}],
    }))
    s.apply_event(PacketEvent(seq=2, ts=2.0, kind="battle_start", payload={"round_num": 5, "my_seat": 1}))
    s.apply_event(PacketEvent(seq=3, ts=3.0, kind="round_sync", payload={
        "round_num": 5, "my_seat": 1, "hp": 20, "source_msg": 310,
        "team_states": [{"seat": 1, "hp": 20, "level": 3}, {"seat": 2, "hp": 18, "level": 3}],
    }))
    out_drop = s.coop_round_outcome(5)
    assert out_drop["has_teammates"] is True
    assert out_drop["mate_dropped"] is True
    assert out_drop["mate_held"] is False

    tracker = EmoteTracker()
    slots = emote_settings({
        "opening": 0, "win": 2, "loss": 3, "mate_hp_drop": 4, "mate_hp_hold": 5, "self_leak_saved": 6,
    })
    em = tracker.observe(_FakePanel(ev=None, counter="active"), 5, slots, team_outcome=out_drop)
    assert em is not None and em.event == "mate_hp_drop" and em.slot == 4
    # 同回合不重复触发 mate_hp_drop
    assert tracker.observe(_FakePanel(ev=None, counter="active"), 5, slots, team_outcome=out_drop) is None

    # (b) 自己漏怪但联防队友成功兜住没掉血 -> 优先触发 self_leak_saved（覆写 loss）
    s2 = PacketMatchState()
    s2.mode_id = "mode_multi_abyss"
    s2.my_seat = 1
    s2.apply_event(PacketEvent(seq=10, ts=10.0, kind="round_sync", payload={
        "round_num": 6, "my_seat": 1, "hp": 20, "mode_id": "mode_multi_abyss",
        "team_states": [{"seat": 1, "hp": 20, "level": 4}, {"seat": 2, "hp": 18, "level": 4}],
    }))
    s2.apply_event(PacketEvent(seq=11, ts=11.0, kind="battle_start", payload={"round_num": 6, "my_seat": 1}))
    s2.apply_event(PacketEvent(seq=12, ts=12.0, kind="battle_result", payload={
        "round_num": 6, "my_seat": 1, "survivors": 2, "leaks": 2, "hp": 20, "source_msg": 311,
    }))
    out_saved = s2.coop_round_outcome(6)
    assert out_saved["self_leaked"] is True
    assert out_saved["self_hp_dropped"] is False
    assert out_saved["mate_dropped"] is False
    assert out_saved["self_leak_saved"] is True

    t2 = EmoteTracker()
    # 画面红条标出漏怪（panel.event() == "loss"）但无扣血 damage=False -> 应精准触发 self_leak_saved 而非 loss
    em_saved = t2.observe(
        _FakePanel(ev="loss", counter="complete", damage=False, leak=True),
        6,
        slots,
        team_outcome=out_saved,
    )
    assert em_saved is not None and em_saved.event == "self_leak_saved" and em_saved.slot == 6

    # (c) 自己没漏怪且队友没掉血 -> 触发 mate_hp_hold（若 win 关闭则直接发 mate_hp_hold；若 win 开启发完 win 后仍可补发）
    s3 = PacketMatchState()
    s3.mode_id = "mode_multi_abyss"
    s3.my_seat = 1
    s3.apply_event(PacketEvent(seq=20, ts=20.0, kind="round_sync", payload={
        "round_num": 7, "my_seat": 1, "hp": 20, "mode_id": "mode_multi_abyss",
        "team_states": [{"seat": 1, "hp": 20, "level": 4}, {"seat": 2, "hp": 18, "level": 4}],
    }))
    s3.apply_event(PacketEvent(seq=21, ts=21.0, kind="battle_start", payload={"round_num": 7, "my_seat": 1}))
    s3.apply_event(PacketEvent(seq=22, ts=22.0, kind="battle_result", payload={
        "round_num": 7, "my_seat": 1, "survivors": 0, "leaks": 0, "hp": 20, "source_msg": 311,
    }))
    out_hold = s3.coop_round_outcome(7)
    assert out_hold["mate_held"] is True
    assert out_hold["self_leak_saved"] is False

    t3 = EmoteTracker()
    slots_hold_only = emote_settings({
        "opening": 0, "win": 0, "loss": 0, "mate_hp_drop": 0, "mate_hp_hold": 5, "self_leak_saved": 0,
    })
    em_hold = t3.observe(_FakePanel(ev="win", counter="complete"), 7, slots_hold_only, team_outcome=out_hold)
    assert em_hold is not None and em_hold.event == "mate_hp_hold" and em_hold.slot == 5


def test_auto_commander_skill_defaults_off_while_preserving_model_native_skill():
    """纯规则策略技能兜底默认关闭，但模型原生 strategy_skill（如铃兰）照常执行。"""
    from types import SimpleNamespace
    from agent.manual_control import manual_settings
    from agent.alphaark_live import AlphaArkTurn
    from agent.packet_fast import PacketFastController, PacketMatchState

    defaults = manual_settings({}, board_default="high_risk")
    assert defaults["auto_commander_skill"] is False

    # 1. AlphaArkTurn._skill_control_ok：纯规则兜底受 auto_commander_skill 控制，模型原生不受其阻拦
    live = object.__new__(AlphaArkTurn)
    live.actor = SimpleNamespace(dry_run=False)
    live.locked = set()
    live.owner = SimpleNamespace(read_manual_control=lambda: dict(defaults))
    st_rest = SimpleNamespace(
        is_battle=False, is_ready=False, is_spectating=False, in_promo_pick=False,
        upgrade_pending=False, promo_picked=False, shop_layout_conflict="", is_rest_phase=True,
    )
    assert live._skill_control_ok(st_rest, require_rule_fallback=True) is False
    assert live._skill_control_ok(st_rest, require_rule_fallback=False) is True

    # 开启纯规则兜底后恢复可用；暂停时两者均拦截
    live.owner = SimpleNamespace(read_manual_control=lambda: dict(defaults, auto_commander_skill=True))
    assert live._skill_control_ok(st_rest, require_rule_fallback=True) is True
    live.owner = SimpleNamespace(read_manual_control=lambda: dict(defaults, paused=True))
    assert live._skill_control_ok(st_rest, require_rule_fallback=False) is False

    # 2. PacketFastController._can_review_command / _needs_command_review：
    #    默认关闭时非铃兰纯规则指令绝不退回 OCR；铃兰仅在模型输出 kind="strategy_skill" 时放行
    pfc = object.__new__(PacketFastController)
    pfc._receipt_context = object()
    pfc._held_for_turn = lambda: ()
    pfc.brain = SimpleNamespace()
    pfc.owner = SimpleNamespace(
        match_strategy_id="band_fund",
        read_manual_control=lambda: dict(defaults),
        _state_round_token=lambda _st: (5, 1),
    )
    st_pkt = PacketMatchState()
    st_pkt.roster_known = True
    st_pkt.is_rest_phase = True
    st_pkt.round_num = 5
    st_pkt.my_seat = 1
    st_pkt.strategy_id = "band_fund"
    st_pkt.strategy_command_owner_seat = 1
    st_pkt.strategy_command_round = 5
    st_pkt.strategy_command_id = "aceffect_band_80"
    st_pkt.strategy_command_strategy_id = "band_fund"
    st_pkt.strategy_command_left = 1
    st_pkt.strategy_command_limit = 1
    pfc.state = st_pkt
    fake_st = SimpleNamespace(round_num=5, money=10, level=3, hand_full=False, shop_cards={})
    cfg = {"mode": "auto", "dry_run": False}

    # 非铃兰主动策略默认关闭 -> 不退回 OCR 复核
    assert pfc._can_review_command(fake_st, cfg, defaults) is False
    assert pfc._can_review_command(fake_st, cfg, dict(defaults, auto_commander_skill=True)) is True

    # 铃兰（band_gain）：默认关闭纯规则兜底时仍允许模型原生 kind="strategy_skill"，但拦截 kind="end" 纯规则兜底
    pfc.owner.match_strategy_id = "band_gain"
    st_pkt.strategy_id = "band_gain"
    st_pkt.strategy_command_id = "aceffect_band_97"
    st_pkt.strategy_command_strategy_id = "band_gain"
    st_pkt.strategy_skill_ready = True
    assert pfc._can_review_command(fake_st, cfg, defaults) is True
    assert pfc._needs_command_review(fake_st, "strategy_skill", control=defaults) is True
    assert pfc._needs_command_review(fake_st, "end", control=defaults) is False
