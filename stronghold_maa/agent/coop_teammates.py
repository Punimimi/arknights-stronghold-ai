# -*- coding: utf-8 -*-
"""联机队友阵营透视与主动买信标送队友主盟约高本卡策略引擎。

核心机制严格对齐游戏官方「信标」（5 阶装备，3 金）说明：
- 「装备时目标干员和本装备销毁，在调度中心出现 2 名与目标干员同等阶的干员，免费获取其中 1 名；
   若在同盟模拟中且存在其他队友，下个休整期向相应盟约人数最多的队友发送 1 个原干员
   （相应盟约人数相同则随机发送）。无法装备给自编干员。」

安全与风控护栏：
1. 仅在联机同盟模式（`is_coop_mode`）生效，单人模式零触发；
2. 严守官方限制：彻底过滤所有自编干员（`isDiy` / `LocalDiySlots`）、召唤物、精锐干员、穿装干员与场上干员，
   仅操作整备区未精锐无装备非自编干员；
3. 严守保己优先：绝不将命中己方主盟约（场上 >= 3 人）的核心干员拿去当信标祭品，也不买会触发三连的卡；
4. 经济与时间护栏：己方血量 `hp <= 10` 或联机残局倒计时 `< 12.0s` 或处于影子降级/待确认回执时暂停；
   每回合最多执行 1 次主动信标送卡，避免耗空经济。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

# 10 个官方核心盟约兜底映射（isCore=True）
CORE_BOND_NAMES: dict[str, str] = {
    "yanShip": "炎",
    "sargonShip": "萨尔贡",
    "victoriaShip": "维多利亚",
    "kjeragShip": "谢拉格",
    "egirShip": "阿戈尔",
    "siracusaShip": "叙拉古",
    "kazimierzShip": "卡西米尔",
    "ursusShip": "乌萨斯",
    "iberiaShip": "伊比利亚",
    "lethaniaShip": "莱塔尼亚",
}

DEFAULT_COOP_BEACON_MIN_TIER = 5
VALID_BEACON_TIERS: frozenset[int] = frozenset({4, 5, 6})


def normalize_beacon_min_tier(value: Any) -> int:
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return DEFAULT_COOP_BEACON_MIN_TIER
    return iv if iv in VALID_BEACON_TIERS else DEFAULT_COOP_BEACON_MIN_TIER


def _find_data_json(filename: str, data_dir: Path | str | None = None) -> Path | None:
    cands: list[Path] = []
    if data_dir is not None:
        dd = Path(data_dir)
        cands.extend([
            dd.parent / "models" / "uabq_gf_split" / "data" / filename,
            dd / filename,
            dd / "stronghold_proto" / filename,
        ])
    here = Path(__file__).resolve()
    maa_root = here.parents[1]
    cands.extend([
        maa_root / "models" / "uabq_gf_split" / "data" / filename,
        maa_root / "data" / filename,
        maa_root / "data" / "stronghold_proto" / filename,
        maa_root.parent / "stronghold_rl_ai" / "data" / filename,
    ])
    for p in cands:
        if p.is_file():
            return p
    return None


@lru_cache(maxsize=8)
def _load_catalog_cached(
    bonds_path: str,
    chess_path: str,
    ops_path: str,
    diy_path: str,
) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, Any]], dict[str, str]]:
    core_bonds: dict[str, str] = dict(CORE_BOND_NAMES)
    all_bonds: dict[str, str] = dict(CORE_BOND_NAMES)

    if bonds_path and Path(bonds_path).is_file():
        try:
            raw_b = json.loads(Path(bonds_path).read_text(encoding="utf-8"))
            if isinstance(raw_b, dict):
                loaded_core: dict[str, str] = {}
                for bid, bdef in raw_b.items():
                    if not isinstance(bdef, dict):
                        continue
                    bname = str(bdef.get("name") or bid).strip()
                    all_bonds[str(bid)] = bname
                    if bdef.get("isCore") is True:
                        loaded_core[str(bid)] = bname
                if loaded_core:
                    core_bonds = loaded_core
        except Exception:
            pass

    op_info: dict[str, dict[str, Any]] = {}
    if chess_path and Path(chess_path).is_file():
        try:
            raw_c = json.loads(Path(chess_path).read_text(encoding="utf-8"))
            rows = raw_c.values() if isinstance(raw_c, dict) else (raw_c if isinstance(raw_c, list) else ())
            for rec in rows:
                if not isinstance(rec, dict) or rec.get("isGolden") is True:
                    continue
                nm = str(rec.get("name") or "").strip()
                if not nm:
                    continue
                tier = int(rec.get("tier") or 0)
                bids = [str(b).strip() for b in (rec.get("bonds") or rec.get("bondIds") or ()) if str(b).strip()]
                cbids = tuple(b for b in bids if b in core_bonds)
                is_diy = bool(rec.get("isDiy")) or str(rec.get("chessType") or "").upper() == "DIY"
                prev = op_info.get(nm)
                if prev is None or (prev.get("is_diy") and not is_diy):
                    op_info[nm] = {
                        "tier": tier,
                        "core_bonds": cbids,
                        "all_bonds": tuple(bids),
                        "is_diy": is_diy,
                    }
        except Exception:
            pass

    if ops_path and Path(ops_path).is_file():
        try:
            raw_o = json.loads(Path(ops_path).read_text(encoding="utf-8"))
            rows_o = raw_o.get("operators") if isinstance(raw_o, dict) else raw_o
            cn_to_id = {v: k for k, v in core_bonds.items()}
            for rec in (rows_o or ()):
                if not isinstance(rec, dict):
                    continue
                nm = str(rec.get("name") or "").strip()
                if not nm or nm in op_info:
                    continue
                tier = int(rec.get("tier") or 0)
                cov_raw = rec.get("coreCovenants") or rec.get("covenants") or rec.get("bonds") or ()
                cbids = tuple(
                    c if c in core_bonds else cn_to_id[c]
                    for c in cov_raw
                    if c in core_bonds or c in cn_to_id
                )
                op_info[nm] = {
                    "tier": tier,
                    "core_bonds": cbids,
                    "all_bonds": cbids,
                    "is_diy": bool(rec.get("isDiy")),
                }
        except Exception:
            pass

    char_id_to_name: dict[str, str] = {}
    if diy_path and Path(diy_path).is_file():
        try:
            raw_d = json.loads(Path(diy_path).read_text(encoding="utf-8"))
            tiers = raw_d.get("tiers") or {}
            for spec in tiers.values():
                if not isinstance(spec, dict):
                    continue
                for cand in (spec.get("cands") or ()):
                    if isinstance(cand, dict) and cand.get("charId") and cand.get("name"):
                        char_id_to_name[str(cand["charId"])] = str(cand["name"])
        except Exception:
            pass

    return core_bonds, all_bonds, op_info, char_id_to_name


def load_coop_bond_catalog(
    data_dir: Path | str | None = None,
) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, Any]], dict[str, str]]:
    bp = _find_data_json("bonds.json", data_dir)
    cp = _find_data_json("chess.json", data_dir)
    op = _find_data_json("operators.json", data_dir)
    dp = _find_data_json("diy_v3_1_1.json", data_dir)
    if dp is None and cp is not None:
        cand_dp = cp.parent.parent / "diy_v3_1_1.json"
        if cand_dp.is_file():
            dp = cand_dp
    return _load_catalog_cached(
        str(bp) if bp else "",
        str(cp) if cp else "",
        str(op) if op else "",
        str(dp) if dp else "",
    )


def local_diy_operator_names(local_diy_slots: Any, data_dir: Path | str | None = None) -> set[str]:
    """将当前对局抓包确认的 `LocalDiySlots`（tier:slot -> char_id）解析为自编干员中文名集合。"""
    if local_diy_slots is None:
        return set()
    entries = getattr(local_diy_slots, "entries", None)
    if entries is None and isinstance(local_diy_slots, Mapping):
        entries = list(local_diy_slots.items())
    if not entries:
        return set()
    _, _, _, cid_map = load_coop_bond_catalog(data_dir)
    names: set[str] = set()
    for _, cid in entries:
        scid = str(cid or "").strip()
        if scid and scid in cid_map:
            names.add(cid_map[scid])
    return names


def is_diy_operator(
    name: str,
    *,
    op_info: Mapping[str, Mapping[str, Any]] | None = None,
    diy_names: set[str] | frozenset[str] = frozenset(),
    meta: Mapping[str, Any] | None = None,
) -> bool:
    """判定干员是否为自编干员（游戏硬规则：信标无法装备给自编干员）。"""
    nm = str(name or "").strip()
    if not nm:
        return True
    if nm in diy_names:
        return True
    if meta and (meta.get("is_diy") is True or meta.get("isDiy") is True or meta.get("is_stand_in") is True):
        return True
    if op_info and nm in op_info and bool(op_info[nm].get("is_diy")):
        return True
    low = nm.lower()
    return ("自编" in nm) or ("diy" in low)


def analyze_teammates(
    raw_mates: Sequence[Mapping[str, Any] | None],
    team_profiles: Mapping[int, Mapping[str, Any]] | None = None,
    *,
    my_seat: int | None = None,
    banned_core: Sequence[str] | set[str] = (),
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """根据抓包透传的队友棋盘与盟约表，解析每位队友的实时阵营主盟约与全队信标领跑表。"""
    core_bonds, all_bonds, op_info, _ = load_coop_bond_catalog(data_dir)
    banned_set = {str(x).strip() for x in (banned_core or ()) if str(x).strip()}
    # 允许用中文名或 bondId 匹配 banned_core
    banned_ids = {
        bid for bid, bname in core_bonds.items()
        if bid in banned_set or bname in banned_set
    }

    profiles = dict(team_profiles or {})
    teammates: list[dict[str, Any]] = []
    seen_seats: set[int] = set()

    for idx, raw in enumerate(raw_mates or ()):
        if raw is None or not isinstance(raw, Mapping):
            continue
        seat_val = raw.get("seat")
        try:
            seat = int(seat_val) if seat_val is not None else None
        except (TypeError, ValueError):
            seat = None
        if seat is not None and my_seat is not None and seat == int(my_seat):
            continue
        if seat is not None:
            seen_seats.add(seat)

        prof = profiles.get(seat, {}) if seat is not None else {}
        nick = str(raw.get("nick") or prof.get("nick") or (f"队友 #{seat}" if seat is not None else f"队友 {idx + 1}")).strip()
        init_band = str(raw.get("initial_band_id") or prof.get("initial_band_id") or "").strip()
        hp = int(raw.get("hp") or 0)
        level = int(raw.get("level") or 1)
        rnd = raw.get("round")
        alive = hp > 0

        raw_board = list(raw.get("board") or ())
        raw_layers = dict(raw.get("layers") or {})
        raw_counts = dict(raw.get("bond_counts") or {})
        raw_active = set(str(x) for x in (raw.get("active_bonds") or ()))

        # 用场上不重复干员核算每个核心盟约的人数与高阶总星级（当服务端未给 char_count 时作精确回退）
        board_out: list[dict[str, Any]] = []
        board_bond_names: dict[str, set[str]] = {}
        board_bond_tier_sum: dict[str, int] = {}
        for u in raw_board:
            if not isinstance(u, Mapping):
                continue
            unm = str(u.get("name") or "").strip()
            if not unm:
                continue
            uinfo = op_info.get(unm) or {}
            utier = int(u.get("tier") or uinfo.get("tier") or 0)
            uelite = bool(u.get("elite", False))
            board_out.append({"name": unm, "elite": uelite, "tier": utier})
            for bid in (uinfo.get("core_bonds") or ()):
                if bid in core_bonds:
                    board_bond_names.setdefault(bid, set()).add(unm)
                    board_bond_tier_sum[bid] = board_bond_tier_sum.get(bid, 0) + max(1, utier)

        core_list: list[dict[str, Any]] = []
        for bid, bname in core_bonds.items():
            if bid in banned_ids:
                continue
            srv_cnt = int(raw_counts.get(bid) or 0)
            brd_cnt = len(board_bond_names.get(bid) or ())
            cnt = max(srv_cnt, brd_cnt)
            lay = int(raw_layers.get(bid) or 0)
            act = (bid in raw_active) or (cnt >= 3)
            if cnt > 0 or lay > 0:
                core_list.append({
                    "id": bid,
                    "name": bname,
                    "count": cnt,
                    "layers": lay,
                    "active": act,
                    "tier_sum": board_bond_tier_sum.get(bid, 0),
                })

        core_list.sort(
            key=lambda x: (x["count"], 1 if x["active"] else 0, x["layers"], x["tier_sum"]),
            reverse=True,
        )
        primary = core_list[0] if core_list else None
        primary_id = primary["id"] if primary else ""
        primary_name = primary["name"] if primary else ""
        primary_count = int(primary["count"]) if primary else 0
        primary_layers = int(primary["layers"]) if primary else 0
        primary_confident = bool(alive and primary_id and primary_count >= 2)

        teammates.append({
            "seat": seat if seat is not None else (idx + 1),
            "nick": nick,
            "initial_band_id": init_band,
            "hp": hp,
            "level": level,
            "alive": alive,
            "round": int(rnd) if rnd is not None else None,
            "primary_bond_id": primary_id,
            "primary_bond_name": primary_name,
            "primary_bond_count": primary_count,
            "primary_bond_layers": primary_layers,
            "primary_confident": primary_confident,
            "core_bonds": [
                {"id": c["id"], "name": c["name"], "count": c["count"], "layers": c["layers"], "active": c["active"]}
                for c in core_list[:4]
            ],
            "board": board_out,
        })

    # 对开局已知但尚未收到首帧 302 棋盘的队友，保留只读档案以便前端展示席位与昵称
    for seat, prof in sorted(profiles.items()):
        if my_seat is not None and int(seat) == int(my_seat):
            continue
        if int(seat) in seen_seats:
            continue
        teammates.append({
            "seat": int(seat),
            "nick": str(prof.get("nick") or f"队友 #{seat}").strip(),
            "initial_band_id": str(prof.get("initial_band_id") or "").strip(),
            "hp": int(prof.get("hp") or 0),
            "level": int(prof.get("level") or 1),
            "alive": int(prof.get("hp") or 1) > 0,
            "round": None,
            "primary_bond_id": "",
            "primary_bond_name": "",
            "primary_bond_count": 0,
            "primary_bond_layers": 0,
            "primary_confident": False,
            "core_bonds": [],
            "board": [],
        })

    # 统计每个核心盟约在所有存活队友中的领跑者（严格对齐官方信标「发给该盟约人数最多的队友」规则）
    alive_mates = [m for m in teammates if m["alive"]]
    bond_leaders: dict[str, dict[str, Any]] = {}
    for bid, bname in core_bonds.items():
        if bid in banned_ids:
            continue
        scored_mates: list[tuple[int, dict[str, Any]]] = []
        for m in alive_mates:
            c_entry = next((c for c in m["core_bonds"] if c["id"] == bid), None)
            cnt = int(c_entry["count"]) if c_entry else 0
            if cnt > 0:
                scored_mates.append((cnt, m))
        if not scored_mates:
            continue
        max_cnt = max(cnt for cnt, _ in scored_mates)
        leaders = [m for cnt, m in scored_mates if cnt == max_cnt]
        # 仅当至少有 1 名领跑队友把该盟约当成主盟约且人数 >= 2 时，纳入主动信标目标
        primary_leaders = [m for m in leaders if m["primary_bond_id"] == bid and m["primary_confident"]]
        if not primary_leaders or max_cnt < 2:
            continue
        # 若领跑者全部都在主玩该盟约（或唯一领跑），发出去绝对不会歪给不玩该阵营的人
        if len(primary_leaders) == len(leaders):
            lead = primary_leaders[0]
            bond_leaders[bid] = {
                "bond_id": bid,
                "bond_name": bname,
                "seat": lead["seat"],
                "nick": lead["nick"],
                "count": max_cnt,
                "unique": len(leaders) == 1,
                "leader_seats": [m["seat"] for m in leaders],
            }

    return {
        "teammates": teammates,
        "bond_leaders": bond_leaders,
        "target_bonds": sorted(bond_leaders.keys()),
    }


def compute_own_main_bonds(
    board_units: Mapping[Any, Mapping[str, Any]],
    *,
    data_dir: Path | str | None = None,
) -> set[str]:
    """统计己方当前场上人数 >= 3 的主盟约集合，避免误把己方核心阵营高本卡送走。"""
    core_bonds, _, op_info, _ = load_coop_bond_catalog(data_dir)
    counts: dict[str, set[str]] = {}
    for u in (board_units or {}).values():
        if not isinstance(u, Mapping) or u.get("is_summon"):
            continue
        nm = str(u.get("name") or "").strip()
        if not nm:
            continue
        for bid in (op_info.get(nm, {}).get("core_bonds") or ()):
            if bid in core_bonds:
                counts.setdefault(bid, set()).add(nm)
    return {bid for bid, nms in counts.items() if len(nms) >= 3}


@dataclass(frozen=True)
class CoopBeaconPlan:
    kind: str  # "equip_beacon" | "buy_target_op" | "buy_beacon"
    slot: int
    label: str
    reason: str
    target_bench_slot: int | None = None
    op_name: str = ""
    op_tier: int = 0
    bond_id: str = ""
    bond_name: str = ""
    teammate_seat: int | None = None
    teammate_nick: str = ""


def plan_coop_beacon_action(
    *,
    is_coop_mode: bool,
    enabled: bool,
    min_tier: int,
    hp: int | None,
    money: int | None,
    level: int | None,
    round_num: int | None,
    coop_remaining_sec: float | None,
    shop_cards: Mapping[int, Mapping[str, Any]],
    bench_units: Mapping[int, Mapping[str, Any]],
    board_units: Mapping[Any, Mapping[str, Any]],
    equip_bag: Mapping[int, Mapping[str, Any]],
    teammates_analysis: Mapping[str, Any],
    local_diy_slots: Any = None,
    blocked_shop_slots: set[int] | frozenset[int] = frozenset(),
    blocked_equip_slots: set[int] | frozenset[int] = frozenset(),
    gifts_sent_this_turn: int = 0,
    max_gifts_per_turn: int = 1,
    data_dir: Path | str | None = None,
) -> CoopBeaconPlan | None:
    """联机主动买信标并送队友主盟约高本卡决策器。

    优先级：
    1. 背包已有「信标」+ 整备区已有合格的队友主盟约非自编高本卡 -> 立刻套信标送出（同时自己免费 2 选 1 同等阶卡）；
    2. 背包已有「信标」+ 商店刷出合格的队友主盟约非自编高本卡（整备有空位且钱够）-> 主动买入高本卡；
    3. 背包暂无「信标」+ 商店刷出「信标」（背包有空位且钱够），满足以下任一时机 -> 主动买入「信标」：
       a) 整备区已有合格高本卡可直接套；
       b) 同页商店同时有合格高本卡且钱够两张一起买 + 整备有空位；
       c) 后期高本回合（level >= 5 或 round >= 9）且余额充裕（money >= 信标价 + 4）且存在 >= 3 人激活的队友主盟约。
    """
    if not is_coop_mode or not enabled:
        return None
    if gifts_sent_this_turn >= max_gifts_per_turn:
        return None
    if hp is not None and int(hp) <= 10:
        return None
    if coop_remaining_sec is not None and float(coop_remaining_sec) < 12.0:
        return None

    bond_leaders: Mapping[str, Mapping[str, Any]] = teammates_analysis.get("bond_leaders") or {}
    if not bond_leaders:
        return None

    eff_min_tier = normalize_beacon_min_tier(min_tier)
    _, _, op_info, _ = load_coop_bond_catalog(data_dir)
    diy_names = local_diy_operator_names(local_diy_slots, data_dir=data_dir)
    own_main_bonds = compute_own_main_bonds(board_units, data_dir=data_dir)

    # 统计己方场上+整备每个干员名的持有数量，防止买完直接合成精锐无法套信标
    owned_copies: dict[str, int] = {}
    for u in list((board_units or {}).values()) + list((bench_units or {}).values()):
        if isinstance(u, Mapping) and not u.get("is_summon") and u.get("name"):
            nm = str(u["name"]).strip()
            owned_copies[nm] = owned_copies.get(nm, 0) + 1

    def _match_teammate_target(op_name: str, meta: Mapping[str, Any] | None = None) -> tuple[int, dict[str, Any]] | None:
        if is_diy_operator(op_name, op_info=op_info, diy_names=diy_names, meta=meta):
            return None
        info = op_info.get(op_name)
        if not info:
            return None
        tier = int(info.get("tier") or 0)
        if tier < eff_min_tier:
            return None
        cbids = tuple(info.get("core_bonds") or ())
        if not cbids:
            return None
        # 若该高本卡命中己方主盟约（己方场上 >= 3 人），保护己方核心绝不误送
        if any(bid in own_main_bonds for bid in cbids):
            return None
        matched_leaders = [bond_leaders[bid] for bid in cbids if bid in bond_leaders]
        if not matched_leaders:
            return None
        # 若多盟约同时命中多个队友，优先选唯一领跑且人数最多者
        matched_leaders.sort(key=lambda ld: (1 if ld.get("unique") else 0, int(ld.get("count") or 0)), reverse=True)
        return tier, dict(matched_leaders[0])

    # 查找装备包中可用的非精锐「信标」
    beacon_bag_slots = [
        int(s)
        for s, item in sorted((equip_bag or {}).items())
        if isinstance(item, Mapping)
        and str(item.get("name") or "").strip() == "信标"
        and not item.get("elite")
        and not item.get("uncertain")
        and int(s) not in blocked_equip_slots
    ]

    # 扫描整备区合格的高本祭品干员
    bench_cands: list[tuple[int, int, int, int, str, dict[str, Any]]] = []
    for b_slot, bmeta in sorted((bench_units or {}).items()):
        if not isinstance(bmeta, Mapping):
            continue
        if (
            bmeta.get("is_summon")
            or bmeta.get("elite")
            or bmeta.get("uncertain")
            or bmeta.get("is_stand_in")
            or bmeta.get("equips")
            or bmeta.get("equip_items")
        ):
            continue
        bnm = str(bmeta.get("name") or "").strip()
        res = _match_teammate_target(bnm, bmeta)
        if res is None:
            continue
        tier, leader = res
        bench_cands.append((
            tier,
            1 if leader.get("unique") else 0,
            int(leader.get("count") or 0),
            -int(b_slot),
            bnm,
            leader,
        ))
    bench_cands.sort(reverse=True)

    # 步骤 1：已有信标 + 整备区已有合格高本卡 -> 立即套信标发送！
    if beacon_bag_slots and bench_cands:
        eq_slot = beacon_bag_slots[0]
        tier, _, _, neg_bslot, bnm, leader = bench_cands[0]
        bslot = -neg_bslot
        bname = str(leader["bond_name"])
        tnick = str(leader["nick"])
        tseat = int(leader["seat"])
        return CoopBeaconPlan(
            kind="equip_beacon",
            slot=eq_slot,
            target_bench_slot=bslot,
            op_name=bnm,
            op_tier=tier,
            bond_id=str(leader["bond_id"]),
            bond_name=bname,
            teammate_seat=tseat,
            teammate_nick=tnick,
            label=f"信标#{eq_slot}→整备#{bslot}「{bnm}」({tier}阶·送{tnick}[{bname}])",
            reason=f"队友 {tnick} 主玩【{bname}】({leader['count']}人)，使用信标送出 {tier} 阶「{bnm}」并免费二选一同阶干员",
        )

    cur_money = int(money) if money is not None else 0
    bench_has_space = len(bench_units or {}) < 10
    bag_has_space = len(equip_bag or {}) < 5

    # 扫描商店中合格的队友主盟约高本干员（且不会买完三连）与「信标」
    shop_op_cands: list[tuple[int, int, int, int, int, str, dict[str, Any]]] = []
    shop_beacon_cands: list[tuple[int, int]] = []  # (price, slot)
    for s_slot, card in sorted((shop_cards or {}).items()):
        if not isinstance(card, Mapping):
            continue
        is_s = int(s_slot)
        if is_s in blocked_shop_slots or card.get("bought") or card.get("uncertain"):
            continue
        cnm = str(card.get("name") or "").strip()
        ckind = str(card.get("kind") or "").strip().lower()
        cprice = card.get("price")
        if type(cprice) is not int or cprice < 0:
            continue
        if ckind == "equipment" and cnm == "信标":
            shop_beacon_cands.append((cprice, is_s))
        elif ckind == "operator" and cnm:
            # 防止买成三连精锐（已持有 >= 2 张同名卡则跳过）
            if owned_copies.get(cnm, 0) >= 2:
                continue
            res = _match_teammate_target(cnm, card)
            if res is None:
                continue
            tier, leader = res
            shop_op_cands.append((
                tier,
                1 if leader.get("unique") else 0,
                int(leader.get("count") or 0),
                -cprice,
                -is_s,
                cnm,
                leader,
            ))
    shop_op_cands.sort(reverse=True)
    shop_beacon_cands.sort()

    # 步骤 2：背包已有信标 + 商店刷出合格队友高本卡 + 整备有空位且钱够 -> 买入高本卡！
    if beacon_bag_slots and bench_has_space and shop_op_cands:
        for tier, _, _, neg_price, neg_sslot, cnm, leader in shop_op_cands:
            cprice = -neg_price
            sslot = -neg_sslot
            if cur_money >= cprice:
                bname = str(leader["bond_name"])
                tnick = str(leader["nick"])
                return CoopBeaconPlan(
                    kind="buy_target_op",
                    slot=sslot,
                    op_name=cnm,
                    op_tier=tier,
                    bond_id=str(leader["bond_id"]),
                    bond_name=bname,
                    teammate_seat=int(leader["seat"]),
                    teammate_nick=tnick,
                    label=f"买卡#{sslot}「{cnm}」({tier}阶·信标送{tnick}[{bname}])",
                    reason=f"背包已有信标，买入 {tier} 阶【{bname}】「{cnm}」准备下拍套信标送给 {tnick}",
                )

    # 步骤 3：背包尚无信标 + 商店刷出信标 + 背包有空位 -> 满足时机条件主动买入信标！
    if not beacon_bag_slots and bag_has_space and shop_beacon_cands:
        bprice, bslot = shop_beacon_cands[0]
        if cur_money >= bprice:
            # 时机 A：整备区已有合格高本卡可直接套
            if bench_cands:
                tier, _, _, _, bnm, leader = bench_cands[0]
                return CoopBeaconPlan(
                    kind="buy_beacon",
                    slot=bslot,
                    op_name=bnm,
                    op_tier=tier,
                    bond_id=str(leader["bond_id"]),
                    bond_name=str(leader["bond_name"]),
                    teammate_seat=int(leader["seat"]),
                    teammate_nick=str(leader["nick"]),
                    label=f"买信标#{bslot}({bprice}金·配整备「{bnm}」送{leader['nick']})",
                    reason=f"整备区已有 {tier} 阶【{leader['bond_name']}】「{bnm}」，主动买信标送给 {leader['nick']}",
                )
            # 时机 B：同页商店同时刷出合格高本卡且余额够两张一起买 + 整备有空位
            if bench_has_space and shop_op_cands:
                for tier, _, _, neg_price, _, cnm, leader in shop_op_cands:
                    if cur_money >= bprice + (-neg_price):
                        return CoopBeaconPlan(
                            kind="buy_beacon",
                            slot=bslot,
                            op_name=cnm,
                            op_tier=tier,
                            bond_id=str(leader["bond_id"]),
                            bond_name=str(leader["bond_name"]),
                            teammate_seat=int(leader["seat"]),
                            teammate_nick=str(leader["nick"]),
                            label=f"买信标#{bslot}({bprice}金·同架「{cnm}」送{leader['nick']})",
                            reason=f"同架刷出 {tier} 阶【{leader['bond_name']}】「{cnm}」，先买信标再买卡送给 {leader['nick']}",
                        )
            # 时机 C：后期高本阶段且余额充裕（至少留 4 金余量），且已有 >=3 人激活主盟约的队友，提前备 1 个信标
            eff_lvl = int(level or 1)
            eff_rnd = int(round_num or 1)
            strong_leaders = [
                ld for ld in bond_leaders.values()
                if int(ld.get("count") or 0) >= 3
            ]
            if (eff_lvl >= 5 or eff_rnd >= 9) and cur_money >= bprice + 4 and strong_leaders:
                strong_leaders.sort(key=lambda ld: (1 if ld.get("unique") else 0, int(ld.get("count") or 0)), reverse=True)
                top = strong_leaders[0]
                return CoopBeaconPlan(
                    kind="buy_beacon",
                    slot=bslot,
                    bond_id=str(top["bond_id"]),
                    bond_name=str(top["bond_name"]),
                    teammate_seat=int(top["seat"]),
                    teammate_nick=str(top["nick"]),
                    label=f"预购信标#{bslot}({bprice}金·待送{top['nick']}[{top['bond_name']}])",
                    reason=f"后期高本且余额充裕，提前备好信标待送 {top['nick']} 主盟约【{top['bond_name']}】({top['count']}人)高本卡",
                )

    return None
