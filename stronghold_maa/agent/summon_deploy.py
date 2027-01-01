# -*- coding: utf-8 -*-
"""桌面实机召唤物元数据单一事实源、禁放地形掩码与纯物理三角色选格/选朝向引擎。

严格对齐 Idea #14 盲审 13 号终审规格：
1. 单一事实源：优先从 `data/tokens.json` + `data/chess.json` 加载全部 18 种 `placeable=true` 召唤物，
   自动补齐缺失的 `狼群 / 樱桃三号 / 本能的召唤 / 结构性原理`，修正 `重构体` `ownerRangeOnly=True`，
   严禁纳入 `placeable=false` 的 `风雪之眼`；
2. 补齐 Rust 引擎隐藏规则：`token_10032_jesca2_jckshd`（涤火杰西卡「机动盾牌」）强制仅允许
   部署在召唤者上下左右 4 邻格（`player.rs:941` `adj_token`）；
3. 动态 `noSummon` 掩码：从 `data/stages.json` 读取 `role == "platform" && active == true` 的激活
   射击台（如 `m03` 4 个常规射击台），部署召唤物时严格避开；
4. 抓包元数据反查：支持从 `"{owner}·召唤物"` 还原完整物理字段（15 名单召唤物干员 1 对 1 还原；
   白铁 3 技能召唤物在纯抓包态保守退化为 `position="MELEE"`）；
5. 纯物理三角色选格与四朝向评估（零硬编码写死 `"right"`）：
   - `blocker`（阻挡型，`blockCnt > 0`）：高流地面主路优先，兼顾方向性冲锋/友方覆盖；
   - `support`（友方增益/护盾/海嗣/夜灯/重构体/幻影）：旋转 `rangeGrid` 最大化覆盖已上场主力友方
     （`tauntLevel > 0` 兼顾前排法伤避雷）；
   - `attacker`（输出/诱敌型）：旋转 `rangeGrid` 最大化覆盖当前波敌方地面与飞行路线权重；
   - 对称射程召唤物自动选取指向棋盘内侧的安全朝向，避免两段滑动部署误滑出界或误入左侧售出区。
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

_FACINGS: tuple[str, str, str, str] = ("right", "left", "up", "down")
_ORTHO_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))

# Rust 引擎 player.rs:941 硬编码 4 邻格特判：涤火杰西卡「机动盾牌」
ADJACENT_OWNER_TOKEN_IDS: frozenset[str] = frozenset({"token_10032_jesca2_jckshd"})
ADJACENT_OWNER_NAMES: frozenset[str] = frozenset({"机动盾牌"})

# 仅在找不到任何 stages.json 时启用的已核实兜底禁放射击台（act3autochess_m03 常规区 4 格）
_FALLBACK_NO_SUMMON_BY_MAP: dict[str, frozenset[tuple[int, int]]] = {
    "m03": frozenset({(0, 2), (1, 2), (4, 1), (5, 1)}),
}

# 与 models/uabq_gf_split/data/tokens.json（18 种 placeable=true）逐项核对的离线兜底表
_FALLBACK_TOKENS_18: tuple[dict[str, Any], ...] = (
    {
        "tokenId": "token_10003_cgbird_bird", "name": "幻影", "owners": ["夜莺"],
        "position": "MELEE", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 0, "tauntLevel": 1, "canHitFly": False,
        "count": 2, "deployLimit": 3, "rangeOffsets": ((0, 0),),
        "role": "support", "preferNearOwner": False, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10009_weedy_cannon", "name": "工程蓄水炮", "owners": ["温蒂"],
        "position": "ALL", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 479, "tauntLevel": 0, "canHitFly": True,
        "count": 1, "deployLimit": 1,
        "rangeOffsets": ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0)),
        "role": "attacker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10017_skadi2_dedant", "name": "斯卡蒂的海嗣", "owners": ["浊心斯卡蒂"],
        "position": "ALL", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 100, "tauntLevel": 0, "canHitFly": True,
        "count": 1, "deployLimit": 1,
        "rangeOffsets": ((-1, -1), (0, -1), (1, -1), (-1, 0), (0, 0), (1, 0), (-1, 1), (0, 1), (1, 1)),
        "role": "support", "preferNearOwner": False, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10018_robrta_mach", "name": "全自动造型仪", "owners": ["罗比菈塔"],
        "position": "ALL", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 100, "tauntLevel": 0, "canHitFly": True,
        "count": 3, "deployLimit": 3, "rangeOffsets": ((0, 0), (1, 0)),
        "role": "support", "preferNearOwner": False, "buffMeleeOnly": True,
    },
    {
        "tokenId": "token_10026_bgsnow_subbow", "name": "“打字机”", "owners": ["鸿雪"],
        "position": "RANGED", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 666, "tauntLevel": 0, "canHitFly": True,
        "count": 1, "deployLimit": 1, "rangeOffsets": ((0, 0), (1, 0), (2, 0), (3, 0)),
        "role": "attacker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10027_ironmn_pile1", "name": "白铁™多功能平台", "owners": ["白铁"],
        "position": "ALL", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 0, "tauntLevel": 0, "canHitFly": True,
        "count": 3, "deployLimit": 2, "rangeOffsets": ((0, 0), (1, 0)),
        "role": "support", "preferNearOwner": False, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10027_ironmn_pile3", "name": "铁钳号·原型机", "owners": ["白铁"],
        "position": "MELEE", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 100, "tauntLevel": -2, "canHitFly": False,
        "count": 3, "deployLimit": 2,
        "rangeOffsets": ((1, -1), (2, -1), (0, 0), (1, 0), (2, 0), (3, 0), (1, 1), (2, 1)),
        "role": "attacker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10028_vigil_wolf", "name": "狼群", "owners": ["伺夜"],
        "position": "MELEE", "ownerRangeOnly": True, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 304, "tauntLevel": 0, "canHitFly": False,
        "count": 1, "deployLimit": 1, "rangeOffsets": ((0, 0),),
        "role": "attacker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10029_slent2_protrb", "name": "夜灯", "owners": ["淬羽赫默"],
        "position": "ALL", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 0, "tauntLevel": 0, "canHitFly": True,
        "count": 1, "deployLimit": 1,
        "rangeOffsets": ((-1, -1), (0, -1), (1, -1), (-1, 0), (0, 0), (1, 0), (-1, 1), (0, 1), (1, 1)),
        "role": "support", "preferNearOwner": False, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10030_mlyss_wtrman", "name": "流形", "owners": ["缪尔赛思"],
        "position": "ALL", "ownerRangeOnly": True, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 247, "tauntLevel": 0, "canHitFly": True,
        "count": 1, "deployLimit": 1, "rangeOffsets": ((0, 0),),
        "role": "attacker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10032_jesca2_jckshd", "name": "机动盾牌", "owners": ["涤火杰西卡"],
        "position": "MELEE", "ownerRangeOnly": False, "adjacentToOwnerOnly": True,
        "baseBlock": 2, "atk": 0, "tauntLevel": 0, "canHitFly": False,
        "count": 1, "deployLimit": 1, "rangeOffsets": ((0, 0),),
        "role": "blocker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10037_mitm_trshrb", "name": "樱桃三号", "owners": ["渡桥"],
        "position": "MELEE", "ownerRangeOnly": True, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 247, "tauntLevel": 0, "canHitFly": False,
        "count": 1, "deployLimit": 1, "rangeOffsets": ((0, 0),),
        "role": "attacker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10041_cathy_catsld", "name": "爬行号·防护单元", "owners": ["凯瑟琳"],
        "position": "ALL", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 100, "tauntLevel": 0, "canHitFly": True,
        "count": 3, "deployLimit": 2, "rangeOffsets": ((0, 0), (1, 0)),
        "role": "support", "preferNearOwner": False, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10050_monstr_prosts", "name": "重构体", "owners": ["Mon3tr"],
        "position": "MELEE", "ownerRangeOnly": True, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 0, "tauntLevel": 0, "canHitFly": False,
        "count": 1, "deployLimit": 1,
        "rangeOffsets": ((-1, -1), (0, -1), (1, -1), (-1, 0), (0, 0), (1, 0), (-1, 1), (0, 1), (1, 1)),
        "role": "support", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10054_phatm2_encdool", "name": "本能的召唤", "owners": ["酒神"],
        "position": "MELEE", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 0, "atk": 100, "tauntLevel": 0, "canHitFly": False,
        "count": 1, "deployLimit": 1,
        "rangeOffsets": (
            (0, -2), (-1, -1), (0, -1), (1, -1), (-2, 0), (-1, 0), (0, 0),
            (1, 0), (2, 0), (-1, 1), (0, 1), (1, 1), (0, 2),
        ),
        "role": "attacker", "preferNearOwner": False, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10066_closur_ourbase", "name": "指挥中心", "owners": ["可露希尔"],
        "position": "ALL", "ownerRangeOnly": True, "adjacentToOwnerOnly": False,
        "baseBlock": 2, "atk": 0, "tauntLevel": 0, "canHitFly": True,
        "count": 1, "deployLimit": 1,
        "rangeOffsets": ((0, -2), (0, -1), (-2, 0), (-1, 0), (0, 0), (1, 0), (2, 0), (0, 1), (0, 2)),
        "role": "blocker", "preferNearOwner": True, "buffMeleeOnly": False,
    },
    {
        "tokenId": "token_10069_mcnist_mcgraf", "name": "结构性原理", "owners": ["机械师"],
        "position": "MELEE", "ownerRangeOnly": False, "adjacentToOwnerOnly": False,
        "baseBlock": 3, "atk": 492, "tauntLevel": 0, "canHitFly": False,
        "count": 1, "deployLimit": 1, "rangeOffsets": ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0)),
        "role": "blocker", "preferNearOwner": False, "buffMeleeOnly": False,
    },
)


def _candidate_data_dirs(data_dir: Path | str | None = None) -> tuple[Path, ...]:
    """按优先级定位包含 `tokens.json` / `stages.json` / `chess.json` 的真实数据目录。"""
    here = Path(__file__).resolve()
    maa_root = here.parents[1]
    cands: list[Path] = []
    if data_dir is not None:
        p = Path(data_dir)
        cands.append(p)
        cands.append(p / "data")
    cands.extend([
        maa_root / "models" / "uabq_gf_split" / "data",
        maa_root / "models" / "alphaark_v040" / "data",
        maa_root / "data",
    ])
    out: list[Path] = []
    seen: set[str] = set()
    for d in cands:
        key = str(d)
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return tuple(out)


def _find_data_file(filename: str, data_dir: Path | str | None = None) -> Path | None:
    for d in _candidate_data_dirs(data_dir):
        fp = d / filename
        if fp.is_file():
            return fp
    return None


def _convert_token_range_grid(raw_grid: Any) -> tuple[tuple[int, int], ...]:
    """将 `tokens.json` 的 `[dr, dc]` 射程表转为桌面 `(dx, dy)`（默认朝右）元组。"""
    if not isinstance(raw_grid, list) or not raw_grid:
        return ((0, 0),)
    pts: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for item in raw_grid:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                dr, dc = int(item[0]), int(item[1])
            except (TypeError, ValueError):
                continue
            pt = (dc, -dr)
            if pt not in seen:
                seen.add(pt)
                pts.append(pt)
    return tuple(pts) if pts else ((0, 0),)


def _rotate_offsets(offsets: tuple[tuple[int, int], ...], facing: str) -> tuple[tuple[int, int], ...]:
    """与 `combat_sim.rotate_offsets` 完全一致的四向旋转。"""
    if facing == "right":
        return offsets
    if facing == "left":
        return tuple((-dx, -dy) for dx, dy in offsets)
    if facing == "down":
        return tuple((-dy, dx) for dx, dy in offsets)
    if facing == "up":
        return tuple((dy, -dx) for dx, dy in offsets)
    return offsets


def _is_symmetric_offsets(offsets: tuple[tuple[int, int], ...]) -> bool:
    base = frozenset(offsets)
    return all(frozenset(_rotate_offsets(offsets, f)) == base for f in ("left", "up", "down"))


def _safe_inward_facing(col: int, row: int) -> str:
    """对旋转对称召唤物，优先选择指向棋盘中心的朝向，避免两段滑动部署滑出边缘或滑入左侧售出区。"""
    if col <= 1:
        return "right"
    if col >= 5:
        return "left"
    if row <= 0:
        return "down"
    if row >= 3:
        return "up"
    return "right"


def _derive_physical_role(
    *,
    base_block: int,
    atk: int,
    skill_type: str,
    skill_desc: str,
    trait_desc: str,
    talent_descs: str,
) -> str:
    """纯物理属性推导三类角色（`blocker` / `support` / `attacker`），绝不硬编码 token ID。"""
    if base_block > 0:
        return "blocker"
    if atk <= 0:
        return "support"
    combined = f"{trait_desc} {skill_desc} {talent_descs}"
    offensive_skill = any(k in skill_desc for k in ("造成", "伤害", "诱导", "停顿", "晕眩", "推开"))
    friendly_buff = any(k in combined for k in ("友方", "友军", "护盾", "屏障", "庇护", "防御力+", "延伸", "技力"))
    if skill_type.upper() == "PASSIVE" and atk <= 100 and friendly_buff and not offensive_skill:
        return "support"
    return "attacker"


def _normalize_meta_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    name = str(entry.get("name") or "").strip()
    token_id = str(entry.get("tokenId") or "").strip()
    owners = [str(x).strip() for x in (entry.get("owners") or ()) if str(x).strip()]
    offsets = tuple(tuple(int(v) for v in pt) for pt in (entry.get("rangeOffsets") or ((0, 0),)))
    if not offsets:
        offsets = ((0, 0),)
    adj_only = bool(
        entry.get("adjacentToOwnerOnly", False)
        or token_id in ADJACENT_OWNER_TOKEN_IDS
        or name in ADJACENT_OWNER_NAMES
    )
    owner_range_only = bool(entry.get("ownerRangeOnly", False))
    base_block = int(entry.get("baseBlock") or 0)
    atk = int(entry.get("atk") or 0)
    taunt = int(entry.get("tauntLevel") or 0)
    role = str(entry.get("role") or "").strip().lower()
    if role not in ("blocker", "support", "attacker"):
        role = "blocker" if base_block > 0 else ("support" if atk <= 0 else "attacker")
    return {
        "tokenId": token_id,
        "name": name,
        "owners": owners,
        "position": str(entry.get("position") or "ALL").upper(),
        "baseBlock": base_block,
        "atk": atk,
        "tauntLevel": taunt,
        "canHitFly": bool(entry.get("canHitFly", False)),
        "occupiesCell": bool(entry.get("occupiesCell", True)),
        "ownerRangeOnly": owner_range_only,
        "adjacentToOwnerOnly": adj_only,
        "preferNearOwner": bool(entry.get("preferNearOwner", False) or owner_range_only or adj_only),
        "buffMeleeOnly": bool(entry.get("buffMeleeOnly", False)),
        "count": int(entry["count"]) if entry.get("count") is not None else None,
        "deployLimit": max(1, int(entry.get("deployLimit") or 1)),
        "rangeOffsets": offsets,
        "isSymmetricRange": _is_symmetric_offsets(offsets),
        "role": role,
    }


@lru_cache(maxsize=8)
def _load_catalog_cached(tokens_path_str: str, chess_path_str: str) -> tuple[dict[str, dict[str, Any]], dict[str, tuple[dict[str, Any], ...]]]:
    """从 `tokens.json` + `chess.json` 加载全部 `placeable=true` 召唤物；缺失时回退至 18 项核实表。"""
    by_name: dict[str, dict[str, Any]] = {}
    by_owner_list: dict[str, list[dict[str, Any]]] = {}

    if tokens_path_str and Path(tokens_path_str).is_file():
        try:
            tokens_doc = json.loads(Path(tokens_path_str).read_text(encoding="utf-8"))
        except Exception:
            tokens_doc = {}
        chess_doc: dict[str, Any] = {}
        if chess_path_str and Path(chess_path_str).is_file():
            try:
                chess_doc = json.loads(Path(chess_path_str).read_text(encoding="utf-8"))
            except Exception:
                chess_doc = {}
        if isinstance(tokens_doc, dict) and tokens_doc:
            for tid, raw in tokens_doc.items():
                if not isinstance(raw, dict) or raw.get("placeable") is not True:
                    continue
                sname = str(raw.get("name") or "").strip()
                if not sname:
                    continue
                owners_cn: list[str] = []
                for oid in (raw.get("owners") or ()):
                    c_entry = chess_doc.get(oid) if isinstance(chess_doc, dict) else None
                    cn = str((c_entry or {}).get("name") or "").strip()
                    if cn and cn not in owners_cn:
                        owners_cn.append(cn)
                # 若 chess.json 缺失，则回退匹配离线表中的召唤者名
                if not owners_cn:
                    for fb in _FALLBACK_TOKENS_18:
                        if fb["tokenId"] == tid or fb["name"] == sname:
                            owners_cn = list(fb["owners"])
                            break
                stats = raw.get("stats") or {}
                v0 = next(iter((raw.get("variants") or {}).values()), {}) if isinstance(raw.get("variants"), dict) else {}
                sk = (v0.get("skill") if isinstance(v0, dict) else None) or raw.get("skill") or {}
                if not isinstance(sk, dict):
                    sk = {}
                talents = (v0.get("talents") if isinstance(v0, dict) else None) or ()
                talent_descs = " ".join(
                    str(t.get("desc") or "") for t in talents if isinstance(t, dict) and t.get("desc")
                )
                trait_desc = str(((v0.get("trait") if isinstance(v0, dict) else None) or {}).get("desc") or raw.get("desc") or "")
                skill_desc = str(sk.get("desc") or "")
                skill_type = str(sk.get("skillType") or "")

                base_grid = _convert_token_range_grid(raw.get("rangeGrid"))
                skill_grid = _convert_token_range_grid(sk.get("rangeGrid")) if sk.get("rangeGrid") else ()
                chosen_grid = skill_grid if len(skill_grid) > len(base_grid) else base_grid

                base_block = int(stats.get("blockCnt") or 0)
                atk = int(stats.get("atk") or 0)
                taunt = int(stats.get("tauntLevel") or 0)
                role = _derive_physical_role(
                    base_block=base_block,
                    atk=atk,
                    skill_type=skill_type,
                    skill_desc=skill_desc,
                    trait_desc=trait_desc,
                    talent_descs=talent_descs,
                )
                prefer_near = bool(
                    raw.get("ownerRange")
                    or tid in ADJACENT_OWNER_TOKEN_IDS
                    or "周围四格" in talent_descs
                    or "周围4格" in talent_descs
                    or "周围四格" in skill_desc
                    or "周围4格" in skill_desc
                )
                buff_melee = "近战位" in talent_descs
                entry = _normalize_meta_entry({
                    "tokenId": str(tid),
                    "name": sname,
                    "owners": owners_cn,
                    "position": str(raw.get("position") or "ALL").upper(),
                    "ownerRangeOnly": bool(raw.get("ownerRange", False)),
                    "adjacentToOwnerOnly": tid in ADJACENT_OWNER_TOKEN_IDS,
                    "baseBlock": base_block,
                    "atk": atk,
                    "tauntLevel": taunt,
                    "canHitFly": bool(raw.get("canHitFly", False)),
                    "occupiesCell": True,
                    "preferNearOwner": prefer_near,
                    "buffMeleeOnly": buff_melee,
                    "count": raw.get("count"),
                    "deployLimit": raw.get("deployLimit") or stats.get("deployLimit") or 1,
                    "rangeOffsets": chosen_grid,
                    "role": role,
                })
                # 同名多形态（如白铁 pile1 / pile2 同名「白铁™多功能平台」）保留首条或合并限额
                if sname not in by_name:
                    by_name[sname] = entry
                for ow in owners_cn:
                    lst = by_owner_list.setdefault(ow, [])
                    if not any(x["tokenId"] == entry["tokenId"] for x in lst):
                        lst.append(entry)

    if not by_name:
        for fb in _FALLBACK_TOKENS_18:
            entry = _normalize_meta_entry(fb)
            by_name[entry["name"]] = entry
            for ow in entry["owners"]:
                by_owner_list.setdefault(ow, []).append(entry)

    by_owner = {ow: tuple(lst) for ow, lst in by_owner_list.items()}
    return by_name, by_owner


def build_summon_catalog(data_dir: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """返回以召唤物中文名为键的完整可部署召唤物元数据表（18 种可部署条目去重后按名索引）。"""
    tp = _find_data_file("tokens.json", data_dir)
    cp = _find_data_file("chess.json", data_dir)
    by_name, _ = _load_catalog_cached(str(tp) if tp else "", str(cp) if cp else "")
    return {k: dict(v) for k, v in by_name.items()}


def resolve_packet_summon_meta(
    raw_name: str,
    *,
    data_dir: Path | str | None = None,
    summon_meta_map: Mapping[str, Mapping[str, Any]] | None = None,
    owner_hint: str = "",
) -> dict[str, Any]:
    """将抓包名称（`"{owner}·召唤物"` 或精确召唤物名）还原为完整物理元数据。

    - 精确命中召唤物名：直接返回完整表项；
    - 命中 1 对 1 召唤干员（15 名）：直接还原其唯一 `tokens.json` 条目；
    - 命中多形态召唤干员（白铁 `pile1/2=ALL, pile3=MELEE`）：纯抓包态保守退化为 `position="MELEE"`；
    - 未知条目：安全兜底 `position="ALL"`。
    """
    nm = str(raw_name or "").strip() or "召唤物"
    tp = _find_data_file("tokens.json", data_dir)
    cp = _find_data_file("chess.json", data_dir)
    by_name, by_owner = _load_catalog_cached(str(tp) if tp else "", str(cp) if cp else "")

    if nm in by_name:
        return dict(by_name[nm], packetName=nm, resolvedName=nm, conservativeDegraded=False)
    if summon_meta_map and nm in summon_meta_map:
        return dict(_normalize_meta_entry(summon_meta_map[nm]), packetName=nm, resolvedName=nm, conservativeDegraded=False)

    owner = str(owner_hint or "").strip()
    if not owner:
        for sep in ("·召唤物", "·装置", "的召唤物"):
            if nm.endswith(sep):
                owner = nm[: -len(sep)].strip()
                break

    if owner and owner in by_owner:
        matches = by_owner[owner]
        distinct_positions = {m["position"] for m in matches}
        distinct_names = {m["name"] for m in matches}
        if len(distinct_names) == 1:
            chosen = dict(matches[0])
            chosen["packetName"] = nm
            chosen["resolvedName"] = chosen["name"]
            chosen["conservativeDegraded"] = False
            return chosen
        # 多形态技能召唤物（如白铁 pile1/2=ALL, pile3=MELEE）：纯抓包无法区分携带几技能，保守退化为 MELEE
        degraded_pos = "MELEE" if "MELEE" in distinct_positions else ("RANGED" if distinct_positions == {"RANGED"} else "ALL")
        max_lim = max(int(m.get("deployLimit") or 1) for m in matches)
        return _normalize_meta_entry({
            "tokenId": "",
            "name": nm,
            "owners": [owner],
            "position": degraded_pos,
            "ownerRangeOnly": any(bool(m.get("ownerRangeOnly")) for m in matches),
            "adjacentToOwnerOnly": any(bool(m.get("adjacentToOwnerOnly")) for m in matches),
            "baseBlock": 0,
            "atk": 0,
            "tauntLevel": 0,
            "canHitFly": False,
            "preferNearOwner": True,
            "count": 3,
            "deployLimit": max_lim,
            "rangeOffsets": ((0, 0), (1, 0)),
            "role": "support",
        }) | {"packetName": nm, "resolvedName": nm, "conservativeDegraded": True}

    return _normalize_meta_entry({
        "name": nm,
        "owners": [owner] if owner else [],
        "position": "ALL",
        "baseBlock": 0,
        "atk": 0,
        "role": "support",
    }) | {"packetName": nm, "resolvedName": nm}


@lru_cache(maxsize=8)
def _load_no_summon_map_cached(stages_path_str: str) -> dict[str, frozenset[tuple[int, int]]]:
    """从 `stages.json` 动态提取每张地图的激活射击台禁放格（`role == "platform" && active == true`）。"""
    result: dict[str, frozenset[tuple[int, int]]] = dict(_FALLBACK_NO_SUMMON_BY_MAP)
    if not stages_path_str or not Path(stages_path_str).is_file():
        return result
    try:
        stages = json.loads(Path(stages_path_str).read_text(encoding="utf-8"))
    except Exception:
        return result
    if not isinstance(stages, dict):
        return result

    for sid, stg in stages.items():
        if not isinstance(stg, dict):
            continue
        short_id = str(sid).strip().lower()
        for prefix in ("act3autochess_", "act2autochess_", "act1autochess_"):
            if short_id.startswith(prefix):
                short_id = short_id[len(prefix):]
                break
        dt = (stg.get("deployTiles") or {}).get("normal") or {}
        raw_tiles = list(dt.get("melee") or ()) + list(dt.get("rangedOnly") or ())
        if not raw_tiles:
            continue
        min_r = min(int(p[0]) for p in raw_tiles)
        max_r = max(int(p[0]) for p in raw_tiles)
        min_c = min(int(p[1]) for p in raw_tiles)
        max_c = max(int(p[1]) for p in raw_tiles)
        blocked: set[tuple[int, int]] = set()
        for dev in (stg.get("devices") or ()):
            if not isinstance(dev, dict):
                continue
            if dev.get("role") != "platform" or dev.get("active") is not True:
                continue
            pos = dev.get("pos")
            if not isinstance(pos, (list, tuple)) or len(pos) < 2:
                continue
            rr, cc = int(pos[0]), int(pos[1])
            if min_r <= rr <= max_r and min_c <= cc <= max_c:
                col, row = cc - min_c, max_r - rr
                if 0 <= col <= 6 and 0 <= row <= 3:
                    blocked.add((col, row))
        result[short_id] = frozenset(blocked)
    return result


def load_no_summon_cells(map_id: str | None, data_dir: Path | str | None = None) -> frozenset[tuple[int, int]]:
    """返回指定地图在桌面 7×4 坐标系下的召唤物禁放格集合（激活射击台等）。"""
    mid = str(map_id or "").strip().lower()
    if not mid:
        return frozenset()
    for prefix in ("act3autochess_", "act2autochess_", "act1autochess_"):
        if mid.startswith(prefix):
            mid = mid[len(prefix):]
            break
    sp = _find_data_file("stages.json", data_dir)
    table = _load_no_summon_map_cached(str(sp) if sp else "")
    return table.get(mid, frozenset())


def _compute_cells(col: int, row: int, offsets: tuple[tuple[int, int], ...], facing: str) -> frozenset[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for dx, dy in _rotate_offsets(offsets, facing):
        c, r = col + dx, row + dy
        if -1 <= c <= 7 and 0 <= r <= 3:
            out.add((c, r))
    return frozenset(out)


def select_summon_candidates(
    *,
    brain: Any,
    summon_meta: Mapping[str, Any],
    board_unit_records: Mapping[tuple[int, int], str],
    board_unit_meta: Mapping[tuple[int, int], Mapping[str, Any]],
    summon_board_cells: Mapping[tuple[int, int], str],
    used_cells: set[tuple[int, int]] | frozenset[tuple[int, int]] = frozenset(),
    map_id: str = "",
    data_dir: Path | str | None = None,
) -> list[tuple[int, int, str]]:
    """按地形、禁放射击台、4 邻/召唤者攻击范围约束及纯物理三角色评分，返回最优 `(col, row, facing)` 候选列表。"""
    meta = _normalize_meta_entry(summon_meta)
    env = getattr(brain, "env", None)
    map_data = getattr(env, "map_data", None)
    tiles = getattr(map_data, "tiles", None) or {}
    if not tiles:
        return []

    eff_map_id = str(map_id or getattr(map_data, "map_id", "") or "").strip()
    no_summon = load_no_summon_cells(eff_map_id, data_dir=data_dir)
    pos_req = meta["position"]
    owners = set(meta["owners"])
    owner_cells = [tuple(cell) for cell, nm in board_unit_records.items() if nm in owners]

    # 1. 硬性空间约束：涤火杰西卡机动盾牌 4 邻格（player.rs:941）
    allowed_set: set[tuple[int, int]] | None = None
    if meta["adjacentToOwnerOnly"]:
        if not owner_cells:
            return []
        allowed_set = {
            (oc + dc, orow + dr)
            for oc, orow in owner_cells
            for dc, dr in _ORTHO_DIRS
            if 0 <= oc + dc <= 6 and 0 <= orow + dr <= 3
        }

    # 2. 硬性空间约束：必须在召唤者实时攻击范围内（狼群/流形/樱桃三号/重构体/指挥中心）
    if meta["ownerRangeOnly"]:
        if not owner_cells:
            return []
        catalog = getattr(env, "catalog", None)
        ops_map = getattr(catalog, "operators", None) or {}
        in_range: set[tuple[int, int]] = set()
        try:
            from combat_sim import compute_attack_cells
            from env import UnitInst
        except Exception:
            compute_attack_cells = None
            UnitInst = None
        for cell in owner_cells:
            umeta = board_unit_meta.get(cell) or {}
            facing = str(umeta.get("facing") or "").lower()
            spec = ops_map.get(board_unit_records[cell])
            if spec is None or umeta.get("uncertain") or facing not in _FACINGS:
                continue
            if compute_attack_cells is not None and UnitInst is not None:
                combat = UnitInst(spec=spec, elite=bool(umeta.get("elite"))).to_combat_spec()
                in_range.update(compute_attack_cells(cell[0], cell[1], combat.range_offsets, facing))
        if not in_range:
            return []
        allowed_set = in_range if allowed_set is None else (allowed_set & in_range)
        if not allowed_set:
            return []

    blocked_all = set(used_cells) | set(board_unit_records) | set(summon_board_cells) | set(no_summon)

    # 3. 预计算己方主力干员权重表与攻格（供 support / 铁钳号评分）
    catalog = getattr(env, "catalog", None)
    ops_map = getattr(catalog, "operators", None) or {}
    ally_weight: dict[tuple[int, int], float] = {}
    ally_is_melee: dict[tuple[int, int], bool] = {}
    ally_attack_cover_count: dict[tuple[int, int], int] = {}
    try:
        from combat_sim import compute_attack_cells as _cac
        from env import UnitInst as _UI
    except Exception:
        _cac, _UI = None, None
    for acell, aname in board_unit_records.items():
        ameta = board_unit_meta.get(acell) or {}
        spec = ops_map.get(aname)
        tier = float(getattr(spec, "tier", 3) or 3)
        elite_mult = 1.6 if bool(ameta.get("elite")) else 1.0
        eq_bonus = 0.45 * float(len(ameta.get("equips") or ()))
        ally_weight[acell] = tier * elite_mult + eq_bonus
        at_tile = tiles.get(acell)
        ally_is_melee[acell] = bool(at_tile is not None and not getattr(at_tile, "is_high", False))
        if meta["tauntLevel"] < 0 and spec is not None and _cac is not None and _UI is not None:
            afacing = str(ameta.get("facing") or "right").lower()
            if afacing in _FACINGS:
                cb = _UI(spec=spec, elite=bool(ameta.get("elite"))).to_combat_spec()
                for hit_c in _cac(acell[0], acell[1], cb.range_offsets, afacing):
                    ally_attack_cover_count[hit_c] = ally_attack_cover_count.get(hit_c, 0) + 1

    fly_cells = set(getattr(map_data, "fly_cell_set", ()) or ())
    route_cells = set(getattr(map_data, "route_cell_set", ()) or ())

    role = meta["role"]
    offsets = meta["rangeOffsets"]
    sym_range = meta["isSymmetricRange"]
    can_hit_fly = meta["canHitFly"]
    taunt = meta["tauntLevel"]
    prefer_near = meta["preferNearOwner"]
    buff_melee = meta["buffMeleeOnly"]

    scored: list[tuple[float, int, int, str]] = []
    for (col, row), tile in tiles.items():
        if not (0 <= col <= 6 and 0 <= row <= 3):
            continue
        cell = (col, row)
        if cell in blocked_all:
            continue
        if allowed_set is not None and cell not in allowed_set:
            continue
        if not getattr(tile, "deployable", True):
            continue
        is_high = bool(getattr(tile, "is_high", False))
        if pos_req == "RANGED" and not is_high:
            continue
        if pos_req == "MELEE" and is_high:
            continue

        # 召唤者近邻加分（如温蒂蓄水炮/鸿雪打字机周围 4 格联动强化）
        owner_bonus = 0.0
        if owner_cells:
            min_d = min(abs(col - oc) + abs(row - orow) for oc, orow in owner_cells)
            if prefer_near:
                if min_d == 1:
                    owner_bonus = 6.5
                elif min_d == 2:
                    owner_bonus = 2.5
                else:
                    owner_bonus = max(0.0, 2.0 - 0.5 * float(min_d))
            else:
                owner_bonus = max(0.0, 1.2 - 0.25 * float(min_d))

        candidate_facings = (_safe_inward_facing(col, row),) if sym_range else _FACINGS
        best_score = -1e9
        best_facing = candidate_facings[0]

        on_route = bool(getattr(tile, "on_route", False)) or (cell in route_cells)
        route_hits = float(getattr(tile, "route_hits", 1 if on_route else 0) or 0)
        dist_blue = float(getattr(tile, "dist_to_blue", 3.0) or 3.0)

        for facing in candidate_facings:
            cov = _compute_cells(col, row, offsets, facing)
            score = owner_bonus

            if role == "blocker":
                # 阻挡型：高流地面主路为核心，兼顾前中排卡口与方向性冲锋/支援范围
                score += (14.0 if on_route else 0.0) + 5.5 * route_hits
                score += max(0.0, 5.0 - abs(dist_blue - 2.5))
                if not is_high:
                    score += 2.0
                if meta["atk"] > 0 and len(offsets) > 1:
                    # 如机械师「结构性原理」5 格向前冲锋：优先朝向敌方高流路径
                    lane_cov = sum(
                        (2.5 + float(getattr(tiles[c], "route_hits", 1) or 1))
                        for c in cov
                        if c in tiles and (getattr(tiles[c], "on_route", False) or c in route_cells)
                    )
                    score += 1.6 * lane_cov
                elif len(offsets) > 1:
                    # 如可露希尔「指挥中心」十字援军范围：兼顾覆盖友方
                    ally_cov = sum(ally_weight.get(c, 0.0) for c in cov)
                    score += 0.9 * ally_cov

            elif role == "support":
                if taunt > 0 and len(offsets) <= 1:
                    # 嘲讽避雷型（如夜莺「幻影」）：靠前排地面吸引敌方远程/法术火力，保护后排主力
                    score += (4.5 if on_route else 1.5) + 1.8 * route_hits
                    score += 3.5 - abs(col - 4.0) * 0.9
                    if ally_weight:
                        max_ally_col = max(ac[0] for ac in ally_weight)
                        if col >= max_ally_col:
                            score += 4.5
                else:
                    # 友方增益/护盾/海嗣/夜灯/重构体：按旋转后射程覆盖主力友方权重打分
                    ally_cov = 0.0
                    for c in cov:
                        if c not in ally_weight:
                            continue
                        w = ally_weight[c]
                        if buff_melee:
                            w *= 2.0 if ally_is_melee.get(c, False) else 0.1
                        ally_cov += w
                    score += 4.5 * ally_cov
                    # 非嘲讽装置在友方覆盖持平时略偏好不堵地面主路（高台/封锁格/侧翼）
                    if not on_route:
                        score += 1.2
                    if is_high and pos_req == "ALL":
                        score += 0.6

            else:
                # 输出 / 诱敌型（打字机、蓄水炮、铁钳号、狼群、流形、樱桃三号、本能的召唤）
                ground_cov = 0.0
                fly_cov = 0.0
                for c in cov:
                    t_c = tiles.get(c)
                    if t_c is not None and (getattr(t_c, "on_route", False) or c in route_cells):
                        ground_cov += 2.2 + float(getattr(t_c, "route_hits", 1) or 1)
                    if can_hit_fly and c in fly_cells:
                        fly_cov += 1.2
                score += 2.8 * ground_cov + 1.4 * fly_cov
                if taunt < 0:
                    # 铁钳号·原型机需被己方干员攻击充能，且为身后 1 格友方减伤
                    score += 4.0 * float(ally_attack_cover_count.get(cell, 0))
                    back_dx, back_dy = _rotate_offsets(((-1, 0),), facing)[0]
                    if (col + back_dx, row + back_dy) in ally_weight:
                        score += 3.0
                if pos_req == "ALL" and is_high and meta["atk"] >= 200:
                    score += 1.0

            # 轻微偏好朝向棋盘内侧，消除同分朝向随机性并保障手势安全
            if facing == _safe_inward_facing(col, row):
                score += 0.05

            if score > best_score:
                best_score = score
                best_facing = facing

        scored.append((best_score, col, row, best_facing))

    scored.sort(key=lambda x: (x[0], -x[1], -x[2]), reverse=True)
    return [(c, r, f) for _, c, r, f in scored]
