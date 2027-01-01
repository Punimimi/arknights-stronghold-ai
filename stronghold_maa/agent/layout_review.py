# -*- coding: utf-8 -*-
"""AI 摆位思路翻译、跨进程 JSONL 复盘持久化与按需单干员反事实真战验证（方案 B）。

设计原则：
1. 局中零阻塞：record_layout_turn() 仅采集内存已有数据并做纯规则翻译与原子落盘（< 5ms），
   绝不触发任何额外战斗推演，也不修改任何实机策略/引擎状态；
2. 零幻觉翻译：translate_layout_record() 严格仅基于原阵/新阵 diff、地形与怪路/友军攻距覆盖、
   静态叠层特质明细及对应后端真实指标（严格分离 Rust 与 Python 单位）生成中文理由；
3. 只读隔离反事实：evaluate_operator_counterfactual() 按需基于完整落盘快照（含 layers / bench /
   difficulty_mode / equips / wave_enemies / enemy_effects / bounties / boss_id）重建独立只读
   StrongholdRLEnv，调用独立 BattleAdvisor.predict_battle（固定 5 种子）+ evaluate_positional_stacking
   执行基准与变体同口径对照，零抢占实机托管与 Rust 引擎进程。
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from copy import copy, deepcopy
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any
import uuid
import weakref

if os.name == "nt":
    import msvcrt
else:
    import fcntl

_MAA_ROOT = Path(__file__).resolve().parents[1]
_WS_ROOT = _MAA_ROOT.parent
_RL_DIR = _WS_ROOT / "stronghold_rl_ai"
if _RL_DIR.is_dir() and str(_RL_DIR) not in sys.path:
    sys.path.insert(0, str(_RL_DIR))

from .alphaark_sim_rerank import (  # noqa: E402
    PREFERENCE_LABELS,
    evaluate_positional_stacking,
    normalize_battle_sim_preference,
    normalize_layout_reposition_mode,
)

DEFAULT_MAX_RECORDS = 120
STORE_FILENAME = "history.jsonl"
FALLBACK_STORE_DIRNAME = "stronghold_ai_layout_reviews"
DEFAULT_COUNTERFACTUAL_SEEDS = 5
_COUNTERFACTUAL_CACHE_MAX = 128

FACING_ORDER: tuple[str, ...] = ("right", "left", "down", "up")
VALID_FACINGS: frozenset[str] = frozenset(FACING_ORDER)
FACING_CN: dict[str, str] = {
    "right": "右",
    "left": "左",
    "up": "上",
    "down": "下",
}
BACKEND_LABELS: dict[str, str] = {
    "rust": "Rust 4线程真战",
    "python": "Python 推演",
    "python_fallback": "Python 推演（Rust 回退）",
    "v040_native": "0.4.0 原生试打搜索",
    "nn_only": "纯神经网络直出",
}
SPECIAL_TERRAIN_DESCRIPTIONS: dict[str, str] = {
    "infection": "踩活性源石格（攻击与攻速提升，注意持续掉血）",
    "speedup": "站优化模块格（攻速 +25 加成）",
    "hide": "站隐匿模块格（免疫敌方远程锁定）",
    "mire": "处于沼泽格（注意攻速衰减）",
}

_BOND_ID_TO_CN: dict[str, str] = {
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
    "preciShip": "精准",
    "swiftShip": "迅捷",
    "skillfulShip": "灵巧",
    "steadShip": "坚守",
    "deputShip": "助力",
    "visiShip": "远见",
    "miraShip": "奇迹",
    "investShip": "投资人",
    "raidShip": "突袭",
    "indomShip": "不屈",
    "maniShip": "调和",
    "emptyShip": "协防干员",
    "soloShip": "独行",
    "suntShip": "绝技",
    "docShip": "聚合",
    "arcaneShip": "奥术",
}

_BOSS_NAME_CACHE: dict[str, dict[str, str]] = {}
_BOSS_CACHE_LOCK = threading.RLock()

_SESSION_LOCK = threading.RLock()
_RECORD_SEQ = 0
_BRAIN_MATCH_STATE: dict[int, dict[str, Any]] = {}
_BRAIN_FINALIZERS: dict[int, Any] = {}

_CF_CACHE_LOCK = threading.RLock()
_COUNTERFACTUAL_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()

_ENV_CACHE_LOCK = threading.RLock()
_ENV_TEMPLATE_CACHE: dict[str, Any] = {}
_DEFAULT_ADVISOR: Any = None
_DEFAULT_STORE: LayoutReviewStore | None = None


# ---------------------------------------------------------------------------
# 通用工具与路径解析
# ---------------------------------------------------------------------------


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _pair_values(data: Mapping[str, Any] | None, key: str) -> tuple[float | None, float | None]:
    if not isinstance(data, Mapping):
        return None, None
    raw = data.get(key)
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        return _finite_float(raw[0]), _finite_float(raw[1])
    val = _finite_float(raw)
    return val, val


def _normalize_facing(val: Any) -> str:
    text = str(val or "").strip().lower()
    return text if text in VALID_FACINGS else "right"


def _normalize_equips(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if isinstance(item, Mapping):
            name = str(item.get("name") or "").strip()
            elite = bool(item.get("elite", False))
        else:
            name = str(item or "").strip()
            elite = False
        if name.endswith("★"):
            name = name[:-1].strip()
            elite = True
        if name:
            out.append({"name": name, "elite": elite})
    return out


def _normalize_cells(raw: Any) -> list[list[int]]:
    cells: set[tuple[int, int]] = set()
    if isinstance(raw, (list, tuple, set, frozenset)):
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                try:
                    cells.add((int(item[0]), int(item[1])))
                except (TypeError, ValueError):
                    continue
    return [[c, r] for c, r in sorted(cells)]


def _normalize_layers(raw: Mapping[str, Any] | None) -> dict[str, int]:
    out: dict[str, int] = {}
    if not isinstance(raw, Mapping):
        return out
    for key, val in raw.items():
        if isinstance(val, bool) or val is None:
            continue
        try:
            cnt = int(val)
        except (TypeError, ValueError):
            continue
        if cnt <= 0:
            continue
        k_str = str(key or "").strip()
        if not k_str:
            continue
        cn_key = _BOND_ID_TO_CN.get(k_str, k_str)
        out[cn_key] = max(cnt, out.get(cn_key, 0))
    return out


def _normalize_bench(raw: Sequence[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if isinstance(item, Mapping):
            name = str(item.get("name") or "").strip()
            canonical = str(item.get("canonical_name") or name).strip()
            if not name and not canonical:
                continue
            uid_raw = item.get("uid")
            try:
                uid_val = int(uid_raw) if uid_raw is not None and not isinstance(uid_raw, bool) else None
            except (TypeError, ValueError):
                uid_val = None
            out.append(
                {
                    "uid": uid_val,
                    "name": name or canonical,
                    "canonical_name": canonical or name,
                    "elite": bool(item.get("elite", False)),
                    "equips": _normalize_equips(
                        item.get("equips") if "equips" in item else item.get("items")
                    ),
                }
            )
        else:
            spec = getattr(item, "spec", None)
            nm = str(getattr(spec, "name", "") or getattr(item, "name", "") or "").strip()
            if not nm:
                continue
            eqs: list[dict[str, Any]] = []
            for eq in getattr(item, "equips", ()) or ():
                eq_spec = getattr(eq, "spec", None)
                eq_nm = str(getattr(eq_spec, "name", "") or getattr(eq, "name", "") or "").strip()
                if eq_nm:
                    eqs.append({"name": eq_nm, "elite": bool(getattr(eq, "elite", False))})
            out.append(
                {
                    "uid": None,
                    "name": nm,
                    "canonical_name": nm,
                    "elite": bool(getattr(item, "elite", False)),
                    "equips": eqs,
                }
            )
    return out


def _normalize_wave_enemies(raw: Sequence[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        eid = str(item.get("id") or item.get("enemy") or item.get("enemyKey") or "").strip()
        try:
            cnt = int(item.get("count") or 0)
        except (TypeError, ValueError):
            continue
        if not eid or cnt <= 0:
            continue
        row: dict[str, Any] = {"id": eid, "count": cnt}
        if item.get("extra"):
            row["extra"] = True
        out.append(row)
    return out


def _resolve_stacking_data_root(asset_root: Path | str | None = None) -> Path | None:
    candidates: list[Path] = []
    if asset_root is not None:
        p = Path(asset_root)
        candidates.append(p / "data" if (p / "data").is_dir() else p)
    candidates.extend(
        [
            _MAA_ROOT / "models" / "uabq_gf_split" / "data",
            _MAA_ROOT / "models" / "alphaark_v040" / "data",
            _MAA_ROOT / "models" / "alphaark" / "data",
            _MAA_ROOT / "models" / "metav3_split_d2" / "data",
            _MAA_ROOT / "models" / "unified_metav3" / "data",
            _RL_DIR / "data",
        ]
    )
    for cand in candidates:
        try:
            if (cand / "chess.json").is_file() and (cand / "bonds.json").is_file():
                return cand
        except OSError:
            continue
    return None


def _resolve_boss_name(boss_id: str, *, asset_root: Path | str | None = None) -> str:
    clean = str(boss_id or "").strip()
    if not clean:
        return ""
    candidates: list[Path] = []
    if asset_root is not None:
        p = Path(asset_root)
        candidates.append(p / "data" / "bosses.json")
    candidates.extend(
        [
            _MAA_ROOT / "models" / "uabq_gf_split" / "data" / "bosses.json",
            _MAA_ROOT / "models" / "alphaark_v040" / "data" / "bosses.json",
            _MAA_ROOT / "models" / "unified_metav3" / "data" / "bosses.json",
        ]
    )
    with _BOSS_CACHE_LOCK:
        for path in candidates:
            key = str(path)
            table = _BOSS_NAME_CACHE.get(key)
            if table is None:
                table = {}
                try:
                    if path.is_file():
                        raw = json.loads(path.read_text(encoding="utf-8"))
                        if isinstance(raw, Mapping):
                            for bid, info in raw.items():
                                if isinstance(info, Mapping) and info.get("name"):
                                    table[str(bid)] = str(info["name"])
                                    ek = str(info.get("enemyKey") or "").strip()
                                    if ek:
                                        table.setdefault(ek, str(info["name"]))
                except (OSError, ValueError, TypeError):
                    table = {}
                _BOSS_NAME_CACHE[key] = table
            if clean in table:
                return table[clean]
    return clean


def _fallback_review_store_path() -> Path:
    return Path(tempfile.gettempdir()) / FALLBACK_STORE_DIRNAME / STORE_FILENAME


def resolve_review_store_path(base_root: Path | None = None) -> Path:
    """解析摆位复盘 JSONL 主路径（默认 stronghold_maa/debug/layout_reviews/history.jsonl）。"""
    root = Path(base_root) if base_root is not None else _MAA_ROOT
    return root / "debug" / "layout_reviews" / STORE_FILENAME


def _probe_dir_writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
        with open(probe, "wb") as fh:
            fh.write(b"")
        try:
            probe.unlink()
        except OSError:
            pass
        return True
    except (PermissionError, OSError):
        return False


def _next_record_seq() -> int:
    global _RECORD_SEQ
    with _SESSION_LOCK:
        _RECORD_SEQ += 1
        return _RECORD_SEQ


def _resolve_match_id(brain: Any, q: Mapping[str, Any], round_num: int) -> str:
    explicit = (
        q.get("match_id")
        or (getattr(brain, "_layout_live_context", None) or {}).get("match_id")
        or getattr(brain, "_layout_review_match_id", None)
        or getattr(brain, "match_id", None)
    )
    if explicit:
        return str(explicit).strip()

    epoch = q.get("match_epoch")
    if epoch is None:
        epoch = (getattr(brain, "_layout_live_context", None) or {}).get("match_epoch")

    bid = id(brain)
    now_tag = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    with _SESSION_LOCK:
        state = _BRAIN_MATCH_STATE.get(bid)
        need_new = state is None
        if state is not None:
            if epoch is not None and state.get("epoch") != epoch:
                need_new = True
            elif epoch is None and round_num < int(state.get("last_round", 0)):
                need_new = True
        if need_new:
            seq = _RECORD_SEQ + 1
            suffix = f"e{epoch}" if epoch is not None else f"s{seq}"
            match_id = f"match_{now_tag}_{suffix}"
            state = {"match_id": match_id, "epoch": epoch, "last_round": round_num}
            _BRAIN_MATCH_STATE[bid] = state
            try:
                _BRAIN_FINALIZERS[bid] = weakref.finalize(
                    brain,
                    lambda key=bid: (_BRAIN_MATCH_STATE.pop(key, None), _BRAIN_FINALIZERS.pop(key, None)),
                )
            except TypeError:
                pass
        else:
            state["last_round"] = round_num
            if epoch is not None:
                state["epoch"] = epoch
        return str(state["match_id"])


def _normalize_run_mode(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in ("auto", "single", "dry"):
        return val
    if val in ("full_auto", "loop", "coop"):
        return "auto"
    if val in ("dry_run", "preview"):
        return "dry"
    return "auto"


# ---------------------------------------------------------------------------
# 反事实 LRU 缓存辅助
# ---------------------------------------------------------------------------


def clear_counterfactual_cache() -> None:
    with _CF_CACHE_LOCK:
        _COUNTERFACTUAL_CACHE.clear()


def get_cached_counterfactuals(record_id: str) -> dict[str, dict[str, Any]]:
    rid = str(record_id or "").strip()
    if not rid:
        return {}
    out: dict[str, dict[str, Any]] = {}
    with _CF_CACHE_LOCK:
        for (c_rid, c_uid, _c_seeds), val in _COUNTERFACTUAL_CACHE.items():
            if c_rid == rid:
                item = deepcopy(val)
                item["cached"] = True
                out[str(c_uid)] = item
    return out


def _attach_cached_counterfactuals(record: Mapping[str, Any]) -> dict[str, Any]:
    out = deepcopy(dict(record))
    rid = str(out.get("record_id") or "").strip()
    out["counterfactuals"] = get_cached_counterfactuals(rid) if rid else {}
    return out


# ---------------------------------------------------------------------------
# 持久化存储 LayoutReviewStore（跨进程安全 + ACL 自动降级）
# ---------------------------------------------------------------------------


def _record_summary(rec: Mapping[str, Any]) -> dict[str, Any]:
    summary = rec.get("summary") if isinstance(rec.get("summary"), Mapping) else {}
    return {
        "record_id": str(rec.get("record_id") or ""),
        "match_id": str(rec.get("match_id") or ""),
        "round": int(rec.get("round") or 0),
        "run_mode": str(rec.get("run_mode") or "auto"),
        "ts": float(rec.get("ts") or 0.0),
        "updated_at": str(rec.get("updated_at") or ""),
        "map_id": str(rec.get("map_id") or ""),
        "map_name": str(rec.get("map_name") or ""),
        "is_coop": bool(rec.get("is_coop", False)),
        "is_boss_wave": bool(rec.get("is_boss_wave", False)),
        "boss_id": str(rec.get("boss_id") or ""),
        "boss_name": str(rec.get("boss_name") or ""),
        "model_id": str(rec.get("model_id") or ""),
        "model_name": str(rec.get("model_name") or ""),
        "backend": str(summary.get("backend") or "nn_only"),
        "changed": bool(summary.get("changed", False)),
        "moved_count": int(summary.get("moved_count") or 0),
        "turned_count": int(summary.get("turned_count") or 0),
        "deployed_count": int(summary.get("deployed_count") or 0),
        "headline": str(summary.get("headline") or ""),
        "operator_count": len(rec.get("after_plan") or ()),
    }


def _build_match_groups(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for rec in records:
        mid = str(rec.get("match_id") or "")
        rnd = int(rec.get("round") or 0)
        ts = float(rec.get("ts") or 0.0)
        entry = groups.get(mid)
        if entry is None:
            entry = {
                "match_id": mid,
                "map_id": str(rec.get("map_id") or ""),
                "map_name": str(rec.get("map_name") or ""),
                "model_id": str(rec.get("model_id") or ""),
                "model_name": str(rec.get("model_name") or ""),
                "is_coop": bool(rec.get("is_coop", False)),
                "run_mode": str(rec.get("run_mode") or "auto"),
                "difficulty_mode": str(rec.get("difficulty_mode") or ""),
                "rounds_set": set(),
                "latest_round": rnd,
                "latest_record_id": str(rec.get("record_id") or ""),
                "latest_ts": ts,
                "updated_at": str(rec.get("updated_at") or ""),
            }
            groups[mid] = entry
        if rnd > 0:
            entry["rounds_set"].add(rnd)
        if ts >= entry["latest_ts"]:
            entry["latest_ts"] = ts
            entry["latest_round"] = rnd
            entry["latest_record_id"] = str(rec.get("record_id") or "")
            entry["updated_at"] = str(rec.get("updated_at") or "")
            if rec.get("map_id"):
                entry["map_id"] = str(rec.get("map_id"))
            if rec.get("map_name"):
                entry["map_name"] = str(rec.get("map_name"))
            if rec.get("model_id"):
                entry["model_id"] = str(rec.get("model_id"))
            if rec.get("model_name"):
                entry["model_name"] = str(rec.get("model_name"))
            entry["is_coop"] = bool(rec.get("is_coop", entry["is_coop"]))
            entry["run_mode"] = str(rec.get("run_mode") or entry["run_mode"])
            if rec.get("difficulty_mode"):
                entry["difficulty_mode"] = str(rec.get("difficulty_mode"))

    out: list[dict[str, Any]] = []
    for entry in groups.values():
        rounds = sorted(entry.pop("rounds_set"))
        count = len(rounds)
        time_short = entry["updated_at"][-8:-3] if len(entry["updated_at"]) >= 8 else entry["updated_at"]
        map_disp = entry["map_name"] or entry["map_id"] or "未知地图"
        model_disp = entry["model_name"] or entry["model_id"] or "AI"
        rnd_span = f"R{rounds[0]}-R{rounds[-1]}" if len(rounds) >= 2 else (f"R{rounds[0]}" if rounds else "R?")
        label_parts = [p for p in (time_short, map_disp, model_disp, f"{rnd_span}（{count}回合）") if p]
        entry["rounds"] = rounds
        entry["count"] = count
        entry["round_count"] = count
        entry["min_round"] = rounds[0] if rounds else 0
        entry["max_round"] = rounds[-1] if rounds else entry["latest_round"]
        entry["label"] = " · ".join(label_parts)
        out.append(entry)

    out.sort(key=lambda item: (-float(item["latest_ts"]), str(item["match_id"])))
    return out


class LayoutReviewStore:
    """跨进程 JSONL 摆位复盘存储（原子写回、120 条上限裁剪、Windows ACL 自动降级 %TEMP%）。"""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        base_root: Path | str | None = None,
        max_records: int = DEFAULT_MAX_RECORDS,
        fallback_path: Path | str | None = None,
    ) -> None:
        if path is not None:
            self._primary_path = Path(path)
        else:
            root = Path(base_root) if base_root is not None else None
            self._primary_path = resolve_review_store_path(root)
        self._explicit_fallback = Path(fallback_path) if fallback_path is not None else None
        self._active_path: Path = self._primary_path
        self._using_fallback: bool = False
        self.max_records: int = max(1, int(max_records))
        self._lock = threading.RLock()

    @property
    def fallback_path(self) -> Path:
        return self._explicit_fallback if self._explicit_fallback is not None else _fallback_review_store_path()

    @property
    def path(self) -> Path:
        return self._active_path

    def _switch_to_fallback(self) -> Path:
        fb = self.fallback_path
        self._active_path = fb
        self._using_fallback = True
        return fb

    @contextmanager
    def _file_lock(self, timeout: float = 0.8):
        """Best-effort inter-process file lock around read-modify-write."""
        lock_path = self._active_path.with_suffix(self._active_path.suffix + ".lock")
        fh = None
        locked = False
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a+b")
            deadline = time.monotonic() + max(0.05, float(timeout))
            while True:
                try:
                    if os.name == "nt":
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.015)
        except OSError:
            pass
        try:
            yield
        finally:
            if fh is not None:
                if locked:
                    try:
                        if os.name == "nt":
                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    fh.close()
                except OSError:
                    pass

    def _read_jsonl_file(self, target: Path) -> list[dict[str, Any]]:
        if not target.is_file():
            return []
        text = ""
        for attempt in range(4):
            try:
                text = target.read_text(encoding="utf-8")
                break
            except PermissionError:
                if attempt >= 3:
                    raise
                time.sleep(0.015 * (attempt + 1))
        records: list[dict[str, Any]] = []
        for line in text.splitlines():
            clean = line.strip()
            if not clean:
                continue
            try:
                obj = json.loads(clean)
            except ValueError:
                continue
            if isinstance(obj, dict):
                records.append(obj)
        return records

    def _read_records_unlocked(self) -> list[dict[str, Any]]:
        if self._using_fallback:
            try:
                return self._read_jsonl_file(self._active_path)
            except (PermissionError, OSError):
                return []
        try:
            if self._primary_path.is_file():
                return self._read_jsonl_file(self._primary_path)
        except (PermissionError, OSError):
            # Only switch permanently to %TEMP% fallback when the primary directory
            # itself is not writable (ACL denial), not on a transient sharing lock.
            if not _probe_dir_writable(self._primary_path.parent):
                fb = self._switch_to_fallback()
                try:
                    return self._read_jsonl_file(fb)
                except (PermissionError, OSError):
                    return []
            return []
        # 主文件尚不存在时，仅在主目录本身不可写（ACL 拒绝）且降级文件存在时自动对齐降级路径
        fb = self.fallback_path
        if fb.is_file() and not _probe_dir_writable(self._primary_path.parent):
            self._switch_to_fallback()
            try:
                return self._read_jsonl_file(fb)
            except (PermissionError, OSError):
                return []
        return []

    def _atomic_write_file(self, target: Path, payload: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_name = f".{target.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp_path = target.parent / tmp_name
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
            last_err: OSError | None = None
            for attempt in range(8):
                try:
                    os.replace(tmp_path, target)
                    return
                except PermissionError as exc:
                    last_err = exc
                    if not target.exists() or attempt >= 7:
                        raise
                    time.sleep(0.015 * (attempt + 1))
            if last_err is not None:
                raise last_err
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def _write_records_unlocked(self, records: Sequence[Mapping[str, Any]]) -> None:
        lines = [
            json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
            for rec in records
        ]
        payload = ("\n".join(lines) + "\n") if lines else ""
        try:
            self._atomic_write_file(self._active_path, payload)
        except (PermissionError, OSError):
            if self._using_fallback:
                raise
            # Never split-brain to %TEMP% on a transient Windows sharing violation when
            # the primary directory is still writable.
            if _probe_dir_writable(self._primary_path.parent):
                raise
            fb = self._switch_to_fallback()
            self._atomic_write_file(fb, payload)

    def append_or_upsert(self, record: dict[str, Any]) -> dict[str, Any]:
        """按 (match_id, round, run_mode) 覆盖聚合写入并自动裁剪至最新 max_records 条。"""
        if not isinstance(record, Mapping):
            raise ValueError("record 必须为字典")
        clean = deepcopy(dict(record))
        now = float(clean.get("ts") or time.time())
        clean["ts"] = now
        if not clean.get("updated_at"):
            clean["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        clean["match_id"] = str(clean.get("match_id") or "default_match")
        clean["round"] = int(clean.get("round") or 1)
        clean["run_mode"] = _normalize_run_mode(clean.get("run_mode"))
        if not clean.get("record_id"):
            clean["record_id"] = f"{clean['match_id']}_r{clean['round']}_{_next_record_seq()}"

        upsert_key = (clean["match_id"], clean["round"], clean["run_mode"])
        with self._lock, self._file_lock():
            existing = self._read_records_unlocked()
            kept = [
                item
                for item in existing
                if (
                    str(item.get("match_id") or ""),
                    int(item.get("round") or 0),
                    _normalize_run_mode(item.get("run_mode")),
                )
                != upsert_key
            ]
            kept.append(clean)
            if len(kept) > self.max_records:
                kept = kept[-self.max_records :]
            self._write_records_unlocked(kept)
            return deepcopy(clean)

    def list_history(
        self,
        *,
        limit: int = 60,
        match_id: str | None = None,
    ) -> dict[str, Any]:
        """返回对局分组、回合概要列表（最新优先）、最新一条完整记录与当前存储路径。"""
        lim = max(1, int(limit or 60))
        with self._lock:
            records = self._read_records_unlocked()
            store_path_str = str(self._active_path)
        matches = _build_match_groups(records)
        filter_mid = str(match_id).strip() if match_id else None
        filtered = (
            [r for r in records if str(r.get("match_id") or "") == filter_mid]
            if filter_mid
            else list(records)
        )
        latest = _attach_cached_counterfactuals(filtered[-1]) if filtered else None
        summaries = [_record_summary(r) for r in reversed(filtered)][:lim]
        return {
            "matches": matches,
            "records": summaries,
            "latest": latest,
            "store_path": store_path_str,
        }

    def get_detail(self, record_id: str) -> dict[str, Any] | None:
        rid = str(record_id or "").strip()
        if not rid:
            return None
        with self._lock:
            records = self._read_records_unlocked()
        for rec in reversed(records):
            if str(rec.get("record_id") or "") == rid:
                return _attach_cached_counterfactuals(rec)
        return None

    def clear(self) -> int:
        with self._lock, self._file_lock():
            existing = self._read_records_unlocked()
            count = len(existing)
            if count > 0 or self._active_path.exists():
                self._write_records_unlocked([])
        clear_counterfactual_cache()
        return count


def _get_default_store() -> LayoutReviewStore:
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = LayoutReviewStore()
    return _DEFAULT_STORE


# ---------------------------------------------------------------------------
# 后端指标严格单位分离与汇总
# ---------------------------------------------------------------------------


def _extract_backend_metrics(
    backend: str,
    sim_rerank: Mapping[str, Any] | None,
    reply: Mapping[str, Any] | None,
    *,
    is_boss_wave: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int | None, int | None, str]:
    """严格按引擎口径提取 before_metrics / after_metrics，绝不混用单位或虚构胜率。"""
    sr = sim_rerank if isinstance(sim_rerank, Mapping) else {}
    rep = reply if isinstance(reply, Mapping) else {}
    prep_note = str(rep.get("prep_note") or "")
    evals: int | None = None
    elapsed_ms: int | None = None

    raw_evals = sr.get("total_evals")
    if isinstance(raw_evals, int) and not isinstance(raw_evals, bool) and raw_evals >= 0:
        evals = raw_evals
    raw_ms = sr.get("elapsed_ms")
    if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool) and math.isfinite(float(raw_ms)):
        elapsed_ms = max(0, int(round(float(raw_ms))))

    if backend == "nn_only":
        return None, None, evals, elapsed_ms, prep_note

    if backend == "rust":
        search = sr.get("search") if isinstance(sr.get("search"), Mapping) else {}
        if not search:
            return None, None, evals, elapsed_ms, prep_note
        rust_mode = str(sr.get("mode") or rep.get("mode") or "")
        is_solo_boss = rust_mode == "solo_boss"
        is_team_boss = rust_mode == "team_boss" or (
            not rust_mode and "kill" in search and "damage" in search
        )
        w0, w1 = _pair_values(search, "win")
        if w0 is None and w1 is None:
            w0, w1 = _pair_values(search, "kill")
        l0, l1 = _pair_values(search, "leaks")
        lp0, lp1 = (None, None) if is_solo_boss else _pair_values(search, "lp")
        d0, d1 = _pair_values(search, "damage")
        ly0, ly1 = _pair_values(search, "layers")
        if is_team_boss:
            b_pct0, b_pct1 = None, None
            ds0 = round(max(0.0, d0), 4) if d0 is not None else None
            ds1 = round(max(0.0, d1), 4) if d1 is not None else None
        else:
            b_pct0 = round(max(0.0, 1.0 - d0), 4) if d0 is not None else None
            b_pct1 = round(max(0.0, 1.0 - d1), 4) if d1 is not None else None
            ds0, ds1 = None, None
        unite_through = (search.get("unite") or {}).get("through") if isinstance(search.get("unite"), Mapping) else None
        u0, u1 = (
            (_finite_float(unite_through[0]), _finite_float(unite_through[1]))
            if isinstance(unite_through, (list, tuple)) and len(unite_through) >= 2
            else (None, None)
        )
        before_m: dict[str, Any] = {
            "unit_system": "rust",
            "win_prob": round(w0, 4) if w0 is not None else None,
            "expected_leaks": round(l0, 4) if l0 is not None else None,
            "expected_hp_loss": round(lp0, 2) if lp0 is not None else None,
            "boss_hp_remaining": None,
            "boss_hp_pct": b_pct0,
            "boss_damage_share": ds0,
            "stack_score": None,
            "rust_layers": round(ly0, 2) if ly0 is not None else None,
        }
        after_m: dict[str, Any] = {
            "unit_system": "rust",
            "win_prob": round(w1, 4) if w1 is not None else None,
            "expected_leaks": round(l1, 4) if l1 is not None else None,
            "expected_hp_loss": round(lp1, 2) if lp1 is not None else None,
            "boss_hp_remaining": None,
            "boss_hp_pct": b_pct1,
            "boss_damage_share": ds1,
            "stack_score": None,
            "rust_layers": round(ly1, 2) if ly1 is not None else None,
        }
        if u0 is not None or u1 is not None:
            before_m["unite_through"] = round(u0, 4) if u0 is not None else None
            after_m["unite_through"] = round(u1, 4) if u1 is not None else None
        return before_m, after_m, evals, elapsed_ms, prep_note

    if backend in ("python", "python_fallback"):
        b_raw = sr.get("current") if isinstance(sr.get("current"), Mapping) else sr.get("original")
        a_raw = sr.get("picked")
        if not isinstance(b_raw, Mapping) and not isinstance(a_raw, Mapping):
            return None, None, evals, elapsed_ms, prep_note

        def _py_norm(src: Mapping[str, Any] | None) -> dict[str, Any] | None:
            if not isinstance(src, Mapping):
                return None
            wp = _finite_float(src.get("win_prob"))
            lk = _finite_float(src.get("expected_leaks"))
            hp_l = _finite_float(src.get("expected_hp_loss"))
            bhp = _finite_float(src.get("boss_hp_remaining"))
            if bhp is not None and not is_boss_wave and bhp <= 0.0:
                bhp = None
            st = _finite_float(src.get("stack_score"))
            return {
                "unit_system": "python",
                "win_prob": round(wp, 4) if wp is not None else None,
                "expected_leaks": round(lk, 4) if lk is not None else None,
                "expected_hp_loss": round(hp_l, 2) if hp_l is not None else None,
                "boss_hp_remaining": round(max(0.0, bhp), 2) if bhp is not None else None,
                "boss_hp_pct": None,
                "stack_score": round(st, 2) if st is not None else None,
                "rust_layers": None,
            }

        return _py_norm(b_raw), _py_norm(a_raw), evals, elapsed_ms, prep_note

    if backend == "v040_native":
        # 0.4.0 原生试打/搜索若未给出明确的 [before, after] 数值对，严禁虚构胜率
        search = rep.get("search") if isinstance(rep.get("search"), Mapping) else {}
        trial = rep.get("trial") if isinstance(rep.get("trial"), Mapping) else {}
        fights = 0
        for part in (trial, search):
            f_val = part.get("fights")
            if isinstance(f_val, int) and not isinstance(f_val, bool) and f_val > 0:
                fights += f_val
        if fights > 0 and evals is None:
            evals = fights
        has_pair = any(
            isinstance(search.get(k), (list, tuple)) and len(search.get(k)) >= 2
            for k in ("win", "kill", "leaks", "lp", "damage", "layers")
        )
        if not has_pair:
            return None, None, evals, elapsed_ms, prep_note
        rust_mode = str(sr.get("mode") or rep.get("mode") or "")
        is_solo_boss = rust_mode == "solo_boss"
        is_team_boss = rust_mode == "team_boss" or (
            not rust_mode and "kill" in search and "damage" in search
        )
        w0, w1 = _pair_values(search, "win")
        if w0 is None and w1 is None:
            w0, w1 = _pair_values(search, "kill")
        l0, l1 = _pair_values(search, "leaks")
        lp0, lp1 = (None, None) if is_solo_boss else _pair_values(search, "lp")
        d0, d1 = _pair_values(search, "damage")
        ly0, ly1 = _pair_values(search, "layers")
        before_v = {
            "unit_system": "rust",
            "win_prob": round(w0, 4) if w0 is not None else None,
            "expected_leaks": round(l0, 4) if l0 is not None else None,
            "expected_hp_loss": round(lp0, 2) if lp0 is not None else None,
            "boss_hp_remaining": None,
            "boss_hp_pct": None if is_team_boss else (round(max(0.0, 1.0 - d0), 4) if d0 is not None else None),
            "boss_damage_share": (round(max(0.0, d0), 4) if d0 is not None else None) if is_team_boss else None,
            "stack_score": None,
            "rust_layers": round(ly0, 2) if ly0 is not None else None,
        }
        after_v = {
            "unit_system": "rust",
            "win_prob": round(w1, 4) if w1 is not None else None,
            "expected_leaks": round(l1, 4) if l1 is not None else None,
            "expected_hp_loss": round(lp1, 2) if lp1 is not None else None,
            "boss_hp_remaining": None,
            "boss_hp_pct": None if is_team_boss else (round(max(0.0, 1.0 - d1), 4) if d1 is not None else None),
            "boss_damage_share": (round(max(0.0, d1), 4) if d1 is not None else None) if is_team_boss else None,
            "stack_score": None,
            "rust_layers": round(ly1, 2) if ly1 is not None else None,
        }
        return before_v, after_v, evals, elapsed_ms, prep_note

    return None, None, evals, elapsed_ms, prep_note


def _normalize_python_candidate_metrics(raw: Any, *, is_boss_wave: bool = False) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping) or not raw:
        return None
    wp = _finite_float(raw.get("win_prob"))
    lk = _finite_float(raw.get("expected_leaks"))
    hp_l = _finite_float(raw.get("expected_hp_loss"))
    bhp = _finite_float(raw.get("boss_hp_remaining"))
    if bhp is not None and not is_boss_wave and bhp <= 0.0:
        bhp = None
    st = _finite_float(raw.get("stack_score"))
    if wp is None and lk is None and hp_l is None and bhp is None and st is None:
        return None
    return {
        "unit_system": "python",
        "win_prob": round(wp, 4) if wp is not None else None,
        "expected_leaks": round(lk, 4) if lk is not None else None,
        "expected_hp_loss": round(hp_l, 2) if hp_l is not None else None,
        "boss_hp_remaining": round(max(0.0, bhp), 2) if bhp is not None else None,
        "boss_hp_pct": None,
        "stack_score": round(st, 2) if st is not None else None,
        "rust_layers": None,
    }


def _plan_signature(rows: Sequence[Mapping[str, Any]]) -> tuple[tuple[int, int, int, str], ...]:
    sig: list[tuple[int, int, int, str]] = []
    for row in rows:
        uid = int(row["uid"])
        if "cell" in row and isinstance(row["cell"], (list, tuple)) and len(row["cell"]) >= 2:
            col, r_idx = int(row["cell"][0]), int(row["cell"][1])
        else:
            col, r_idx = int(row["col"]), int(row["row"])
        face = _normalize_facing(row.get("dir"))
        sig.append((uid, col, r_idx, face))
    sig.sort()
    return tuple(sig)


def _normalize_plan_entry(
    raw: Mapping[str, Any],
    *,
    tile_map: Mapping[tuple[int, int], Mapping[str, Any]],
    fallback_by_uid: Mapping[int, Mapping[str, Any]] | None = None,
    compute_range_fn: Any = None,
) -> dict[str, Any]:
    uid = int(raw["uid"])
    ref = (fallback_by_uid or {}).get(uid) or {}
    if "cell" in raw and isinstance(raw["cell"], (list, tuple)) and len(raw["cell"]) >= 2:
        col, row = int(raw["cell"][0]), int(raw["cell"][1])
    else:
        col, row = int(raw.get("col", ref.get("col", 0))), int(raw.get("row", ref.get("row", 0)))
    face = _normalize_facing(raw.get("dir", ref.get("dir", "right")))
    tile = tile_map.get((col, row)) or {}
    name = str(raw.get("name") or ref.get("name") or f"干员#{uid}")
    canonical = str(raw.get("canonical_name") or ref.get("canonical_name") or name)
    is_high = bool(raw["is_high"]) if "is_high" in raw else bool(tile.get("is_high", ref.get("is_high", False)))
    is_melee = bool(raw.get("is_melee", ref.get("is_melee", not is_high)))
    is_healer = bool(raw.get("is_healer", ref.get("is_healer", False)))
    anti_air = bool(raw.get("anti_air", ref.get("anti_air", False)))
    profession = str(raw.get("profession") or ref.get("profession") or "")
    if not is_healer and profession.upper() == "MEDIC":
        is_healer = True
    try:
        block = int(raw.get("block", ref.get("block", 0 if not is_melee else 1)))
    except (TypeError, ValueError):
        block = 1 if is_melee else 0
    elite = bool(raw.get("elite", ref.get("elite", False)))
    equips = _normalize_equips(
        raw.get("equips")
        if "equips" in raw
        else (raw.get("items") if "items" in raw else ref.get("equips"))
    )

    if "attack_cells" in raw and raw.get("attack_cells") is not None:
        atk_cells = _normalize_cells(raw.get("attack_cells"))
        sk_cells = _normalize_cells(raw.get("skill_attack_cells"))
    elif callable(compute_range_fn):
        atk_cells, sk_cells = compute_range_fn(uid, canonical, elite, col, row, face)
    elif ref and int(ref.get("col", -99)) == col and int(ref.get("row", -99)) == row and _normalize_facing(ref.get("dir")) == face:
        atk_cells = _normalize_cells(ref.get("attack_cells"))
        sk_cells = _normalize_cells(ref.get("skill_attack_cells"))
    else:
        atk_cells = [[col, row]]
        sk_cells = []

    out = {
        "uid": uid,
        "name": name,
        "canonical_name": canonical,
        "char_id": str(raw.get("char_id") or ref.get("char_id") or ""),
        "col": col,
        "row": row,
        "dir": face,
        "elite": elite,
        "equips": equips,
        "is_high": is_high,
        "is_melee": is_melee,
        "is_healer": is_healer,
        "anti_air": anti_air,
        "profession": profession,
        "block": block,
        "attack_cells": atk_cells,
        "skill_attack_cells": sk_cells,
    }
    for extra_key in ("newly_fielded", "deferred_staging", "delta_kind", "prev_cell", "prev_dir"):
        if extra_key in raw:
            out[extra_key] = deepcopy(raw[extra_key])
    return out


# ---------------------------------------------------------------------------
# 纯事实规则翻译器 translate_layout_record
# ---------------------------------------------------------------------------


def _static_stack_details_for_record(record: Mapping[str, Any]) -> tuple[str, ...]:
    rnd = int(record.get("round") or 1)
    if rnd >= 15:
        return ()
    after_plan = record.get("after_plan") or ()
    if not after_plan:
        return ()
    data_root = _resolve_stacking_data_root()
    if data_root is None:
        return ()
    plan_rows = []
    placed_stubs = []
    for row in after_plan:
        if not isinstance(row, Mapping):
            continue
        col = int(row.get("col") or 0)
        r_idx = int(row.get("row") or 0)
        face = _normalize_facing(row.get("dir"))
        plan_rows.append({"uid": int(row["uid"]), "cell": [col, r_idx], "dir": face})
        atk_set = frozenset((int(c[0]), int(c[1])) for c in (row.get("attack_cells") or ()) if len(c) >= 2)
        unit_stub = SimpleNamespace(
            name=str(row.get("canonical_name") or row.get("name") or ""),
            elite=bool(row.get("elite", False)),
            all_covenants=(),
            covenants=(),
        )
        placed_stubs.append(
            SimpleNamespace(
                unit=unit_stub,
                col=col,
                row=r_idx,
                facing=face,
                attack_cells=atk_set,
            )
        )
    if not placed_stubs:
        return ()
    try:
        info = evaluate_positional_stacking(
            plan_rows,
            placed_stubs,
            SimpleNamespace(round_num=rnd),
            {"round": rnd, "bench": record.get("bench") or ()},
            data_root=data_root,
            round_num=rnd,
        )
        return tuple(str(x) for x in (info.get("details") or ()) if str(x).strip())
    except Exception:
        return ()


def _format_global_sim_delta_text(
    backend: str,
    before_m: Mapping[str, Any] | None,
    after_m: Mapping[str, Any] | None,
    *,
    is_boss_wave: bool = False,
) -> str:
    if not isinstance(before_m, Mapping) or not isinstance(after_m, Mapping):
        return ""
    parts: list[str] = []
    w0, w1 = _finite_float(before_m.get("win_prob")), _finite_float(after_m.get("win_prob"))
    if w0 is not None and w1 is not None:
        if abs(w1 - w0) >= 0.005:
            parts.append(f"胜率 {w0:.0%} → {w1:.0%}")
        else:
            parts.append(f"胜率 {w1:.0%}")
    l0, l1 = _finite_float(before_m.get("expected_leaks")), _finite_float(after_m.get("expected_leaks"))
    if l0 is not None and l1 is not None and (abs(l1 - l0) >= 0.05 or l1 > 0.0):
        parts.append(f"漏怪 {l0:.2f} → {l1:.2f}" if abs(l1 - l0) >= 0.05 else f"漏怪 {l1:.2f}")
    if backend in ("rust", "v040_prepfin"):
        ds0, ds1 = _finite_float(before_m.get("boss_damage_share")), _finite_float(after_m.get("boss_damage_share"))
        if ds0 is not None and ds1 is not None and (is_boss_wave or abs(ds1 - ds0) >= 0.01):
            parts.append(f"本席首领伤害占比 {ds0:.0%} → {ds1:.0%}")
        else:
            bp0, bp1 = _finite_float(before_m.get("boss_hp_pct")), _finite_float(after_m.get("boss_hp_pct"))
            if bp0 is not None and bp1 is not None and (is_boss_wave or abs(bp1 - bp0) >= 0.01):
                parts.append(f"首领剩血 {bp0:.0%} → {bp1:.0%}")
        rl0, rl1 = _finite_float(before_m.get("rust_layers")), _finite_float(after_m.get("rust_layers"))
        if rl0 is not None and rl1 is not None and abs(rl1 - rl0) >= 0.1:
            parts.append(f"叠层估值 {rl0:.1f} → {rl1:.1f}")
    elif backend in ("python", "python_fallback"):
        bh0, bh1 = _finite_float(before_m.get("boss_hp_remaining")), _finite_float(after_m.get("boss_hp_remaining"))
        if bh0 is not None and bh1 is not None and (is_boss_wave or bh0 > 0.0 or bh1 > 0.0):
            if abs(bh1 - bh0) >= 1.0:
                parts.append(f"首领剩血 {bh0:.0f} → {bh1:.0f}")
        st0, st1 = _finite_float(before_m.get("stack_score")), _finite_float(after_m.get("stack_score"))
        if st0 is not None and st1 is not None and abs(st1 - st0) >= 0.1:
            parts.append(f"叠层分 {st0:.1f} → {st1:.1f}")
    return "，".join(parts)


def _build_headline_and_factors(
    record: Mapping[str, Any],
    summary: Mapping[str, Any],
) -> tuple[str, list[str]]:
    backend = str(summary.get("backend") or "nn_only")
    backend_label = BACKEND_LABELS.get(backend, backend)
    changed = bool(summary.get("changed", False))
    moved = int(summary.get("moved_count") or 0)
    turned = int(summary.get("turned_count") or 0)
    deployed = int(summary.get("deployed_count") or 0)
    before_m = summary.get("before_metrics") if isinstance(summary.get("before_metrics"), Mapping) else None
    after_m = summary.get("after_metrics") if isinstance(summary.get("after_metrics"), Mapping) else None
    is_boss_wave = bool(record.get("is_boss_wave", False))
    rnd = int(record.get("round") or 1)
    hp = int(record.get("hp") if record.get("hp") is not None else 25)
    pref = normalize_battle_sim_preference(record.get("preference"))
    repo_mode = normalize_layout_reposition_mode(record.get("reposition_mode"))
    prep_note = str(summary.get("prep_note") or "")
    uabq_diag = summary.get("uabq_diag") if isinstance(summary.get("uabq_diag"), Mapping) else {}

    change_bits: list[str] = []
    if moved > 0:
        change_bits.append(f"挪位 {moved} 人")
    if turned > 0:
        change_bits.append(f"转向 {turned} 人")
    if deployed > 0:
        change_bits.append(f"新上场 {deployed} 人")
    change_desc = "、".join(change_bits) if change_bits else "维持当前原阵"

    if backend == "nn_only":
        if changed:
            headline = f"纯神经网络直出（未运行战斗推演）：{change_desc}"
        else:
            headline = "纯神经网络直出（未运行战斗推演）：维持当前原阵"
    elif backend == "v040_native":
        sim_delta = _format_global_sim_delta_text("rust", before_m, after_m, is_boss_wave=is_boss_wave)
        if sim_delta:
            headline = f"0.4.0 原生试打/搜索：{change_desc}（{sim_delta}）"
        elif prep_note:
            headline = f"{prep_note}；{change_desc}"
        else:
            headline = f"0.4.0 原生摆位：{change_desc}"
    else:
        sim_delta = _format_global_sim_delta_text(backend, before_m, after_m, is_boss_wave=is_boss_wave)
        if changed:
            headline = f"{backend_label}切换阵型（{change_desc}）" + (f"：{sim_delta}" if sim_delta else "")
        else:
            headline = f"{backend_label}评估后维持原阵（防抖/换位门槛未触发）" + (f"：{sim_delta}" if sim_delta else "")

    factors: list[str] = []
    if backend == "rust":
        factors.append("Rust 4线程真战推演")
    elif backend == "python":
        factors.append("Python 本地战斗推演")
    elif backend == "python_fallback":
        factors.append("Rust 不可用回退 Python")
    elif backend == "v040_native":
        factors.append("0.4.0 原生试打/搜索")
    else:
        factors.append("纯神经网络直出（未运行推演）")

    if is_boss_wave or summary.get("boss_deep_search"):
        boss_nm = str(record.get("boss_name") or record.get("boss_id") or "")
        factors.append(f"Boss 深搜（{boss_nm}）" if boss_nm else "Boss 深搜")
    if hp <= 8 or str(uabq_diag.get("safety_profile") or "").lower() == "safe" or uabq_diag.get("emergency_safe"):
        factors.append("低血保命")
    if not changed and backend != "nn_only":
        factors.append("防抖维持原位")
    if repo_mode == "high_round_free" and (rnd >= 10 or is_boss_wave):
        factors.append("R10+ 零换位惩罚")
    elif repo_mode == "free":
        factors.append("自由换位模式")
    elif repo_mode == "stable" and not changed:
        factors.append("稳定低换位惩罚")
    if backend != "nn_only":
        pref_label = PREFERENCE_LABELS.get(pref, "")
        if pref_label and len(factors) < 5:
            factors.append(pref_label)
    if summary.get("siracusa_front_moved") and len(factors) < 5:
        factors.append("叙拉古前排微调")

    # 保持 2 到 5 条去重因素标签
    dedup_factors = list(dict.fromkeys(factors))
    if len(dedup_factors) < 2:
        dedup_factors.append("全阵调整" if changed else "保持原位")
    return headline, dedup_factors[:5]


def translate_layout_record(
    record: dict[str, Any],
    *,
    route_cells: set[tuple[int, int]] | None = None,
    stack_details: Sequence[str] = (),
) -> dict[str, Any]:
    """纯事实规则翻译器：为每个干员生成 2 到 4 条事实理由，并完善回合总评与决策因素。"""
    tiles = record.get("tiles") or ()
    tile_map: dict[tuple[int, int], Mapping[str, Any]] = {}
    inferred_route: set[tuple[int, int]] = set()
    for t in tiles:
        if not isinstance(t, Mapping):
            continue
        cell = (int(t.get("col") or 0), int(t.get("row") or 0))
        tile_map[cell] = t
        if t.get("on_route"):
            inferred_route.add(cell)
    eff_route = set(route_cells) if route_cells is not None else inferred_route

    before_plan = list(record.get("before_plan") or ())
    after_plan = list(record.get("after_plan") or ())
    before_by_uid: dict[int, Mapping[str, Any]] = {
        int(row["uid"]): row for row in before_plan if isinstance(row, Mapping) and "uid" in row
    }

    summary = dict(record.get("summary") or {})
    backend = str(summary.get("backend") or "nn_only")
    backend_label = BACKEND_LABELS.get(backend, backend)
    before_m = summary.get("before_metrics") if isinstance(summary.get("before_metrics"), Mapping) else None
    after_m = summary.get("after_metrics") if isinstance(summary.get("after_metrics"), Mapping) else None
    is_boss_wave = bool(record.get("is_boss_wave", False))

    # 收集叠层特质明细（显式传入 > 记录自带 > 零模拟轻量静态规则）
    eff_stack_details: list[str] = [str(x).strip() for x in stack_details if str(x).strip()]
    if not eff_stack_details:
        for item in (record.get("stack_details") or ()):
            s = str(item).strip()
            if s:
                eff_stack_details.append(s)
    if not eff_stack_details and int(record.get("round") or 1) < 15:
        eff_stack_details = list(_static_stack_details_for_record(record))
    record["stack_details"] = eff_stack_details

    # 统计变化并完善 delta_kind
    moved_count = 0
    turned_count = 0
    deployed_count = 0
    for op in after_plan:
        if not isinstance(op, dict):
            continue
        uid = int(op["uid"])
        c1, r1 = int(op["col"]), int(op["row"])
        d1 = _normalize_facing(op.get("dir"))
        op["dir"] = d1
        prev = before_by_uid.get(uid)
        newly_fielded = bool(op.get("newly_fielded", prev is None))
        if prev is not None:
            c0, r0 = int(prev["col"]), int(prev["row"])
            d0 = _normalize_facing(prev.get("dir"))
            op.setdefault("prev_cell", [c0, r0])
            op.setdefault("prev_dir", d0)
        else:
            op.setdefault("prev_cell", None)
            op.setdefault("prev_dir", None)
        op["newly_fielded"] = newly_fielded
        op["deferred_staging"] = bool(op.get("deferred_staging", False))

        if newly_fielded:
            delta_kind = "deployed"
            deployed_count += 1
        elif prev is not None:
            c0, r0 = int(prev["col"]), int(prev["row"])
            d0 = _normalize_facing(prev.get("dir"))
            moved_flag = (c1, r1) != (c0, r0)
            turned_flag = d1 != d0
            if moved_flag and turned_flag:
                delta_kind = "moved_and_turned"
                moved_count += 1
                turned_count += 1
            elif moved_flag:
                delta_kind = "moved"
                moved_count += 1
            elif turned_flag:
                delta_kind = "turned"
                turned_count += 1
            else:
                delta_kind = "unchanged"
        else:
            delta_kind = "deployed"
            deployed_count += 1
        op["delta_kind"] = delta_kind

    board_changed = bool(moved_count > 0 or turned_count > 0 or deployed_count > 0)
    summary["changed"] = board_changed
    summary["moved_count"] = moved_count
    summary["turned_count"] = turned_count
    summary["deployed_count"] = deployed_count
    summary["backend"] = backend
    summary["backend_label"] = backend_label

    headline, factors = _build_headline_and_factors(record, summary)
    summary["headline"] = headline
    summary["decision_factors"] = factors
    record["summary"] = summary

    # 预先建立阵上所有干员坐标索引（供医疗友军覆盖数统计）
    after_positions = {
        int(op["uid"]): (int(op["col"]), int(op["row"]))
        for op in after_plan
        if isinstance(op, Mapping) and "uid" in op
    }
    before_positions = {
        int(op["uid"]): (int(op["col"]), int(op["row"]))
        for op in before_plan
        if isinstance(op, Mapping) and "uid" in op
    }
    global_sim_delta = _format_global_sim_delta_text(backend, before_m, after_m, is_boss_wave=is_boss_wave)

    for op in after_plan:
        if not isinstance(op, dict):
            continue
        uid = int(op["uid"])
        name = str(op.get("name") or "")
        canonical = str(op.get("canonical_name") or name)
        c1, r1 = int(op["col"]), int(op["row"])
        d1 = _normalize_facing(op.get("dir"))
        d1_cn = FACING_CN.get(d1, d1)
        delta_kind = str(op.get("delta_kind") or "unchanged")
        prev = before_by_uid.get(uid)
        prev_cell = op.get("prev_cell")
        prev_dir = op.get("prev_dir")
        d0_cn = FACING_CN.get(str(prev_dir or ""), "")

        tile = tile_map.get((c1, r1)) or {}
        is_high = bool(op.get("is_high", tile.get("is_high", False)))
        is_sealed = bool(tile.get("is_sealed_ground", False))
        special = str(tile.get("special_terrain") or "")
        on_route = bool((c1, r1) in eff_route or tile.get("on_route", False))
        is_healer = bool(op.get("is_healer") or str(op.get("profession") or "").upper() == "MEDIC")
        block = int(op.get("block") or 0)

        atk_set = {(int(c[0]), int(c[1])) for c in (op.get("attack_cells") or ()) if len(c) >= 2}
        sk_set = {(int(c[0]), int(c[1])) for c in (op.get("skill_attack_cells") or ()) if len(c) >= 2}
        prev_atk_set = (
            {(int(c[0]), int(c[1])) for c in (prev.get("attack_cells") or ()) if len(c) >= 2}
            if prev is not None
            else set()
        )

        route_hits = len(atk_set & eff_route)
        skill_route_hits = len(sk_set & eff_route)
        prev_route_hits = len(prev_atk_set & eff_route) if prev is not None else None
        ally_hits = sum(1 for o_uid, pos in after_positions.items() if o_uid != uid and pos in atk_set)
        prev_ally_hits = (
            sum(1 for o_uid, pos in before_positions.items() if o_uid != uid and pos in prev_atk_set)
            if prev is not None
            else None
        )

        op["on_route"] = on_route
        op["route_hits"] = route_hits
        op["prev_route_hits"] = prev_route_hits
        op["ally_hits"] = ally_hits
        op["prev_ally_hits"] = prev_ally_hits

        reasons: list[dict[str, str]] = []

        # 1) 动作变化（必选第一条）
        if delta_kind == "deployed":
            if op.get("deferred_staging") and isinstance(prev_cell, (list, tuple)) and len(prev_cell) >= 2:
                reasons.append(
                    {
                        "tag": "deploy",
                        "text": f"本回合新上场干员，从临时落位格 ({prev_cell[0]},{prev_cell[1]}) 正式部署至 ({c1},{r1}) 朝{d1_cn}",
                    }
                )
            else:
                reasons.append(
                    {
                        "tag": "deploy",
                        "text": f"本回合新上场部署于 ({c1},{r1}) 朝{d1_cn}",
                    }
                )
        elif delta_kind == "moved_and_turned" and isinstance(prev_cell, (list, tuple)) and len(prev_cell) >= 2:
            reasons.append(
                {
                    "tag": "move",
                    "text": f"从 ({prev_cell[0]},{prev_cell[1]}) 朝{d0_cn} 挪至 ({c1},{r1}) 并转向朝{d1_cn}",
                }
            )
        elif delta_kind == "moved" and isinstance(prev_cell, (list, tuple)) and len(prev_cell) >= 2:
            reasons.append(
                {
                    "tag": "move",
                    "text": f"从 ({prev_cell[0]},{prev_cell[1]}) 挪至 ({c1},{r1})（保持朝{d1_cn}）",
                }
            )
        elif delta_kind == "turned":
            reasons.append(
                {
                    "tag": "turn",
                    "text": f"原地 ({c1},{r1}) 从朝{d0_cn} 转向朝{d1_cn}",
                }
            )
        else:
            if not board_changed:
                if backend == "nn_only":
                    hold_txt = f"维持原位 ({c1},{r1}) 朝{d1_cn}（纯神经网络未触发换位）"
                else:
                    hold_txt = f"维持原位 ({c1},{r1}) 朝{d1_cn}（防抖/换位成本门控未达换阵门槛）"
            else:
                hold_txt = f"维持原位 ({c1},{r1}) 朝{d1_cn}，稳守当前防线节点"
            reasons.append({"tag": "hold", "text": hold_txt})

        # 2) 站位叠层与特质联动（若有明确匹配明细，高优先置前）
        matched_stacks: list[str] = []
        name_tokens = tuple(dict.fromkeys(tok for tok in (name, canonical) if tok))
        for detail in eff_stack_details:
            if any(tok in detail for tok in name_tokens):
                matched_stacks.append(detail)
        if matched_stacks:
            first_det = matched_stacks[0]
            if any(first_det.startswith(f"{tok}→") or first_det.startswith(f"{tok}背后") or first_det.startswith(f"{tok}增幅") or first_det.startswith(f"{tok}提上限") for tok in name_tokens):
                stack_txt = f"站位叠层特质生效：{first_det}"
            elif "→" in first_det and any(tok in first_det.split("→", 1)[1] for tok in name_tokens):
                stack_txt = f"承接队友身前/身后叠层增益：{first_det}"
            else:
                stack_txt = f"站位/战斗目击叠层特质：{first_det}"
            reasons.append({"tag": "stack", "text": stack_txt})

        # 3) 怪路与攻距 / 医疗友军覆盖
        if is_healer:
            if ally_hits > 0:
                delta_str = ""
                if prev_ally_hits is not None and ally_hits != prev_ally_hits and delta_kind != "deployed":
                    diff = ally_hits - prev_ally_hits
                    delta_str = f"（较原位{'多' if diff > 0 else '少'}覆盖 {abs(diff)} 名）"
                cov_txt = f"治疗范围覆盖 {ally_hits} 名友军{delta_str}"
            else:
                cov_txt = "治疗范围当前未覆盖其他友军（偏向自保或边缘格位）"
            reasons.append({"tag": "coverage", "text": cov_txt})
        else:
            delta_str = ""
            if prev_route_hits is not None and route_hits != prev_route_hits and delta_kind != "deployed":
                diff = route_hits - prev_route_hits
                delta_str = f"，较原位{'多' if diff > 0 else '少'}覆盖 {abs(diff)} 格"
            if on_route and block > 0 and not is_high:
                cov_txt = f"直接站位怪路卡口（阻挡 {block}），攻距覆盖 {route_hits} 个怪路格{delta_str}"
            elif route_hits > 0:
                sk_note = f"（技能期扩至 {skill_route_hits} 格）" if skill_route_hits > route_hits else ""
                cov_txt = f"攻距覆盖 {route_hits} 个怪路格{delta_str}{sk_note}"
            elif skill_route_hits > 0:
                cov_txt = f"技能攻击范围覆盖 {skill_route_hits} 个怪路格"
            elif eff_route:
                cov_txt = "当前攻距未直接覆盖地面怪路（可能偏向防空、辅助或叠层对位）"
            else:
                cov_txt = f"当前朝{d1_cn}覆盖 {len(atk_set)} 格攻击范围"
            reasons.append({"tag": "coverage", "text": cov_txt})

        # 4) 地形与职责
        if special in SPECIAL_TERRAIN_DESCRIPTIONS:
            terrain_txt = SPECIAL_TERRAIN_DESCRIPTIONS[special]
        elif is_high:
            aa_note = "，具备对空火力" if (op.get("anti_air") and not is_healer) else ""
            terrain_txt = f"高台远程安全位（免受地面近战威胁{aa_note}）"
        elif is_sealed:
            terrain_txt = "封锁安全地面格（地面敌人绕行，免受近战伤害）"
        elif on_route and block > 0:
            terrain_txt = f"常规怪路地面阻挡位（阻挡 {block}），承担前排拦截职责"
        else:
            terrain_txt = "常规地面部署位"
        reasons.append({"tag": "terrain", "text": terrain_txt})

        # 5) 真战/排序证据（严禁给未动干员虚假归因，严禁给纯 NN 虚构胜率）
        if delta_kind != "unchanged" and len(reasons) < 4:
            if backend in ("rust", "python", "python_fallback") and global_sim_delta:
                reasons.append(
                    {
                        "tag": "sim",
                        "text": f"参与本回合 {backend_label} 整阵调整（整阵结果：{global_sim_delta}）",
                    }
                )
            elif backend == "v040_native":
                v040_txt = "由 0.4.0 原生试打/搜索选定整阵方案" if summary.get("prep_simulated") else "由 0.4.0 摆位网络直出"
                reasons.append({"tag": "sim", "text": v040_txt})
            elif backend == "nn_only":
                reasons.append({"tag": "sim", "text": "由摆位神经网络直出（本回合未运行战斗推演）"})

        # 去重并截断为 2 到 4 条
        dedup_reasons: list[dict[str, str]] = []
        seen_texts: set[str] = set()
        for item in reasons:
            txt = item["text"]
            if txt not in seen_texts:
                seen_texts.add(txt)
                dedup_reasons.append(item)
            if len(dedup_reasons) >= 4:
                break
        op["reasons"] = dedup_reasons

    record["after_plan"] = after_plan
    return record


# ---------------------------------------------------------------------------
# 构造完整复盘记录 build_layout_review_record & 局中轻量埋点 record_layout_turn
# ---------------------------------------------------------------------------


def build_layout_review_record(
    *,
    match_id: str,
    round_num: int,
    map_id: str,
    map_name: str = "",
    before_plan: Sequence[Mapping[str, Any]],
    after_plan: Sequence[Mapping[str, Any]],
    tiles: Sequence[Mapping[str, Any]] = (),
    run_mode: str = "auto",
    difficulty_mode: str = "",
    is_coop: bool = False,
    is_boss_wave: bool = False,
    boss_id: str = "",
    boss_name: str = "",
    wave_enemy_key: str = "",
    wave_enemies: Sequence[Mapping[str, Any]] = (),
    enemy_effects: Sequence[str] = (),
    enemy_buff_summary: Any = None,
    bounties: Sequence[Mapping[str, Any]] = (),
    layers: Mapping[str, int] | None = None,
    bench: Sequence[Mapping[str, Any]] = (),
    hp: int = 25,
    max_hp: int = 25,
    level: int = 1,
    money: int = 0,
    strategy_id: str = "",
    model_id: str = "",
    model_name: str = "",
    preference: str = "balanced",
    reposition_mode: str = "stable",
    thinking_level: str = "auto",
    backend: str = "nn_only",
    sim_rerank: Mapping[str, Any] | None = None,
    reply: Mapping[str, Any] | None = None,
    candidates: Sequence[Mapping[str, Any]] = (),
    uabq_diag: Mapping[str, Any] | None = None,
    fielded_uids: Sequence[int] | set[int] | frozenset[int] = (),
    deferred_cells: Sequence[Sequence[int]] | set[tuple[int, int]] | frozenset[tuple[int, int]] = (),
    route_cells: set[tuple[int, int]] | None = None,
    stack_details: Sequence[str] = (),
    record_id: str | None = None,
    ts: float | None = None,
    compute_range_fn: Any = None,
) -> dict[str, Any]:
    """构造完整可序列化的 LayoutReviewRecord，并运行规则翻译器。"""
    now = float(ts if ts is not None else time.time())
    rnd = max(1, min(15, int(round_num or 1)))
    clean_match_id = str(match_id or "default_match")
    clean_rid = str(record_id or f"{clean_match_id}_r{rnd}_{_next_record_seq()}")
    clean_backend = str(backend or "nn_only").strip().lower()
    if clean_backend not in BACKEND_LABELS:
        clean_backend = "nn_only"
    eff_diff = str(difficulty_mode or ("mode_multi_abyss" if is_coop else "mode_single_20"))

    norm_tiles: list[dict[str, Any]] = []
    tile_map: dict[tuple[int, int], dict[str, Any]] = {}
    for t in tiles:
        if not isinstance(t, Mapping):
            continue
        col, r_idx = int(t.get("col") or 0), int(t.get("row") or 0)
        entry = {
            "col": col,
            "row": r_idx,
            "is_high": bool(t.get("is_high", False)),
            "is_sealed_ground": bool(t.get("is_sealed_ground", False)),
            "special_terrain": str(t.get("special_terrain") or ""),
            "on_route": bool(t.get("on_route", False)),
            "allowed": bool(t.get("allowed", True)),
        }
        norm_tiles.append(entry)
        tile_map[(col, r_idx)] = entry

    norm_before = [
        _normalize_plan_entry(row, tile_map=tile_map, compute_range_fn=compute_range_fn)
        for row in before_plan
        if isinstance(row, Mapping) and "uid" in row
    ]
    before_by_uid = {int(row["uid"]): row for row in norm_before}

    fielded_set = {int(u) for u in fielded_uids if not isinstance(u, bool)}
    deferred_set = {
        (int(c[0]), int(c[1]))
        for c in deferred_cells
        if isinstance(c, (list, tuple)) and len(c) >= 2
    }

    norm_after: list[dict[str, Any]] = []
    for row in after_plan:
        if not isinstance(row, Mapping) or "uid" not in row:
            continue
        entry = _normalize_plan_entry(
            row,
            tile_map=tile_map,
            fallback_by_uid=before_by_uid,
            compute_range_fn=compute_range_fn,
        )
        uid = int(entry["uid"])
        prev = before_by_uid.get(uid)
        prev_cell_tuple = (int(prev["col"]), int(prev["row"])) if prev is not None else None
        is_deferred = bool(
            entry.get("deferred_staging", False)
            or (prev_cell_tuple is not None and prev_cell_tuple in deferred_set)
        )
        is_newly = bool(
            entry.get("newly_fielded", False)
            or (prev is None)
            or (uid in fielded_set)
            or is_deferred
        )
        entry["newly_fielded"] = is_newly
        entry["deferred_staging"] = is_deferred
        if prev is not None:
            entry["prev_cell"] = [int(prev["col"]), int(prev["row"])]
            entry["prev_dir"] = str(prev["dir"])
        else:
            entry["prev_cell"] = None
            entry["prev_dir"] = None
        norm_after.append(entry)

    after_by_uid = {int(row["uid"]): row for row in norm_after}
    after_sig = _plan_signature(norm_after) if norm_after else ()

    before_m, after_m, evals, elapsed_ms, prep_note = _extract_backend_metrics(
        clean_backend,
        sim_rerank,
        reply,
        is_boss_wave=bool(is_boss_wave),
    )

    # 候选阵列表（严格遵守各后端契约：v040_native=[], Rust/NN metrics=None, Python Top-3 含真实 metrics）
    norm_candidates: list[dict[str, Any]] = []
    if clean_backend != "v040_native":
        raw_cands: list[Mapping[str, Any]] = []
        if clean_backend in ("python", "python_fallback"):
            if candidates:
                raw_cands = [c for c in candidates if isinstance(c, Mapping)]
            elif isinstance(sim_rerank, Mapping) and isinstance(sim_rerank.get("top_candidates"), Sequence):
                raw_cands = [c for c in sim_rerank["top_candidates"] if isinstance(c, Mapping)]
        else:
            src_cands = candidates if candidates else ((reply or {}).get("candidates") if isinstance(reply, Mapping) else ())
            if isinstance(src_cands, Sequence):
                raw_cands = [c for c in src_cands if isinstance(c, Mapping)]

        seen_sigs: set[tuple[tuple[int, int, int, str], ...]] = set()
        for raw_c in raw_cands:
            raw_plan = raw_c.get("plan")
            if not isinstance(raw_plan, Sequence) or not raw_plan:
                continue
            enriched_plan = [
                _normalize_plan_entry(
                    prow,
                    tile_map=tile_map,
                    fallback_by_uid=after_by_uid or before_by_uid,
                    compute_range_fn=compute_range_fn,
                )
                for prow in raw_plan
                if isinstance(prow, Mapping) and "uid" in prow
            ]
            if not enriched_plan:
                continue
            sig = _plan_signature(enriched_plan)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            rank_num = len(norm_candidates) + 1
            if clean_backend in ("python", "python_fallback"):
                c_metrics = _normalize_python_candidate_metrics(
                    raw_c.get("metrics"), is_boss_wave=bool(is_boss_wave)
                )
                m_avail = c_metrics is not None
                default_lbl = f"候选 #{rank_num}（Python 推演）"
                c_source = str(raw_c.get("source") or "python_pool")
            else:
                c_metrics = None
                m_avail = False
                default_lbl = f"NN 原始候选 #{rank_num}"
                c_source = "nn_candidate"
            norm_candidates.append(
                {
                    "rank": rank_num,
                    "label": str(raw_c.get("label") or default_lbl),
                    "source": c_source,
                    "plan": enriched_plan,
                    "metrics": c_metrics,
                    "metrics_available": m_avail,
                    "is_final": bool(sig == after_sig),
                }
            )
            if len(norm_candidates) >= 3:
                break

    # 提取 Python 叠层明细（若有）
    eff_stack_details = [str(x).strip() for x in stack_details if str(x).strip()]
    if not eff_stack_details and isinstance(sim_rerank, Mapping):
        picked_raw = sim_rerank.get("picked")
        if isinstance(picked_raw, Mapping):
            eff_stack_details = [str(x).strip() for x in (picked_raw.get("stack_details") or ()) if str(x).strip()]

    clean_uabq_diag: dict[str, Any] | None = None
    if isinstance(uabq_diag, Mapping) and uabq_diag:
        clean_uabq_diag = {}
        for k in (
            "econ_arch",
            "steering_mode",
            "pref_steering_mode",
            "greed_stack_level",
            "dead_prob",
            "safety_profile",
            "emergency_safe",
            "pref_bonds",
        ):
            if k in uabq_diag and uabq_diag[k] is not None:
                clean_uabq_diag[k] = deepcopy(uabq_diag[k])
        if "steering_mode" not in clean_uabq_diag and clean_uabq_diag.get("pref_steering_mode"):
            clean_uabq_diag["steering_mode"] = clean_uabq_diag["pref_steering_mode"]
        if not clean_uabq_diag:
            clean_uabq_diag = {str(k): v for k, v in uabq_diag.items() if isinstance(v, (str, int, float, bool, list))}

    eff_boss_id = str(boss_id or "").strip()
    eff_boss_name = str(boss_name or "").strip() or (_resolve_boss_name(eff_boss_id) if eff_boss_id else "")

    summary: dict[str, Any] = {
        "backend": clean_backend,
        "backend_label": BACKEND_LABELS.get(clean_backend, clean_backend),
        "changed": False,
        "moved_count": 0,
        "turned_count": 0,
        "deployed_count": 0,
        "before_metrics": before_m,
        "after_metrics": after_m,
        "headline": "",
        "decision_factors": [],
        "evals": evals,
        "elapsed_ms": elapsed_ms,
        "prep_note": prep_note,
        "prep_simulated": bool((reply or {}).get("prep_simulated", False)) if isinstance(reply, Mapping) else False,
        "boss_deep_search": bool((sim_rerank or {}).get("boss_deep_search", False)) if isinstance(sim_rerank, Mapping) else False,
        "siracusa_front_moved": bool(((reply or {}).get("front") or {}).get("moved", False)) if isinstance(reply, Mapping) else False,
        "uabq_diag": clean_uabq_diag,
    }

    record: dict[str, Any] = {
        "record_id": clean_rid,
        "run_mode": _normalize_run_mode(run_mode),
        "ts": now,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "match_id": clean_match_id,
        "round": rnd,
        "difficulty_mode": eff_diff,
        "map_id": str(map_id or ""),
        "map_name": str(map_name or map_id or ""),
        "is_coop": bool(is_coop),
        "is_boss_wave": bool(is_boss_wave),
        "boss_id": eff_boss_id,
        "boss_name": eff_boss_name,
        "wave_enemy_key": str(wave_enemy_key or "").strip(),
        "wave_enemies": _normalize_wave_enemies(wave_enemies),
        "enemy_effects": [str(e).strip() for e in (enemy_effects or ()) if str(e).strip()],
        "enemy_buff_summary": deepcopy(enemy_buff_summary) if enemy_buff_summary is not None else None,
        "bounties": deepcopy(list(bounties or ())),
        "layers": _normalize_layers(layers),
        "bench": _normalize_bench(bench),
        "hp": int(hp),
        "max_hp": int(max(1, max_hp, hp)),
        "level": int(level),
        "money": int(money),
        "strategy_id": str(strategy_id or ""),
        "model_id": str(model_id or ""),
        "model_name": str(model_name or model_id or ""),
        "preference": normalize_battle_sim_preference(preference),
        "reposition_mode": normalize_layout_reposition_mode(reposition_mode),
        "thinking_level": str(thinking_level or "auto"),
        "tiles": norm_tiles,
        "before_plan": norm_before,
        "after_plan": norm_after,
        "candidates": norm_candidates,
        "summary": summary,
    }
    return translate_layout_record(record, route_cells=route_cells, stack_details=eff_stack_details)


def record_layout_turn(
    *,
    brain: Any,
    seat: Any,
    q: Mapping[str, Any],
    current_plan: Sequence[Mapping[str, Any]] | None,
    reply: Mapping[str, Any],
    placed: Sequence[Any],
    mp: Any,
    candidates_pool: Sequence[Mapping[str, Any]] | None = None,
    uabq_diag: Mapping[str, Any] | None = None,
    store: LayoutReviewStore | None = None,
) -> dict[str, Any] | None:
    """AlphaArkBrain.layout() 末尾零阻塞埋点：采集完整快照、规则翻译并原子持久化。"""
    if not isinstance(reply, Mapping) or not reply.get("plan"):
        return None
    sim_rerank = reply.get("sim_rerank") if isinstance(reply.get("sim_rerank"), Mapping) else None
    if sim_rerank is not None and str(sim_rerank.get("reason") or "") == "interrupted_or_reserve":
        return None

    try:
        from combat_sim import compute_attack_cells
    except Exception:
        compute_attack_cells = None  # type: ignore[assignment]

    env = getattr(brain, "env", None)
    catalog = getattr(env, "catalog", None)
    operators_cat = getattr(catalog, "operators", None) or {}
    if mp is None and catalog is not None:
        mp = (getattr(catalog, "maps", None) or {}).get(str(q.get("map") or ""))

    control = getattr(seat, "layout_control", None)
    is_coop = bool(
        getattr(control, "is_coop", False)
        or str(getattr(env, "difficulty_mode", "") or "").startswith("mode_multi_")
    )
    difficulty_mode = str(
        q.get("difficulty_mode")
        or getattr(env, "difficulty_mode", "")
        or ("mode_multi_abyss" if is_coop else "mode_single_20")
    )
    round_num = max(1, min(15, int(q.get("round") or getattr(env, "round_num", 1) or 1)))
    live = getattr(brain, "_layout_live_context", None) or {}
    map_id = str(q.get("map") or getattr(mp, "map_id", "") or "")
    map_name = str(getattr(mp, "name", "") or map_id)
    is_boss_wave = bool(
        q.get("is_boss_wave")
        or (callable(getattr(brain, "_is_boss_wave", None)) and brain._is_boss_wave(q))
        or round_num >= 14
    )
    boss_id = str(q.get("boss") or live.get("boss_id") or "").strip()
    boss_name = _resolve_boss_name(boss_id, asset_root=getattr(brain, "_asset_root", None))

    # 识别后端类型
    if getattr(brain, "_uses_v040", False) or ("prep_note" in reply) or ("prep_simulated" in reply):
        backend = "v040_native"
    elif sim_rerank and sim_rerank.get("used"):
        if str(sim_rerank.get("reason") or "") == "rust_search" or str(sim_rerank.get("backend") or "") == "rust":
            backend = "rust"
        elif str(sim_rerank.get("backend") or "") == "python_fallback" or reply.get("rust_fallback"):
            backend = "python_fallback"
        else:
            backend = "python"
    else:
        backend = "nn_only"

    # 地图格位元数据
    allowed_set = {
        (int(c), int(r))
        for row in (q.get("tiles") or ())
        if isinstance(row, (list, tuple)) and len(row) >= 2
        for c, r in [(row[0], row[1])]
    }
    tiles_out: list[dict[str, Any]] = []
    if mp is not None and getattr(mp, "tiles", None):
        for (c, r), tile in sorted(mp.tiles.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            tiles_out.append(
                {
                    "col": int(c),
                    "row": int(r),
                    "is_high": bool(getattr(tile, "is_high", False)),
                    "is_sealed_ground": bool(getattr(tile, "is_sealed_ground", False)),
                    "special_terrain": str(getattr(tile, "special_terrain", "") or ""),
                    "on_route": bool(getattr(tile, "on_route", False)),
                    "allowed": (int(c), int(r)) in allowed_set if allowed_set else True,
                }
            )
    else:
        for row in q.get("tiles") or ():
            if isinstance(row, (list, tuple)) and len(row) >= 3:
                tiles_out.append(
                    {
                        "col": int(row[0]),
                        "row": int(row[1]),
                        "is_high": bool(row[2]),
                        "is_sealed_ground": False,
                        "special_terrain": "",
                        "on_route": False,
                        "allowed": True,
                    }
                )
    route_cells = set(getattr(mp, "route_cell_set", ()) or ()) if mp is not None else None

    # 单位元数据查找与范围计算缓存（不跑任何模拟）
    pieces = getattr(seat, "pieces", None) or {}
    placed_by_uid: dict[int, Any] = {}
    reply_plan = list(reply.get("plan") or ())
    if len(reply_plan) == len(placed):
        for prow, pu in zip(reply_plan, placed):
            try:
                placed_by_uid[int(prow["uid"])] = pu
            except (KeyError, TypeError, ValueError):
                continue

    def _piece_identity(uid: int) -> Mapping[str, Any]:
        if uid in pieces and isinstance(pieces[uid], Mapping):
            return pieces[uid]
        fn = getattr(seat, "identity", None)
        if callable(fn):
            try:
                res = fn(uid)
                if isinstance(res, Mapping):
                    return res
            except Exception:
                pass
        return {}

    def _compute_range_for(uid: int, canonical: str, elite: bool, col: int, row: int, face: str) -> tuple[list[list[int]], list[list[int]]]:
        if compute_attack_cells is None:
            return [[col, row]], []
        pu = placed_by_uid.get(uid)
        spec_u = getattr(pu, "unit", None)
        if spec_u is not None:
            r_offs = getattr(spec_u, "range_offsets", ()) or ()
            s_offs = getattr(spec_u, "skill_range_offsets", ()) or ()
        else:
            op_spec = operators_cat.get(canonical)
            if op_spec is None:
                return [[col, row]], []
            r_offs = (getattr(op_spec, "e_range_offsets", None) if elite else getattr(op_spec, "n_range_offsets", None)) or ()
            s_offs = ()
        atk = _normalize_cells(compute_attack_cells(col, row, tuple(r_offs), face)) if r_offs else [[col, row]]
        sk = _normalize_cells(compute_attack_cells(col, row, tuple(s_offs), face)) if s_offs else []
        return atk, sk

    def _build_entry_from_plan_row(prow: Mapping[str, Any], *, use_placed_cells: bool) -> dict[str, Any]:
        uid = int(prow["uid"])
        cell = prow.get("cell") or (prow.get("col", 0), prow.get("row", 0))
        col, r_idx = int(cell[0]), int(cell[1])
        face = _normalize_facing(prow.get("dir"))
        ident = _piece_identity(uid)
        disp_name = str(ident.get("name") or prow.get("name") or f"干员#{uid}")
        canon_name = str(
            ident.get("canonical_name")
            if ident.get("is_stand_in") is True and ident.get("canonical_name")
            else (ident.get("canonical_name") or disp_name)
        )
        elite = bool(ident.get("elite", prow.get("elite", False)))
        equips = _normalize_equips(ident.get("items") if "items" in ident else ident.get("equips"))
        pu = placed_by_uid.get(uid)
        spec_u = getattr(pu, "unit", None)
        op_spec = operators_cat.get(canon_name) or operators_cat.get(disp_name)
        tile = mp.tiles.get((col, r_idx)) if (mp is not None and getattr(mp, "tiles", None)) else None
        is_high = bool(getattr(tile, "is_high", False))
        is_melee = bool(
            getattr(spec_u, "is_melee", getattr(op_spec, "is_melee", not is_high))
        )
        is_healer = bool(
            getattr(spec_u, "is_healer", getattr(op_spec, "is_healer", False))
        )
        anti_air = bool(
            getattr(spec_u, "anti_air", getattr(op_spec, "anti_air", False))
        )
        profession = str(getattr(op_spec, "profession", "") or "")
        block = int(
            getattr(
                spec_u,
                "block",
                (getattr(op_spec, "e_block", 1) if elite else getattr(op_spec, "n_block", 1)) if op_spec is not None else (1 if is_melee else 0),
            )
        )
        if use_placed_cells and pu is not None:
            atk_cells = _normalize_cells(getattr(pu, "attack_cells", ()))
            sk_cells = _normalize_cells(getattr(pu, "skill_attack_cells", ()))
        else:
            atk_cells, sk_cells = _compute_range_for(uid, canon_name, elite, col, r_idx, face)
        return {
            "uid": uid,
            "name": disp_name,
            "canonical_name": canon_name,
            "char_id": str(ident.get("char_id") or getattr(op_spec, "char_id", "") or ""),
            "col": col,
            "row": r_idx,
            "dir": face,
            "elite": elite,
            "equips": equips,
            "is_high": is_high,
            "is_melee": is_melee,
            "is_healer": is_healer,
            "anti_air": anti_air,
            "profession": profession,
            "block": block,
            "attack_cells": atk_cells,
            "skill_attack_cells": sk_cells,
        }

    raw_before = list(current_plan) if current_plan else list(q.get("board") or ())
    before_entries = [_build_entry_from_plan_row(r, use_placed_cells=False) for r in raw_before if isinstance(r, Mapping) and "uid" in r]
    after_entries = [_build_entry_from_plan_row(r, use_placed_cells=True) for r in reply_plan if isinstance(r, Mapping) and "uid" in r]

    # 完整采集 layers 与 bench（Review Focus #1）
    merged_layers = _normalize_layers(getattr(env, "layers", None))
    merged_layers.update(_normalize_layers(q.get("layers")))

    raw_bench_rows: list[dict[str, Any]] = []
    for brow in (q.get("bench") or ()):
        if not isinstance(brow, Mapping):
            continue
        b_uid = brow.get("uid")
        ident = _piece_identity(int(b_uid)) if isinstance(b_uid, int) and not isinstance(b_uid, bool) else brow
        b_name = str(ident.get("name") or brow.get("name") or "").strip()
        b_canon = str(
            ident.get("canonical_name")
            if ident.get("is_stand_in") is True and ident.get("canonical_name")
            else (ident.get("canonical_name") or brow.get("name") or b_name)
        ).strip()
        raw_bench_rows.append(
            {
                "uid": b_uid,
                "name": b_name or b_canon,
                "canonical_name": b_canon or b_name,
                "elite": bool(ident.get("elite", brow.get("elite", False))),
                "equips": _normalize_equips(ident.get("items") if "items" in ident else brow.get("items")),
            }
        )
    if not raw_bench_rows and env is not None and getattr(env, "bench", None):
        raw_bench_rows = _normalize_bench(env.bench)

    # 候选阵来源
    cand_input = (
        candidates_pool
        if candidates_pool is not None
        else (
            (sim_rerank or {}).get("top_candidates")
            if backend in ("python", "python_fallback")
            else reply.get("candidates")
        )
    )

    run_mode = (
        q.get("run_mode")
        or live.get("run_mode")
        or getattr(brain, "run_mode", None)
        or getattr(brain, "_task_mode", None)
        or getattr(control, "run_mode", None)
        or "auto"
    )
    match_id = _resolve_match_id(brain, q, round_num)
    hp = int(q.get("hp") if q.get("hp") is not None else getattr(env, "hp", 25))
    max_hp = int(getattr(env, "max_hp", max(25, hp)) or max(25, hp))
    level = int(q.get("level") if q.get("level") is not None else getattr(env, "level", 1))
    money = int(q.get("money") if q.get("money") is not None else getattr(env, "money", 0))
    strategy_id = str(q.get("band") or getattr(env, "strategy_id", "") or "")
    preference = str((sim_rerank or {}).get("preference") or getattr(control, "preference", "") or "balanced")
    reposition_mode = str((sim_rerank or {}).get("reposition_mode") or "stable")
    thinking_level = str((sim_rerank or {}).get("level") or getattr(control, "level", "") or "auto")

    record = build_layout_review_record(
        match_id=match_id,
        round_num=round_num,
        map_id=map_id,
        map_name=map_name,
        before_plan=before_entries,
        after_plan=after_entries,
        tiles=tiles_out,
        run_mode=str(run_mode),
        difficulty_mode=difficulty_mode,
        is_coop=is_coop,
        is_boss_wave=is_boss_wave,
        boss_id=boss_id,
        boss_name=boss_name,
        wave_enemy_key=str(q.get("wave_enemy_key") or live.get("wave_enemy_key") or ""),
        wave_enemies=live.get("wave_enemies") or q.get("wave_enemies") or (),
        enemy_effects=live.get("enemy_effects") or q.get("effects") or (),
        enemy_buff_summary=live.get("enemy_buff_summary"),
        bounties=q.get("bounties") or (),
        layers=merged_layers,
        bench=raw_bench_rows,
        hp=hp,
        max_hp=max_hp,
        level=level,
        money=money,
        strategy_id=strategy_id,
        model_id=str(getattr(brain, "variant", "") or ""),
        model_name=str(getattr(brain, "active_engine_name", "") or getattr(brain, "variant", "") or ""),
        preference=preference,
        reposition_mode=reposition_mode,
        thinking_level=thinking_level,
        backend=backend,
        sim_rerank=sim_rerank,
        reply=reply,
        candidates=cand_input or (),
        uabq_diag=uabq_diag,
        fielded_uids=getattr(brain, "fielded", ()) or (),
        deferred_cells=getattr(brain, "_deferred_field_cells", ()) or (),
        route_cells=route_cells,
        compute_range_fn=_compute_range_for,
    )

    eff_store = store if store is not None else _get_default_store()
    return eff_store.append_or_upsert(record)


# ---------------------------------------------------------------------------
# 按需单干员反事实真战验证器 evaluate_operator_counterfactual
# ---------------------------------------------------------------------------


def _get_template_env(difficulty_mode: str) -> Any:
    eff_diff = str(difficulty_mode or "mode_single_20").strip() or "mode_single_20"
    with _ENV_CACHE_LOCK:
        cached = _ENV_TEMPLATE_CACHE.get(eff_diff)
        if cached is not None:
            return cached
        from env import StrongholdRLEnv

        env_obj = StrongholdRLEnv(difficulty_mode=eff_diff)
        _ENV_TEMPLATE_CACHE[eff_diff] = env_obj
        return env_obj


def _get_default_advisor() -> Any:
    global _DEFAULT_ADVISOR
    with _ENV_CACHE_LOCK:
        if _DEFAULT_ADVISOR is None:
            from .battle_advisor import BattleAdvisor

            _DEFAULT_ADVISOR = BattleAdvisor()
        return _DEFAULT_ADVISOR


def _build_unit_inst(catalog: Any, row: Mapping[str, Any]) -> Any:
    from env import EquipInst, MAX_EQUIPS_PER_UNIT, UnitInst

    canon = str(row.get("canonical_name") or row.get("name") or "").strip()
    disp = str(row.get("name") or canon).strip()
    op_spec = catalog.operators.get(canon) or catalog.operators.get(disp)
    if op_spec is None:
        return None
    equips: list[Any] = []
    for eq_item in _normalize_equips(row.get("equips") if "equips" in row else row.get("items")):
        eq_spec = catalog.equipments.get(eq_item["name"])
        if eq_spec is not None:
            equips.append(EquipInst(eq_spec, elite=bool(eq_item["elite"])))
            if len(equips) >= MAX_EQUIPS_PER_UNIT:
                break
    return UnitInst(op_spec, elite=bool(row.get("elite", False)), equips=equips)


def _merge_wave_enemies_with_bounties(
    wave_enemies: Sequence[Mapping[str, Any]] | None,
    bounties: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    rows = _normalize_wave_enemies(wave_enemies)
    has_extra = any(r.get("extra") for r in rows)
    if not has_extra and isinstance(bounties, Sequence):
        for b in bounties:
            if not isinstance(b, Mapping):
                continue
            r_left = b.get("roundsLeft", 1)
            try:
                if int(r_left) <= 0:
                    continue
            except (TypeError, ValueError):
                pass
            card = b.get("card") if isinstance(b.get("card"), Mapping) else b
            ek = str(card.get("enemyKey") or card.get("id") or "").strip()
            try:
                cnt = int(card.get("count") or 0)
            except (TypeError, ValueError):
                cnt = 0
            if ek and cnt > 0:
                rows.append({"id": ek, "count": cnt, "extra": True})
    return rows


def _reconstruct_readonly_env(
    record: Mapping[str, Any],
    after_rows: Sequence[Mapping[str, Any]],
) -> tuple[Any, Any, dict[int, Any]]:
    """从快照完整重建只读 StrongholdRLEnv、MapData 与各 UID 的已吃满叠层/装备加成 CombatUnitSpec。"""
    from combat_sim import WavePreview

    is_coop = bool(record.get("is_coop", False))
    diff_mode = str(record.get("difficulty_mode") or ("mode_multi_abyss" if is_coop else "mode_single_20"))
    template = _get_template_env(diff_mode)
    env = copy(template)
    catalog = env.catalog

    map_id = str(record.get("map_id") or "")
    mp = catalog.maps.get(map_id)
    if mp is None:
        mp = next(iter(catalog.maps.values()))
    env.map_data = mp
    env.round_num = max(1, min(15, int(record.get("round") or 1)))
    env.hp = max(0, int(record.get("hp") if record.get("hp") is not None else 25))
    env.max_hp = max(1, int(record.get("max_hp") or max(25, env.hp)), env.hp)
    env.level = max(1, min(6, int(record.get("level") or 1)))
    env.money = max(0, int(record.get("money") or 0))
    env.strategy_id = str(record.get("strategy_id") or "")
    env.in_strategy_pick = False
    env.banned_core = set()
    env.banned_add = set()
    env.equip_bag = []
    env._cached_dps_sig = None

    # 完整还原盟约叠层（未列出的盟约归 0）
    base_layers = {c: 0 for c in catalog.all_covenants}
    for k, v in _normalize_layers(record.get("layers")).items():
        base_layers[k] = int(v)
    env.layers = base_layers

    # 完整还原场上干员（保留顺序与 UID 映射）及整备区干员
    board_uids: list[int] = []
    board_units: list[Any] = []
    for row in after_rows:
        unit = _build_unit_inst(catalog, row)
        if unit is None:
            continue
        board_uids.append(int(row["uid"]))
        board_units.append(unit)
    env.board = board_units

    bench_units: list[Any] = []
    for brow in (record.get("bench") or ()):
        if not isinstance(brow, Mapping):
            continue
        b_unit = _build_unit_inst(catalog, brow)
        if b_unit is not None:
            bench_units.append(b_unit)
    env.bench = bench_units

    # 为依赖 enemy_count 的动态词条（如乌萨斯击杀临时层）设置波次预览人数
    eff_we = _merge_wave_enemies_with_bounties(record.get("wave_enemies"), record.get("bounties"))
    est_enemy_cnt = sum(int(x.get("count") or 0) for x in eff_we) or max(8, env.round_num * 2)
    env.current_preview = WavePreview(
        enemy_count=est_enemy_cnt,
        total_hp=0.0,
        avg_def=0.0,
        avg_res=0.0,
        max_atk=0.0,
        ranged_ratio=0.0,
        is_boss=bool(record.get("is_boss_wave", env.round_num >= 14)),
    )

    spec_by_uid: dict[int, Any] = {}
    if board_units:
        if callable(getattr(env, "_build_buffed_combat_units", None)):
            for spec in env._build_buffed_combat_units():
                idx = getattr(spec, "board_index", -1)
                if 0 <= idx < len(board_uids):
                    spec_by_uid[board_uids[idx]] = spec
        for uid_val, unit in zip(board_uids, board_units):
            if uid_val not in spec_by_uid:
                spec_by_uid[uid_val] = unit.to_combat_spec()

    return env, mp, spec_by_uid


def _prediction_boss_hp_avg(pred: Any) -> float:
    outcomes = list(getattr(pred, "wave_outcomes", ()) or ())
    if not outcomes:
        return 0.0
    total = sum(float(getattr(item, "boss_hp_remaining", 0.0) or 0.0) for item in outcomes)
    return total / float(len(outcomes))


def _format_variant_verdict(
    *,
    baseline: Mapping[str, float],
    metrics: Mapping[str, float],
    delta_win: float,
    delta_leaks: float,
    delta_hp: float,
    delta_boss: float,
    delta_stack: float,
) -> str:
    parts: list[str] = []
    if abs(delta_win) >= 0.005:
        direction = "升" if delta_win > 0 else "降"
        parts.append(
            f"胜率 {baseline['win_prob']:.0%} → {metrics['win_prob']:.0%}（{direction} {abs(delta_win):.0%}）"
        )
    if abs(delta_leaks) >= 0.05:
        verb = "多漏" if delta_leaks > 0 else "少漏"
        parts.append(f"预计{verb} {abs(delta_leaks):.2f} 只怪")
    if abs(delta_hp) >= 0.1:
        verb = "多掉血" if delta_hp > 0 else "少掉血"
        parts.append(f"预计{verb} {abs(delta_hp):.1f}")
    if abs(delta_boss) >= 100.0:
        verb = "多剩" if delta_boss > 0 else "少剩"
        parts.append(f"首领{verb} {abs(delta_boss):.0f} 血")
    if abs(delta_stack) >= 0.1:
        verb = "升" if delta_stack > 0 else "降"
        parts.append(f"叠层分{verb} {abs(delta_stack):.1f}")
    if not parts:
        return "与当前摆位战果及叠层基本持平"
    body = "，".join(parts)
    # Lexicographic verdict aligned with prediction_score priority:
    # (win_prob, -expected_leaks, -expected_hp_loss, -boss_hp_remaining, stack_score).
    harm_axes = (
        (-delta_win, 0.005),
        (delta_leaks, 0.05),
        (delta_hp, 0.1),
        (delta_boss, 100.0),
        (-delta_stack, 0.1),
    )
    for diff_val, thresh in harm_axes:
        if diff_val >= thresh:
            return f"更差：{body}"
        if diff_val <= -thresh:
            return f"更优：{body}"
    return body


def _summarize_counterfactual(
    target_row: Mapping[str, Any],
    baseline: Mapping[str, float],
    variants: Sequence[Mapping[str, Any]],
) -> str:
    legal_vs = [v for v in variants if v.get("legal") and isinstance(v.get("metrics"), Mapping)]
    c_cur, r_cur = int(target_row["col"]), int(target_row["row"])
    d_cur = FACING_CN.get(_normalize_facing(target_row.get("dir")), "")
    cur_desc = f"({c_cur},{r_cur}) 朝{d_cur}"
    if not legal_vs:
        return f"当前 {cur_desc} 无可运行的合法对照变体"

    def _harm_score(v: Mapping[str, Any]) -> tuple[float, float, float, float, float]:
        # 正值越大表示偏离当前摆位后损失越严重
        return (
            -float(v.get("delta_win_prob") or 0.0),
            float(v.get("delta_leaks") or 0.0),
            float(v.get("delta_hp_loss") or 0.0),
            float(v.get("delta_boss_hp") or 0.0),
            -float(v.get("delta_stack") or 0.0),
        )

    def _significant_direction(harm: tuple[float, float, float, float, float], thresholds: tuple[float, ...]) -> int:
        for val, thr in zip(harm, thresholds):
            if val >= thr:
                return 1
            if val <= -thr:
                return -1
        return 0

    worst = max(legal_vs, key=_harm_score)
    best_alt = min(legal_vs, key=_harm_score)
    w_harm = _harm_score(worst)
    b_harm = _harm_score(best_alt)
    combat_thresholds = (0.05, 0.2, 0.5, 5000.0)

    # 先检查是否存在显著优于当前摆位的合法对照，避免在已有更优解时误报“当前明显占优”
    if _significant_direction(b_harm[:4], combat_thresholds) < 0:
        return (
            f"Python 5 种子对照显示「{best_alt['label']}」略优（{best_alt['verdict']}），"
            "当前摆位可能受 Rust 口径、防抖门控或神经网络先验影响"
        )
    # 显著战斗惩罚
    if _significant_direction(w_harm[:4], combat_thresholds) > 0:
        return f"当前 {cur_desc} 明显占优：若「{worst['label']}」，{worst['verdict']}"
    # 战果相近但叠层明显占优
    if w_harm[4] >= 0.5:
        return f"当前 {cur_desc} 主要由站位叠层驱动：若「{worst['label']}」，叠层分降 {w_harm[4]:.1f}"
    return "改朝向或回原位战果与叠层接近，此格主要受神经网络先验或防抖稳定策略驱动"


def evaluate_operator_counterfactual(
    record: Mapping[str, Any],
    uid: int,
    *,
    seed_count: int = DEFAULT_COUNTERFACTUAL_SEEDS,
    advisor: Any | None = None,
) -> dict[str, Any]:
    """按需单干员反事实真战验证（独立只读 BattleAdvisor · 固定种子 · (record_id, uid) LRU 缓存）。"""
    if not isinstance(record, Mapping):
        raise ValueError("record 必须为有效摆位记录字典")
    if isinstance(uid, bool):
        raise ValueError("uid 必须为整数")
    try:
        uid_int = int(uid)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效干员 uid: {uid!r}") from exc

    after_rows = [row for row in (record.get("after_plan") or ()) if isinstance(row, Mapping) and "uid" in row]
    if not after_rows:
        raise ValueError("记录中缺少 after_plan 棋盘阵容")

    target_row = next((row for row in after_rows if int(row["uid"]) == uid_int), None)
    if target_row is None:
        raise KeyError(f"摆位记录中不存在干员 uid={uid_int}")

    eff_seeds = max(1, min(30, int(seed_count or DEFAULT_COUNTERFACTUAL_SEEDS)))
    record_id = str(record.get("record_id") or "").strip()
    cache_key = (record_id, uid_int, eff_seeds)
    if record_id:
        with _CF_CACHE_LOCK:
            cached_val = _COUNTERFACTUAL_CACHE.get(cache_key)
            if cached_val is not None:
                _COUNTERFACTUAL_CACHE.move_to_end(cache_key)
                hit = deepcopy(cached_val)
                hit["cached"] = True
                return hit

    from combat_sim import PlacedUnit, can_place_unit_on_tile, compute_attack_cells

    env, mp, spec_by_uid = _reconstruct_readonly_env(record, after_rows)
    if uid_int not in spec_by_uid:
        raise ValueError(f"干员「{target_row.get('name', uid_int)}」无法在战斗模拟器词表中重建")

    eff_advisor = advisor if advisor is not None else _get_default_advisor()
    data_root = _resolve_stacking_data_root()
    round_num = int(env.round_num)

    # 解析可用格集合（尊重 record["tiles"] 的 allowed 标记）
    allowed_cells: set[tuple[int, int]] = set(mp.tiles.keys())
    raw_tiles = record.get("tiles") or ()
    if raw_tiles:
        explicit_disallowed = {
            (int(t["col"]), int(t["row"]))
            for t in raw_tiles
            if isinstance(t, Mapping) and t.get("allowed") is False
        }
        allowed_cells -= explicit_disallowed

    eff_wave_enemies = _merge_wave_enemies_with_bounties(
        record.get("wave_enemies"),
        record.get("bounties"),
    )
    wave_key = str(record.get("wave_enemy_key") or "").strip() or None
    enemy_effects = tuple(str(x).strip() for x in (record.get("enemy_effects") or ()) if str(x).strip()) or None
    enemy_buff_summary = record.get("enemy_buff_summary")
    boss_id = str(record.get("boss_id") or "").strip() or None
    state_for_stacking = {"round": round_num, "bench": record.get("bench") or ()}

    def _tile_legal(u_id: int, cell: tuple[int, int]) -> tuple[bool, str]:
        if cell not in mp.tiles:
            return False, f"目标格 {cell} 不在当前地图中"
        if cell not in allowed_cells:
            return False, f"目标格 {cell} 当前不可部署"
        tile = mp.tiles[cell]
        spec = spec_by_uid.get(u_id)
        if spec is None:
            return False, "干员战斗规格缺失"
        if not can_place_unit_on_tile(spec, tile):
            return False, f"地形不合法：地面干员「{spec.name}」无法站立在高台格 ({cell[0]},{cell[1]})"
        return True, ""

    def _eval_plan(pos_by_uid: Mapping[int, tuple[tuple[int, int], str]]) -> tuple[dict[str, float], Any]:
        plan_rows: list[dict[str, Any]] = []
        placed_units: list[PlacedUnit] = []
        for row in after_rows:
            u_id = int(row["uid"])
            spec = spec_by_uid.get(u_id)
            if spec is None or u_id not in pos_by_uid:
                continue
            (c, r_idx), face = pos_by_uid[u_id]
            tile = mp.tiles[(c, r_idx)]
            plan_rows.append({"uid": u_id, "cell": [c, r_idx], "dir": face})
            atk_cells = compute_attack_cells(c, r_idx, spec.range_offsets, face)
            sk_cells = (
                compute_attack_cells(c, r_idx, spec.skill_range_offsets, face)
                if spec.skill_range_offsets
                else frozenset()
            )
            placed_units.append(
                PlacedUnit(
                    unit=spec,
                    col=c,
                    row=r_idx,
                    facing=face,
                    is_high=tile.is_high,
                    attack_cells=atk_cells,
                    is_sealed_ground=tile.is_sealed_ground,
                    special_terrain=tile.special_terrain,
                    skill_attack_cells=sk_cells,
                )
            )
        pred = eff_advisor.predict_battle(
            env,
            tuple(placed_units),
            wave_enemy_key=wave_key,
            wave_enemies=eff_wave_enemies or None,
            seed_count=eff_seeds,
            hp=env.hp,
            max_hp=env.max_hp,
            round_num=round_num,
            enemy_effects=enemy_effects,
            enemy_buff_summary=enemy_buff_summary,
            boss_id=boss_id,
        )
        stack_info = evaluate_positional_stacking(
            plan_rows,
            placed_units,
            pred,
            state_for_stacking,
            data_root=data_root,
            round_num=round_num,
        )
        metrics = {
            "win_prob": round(float(getattr(pred, "win_prob", 0.0) or 0.0), 4),
            "expected_leaks": round(float(getattr(pred, "expected_leaks", 0.0) or 0.0), 4),
            "expected_hp_loss": round(float(getattr(pred, "expected_hp_loss", 0.0) or 0.0), 2),
            "boss_hp_remaining": round(_prediction_boss_hp_avg(pred), 2),
            "stack_score": round(float(stack_info.get("score", 0.0) or 0.0), 2),
        }
        return metrics, pred

    # 基准阵（当前 AI 最终阵）
    base_pos: dict[int, tuple[tuple[int, int], str]] = {
        int(row["uid"]): ((int(row["col"]), int(row["row"])), _normalize_facing(row.get("dir")))
        for row in after_rows
        if int(row["uid"]) in spec_by_uid
    }
    baseline_metrics, base_pred = _eval_plan(base_pos)

    cur_cell, cur_dir = base_pos[uid_int]
    before_by_uid: dict[int, Mapping[str, Any]] = {
        int(row["uid"]): row
        for row in (record.get("before_plan") or ())
        if isinstance(row, Mapping) and "uid" in row
    }
    prev_entry = before_by_uid.get(uid_int)
    raw_prev_cell = target_row.get("prev_cell")
    if isinstance(raw_prev_cell, (list, tuple)) and len(raw_prev_cell) >= 2:
        prev_cell: tuple[int, int] | None = (int(raw_prev_cell[0]), int(raw_prev_cell[1]))
    elif prev_entry is not None:
        prev_cell = (int(prev_entry["col"]), int(prev_entry["row"]))
    else:
        prev_cell = None
    prev_dir = _normalize_facing(
        target_row.get("prev_dir")
        or (prev_entry.get("dir") if prev_entry is not None else cur_dir)
    )
    is_newly_fielded = bool(
        target_row.get("newly_fielded", False)
        or target_row.get("deferred_staging", False)
        or str(target_row.get("delta_kind") or "") == "deployed"
    )

    # 构造对照变体计划
    # 项格式: (kind, label, col, row, dir, swapped_with, pos_map_or_None, skip_reason)
    variant_specs: list[tuple[str, str, int, int, str, str | None, dict[int, tuple[tuple[int, int], str]] | None, str]] = []

    if not is_newly_fielded and prev_cell is not None and prev_cell != cur_cell:
        occupant_uid = next(
            (o_uid for o_uid, (o_cell, _o_dir) in base_pos.items() if o_uid != uid_int and o_cell == prev_cell),
            None,
        )
        if occupant_uid is None:
            ok_a, reason_a = _tile_legal(uid_int, prev_cell)
            lbl = f"挪回原位 ({prev_cell[0]},{prev_cell[1]}) 朝{FACING_CN[prev_dir]}"
            if ok_a:
                pos_prev = dict(base_pos)
                pos_prev[uid_int] = (prev_cell, prev_dir)
                variant_specs.append(("prev_pos", lbl, prev_cell[0], prev_cell[1], prev_dir, None, pos_prev, ""))
            else:
                variant_specs.append(("prev_pos", lbl, prev_cell[0], prev_cell[1], prev_dir, None, None, reason_a))
        else:
            occ_row = next((r for r in after_rows if int(r["uid"]) == occupant_uid), {})
            occ_name = str(occ_row.get("name") or f"干员#{occupant_uid}")
            occ_before = before_by_uid.get(occupant_uid)
            if occ_before is not None and (int(occ_before["col"]), int(occ_before["row"])) == cur_cell:
                occ_restore_dir = _normalize_facing(occ_before.get("dir"))
            else:
                occ_restore_dir = base_pos[occupant_uid][1]
            ok_a, reason_a = _tile_legal(uid_int, prev_cell)
            ok_b, reason_b = _tile_legal(occupant_uid, cur_cell)
            lbl_swap = f"与「{occ_name}」互换回原位 ({prev_cell[0]},{prev_cell[1]}) 朝{FACING_CN[prev_dir]}"
            if ok_a and ok_b:
                pos_swap = dict(base_pos)
                pos_swap[uid_int] = (prev_cell, prev_dir)
                pos_swap[occupant_uid] = (cur_cell, occ_restore_dir)
                variant_specs.append(
                    ("swap_prev", lbl_swap, prev_cell[0], prev_cell[1], prev_dir, occ_name, pos_swap, "")
                )
            else:
                skip_msg = reason_b if not ok_b else reason_a
                variant_specs.append(
                    (
                        "swap_prev",
                        lbl_swap,
                        prev_cell[0],
                        prev_cell[1],
                        prev_dir,
                        occ_name,
                        None,
                        f"2 人互换不可行（{skip_msg}），已附带整盘回退对照",
                    )
                )
                # 自动兜底：生成整盘回退原阵 revert_all
                revert_pos: dict[int, tuple[tuple[int, int], str]] = {}
                used_cells: set[tuple[int, int]] = set()
                revert_ok = bool(before_by_uid)
                revert_err = ""
                if revert_ok:
                    for u_id in base_pos:
                        b_row = before_by_uid.get(u_id)
                        if b_row is not None:
                            rcell = (int(b_row["col"]), int(b_row["row"]))
                            rdir = _normalize_facing(b_row.get("dir"))
                        else:
                            rcell, rdir = base_pos[u_id]
                        ok_u, err_u = _tile_legal(u_id, rcell)
                        if not ok_u or rcell in used_cells:
                            revert_ok = False
                            revert_err = err_u or f"格位 ({rcell[0]},{rcell[1]}) 冲突"
                            break
                        used_cells.add(rcell)
                        revert_pos[u_id] = (rcell, rdir)
                else:
                    revert_err = "缺少完整原阵记录，无法整盘回退"
                variant_specs.append(
                    (
                        "revert_all",
                        "整盘回退原阵",
                        prev_cell[0],
                        prev_cell[1],
                        prev_dir,
                        None,
                        revert_pos if revert_ok else None,
                        "" if revert_ok else revert_err,
                    )
                )

    # 原地其余 3 个朝向（始终生成）
    for face in FACING_ORDER:
        if face == cur_dir:
            continue
        is_orig_face = bool(
            not is_newly_fielded
            and prev_cell == cur_cell
            and prev_dir == face
        )
        suffix = "（原朝向）" if is_orig_face else ""
        lbl_turn = f"原地转朝{FACING_CN[face]}{suffix}"
        pos_turn = dict(base_pos)
        pos_turn[uid_int] = (cur_cell, face)
        variant_specs.append(("turn", lbl_turn, cur_cell[0], cur_cell[1], face, None, pos_turn, ""))

    # 逐一运行对照变体
    variants_out: list[dict[str, Any]] = []
    for kind, label, v_col, v_row, v_dir, swapped_with, pos_map, skip_reason in variant_specs:
        if pos_map is None:
            variants_out.append(
                {
                    "label": label,
                    "kind": kind,
                    "col": v_col,
                    "row": v_row,
                    "dir": v_dir,
                    "swapped_with": swapped_with,
                    "legal": False,
                    "skip_reason": skip_reason or "地形或格位不可行",
                    "metrics": None,
                    "delta_win_prob": None,
                    "delta_leaks": None,
                    "delta_hp_loss": None,
                    "delta_boss_hp": None,
                    "delta_stack": None,
                    "verdict": skip_reason or "已跳过",
                }
            )
            continue
        m_var, _pred_var = _eval_plan(pos_map)
        d_win = round(m_var["win_prob"] - baseline_metrics["win_prob"], 4)
        d_leaks = round(m_var["expected_leaks"] - baseline_metrics["expected_leaks"], 4)
        d_hp = round(m_var["expected_hp_loss"] - baseline_metrics["expected_hp_loss"], 2)
        d_boss = round(m_var["boss_hp_remaining"] - baseline_metrics["boss_hp_remaining"], 2)
        d_stack = round(m_var["stack_score"] - baseline_metrics["stack_score"], 2)
        verdict = _format_variant_verdict(
            baseline=baseline_metrics,
            metrics=m_var,
            delta_win=d_win,
            delta_leaks=d_leaks,
            delta_hp=d_hp,
            delta_boss=d_boss,
            delta_stack=d_stack,
        )
        variants_out.append(
            {
                "label": label,
                "kind": kind,
                "col": v_col,
                "row": v_row,
                "dir": v_dir,
                "swapped_with": swapped_with,
                "legal": True,
                "skip_reason": "",
                "metrics": m_var,
                "delta_win_prob": d_win,
                "delta_leaks": d_leaks,
                "delta_hp_loss": d_hp,
                "delta_boss_hp": d_boss,
                "delta_stack": d_stack,
                "verdict": verdict,
            }
        )

    wave_match = str(getattr(base_pred, "wave_match", "") or "")
    sim_basis = str(getattr(base_pred, "sim_basis", "") or "")
    actual_seeds = int(getattr(base_pred, "seed_count", eff_seeds) or eff_seeds)
    engine_note = f"单席反事实对照（Python combat_sim · {eff_seeds} 固定种子，基准与变体同口径）"
    wave_note = (
        ""
        if wave_match in ("enemy_counts", "boss_id")
        else "本回合未捕获精确怪波，按该回合典型波次模拟"
    )
    summary_text = _summarize_counterfactual(target_row, baseline_metrics, variants_out)

    result: dict[str, Any] = {
        "engine_note": engine_note,
        "wave_note": wave_note,
        "record_id": record_id,
        "uid": uid_int,
        "operator_name": str(target_row.get("name") or f"干员#{uid_int}"),
        "seed_count": actual_seeds,
        "requested_seed_count": eff_seeds,
        "sim_basis": sim_basis,
        "wave_match": wave_match,
        "cached": False,
        "baseline": baseline_metrics,
        "variants": variants_out,
        "summary": summary_text,
    }

    if record_id:
        with _CF_CACHE_LOCK:
            _COUNTERFACTUAL_CACHE[cache_key] = deepcopy(result)
            _COUNTERFACTUAL_CACHE.move_to_end(cache_key)
            while len(_COUNTERFACTUAL_CACHE) > _COUNTERFACTUAL_CACHE_MAX:
                _COUNTERFACTUAL_CACHE.popitem(last=False)

    return result


__all__ = [
    "DEFAULT_MAX_RECORDS",
    "DEFAULT_COUNTERFACTUAL_SEEDS",
    "LayoutReviewStore",
    "resolve_review_store_path",
    "build_layout_review_record",
    "translate_layout_record",
    "record_layout_turn",
    "evaluate_operator_counterfactual",
    "get_cached_counterfactuals",
    "clear_counterfactual_cache",
]
