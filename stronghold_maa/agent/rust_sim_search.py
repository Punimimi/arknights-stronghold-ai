"""One lazily started, data-only search worker per brain. Never mount a weight bank."""
from __future__ import annotations

import atexit
import json
from pathlib import Path
import queue
import subprocess
import threading
import time
import weakref

from . import engine_profiles
from .coop_support import coop_turn_prep_limit_sec

_ROOT = Path(__file__).resolve().parents[1]
_TABLES = ("simdata_v3_1_1_diy_p1.json", "loadout_v3_1_1.json", "diy_pool.json",
           "bossrules_mode_multi_abyss.json", "tables_v3_1_1.json", "diy_v3_1_1.json")
_workers = weakref.WeakSet()
_guard = threading.RLock()


def data_dir(coop):
    buff = "enemy_buffs_multi_abyss.json" if coop else "enemy_buffs_single20.json"
    base = ("backups", "bands", "bonds", "bosses", "chess", "choices", "config", "effects",
            "enemies", "factions", "garrisons", "items", "stages", "tokens", "tuning", "waves")
    econ = ("cycle_dps2", "loadout", "map", "rates", "rates_skillref", "rates_user", "zones", "full/vocab")
    required = (*_TABLES, buff, *(f"data/{n}.json" for n in base),
                *(f"training/econ/versions/v3_1_1/{n}.json" for n in econ))
    for root in (_ROOT / "sim_data", _ROOT / "models" / "sim_data", _ROOT / "models" / "alphaark_v040"):
        if all((root / name).is_file() for name in required):
            return root
    raise FileNotFoundError("未安装完整的静态战斗数据")


def deadline(control, q, started, limit, *, boss_deep_search: bool = False):
    try:
        budget_sec = control.search_limits(boss_deep_search=boss_deep_search)[1]
    except TypeError:
        budget_sec = control.search_limits()[1]
    end = started + min(limit, budget_sec)
    if control.is_coop:
        start = control.turn_started
        if start is None or start > started:
            return started
        reserve = max(12, 5 + len(q["board"]))
        end = min(end, start + coop_turn_prep_limit_sec(q["round"]) - reserve)
    return end


class Cancelled(Exception):
    pass


def _exchange(proc, payload, result):
    try:
        proc.stdin.write(payload)
        proc.stdin.flush()
        result.put(json.loads(proc.stdout.readline(1048576)))
    except (ValueError, OSError) as exc:
        result.put({"error": str(exc)})


_VALID_FACINGS = frozenset({"left", "right", "up", "down"})


