"""Task A（准备前展开商店复核）与 Task B（Idea #14 Blind Review #13 Step 1：AI 免费部署召唤物）TDD 回归测试。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from agent.alphaark_live import AlphaArkTurn
from agent.packet_capture import PacketEvent
from agent.packet_fast import PacketFastController, PacketIngestStatus, PacketMatchState
from agent.packet_receipts import PendingReceipt
from agent.summon_deploy import (
    _safe_inward_facing,
    build_summon_catalog,
    load_no_summon_cells,
    resolve_packet_summon_meta,
    select_summon_candidates,
)
from agent.vision import LiveScreenState


def _real_data_dir() -> Path:
    """定位包含 `models/uabq_gf_split/data/tokens.json` 的有效 data_dir。"""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[1] / "data",
        here.parents[2] / "stronghold_maa" / "data",
    ]
    for p in candidates:
        if (p.parent / "models" / "uabq_gf_split" / "data" / "tokens.json").is_file():
            return p
    pytest.skip("未找到本地 tokens.json 单源真值文件")


@dataclass
class _FakeTile:
    deployable: bool = True
    is_high: bool = False
    on_route: bool = False
    route_hits: int = 0
    dist_to_blue: float = 3.0


@dataclass
class _FakeMap:
    map_id: str
    tiles: dict[tuple[int, int], _FakeTile]
    route_cell_set: frozenset[tuple[int, int]] = frozenset()
    fly_cell_set: frozenset[tuple[int, int]] = frozenset()


def _make_standard_map(
    map_id: str = "m01",
    *,
    high_cells: set[tuple[int, int]] | None = None,
    blocked_cells: set[tuple[int, int]] | None = None,
    enemy_paths: list[list[tuple[int, int]]] | None = None,
) -> _FakeMap:
    high_cells = high_cells or set()
    blocked_cells = blocked_cells or set()
    route_hits_map: dict[tuple[int, int], int] = {}
    for path in enemy_paths or ():
        for cell in path:
            route_hits_map[cell] = route_hits_map.get(cell, 0) + 1
    tiles: dict[tuple[int, int], _FakeTile] = {}
    for col in range(7):
        for row in range(4):
            hits = route_hits_map.get((col, row), 0)
            tiles[(col, row)] = _FakeTile(
                deployable=(col, row) not in blocked_cells,
                is_high=(col, row) in high_cells,
                on_route=hits > 0,
                route_hits=hits,
            )
    return _FakeMap(
        map_id=map_id,
        tiles=tiles,
        route_cell_set=frozenset(route_hits_map.keys()),
        fly_cell_set=frozenset(),
    )


def _make_fake_brain(map_data: _FakeMap, operators: dict | None = None):
    catalog = NS(operators=operators or {})
    env = NS(map_data=map_data, catalog=catalog)
    return NS(env=env, is_alphaark=False)


# ---------------------------------------------------------------------------
# 1. 单源真值目录（tokens.json + chess.json）与职能/限制校验
# ---------------------------------------------------------------------------


def test_build_summon_catalog_matches_tokens_json_single_source_of_truth():
    data_dir = _real_data_dir()
    by_name = build_summon_catalog(data_dir)

    # 18 条 placeable=true（白铁多功能平台 2 个 tokenId 合并去重后为 17 个唯一中文名）
    assert len(by_name) == 17
    assert "风雪之眼" not in by_name

    # 旧版漏掉的 4 个召唤物必须全部补齐
    for added in ("狼群", "樱桃三号", "本能的召唤", "结构性原理"):
        assert added in by_name, f"缺少召唤物: {added}"

    # 重构体修复 ownerRangeOnly=True
    assert by_name["重构体"]["ownerRangeOnly"] is True
    # 机动盾牌硬规则 adjacentToOwnerOnly=True 且 MELEE
    assert by_name["机动盾牌"]["adjacentToOwnerOnly"] is True
    assert by_name["机动盾牌"]["position"] == "MELEE"
    assert by_name["机动盾牌"]["owners"] == ["涤火杰西卡"]

    # 3 类物理职能精确分类
    support_names = {
        "幻影",
        "夜灯",
        "斯卡蒂的海嗣",
        "全自动造型仪",
        "爬行号·防护单元",
        "重构体",
        "白铁™多功能平台",
    }
    blocker_names = {"机动盾牌", "指挥中心", "结构性原理"}
    attacker_names = {
        "“打字机”",
        "工程蓄水炮",
        "铁钳号·原型机",
        "狼群",
        "流形",
        "樱桃三号",
        "本能的召唤",
    }
    assert {n for n, v in by_name.items() if v["role"] == "support"} == support_names
    assert {n for n, v in by_name.items() if v["role"] == "blocker"} == blocker_names
    assert {n for n, v in by_name.items() if v["role"] == "attacker"} == attacker_names


def test_load_no_summon_cells_m03_and_candidate_exclusion():
    data_dir = _real_data_dir()
    no_sum = load_no_summon_cells("m03", data_dir)
    assert no_sum == {(0, 2), (1, 2), (4, 1), (5, 1)}

    # 即便是 RANGED 高台召唤物（“打字机”）或 ALL（夜灯），也绝不能落到这 4 个激活射击台
    high_cells = {(0, 2), (1, 2), (4, 1), (5, 1), (2, 1)}
    fake_map = _make_standard_map("m03", high_cells=high_cells, enemy_paths=[[(6, 1), (5, 1), (4, 1), (3, 1), (2, 1)]])
    brain = _make_fake_brain(fake_map)
    catalog = build_summon_catalog(data_dir)

    cands = select_summon_candidates(
        brain=brain,
        summon_meta=catalog["“打字机”"],
        board_unit_records={(2, 2): "鸿雪"},
        board_unit_meta={(2, 2): {"name": "鸿雪", "facing": "right", "elite": False}},
        summon_board_cells={},
        used_cells=set(),
        map_id="m03",
        data_dir=data_dir,
    )
    coords = {(c, r) for c, r, _ in cands}
    assert coords.isdisjoint(no_sum)
    assert (2, 1) in coords


# ---------------------------------------------------------------------------
# 2. adj_token（机动盾牌）与 ownerRangeOnly 硬规则
# ---------------------------------------------------------------------------


def test_mobile_shield_strictly_adjacent_to_jessica_only():
    data_dir = _real_data_dir()
    catalog = build_summon_catalog(data_dir)
    shield = catalog["机动盾牌"]
    fake_map = _make_standard_map("m01", high_cells={(3, 0)}, enemy_paths=[[(6, 1), (5, 1), (4, 1), (3, 1), (2, 1)]])
    brain = _make_fake_brain(fake_map)

    # 涤火杰西卡不在场 -> 必须返回空
    assert select_summon_candidates(
        brain=brain,
        summon_meta=shield,
        board_unit_records={(2, 2): "能天使"},
        board_unit_meta={(2, 2): {"name": "能天使", "facing": "right"}},
        summon_board_cells={},
        used_cells=set(),
        map_id="m01",
        data_dir=data_dir,
    ) == []

    # 涤火杰西卡在 (3, 1)：(3, 0) 是高台，(4, 1) 被真干员占据 -> 仅剩 (2, 1) 和 (3, 2)
    cands = select_summon_candidates(
        brain=brain,
        summon_meta=shield,
        board_unit_records={(3, 1): "涤火杰西卡", (4, 1): "银灰"},
        board_unit_meta={(3, 1): {"name": "涤火杰西卡", "facing": "right"}, (4, 1): {"name": "银灰", "facing": "right"}},
        summon_board_cells={},
        used_cells=set(),
        map_id="m01",
        data_dir=data_dir,
    )
    assert {(c, r) for c, r, _ in cands} == {(2, 1), (3, 2)}

    # 剩余两个邻格也全满 -> 返回空，绝不溢出到其他格
    assert select_summon_candidates(
        brain=brain,
        summon_meta=shield,
        board_unit_records={(3, 1): "涤火杰西卡", (4, 1): "银灰", (2, 1): "山"},
        board_unit_meta={},
        summon_board_cells={(3, 2): "幻影"},
        used_cells=set(),
        map_id="m01",
        data_dir=data_dir,
    ) == []


def test_owner_range_only_respects_owner_rotated_attack_cells():
    data_dir = _real_data_dir()
    catalog = build_summon_catalog(data_dir)
    reconstruct = catalog["重构体"]
    assert reconstruct["ownerRangeOnly"] is True

    # 构造一个最小 Mon3tr 攻击范围：仅覆盖朝向正前方 1 格与 2 格
    fake_map = _make_standard_map("m01", enemy_paths=[[(6, 2), (5, 2), (4, 2), (3, 2), (2, 2)]])
    from env import GameCatalog

    real_catalog = GameCatalog.load(data_dir)
    if "Mon3tr" not in real_catalog.operators:
        pytest.skip("当前 data_dir 不含 Mon3tr")
    brain = NS(env=NS(map_data=fake_map, catalog=real_catalog), is_alphaark=False)

    # (1) Mon3tr 在 (4, 2) 朝左（含自身左右与背后 1 格 col=2..5），绝不会落到范围外的 col=0/1/6
    from combat_sim import compute_attack_cells
    from env import UnitInst

    mon_range = compute_attack_cells(
        4, 2, UnitInst(spec=real_catalog.operators["Mon3tr"], elite=False).to_combat_spec().range_offsets, "left"
    )
    cands = select_summon_candidates(
        brain=brain,
        summon_meta=reconstruct,
        board_unit_records={(4, 2): "Mon3tr"},
        board_unit_meta={(4, 2): {"name": "Mon3tr", "facing": "left", "elite": False}},
        summon_board_cells={},
        used_cells=set(),
        map_id="m01",
        data_dir=data_dir,
    )
    assert cands, "Mon3tr 朝左前方应有合法重构体候选格"
    assert {(c, r) for c, r, _ in cands} <= set(mon_range)
    assert all(c != 6 and c != 0 for c, _, _ in cands)

    # (2) 伺夜（狼群）无背后格，朝左在 (4, 2) 时严格只允许 col <= 4，绝不选到背后 col=5/6
    if "伺夜" in real_catalog.operators:
        wolf = catalog["狼群"]
        assert wolf["ownerRangeOnly"] is True
        wolf_cands = select_summon_candidates(
            brain=brain,
            summon_meta=wolf,
            board_unit_records={(4, 2): "伺夜"},
            board_unit_meta={(4, 2): {"name": "伺夜", "facing": "left", "elite": False}},
            summon_board_cells={},
            used_cells=set(),
            map_id="m01",
            data_dir=data_dir,
        )
        assert wolf_cands
        assert all(c <= 4 for c, _, _ in wolf_cands)


# ---------------------------------------------------------------------------
# 3. 纯物理 3 职能选格与 4 朝向算法（不写死 right）
# ---------------------------------------------------------------------------


def test_support_faces_allies_and_attacker_faces_enemy_route_not_hardcoded_right():
    data_dir = _real_data_dir()
    catalog = build_summon_catalog(data_dir)

    # (a) 攻击型：工程蓄水炮（直线 3 格），敌方路径在左上方 col=0..3, row=1，把其余格占满仅留 (4, 1)
    blocked = {(c, r) for c in range(7) for r in range(4) if (c, r) != (4, 1)}
    fake_map_atk = _make_standard_map(
        "m01",
        blocked_cells=blocked,
        enemy_paths=[[(0, 1), (1, 1), (2, 1), (3, 1)]],
    )
    brain_atk = _make_fake_brain(fake_map_atk)
    cands_atk = select_summon_candidates(
        brain=brain_atk,
        summon_meta=catalog["工程蓄水炮"],
        board_unit_records={},
        board_unit_meta={},
        summon_board_cells={},
        used_cells=set(),
        map_id="m01",
        data_dir=data_dir,
    )
    assert len(cands_atk) == 1
    assert cands_atk[0] == (4, 1, "left")

    # (b) 辅助型：单向射程辅助召唤物（模拟仅覆盖前方 2 格），友军全部在下方 (3, 2) 和 (3, 3)，
    # 唯一空位在 (3, 1) -> 必须选择 "down" 朝向友军，而非写死 "right"
    support_dir_meta = {
        "name": "定向辅助装置",
        "owners": ["罗比菈塔"],
        "position": "ALL",
        "baseBlock": 0,
        "role": "support",
        "ownerRangeOnly": False,
        "adjacentToOwnerOnly": False,
        "rangeOffsets": [(0, 0), (1, 0), (2, 0)],
        "symmetricRange": False,
    }
    blocked_sup = {(c, r) for c in range(7) for r in range(4) if (c, r) not in {(3, 1), (3, 2), (3, 3)}}
    fake_map_sup = _make_standard_map("m01", blocked_cells=blocked_sup, enemy_paths=[[(6, 1), (5, 1)]])
    brain_sup = _make_fake_brain(fake_map_sup)
    cands_sup = select_summon_candidates(
        brain=brain_sup,
        summon_meta=support_dir_meta,
        board_unit_records={(3, 2): "银灰", (3, 3): "能天使"},
        board_unit_meta={},
        summon_board_cells={},
        used_cells=set(),
        map_id="m01",
        data_dir=data_dir,
    )
    assert len(cands_sup) == 1
    assert cands_sup[0] == (3, 1, "down")


def test_symmetric_token_uses_safe_inward_facing():
    assert _safe_inward_facing(0, 1) == "right"
    assert _safe_inward_facing(6, 1) == "left"
    assert _safe_inward_facing(3, 0) == "down"
    assert _safe_inward_facing(3, 3) == "up"


# ---------------------------------------------------------------------------
# 4. 抓包名称反查（resolve_packet_summon_meta）
# ---------------------------------------------------------------------------


def test_resolve_packet_summon_meta_exact_and_stainless_conservative():
    data_dir = _real_data_dir()

    typer = resolve_packet_summon_meta("鸿雪·召唤物", data_dir=data_dir)
    assert typer["resolvedName"] == "“打字机”"
    assert typer["position"] == "RANGED"
    assert typer["role"] == "attacker"
    assert typer["conservativeDegraded"] is False

    shield = resolve_packet_summon_meta("涤火杰西卡·召唤物", data_dir=data_dir)
    assert shield["resolvedName"] == "机动盾牌"
    assert shield["adjacentToOwnerOnly"] is True
    assert shield["position"] == "MELEE"

    stainless = resolve_packet_summon_meta("白铁·召唤物", data_dir=data_dir)
    assert stainless["position"] == "MELEE"
    assert stainless["conservativeDegraded"] is True

    # 通过 owner_hint 反查通用占位名（夜莺单次给 count=2 个，场上上限 deployLimit=3）
    by_hint = resolve_packet_summon_meta("召唤物", data_dir=data_dir, owner_hint="夜莺")
    assert by_hint["resolvedName"] == "幻影"
    assert by_hint["count"] == 2
    assert by_hint["deployLimit"] == 3


# ---------------------------------------------------------------------------
# 5. deploy_summon 专用回执校验（含多副本堆叠保留原槽）
# ---------------------------------------------------------------------------


def _pkt_event(seq: int, kind: str, source_msg: int, **payload) -> PacketEvent:
    return PacketEvent(
        seq=seq,
        ts=float(seq),
        kind=kind,
        payload={
            "my_seat": 1,
            "seat": 1,
            "round_num": 6,
            "is_rest_phase": True,
            "mode_id": "mode_multi_abyss",
            "roster_known": True,
            "layout_observed": True,
            "incremental": False,
            "money": 4,
            "level": 3,
            "source_msg": source_msg,
            **payload,
        },
    )


@pytest.mark.parametrize("stacked_remaining", [False, True])
def test_deploy_summon_receipt_single_and_stacked_copies(stacked_remaining: bool):
    state = PacketMatchState()
    owner_row = dict(
        name="夜莺",
        col=2,
        row=1,
        facing="right",
        elite=False,
        entity_id=501,
        equip_items=[],
        is_summon=False,
    )
    bench_token = dict(
        name="夜莺·召唤物",
        slot=9,
        occupied=True,
        entity_id=501,
        owner_entity_id=501,
        elite=False,
        equip_items=[],
        is_summon=True,
    )
    state.apply_event(_pkt_event(10, "round_sync", 306, units=[owner_row], bench=[bench_token], equip_bag=[]))
    receipt = PendingReceipt(state, "deploy_summon", slot=9, target=(4, 1), facing="right", name="夜莺·召唤物")

    # 327 预览不能提前确认
    ev327 = _pkt_event(11, "board_sync", 327, units=[owner_row], bench=[bench_token])
    assert receipt.matches(ev327, state) is False
    assert receipt.client_layout_seen is True

    # 328 落盘：单副本槽位清空，多副本堆叠（夜莺 2 / 罗比菈塔 3 / 凯瑟琳 3 / 白铁 3）保留原槽
    landed_token = dict(
        name="夜莺·召唤物",
        col=4,
        row=1,
        facing="right",
        entity_id=501,
        owner_entity_id=501,
        is_summon=True,
    )
    after_bench = [bench_token] if stacked_remaining else []
    ack = _pkt_event(
        12,
        "action_ack",
        328,
        action="layout",
        units=[owner_row, landed_token],
        bench=after_bench,
        equip_bag=[],
    )
    state.apply_event(ack)
    assert receipt.matches(ack, state) is True
    assert state.summon_board_cells == {(4, 1): "夜莺·召唤物"}
    assert (9 in state.bench_units) is stacked_remaining


def test_deploy_summon_receipt_rejects_wrong_facing_or_missing_token():
    state = PacketMatchState()
    owner_row = dict(name="鸿雪", col=1, row=1, facing="right", elite=False, entity_id=601, equip_items=[], is_summon=False)
    bench_token = dict(name="鸿雪·召唤物", slot=8, occupied=True, entity_id=601, owner_entity_id=601, elite=False, equip_items=[], is_summon=True)
    state.apply_event(_pkt_event(20, "round_sync", 306, units=[owner_row], bench=[bench_token], equip_bag=[]))
    receipt = PendingReceipt(state, "deploy_summon", slot=8, target=(2, 1), facing="right", name="鸿雪·召唤物")

    # 朝向不对（left != right）必须拒绝
    bad_token = dict(name="鸿雪·召唤物", col=2, row=1, facing="left", entity_id=601, owner_entity_id=601, is_summon=True)
    ack = _pkt_event(21, "action_ack", 328, action="layout", units=[owner_row, bad_token], bench=[], equip_bag=[])
    state.apply_event(ack)
    assert receipt.matches(ack, state) is False


# ---------------------------------------------------------------------------
# 6. 抓包 _deploy_bench_summons_packet_fast 安全护栏
# ---------------------------------------------------------------------------


def _make_packet_fast_harness(
    *,
    data_dir: Path,
    map_id: str = "m01",
    coop_remaining_sec: float | None = None,
    shop_expanded: bool = True,
):
    src = Mock()
    src.status.return_value = PacketIngestStatus("active_plaintext", "passive_sniffer")
    src.poll_events.return_value = []
    src.is_eof.return_value = False

    actor = Mock(k=1.0, w=1280, h=720, dry_run=False)
    actor.ctrl = None
    fake_map = _make_standard_map(
        map_id=map_id,
        high_cells={(0, 1), (1, 1), (2, 1), (3, 1)},
        enemy_paths=[[(6, 2), (5, 2), (4, 2), (3, 2), (2, 2)]],
    )
    brain = _make_fake_brain(fake_map)
    owner = NS(
        data_dir=data_dir,
        match_map_id=map_id,
        vision=NS(matcher=NS(summon_meta={})),
    )
    pf = PacketFastController(src, owner=owner, brain=brain, actor=actor)
    pf._read_manual_control_safe = Mock(
        return_value={"paused": False, "pending_commands": [], "auto_equip": True, "pause_before_ready": False}
    )
    pf._prepare_live_action_view = Mock(return_value=True)
    pf._requires_live_camera = Mock(return_value=False)

    st = pf.state
    st.my_seat = 1
    st.round_num = 7
    st.level = 4
    st.money = 2
    st.map_id = map_id
    st.mode_id = "mode_multi_abyss" if coop_remaining_sec is not None else "mode_single_20"
    st.is_rest_phase = True
    st.roster_known = True
    st.shop_expanded = shop_expanded
    st.last_seq = 100
    if coop_remaining_sec is not None:
        prep = Mock()
        prep.known_start = True
        prep.epoch = st.match_epoch
        prep.round_num = st.round_num
        prep.seat = st.my_seat
        prep.status.return_value = {"remaining_sec": coop_remaining_sec}
        st.prep_budget = prep

    live_st = LiveScreenState(
        width=1280,
        height=720,
        is_rest_phase=True,
        round_num=7,
        level=4,
        money=2,
        shop_expanded=shop_expanded,
    )
    pf.project_to_controller = Mock(return_value=live_st)
    return pf, live_st, actor, src


def test_packet_fast_summon_deploy_respects_coop_8s_cap3_bounce2_and_no_board_pollution():
    data_dir = _real_data_dir()

    # (a) 联机余时 < 8.0s 必须直接跳过
    pf_low, live_low, actor_low, _ = _make_packet_fast_harness(data_dir=data_dir, coop_remaining_sec=7.5)
    pf_low.state.board_units = {(1, 1): {"name": "夜莺", "facing": "right", "elite": False}}
    pf_low.state.board_entity_ids = {(1, 1): 10}
    pf_low.state.bench_units = {9: {"name": "夜莺·召唤物", "is_summon": True}}
    pf_low.state.bench_entity_ids = {9: 10}
    _, cnt_low = pf_low._deploy_bench_summons_packet_fast(live_low, [], dry_run=False, stop_event=None, on_status=None)
    assert cnt_low == 0
    actor_low.deploy_from_bench.assert_not_called()

    # (b) 4 个召唤物受限于单回合上限 3，且绝不污染 board_units
    pf, live_st, actor, _ = _make_packet_fast_harness(data_dir=data_dir, coop_remaining_sec=20.0)
    pf.state.board_units = {
        (0, 1): {"name": "夜莺", "facing": "right", "elite": False},
        (1, 1): {"name": "罗比菈塔", "facing": "right", "elite": False},
    }
    pf.state.board_entity_ids = {(0, 1): 11, (1, 1): 12}
    pf.state.bench_units = {
        9: {"name": "夜莺·召唤物", "is_summon": True},
        8: {"name": "罗比菈塔·召唤物", "is_summon": True},
    }
    pf.state.bench_entity_ids = {9: 11, 8: 12}

    def _fake_wait(prev_seq, receipt, **kwargs):
        # 模拟成功落盘且支持夜莺/罗比菈塔多副本堆叠（前两次保留原槽）
        pf.state.summon_board_cells[receipt.target] = receipt.name
        return True

    pf._wait_for_ack_or_delta = Mock(side_effect=_fake_wait)
    logs: list[str] = []
    _, cnt = pf._deploy_bench_summons_packet_fast(live_st, logs, dry_run=False, stop_event=None, on_status=None)
    assert cnt == 3
    assert len(pf.state.summon_board_cells) == 3
    # 真干员表 board_units 绝不能被召唤物写入
    assert set(pf.state.board_units.keys()) == {(0, 1), (1, 1)}
    assert not pf.trace.degraded_reason

    # (c) 弹回失败最多试 2 格后静默跳过，绝不降级回合
    pf_b, live_b, actor_b, _ = _make_packet_fast_harness(data_dir=data_dir, coop_remaining_sec=20.0)
    pf_b.state.board_units = {(0, 1): {"name": "鸿雪", "facing": "right", "elite": False}}
    pf_b.state.board_entity_ids = {(0, 1): 21}
    pf_b.state.bench_units = {9: {"name": "鸿雪·召唤物", "is_summon": True}}
    pf_b.state.bench_entity_ids = {9: 21}
    pf_b._wait_for_ack_or_delta = Mock(return_value=False)
    _, cnt_b = pf_b._deploy_bench_summons_packet_fast(live_b, [], dry_run=False, stop_event=None, on_status=None)
    assert cnt_b == 0
    assert actor_b.deploy_from_bench.call_count == 2
    assert 9 in pf_b._summon_failed_slots
    assert not pf_b.trace.degraded_reason


# ---------------------------------------------------------------------------
# 7. Task A：准备就绪前强制展开商店并做一次识别
# ---------------------------------------------------------------------------


def test_pre_ready_expanded_shop_check_expands_and_cancels_ready_when_action_needed():
    data_dir = _real_data_dir()
    pf, live_st, actor, _ = _make_packet_fast_harness(data_dir=data_dir, shop_expanded=False)
    # 模型在展开商店后决定继续买卡（action=0 != ACT_END_TURN）
    pf.brain.decide = Mock(return_value=(0, {"action": 0}))

    _, verdict = pf._pre_ready_expanded_shop_check(
        live_st,
        {},
        [],
        board_changed_after_end=False,
        stop_event=None,
        on_status=None,
    )
    assert verdict == "recheck"
    actor.ensure_shop_open.assert_called_once_with(False)
    assert pf.state.shop_expanded is True
    assert pf._pre_ready_shop_checks == 1


def test_pre_ready_expanded_shop_check_ocr_detects_promo_or_unbought_card_and_caps_at_2():
    data_dir = _real_data_dir()
    pf, live_st, actor, _ = _make_packet_fast_harness(data_dir=data_dir, shop_expanded=True)
    pf._receipt_context = object()
    img = np.ones((720, 1280, 3), dtype=np.uint8)
    job = Mock(succeeded=True)
    job.get.return_value = img
    actor.ctrl = Mock()
    actor.ctrl.post_screencap.return_value.wait.return_value = job

    # 抓包以为 0 号位已经买光，但展开商店 OCR 看到 0 号位实际仍是未买卡 -> 取消就绪回流
    pf.state.shop_cards = {0: {"name": "银灰", "bought": True}}
    ocr_screen = LiveScreenState(
        width=1280,
        height=720,
        is_rest_phase=True,
        shop_expanded=True,
        round_num=7,
        money=2,
        free_refreshes=0,
        shop_cards={0: NS(slot=0, name="银灰", kind="operator", bought=False, uncertain=False)},
    )
    pf.owner.vision.read_state = Mock(return_value=ocr_screen)
    pf._actor_scale = Mock(return_value=1.0)

    _, v1 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
    )
    assert v1 == "recheck"
    assert pf.trace.ocr_calls == 1
    assert pf._pre_ready_shop_checks == 1

    # 再触发一次到达上限 2，第 3 次必须放行 "ready" 防死循环
    _, v2 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
    )
    assert v2 == "recheck"
    assert pf._pre_ready_shop_checks == 2

    _, v3 = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=False, stop_event=None, on_status=None,
    )
    assert v3 == "ready"


def test_pre_ready_expanded_shop_check_bypasses_when_coop_under_3_5s():
    data_dir = _real_data_dir()
    pf, live_st, actor, _ = _make_packet_fast_harness(
        data_dir=data_dir, coop_remaining_sec=3.0, shop_expanded=False,
    )
    _, verdict = pf._pre_ready_expanded_shop_check(
        live_st, {}, [], board_changed_after_end=True, stop_event=None, on_status=None,
    )
    assert verdict == "ready"
    actor.ensure_shop_open.assert_not_called()


def test_alphaark_finish_purchase_expands_shop_and_rescans_before_ready():
    owner = NS(
        live_bench_summon_slots={},
        summon_board_cells={},
        _last_detected_bench_occ=[],
    )
    brain = NS(active_engine_name="alphaark_test", is_alphaark=True)
    turn = AlphaArkTurn(owner, brain, context=object(), controller=Mock(), scale=1.0, actions=[])
    turn.actor = Mock(dry_run=False)
    turn.st = NS(shop_expanded=False)
    turn._try_reposition = Mock()
    turn._snapshot = Mock()
    turn.current = Mock(return_value=None)  # 模拟商店未展开

    seat = NS(unknown_board=[], state={"round": 8, "board": [{"uid": 1, "name": "银灰"}]})

    # 第一次到 end：商店收起 -> 强制展开商店并返回重扫，绝不能直接 ended=True
    turn._finish_purchase(seat, "结束回合")
    assert turn.ended is False
    assert turn._pre_ready_shop_rechecks == 1
    assert turn._pre_ready_shop_verified is True
    turn.actor.ensure_shop_open.assert_called_once_with(False)

    # 重扫后再次到 end（且期间无新动作复位 _pre_ready_shop_verified）：放行就绪
    turn._finish_purchase(seat, "结束回合")
    assert turn.ended is True
    assert "结束回合" in turn.actions


def test_alphaark_finish_purchase_bypasses_recheck_when_coop_under_3_5s():
    owner = NS(live_bench_summon_slots={}, summon_board_cells={}, _last_detected_bench_occ=[])
    brain = NS(active_engine_name="alphaark_test", is_alphaark=True)
    turn = AlphaArkTurn(owner, brain, context=object(), controller=Mock(), scale=1.0, actions=[])
    turn.actor = Mock(dry_run=False)
    turn.st = NS(shop_expanded=False)
    turn._try_reposition = Mock()
    turn._snapshot = Mock()
    turn.current = Mock(return_value=None)
    prep = Mock()
    prep.known_start = True
    prep.status.return_value = {"remaining_sec": 2.8}
    turn.coop_prep = prep

    seat = NS(unknown_board=[], state={"round": 14, "board": [{"uid": 1, "name": "银灰"}]})
    turn._finish_purchase(seat, "结束回合")
    assert turn.ended is True
    turn.actor.ensure_shop_open.assert_not_called()


def test_vision_matcher_summon_catalog_excludes_snow_eye_and_includes_new_tokens():
    from agent.vision import CardNameMatcher

    here = Path(__file__).resolve()
    data_dir = next(
        (
            p
            for p in (
                here.parents[2] / "stronghold_rl_ai" / "data",
                here.parents[1] / "data",
            )
            if (p / "operators.json").is_file()
        ),
        None,
    )
    if data_dir is None:
        pytest.skip("未找到 operators.json")
    matcher = CardNameMatcher(data_dir)
    assert len(matcher.summon_meta) == 17
    assert "风雪之眼" not in matcher.summon_meta
    for added in ("狼群", "樱桃三号", "本能的召唤", "结构性原理"):
        assert added in matcher.summon_meta
    assert matcher.summon_meta["重构体"]["ownerRangeOnly"] is True
    assert matcher.summon_meta["机动盾牌"]["adjacentToOwnerOnly"] is True