def _as_strict_int(val) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def sanitize_mates(raw_mates, *, allowed_ops=None, allowed_gear=None) -> list:
    """清洗发往 Rust 引擎的联机队友棋盘列表。

    - 过滤队友棋盘中引擎词表未收录的隐藏/表外干员（如“暴躁铁皮”、盟约·辅助干员）与未知装备，
      保留同席其余合法干员继续参与联机推演，防止整次终局摆位被 unknown operator 拒收。
    - 校验坐标范围 [0..6]x[0..3]、重复格、uid 范围与 deploy cap（≤12）。
    - 非 dict 项维持 None（代表已淘汰席位）。
    """
    fixed_mates = []
    for row in raw_mates:
        if not isinstance(row, dict):
            fixed_mates.append(None)
            continue
        m_board = row.get("board")
        if not isinstance(m_board, list):
            fixed_mates.append(None)
            continue
        m_round = _as_strict_int(row.get("round"))
        if m_round is None:
            m_round = 1
        m_level = _as_strict_int(row.get("level"))
        if m_level is None:
            m_level = 1
        if not (1 <= m_round <= 15 and 1 <= m_level <= 6):
            fixed_mates.append(None)
            continue

        clean_board = []
        used_cells: set[tuple[int, int]] = set()
        used_uids: set[int] = set()
        next_uid = 101
        for unit in m_board:
            if not isinstance(unit, dict):
                continue
            name = str(unit.get("name") or "").strip()
            if not name:
                continue
            if allowed_ops is not None and name not in allowed_ops:
                continue
            raw_cell = unit.get("cell")
            if not isinstance(raw_cell, (list, tuple)) or len(raw_cell) != 2:
                continue
            col = _as_strict_int(raw_cell[0])
            row_idx = _as_strict_int(raw_cell[1])
            if col is None or row_idx is None or not (0 <= col <= 6 and 0 <= row_idx <= 3):
                continue
            cell = (col, row_idx)
            if cell in used_cells:
                continue
            used_cells.add(cell)

            uid = _as_strict_int(unit.get("uid"))
            if uid is None or not (1 <= uid < 10000) or uid in used_uids:
                while next_uid in used_uids and next_uid < 10000:
                    next_uid += 1
                if next_uid >= 10000:
                    continue
                uid = next_uid
                next_uid += 1
            used_uids.add(uid)

            facing = str(unit.get("dir") or "right").strip().lower()
            if facing not in _VALID_FACINGS:
                facing = "right"

            clean_items = []
            raw_items = unit.get("items")
            if isinstance(raw_items, list):
                for item in raw_items:
                    if len(clean_items) >= 4:
                        break
                    if not isinstance(item, dict):
                        continue
                    item_name = str(item.get("name") or "").strip()
                    if not item_name:
                        continue
                    if allowed_gear is not None and item_name not in allowed_gear:
                        continue
                    clean_items.append({"name": item_name, "elite": bool(item.get("elite"))})

            clean_board.append({
                "uid": uid,
                "cell": [col, row_idx],
                "dir": facing,
                "name": name,
                "elite": bool(unit.get("elite")),
                "items": clean_items,
            })

        if len(clean_board) > 12:
            fixed_mates.append(None)
            continue

        m_copy = {k: v for k, v in row.items() if not str(k).startswith("_")}
        m_copy["round"] = m_round
        m_copy["level"] = m_level
        m_copy["board"] = clean_board
        m_cap = _as_strict_int(m_copy.get("cap"))
        if m_cap is None or m_cap <= 0:
            m_cap = 8
        m_copy["cap"] = min(12, max(1, m_cap, len(clean_board)))
        fixed_mates.append(m_copy)
    return fixed_mates


def sanitize_search_query(q: dict, *, allowed_ops=None, allowed_gear=None) -> dict:
    """清洗发往 Rust 搜索引擎的局面载荷：补齐本机与联机队友 deploy cap，过滤队友表外干员/装备并剔除非法超编队友防整席崩溃。"""
    clean = {k: v for k, v in q.items() if not str(k).startswith("_")}
    board = clean.get("board")
    if isinstance(board, list):
        try:
            raw_cap = int(clean.get("cap") or 8)
        except (TypeError, ValueError):
            raw_cap = 8
        clean["cap"] = min(12, max(1, raw_cap, len(board)))
    raw_mates = clean.get("mates")
    if isinstance(raw_mates, list):
        clean["mates"] = sanitize_mates(
            raw_mates,
            allowed_ops=allowed_ops,
            allowed_gear=allowed_gear,
        )
    return clean


class Worker:
    def __init__(self):
        self.proc = self.mode = None
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        with _guard:
            _workers.add(self)

    def _stop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass

    def close(self):
        self.cancel.set()
        with self.lock:
            self._stop()

    def _ask(self, request, end, control):
        raw = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
        if len(raw) > 262144:
            raise ValueError("候选消息过大")
        result = queue.Queue()
        threading.Thread(target=_exchange, args=(self.proc, raw, result), daemon=True).start()
        while True:
            if self.cancel.is_set() or control.interrupted():
                raise Cancelled
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("搜索已到时限")
            try:
                reply = result.get(timeout=min(.05, left))
            except queue.Empty:
                continue
            if "error" in reply:
                raise ValueError(reply["error"])
            return reply["result"]

    def search(self, q, plans, control, end):
        # A second caller must not spend the cooperative reserve waiting for a busy worker.
        if not self.lock.acquire(blocking=False):
            raise TimeoutError("推演进程忙")
        try:
            coop = control.is_coop
            if self.cancel.is_set() or control.interrupted():
                raise Cancelled
            if end - time.monotonic() < .5:
                raise TimeoutError("余时不足")
            try:
                if self.mode != coop or self.proc is None or self.proc.poll() is not None:
                    self._stop()
                    folder = data_dir(coop)
                    args = [str(engine_profiles.validate_engine(force=True)), "--sim-only"]
                    if coop:
                        args.append("--coop")
                    self.proc = subprocess.Popen(args, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                 stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
                    self.mode = coop
                    status = self._ask({"op": "status"}, end, control)
                    if status.get("sim_only") is not True or status.get("coop") != coop or status.get("threads") != 4:
                        raise ValueError("搜索引擎协议不匹配")
                left = end - time.monotonic()
                if left < .5:
                    raise TimeoutError("启动后余时不足")
                # Leave time for the last parallel batch and IPC, including cold startup.
                ms = int((left - min(.25, left * .15)) * 1000)
                q_wire = sanitize_search_query(q)
                try:
                    out = self._ask(dict(op="search_candidates", q=q_wire, candidates=plans,
                                         preference=control.preference, ms=ms, unite=coop), end, control)
                except ValueError:
                    # 联机容错：若个别队友含未知新干员/异常装备导致整席报错，隔离剔除坏队友重跑，绝不误杀本机 Rust 四线程推演
                    mates = q_wire.get("mates") if coop else None
                    active_idx = [i for i, m in enumerate(mates or ()) if isinstance(m, dict)]
                    if not active_idx or (end - time.monotonic()) < 0.7:
                        raise
                    out = None
                    # 优先尝试逐个剔除单个问题队友（保留其余健康队友参与联机首领推演）
                    for drop_i in active_idx:
                        if (end - time.monotonic()) < 0.7:
                            break
                        trial_q = dict(q_wire)
                        trial_mates = list(mates)
                        trial_mates[drop_i] = None
                        trial_q["mates"] = trial_mates
                        ms_retry = max(250, int(((end - time.monotonic()) - min(.2, (end - time.monotonic()) * .15)) * 1000))
                        try:
                            out = self._ask(dict(op="search_candidates", q=trial_q, candidates=plans,
                                                 preference=control.preference, ms=ms_retry, unite=coop), end, control)
                            break
                        except ValueError:
                            continue
                    # 若多名队友异常且非 Boss 波（或单席可退），再尝试清空 mates 保留本机 Rust 推演
                    if out is None and (end - time.monotonic()) >= 0.7:
                        trial_q = dict(q_wire)
                        trial_q["mates"] = [None for _ in mates]
                        ms_retry = max(250, int(((end - time.monotonic()) - min(.2, (end - time.monotonic()) * .15)) * 1000))
                        out = self._ask(dict(op="search_candidates", q=trial_q, candidates=plans,
                                             preference=control.preference, ms=ms_retry, unite=False), end, control)
                if self.cancel.is_set() or control.interrupted(force=True):
                    raise Cancelled
                return out
            except Exception:
                self._stop()
                raise
        finally:
            self.lock.release()


def close_all():
    with _guard:
        workers = list(_workers)
    for worker in workers:
        try:
            worker.close()
        except Exception:
            pass


atexit.register(close_all)


def _active_manual_boss_override(
    round_num: int,
    *,
    boss_override: str | None = None,
    hidden_boss_override: str | None = None,
) -> str:
    if boss_override is None and hidden_boss_override is None:
        try:
            from .alphaark_sim_rerank import read_uabq_policy_prefs
            prefs = read_uabq_policy_prefs()
            boss_override = prefs.get("boss_override", "")
            hidden_boss_override = prefs.get("hidden_boss_override", "")
        except Exception:
            boss_override = ""
            hidden_boss_override = ""
    mb = str(boss_override or "").strip()
    mhb = str(hidden_boss_override or "").strip()
    try:
        rnd = int(round_num or 0)
    except (TypeError, ValueError):
        rnd = 0
    # At R15, only hidden_boss_override overrides the auto-detected hidden boss;
    # R14 boss_override must not clobber state.hidden_boss_id.
    return mhb if rnd >= 15 else mb


def observation(
    q,
    state,
    *,
    boss_override: str | None = None,
    hidden_boss_override: str | None = None,
):
    """Only public same-round teammate fields. Keep the live seat and links intact."""
    if state.round_num != q.get("round"):
        return
    if state.live_effects or state.enemy_effects:
        q["effects"] = list(state.live_effects or state.enemy_effects)
    if state.live_bounties:
        q["bounties"] = list(state.live_bounties)
    if state.wave_enemy_key:
        q["wave_enemy_key"] = state.wave_enemy_key
    manual_locked = bool(q.get("_boss_override") or q.get("boss_override")) and bool(str(q.get("boss") or "").strip())
    if not manual_locked:
        manual_boss = _active_manual_boss_override(
            q.get("round", 0),
            boss_override=boss_override,
            hidden_boss_override=hidden_boss_override,
        )
        if manual_boss:
            q["boss"] = manual_boss
            q["_boss_override"] = True
        else:
            rnd = int(q.get("round") or 0)
            boss = state.hidden_boss_id if rnd >= 15 else state.boss_id
            if not boss and rnd >= 15:
                boss = _active_manual_boss_override(
                    14, boss_override=boss_override, hidden_boss_override=hidden_boss_override,
                ) or state.boss_id
            if boss:
                q["boss"] = boss
    if state.is_coop_mode:
        q["mates"] = list(state.live_mates)
        if state.team_lp is not None:
            q["team_lp"] = state.team_lp


def rerank(brain, seat, q, reply, mp, started, cache, *, boss_deep_search: bool = False):
    # Legacy runners may only echo the board, without requesting a comparison.
    # Boss and classic runners supply just their selected proposal, even at R14/R15.
    if not reply.get("plan") and not reply.get("candidates"):
        return None
    if not reply.get("candidates") and not reply.get("source"):
        baseline = brain._layout_current_board_plan(seat, {(c,r) for c,r,_ in q["tiles"]})
        if baseline and brain._layout_plan_signature(reply["plan"]) == brain._layout_plan_signature(baseline):
            return None
    control = seat.layout_control
    if control.interrupted(force=True):
        return {"used": False, "reason": "disabled"}
    end = deadline(control, q, started, brain.battle_sim_search_seconds, boss_deep_search=boss_deep_search)
    current = brain._layout_current_board_plan(seat, {(c,r) for c,r,_ in q["tiles"]})
    if not current or seat.unknown_board or reply.get("owner_lock"):
        return None
    if end - time.monotonic() < .5:
        return {"used": False, "reason": "coop_expired" if control.is_coop else "engine_time"}
    expected = {x["uid"] for x in current}
    allowed = {(c, r) for c, r, _ in q["tiles"]}
    plans, seen = [], set()
    for item in [reply, *(reply.get("candidates") or [])]:
        try:
            rows = item["plan"] if isinstance(item, dict) else item
            signature = brain._layout_plan_signature(rows)
            if signature in seen or len(signature) != len(expected) or {x[0] for x in signature} != expected:
                continue
            if len({x[1:3] for x in signature} & allowed) != len(expected):
                continue
            if any(x[3] not in ("left", "right", "up", "down") for x in signature):
                continue
            seen.add(signature)
            plans.append(rows)
        except (TypeError, KeyError, ValueError, IndexError):
            continue
    if not plans:
        return None
    with _guard:
        worker = getattr(brain, "_sim_worker", None)
        if worker is None or worker.cancel.is_set():
            worker = brain._sim_worker = Worker()
            weakref.finalize(brain, worker.close)
    preference = control.preference
    q_for_search = sanitize_search_query(
        q,
        allowed_ops=getattr(brain, "ops", None),
        allowed_gear=getattr(brain, "gear", None),
    )
    try:
        out = worker.search(q_for_search, plans, control, end)
    except TimeoutError:
        return {"used": False, "reason": "search_timeout"}
    except Cancelled:
        reply["plan"] = current
        return {"used": False, "reason": "interrupted_or_reserve"}
    result = out["search"]
    if not result or result.get("error") or not result.get("fights"):
        raise ValueError("没有可用的模拟结果")
    plan = out["plan"]
    for row in plan:
        uid = row["uid"]
        if uid in expected and uid not in cache:
            cache[uid] = brain._mirror_unit(seat.identity(uid)).to_combat_spec()
    brain._layout_candidate_placed(seat, plan, mp, expected, allowed, cache)
    if result.get("why") or ("win" not in result and "kill" not in result):
        plan = current
    signature = brain._layout_plan_signature(plan)
    changed = signature != brain._layout_plan_signature(current)
    reply["plan"] = plan
    if "kept_current" in reply:
        reply["kept_current"] = not changed
    reply["picked"] = next((x.get("index", i) for i,x in enumerate(reply.get("candidates") or [])
                            if isinstance(x, dict) and x.get("plan") == plan), None)
    return dict(used=True, reason="rust_search", changed=changed, preference=preference,
                elapsed_ms=round((time.monotonic()-started)*1000), mode=out["mode"],
                total_evals=result["fights"] + (result.get("unite") or {}).get("fights", 0),
                search=result, candidates=out["candidates"])
