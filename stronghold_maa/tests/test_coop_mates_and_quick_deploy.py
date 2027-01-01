"""Regression tests for co-op teammate observation sanitization, layout fallback, and quick-deploy placement."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.alphaark_policy import AlphaArkBrain, Seat, UNSUPPORTED_VERSION_REASON_CODE
from agent.alphaark_runtime import AlphaArkError
from agent.rust_sim_search import sanitize_mates, sanitize_search_query
import agent.onnx_brain  # noqa: F401 - ensures stronghold_rl_ai is importable
import env as rl_env


def _mate_unit(uid: int, col: int, row: int, name: str, *, facing: str = "right", items=None) -> dict:
    return {
        "uid": uid,
        "cell": [col, row],
        "dir": facing,
        "name": name,
        "elite": False,
        "items": list(items or ()),
    }


def _make_stub_brain(*, ops=None, gear=None, runner=None) -> AlphaArkBrain:
    brain = object.__new__(AlphaArkBrain)
    brain.env = rl_env.StrongholdRLEnv()
    brain.ops = frozenset(ops if ops is not None else ("空弦", "陨星", "镜匠", "卡达", "涤火杰西卡", "慕斯"))
    brain.gear = frozenset(gear if gear is not None else ("精准狙击镜", "灵巧涡轮手套"))
    brain.runner = runner
    brain._deferred_field_cells = set()
    return brain


def test_sanitize_mates_filters_hidden_operators_unknown_gear_and_invalid_cells():
    raw_mates = [
        None,
        {
            "round": 8,
            "hp": 29,
            "level": 4,
            "cap": 8,
            "board": [
                _mate_unit(101, 0, 1, "涤火杰西卡", items=[{"name": "精准狙击镜", "elite": False}, {"name": "未知测试装备", "elite": False}]),
                _mate_unit(102, 1, 1, "“暴躁铁皮”", items=[{"name": "精准狙击镜", "elite": False}]),
                _mate_unit(103, 2, 1, "盟约·辅助干员"),
                _mate_unit(104, 9, 1, "慕斯"),  # out-of-bounds col
                _mate_unit(105, 0, 1, "空弦"),  # duplicate cell (0, 1)
                _mate_unit(101, 3, 2, "慕斯", facing="INVALID"),  # duplicate uid -> reassigned, invalid dir -> right
            ],
            "layers": {"维多利亚": 12},
            "_internal": "drop_me",
        },
        {
            "round": 99,  # invalid round -> dropped to None
            "hp": 10,
            "level": 4,
            "cap": 8,
            "board": [_mate_unit(101, 0, 1, "慕斯")],
        },
    ]

    cleaned = sanitize_mates(
        raw_mates,
        allowed_ops={"涤火杰西卡", "慕斯", "空弦"},
        allowed_gear={"精准狙击镜"},
    )

    assert cleaned[0] is None
    assert cleaned[2] is None
    mate = cleaned[1]
    assert isinstance(mate, dict)
    assert "_internal" not in mate
    assert [u["name"] for u in mate["board"]] == ["涤火杰西卡", "慕斯"]
    assert mate["board"][0]["items"] == [{"name": "精准狙击镜", "elite": False}]
    assert mate["board"][1]["dir"] == "right"
    assert mate["board"][0]["uid"] != mate["board"][1]["uid"]
    assert 1 <= mate["board"][1]["uid"] < 10000
    assert mate["cap"] == 8


def test_sanitize_search_query_rejects_over_cap_mate_and_clamps_caps():
    over_board = [_mate_unit(101 + i, i % 7, i // 7, "慕斯") for i in range(13)]
    q = {
        "_internal": 1,
        "cap": 6,
        "board": [_mate_unit(i + 1, i % 7, i // 7, "慕斯") for i in range(8)],
        "mates": [
            {"round": 5, "level": 3, "cap": 4, "board": [_mate_unit(101 + i, i, 1, "慕斯") for i in range(6)]},
            {"round": 5, "level": 3, "cap": 8, "board": over_board},
        ],
    }
    clean = sanitize_search_query(q, allowed_ops={"慕斯"}, allowed_gear=set())
    assert "_internal" not in clean
    assert clean["cap"] == 8
    assert clean["mates"][0]["cap"] == 6
    assert clean["mates"][1] is None


def test_prepare_engine_query_strips_rage_ironhide_from_mates_before_layout():
    seen_payloads = []

    class FakeRunner:
        def request(self, op, state=None):
            seen_payloads.append((op, state))
            for mate in (state or {}).get("mates") or ():
                if isinstance(mate, dict):
                    for unit in mate.get("board") or ():
                        if unit["name"] == "“暴躁铁皮”":
                            raise AlphaArkError("AlphaArk 拒绝当前观测 unknown operator “暴躁铁皮”")
            return {"plan": [{"uid": 1, "cell": [0, 2], "dir": "right"}], "source": "prepfin"}

    brain = _make_stub_brain(runner=FakeRunner())
    q = {
        "round": 8,
        "map": "m04",
        "board": [_mate_unit(1, 4, 2, "空弦")],
        "mates": [
            {
                "round": 8,
                "hp": 29,
                "level": 4,
                "cap": 8,
                "board": [
                    _mate_unit(101, 0, 1, "涤火杰西卡"),
                    _mate_unit(102, 1, 1, "“暴躁铁皮”"),
                ],
            }
        ],
        "unite": True,
        "_boss_override": True,
    }
    reply = brain._request_layout_with_mate_fallback(q)
    assert reply["source"] == "prepfin"
    # Pre-filtering succeeds on the very first attempt with zero retries and keeps the healthy unit.
    assert len(seen_payloads) == 1
    op, wire = seen_payloads[0]
    assert op == "layout"
    assert "_boss_override" not in wire
    assert [u["name"] for u in wire["mates"][0]["board"]] == ["涤火杰西卡"]


def test_layout_fallback_isolates_single_bad_mate_then_all_mates():
    calls = []

    class SingleBadMateRunner:
        def request(self, op, state=None):
            calls.append(state)
            mates = (state or {}).get("mates") or []
            if isinstance(mates[1], dict):
                raise AlphaArkError("AlphaArk 拒绝当前观测 bad mate payload")
            return {"plan": [{"uid": 1, "cell": [0, 1], "dir": "right"}], "source": "prepfin"}

    brain = _make_stub_brain(runner=SingleBadMateRunner())
    base_q = {
        "round": 8,
        "map": "m04",
        "board": [_mate_unit(1, 4, 2, "空弦")],
        "mates": [
            {"round": 8, "hp": 20, "level": 4, "cap": 8, "board": [_mate_unit(101, 0, 1, "慕斯")]},
            {"round": 8, "hp": 25, "level": 4, "cap": 8, "board": [_mate_unit(101, 0, 1, "涤火杰西卡")]},
        ],
        "unite": True,
    }
    reply = brain._request_layout_with_mate_fallback(base_q)
    assert reply["source"] == "prepfin"
    # Call 0: both mates -> fail; Call 1: drop mate 0 -> fail; Call 2: drop mate 1 -> succeeds keeping mate 0 & unite=True.
    assert len(calls) == 3
    assert calls[2]["mates"][0] is not None and calls[2]["mates"][1] is None
    assert calls[2]["unite"] is True

    # Multiple bad mates -> falls back to mate-free layout with unite=False.
    multi_calls = []

    class MultiBadMateRunner:
        def request(self, op, state=None):
            multi_calls.append(state)
            if any(isinstance(m, dict) for m in (state or {}).get("mates") or ()):
                raise AlphaArkError("AlphaArk 拒绝当前观测 bad mates")
            return {"plan": [{"uid": 1, "cell": [0, 1], "dir": "right"}], "source": "prepfin"}

    brain2 = _make_stub_brain(runner=MultiBadMateRunner())
    reply2 = brain2._request_layout_with_mate_fallback(base_q)
    assert reply2["source"] == "prepfin"
    assert multi_calls[-1]["mates"] == [None, None]
    assert multi_calls[-1]["unite"] is False


def test_layout_fallback_does_not_mask_own_board_error_or_timeout():
    class OwnErrorRunner:
        def __init__(self, msg: str, reason_code: str = ""):
            self.msg = msg
            self.reason_code = reason_code
            self.calls = 0

        def request(self, op, state=None):
            self.calls += 1
            err = AlphaArkError(self.msg)
            if self.reason_code:
                err.reason_code = self.reason_code
            raise err

    base_q = {
        "round": 8,
        "map": "m04",
        "board": [_mate_unit(1, 4, 2, "空弦")],
        "mates": [{"round": 8, "hp": 20, "level": 4, "cap": 8, "board": [_mate_unit(101, 0, 1, "慕斯")]}],
    }

    # Timeout must NOT retry.
    timeout_runner = OwnErrorRunner("AlphaArk 运行失败，已停止操作。推理超时")
    brain_t = _make_stub_brain(runner=timeout_runner)
    with pytest.raises(AlphaArkError, match="推理超时"):
        brain_t._request_layout_with_mate_fallback(base_q)
    assert timeout_runner.calls == 1

    # Unsupported version must NOT retry.
    ver_runner = OwnErrorRunner("unsupported", reason_code=UNSUPPORTED_VERSION_REASON_CODE)
    brain_v = _make_stub_brain(runner=ver_runner)
    with pytest.raises(AlphaArkError):
        brain_v._request_layout_with_mate_fallback(base_q)
    assert ver_runner.calls == 1

    # Genuine own-board error fails even without mates and re-raises original error.
    own_runner = OwnErrorRunner("AlphaArk 拒绝当前观测 duplicate map tile")
    brain_o = _make_stub_brain(runner=own_runner)
    with pytest.raises(AlphaArkError, match="duplicate map tile"):
        brain_o._request_layout_with_mate_fallback(base_q)
    assert own_runner.calls == 2  # initial + single mate-free fallback (no redundant single-drop when len(active_idx)==1)


def test_quick_field_placement_places_ranged_on_safe_backline_and_avoids_hazards():
    brain = _make_stub_brain()

    def run_quick(map_id: str, op_names: list[str]) -> list[tuple[str, tuple[int, int]]]:
        mp = brain.env.catalog.maps[map_id]
        tiles = [[c, r, t.is_high] for (c, r), t in sorted(mp.tiles.items())]
        board = []
        pieces = {}
        picked = []
        for idx, name in enumerate(op_names, start=101):
            piece = {"uid": idx, "name": name, "canonical_name": name, "elite": False, "items": [], "slot": idx - 101}
            pieces[idx] = piece
            seat = Seat(
                state={"map": map_id, "tiles": tiles, "board": list(board), "bench": [piece]},
                pieces=dict(pieces),
            )
            plan = brain._quick_field_placement(seat, idx, record=False)
            cell = (int(plan["cell"][0]), int(plan["cell"][1]))
            picked.append((name, cell))
            board.append({**piece, "cell": list(cell), "dir": plan["dir"]})
        return picked

    # m04 (no high ground, infection at (3,1)/(3,2), sealed backline at (0,1)/(0,2)):
    m04_picks = run_quick("m04", ["镜匠", "空弦", "陨星"])
    assert m04_picks[0][1] not in {(3, 1), (3, 2)}  # melee avoids infection tile
    assert m04_picks[1][1] in {(0, 1), (0, 2)}  # sniper -> sealed backline, not (3,2)/(4,2)
    assert m04_picks[2][1] in {(0, 1), (0, 2)}  # second sniper -> other sealed backline

    # m03 (high ground at back (0,2)/(1,2) and front (4,1)/(5,1)):
    m03_picks = run_quick("m03", ["空弦", "陨星"])
    assert {m03_picks[0][1], m03_picks[1][1]} == {(0, 2), (1, 2)}

    # m06 (mire at (4,0)/(4,1)/(4,2), high ground at (1,2)/(2,1)/(3,0)):
    m06_picks = run_quick("m06", ["镜匠", "空弦"])
    assert m06_picks[0][1] not in {(4, 0), (4, 1), (4, 2)}  # melee avoids mire
    assert m06_picks[1][1] in {(1, 2), (2, 1), (3, 0)}  # sniper takes high ground


def test_rust_sim_search_rerank_sanitizes_mates_with_brain_vocab(monkeypatch):
    from agent import rust_sim_search

    captured = {}

    class FakeWorker:
        cancel = SimpleNamespace(is_set=lambda: False)

        def search(self, q, plans, control, end):
            captured["q"] = q
            return {
                "plan": plans[0],
                "mode": "coop",
                "candidates": [],
                "search": {"fights": 16, "win": 1.0},
            }

        def close(self):
            pass

    brain = _make_stub_brain()
    brain._sim_worker = FakeWorker()
    brain.battle_sim_search_seconds = 5.0
    mp = brain.env.catalog.maps["m04"]
    tiles = [[c, r, t.is_high] for (c, r), t in sorted(mp.tiles.items())]
    p1 = {"uid": 1, "name": "镜匠", "canonical_name": "镜匠", "elite": False, "items": [], "cell": [1, 3], "dir": "up"}
    p2 = {"uid": 2, "name": "空弦", "canonical_name": "空弦", "elite": False, "items": [], "cell": [0, 2], "dir": "right"}
    q = {
        "round": 8, "map": "m04", "cap": 8, "tiles": tiles,
        "board": [p1, p2],
        "mates": [{
            "round": 8, "hp": 29, "level": 4, "cap": 8,
            "board": [
                _mate_unit(101, 0, 1, "涤火杰西卡"),
                _mate_unit(102, 1, 1, "“暴躁铁皮”"),
            ],
        }],
    }
    seat = Seat(state=q, pieces={1: p1, 2: p2})
    seat.layout_control = SimpleNamespace(
        is_coop=True,
        turn_started=1000.0,
        preference="balanced",
        interrupted=lambda force=False: False,
        search_limits=lambda boss_deep_search=False: (100, 5.0),
    )
    reply = {
        "plan": [{"uid": 1, "cell": [1, 3], "dir": "up"}, {"uid": 2, "cell": [0, 1], "dir": "right"}],
        "source": "scorer",
        "candidates": [],
    }
    monkeypatch.setattr(rust_sim_search.time, "monotonic", lambda: 1001.0)
    meta = rust_sim_search.rerank(brain, seat, q, reply, mp, 1001.0, {})
    assert meta and meta["used"] is True
    assert [u["name"] for u in captured["q"]["mates"][0]["board"]] == ["涤火杰西卡"]


def test_alphaark_swaps_sanitizes_mates_before_request():
    from agent import alphaark_swaps

    seen = {}

    class FakeRunner:
        def request(self, op, state=None):
            seen["op"] = op
            seen["state"] = state
            return {"swaps": []}

    brain = _make_stub_brain(runner=FakeRunner())
    brain._swap_plan = None
    p_board = {"uid": 1, "name": "镜匠", "canonical_name": "镜匠", "elite": False, "items": [], "cell": [1, 3], "dir": "up"}
    p_bench = {"uid": 100, "name": "空弦", "canonical_name": "空弦", "elite": False, "items": [], "slot": 0}
    q = {
        "round": 8, "map": "m04", "level": 4, "money": 0, "free": 0, "cap": 8, "promo": False,
        "tiles": [[1, 3, False]], "board": [p_board], "bench": [p_bench], "unknown_bench": [],
        "mates": [{"round": 8, "hp": 29, "level": 4, "cap": 8, "board": [_mate_unit(101, 0, 1, "涤火杰西卡"), _mate_unit(102, 1, 1, "“暴躁铁皮”")]}],
    }
    seat = Seat(state=q, pieces={1: p_board, 100: p_bench})
    st = SimpleNamespace(is_ready=False, is_battle=False, is_spectating=False, in_promo_pick=False, bench_summons=())
    sentinel = object()
    res = alphaark_swaps.finish_step(brain, seat, st, locked=set(), blocked=set(), end=sentinel)
    assert res is sentinel
    assert seen["op"] == "swaps"
    assert [u["name"] for u in seen["state"]["mates"][0]["board"]] == ["涤火杰西卡"]


def test_real_v040_engine_handles_mate_with_rage_ironhide():
    from agent import alphaark_v040

    st = alphaark_v040.status(alphaark_v040.ROOT)
    if not st.get("available"):
        pytest.skip("AlphaArk v0.4.0 not installed")

    runner = alphaark_v040.Runner(coop=True)
    try:
        cat = runner.request("catalog")
        brain = _make_stub_brain(ops=cat["operators"], gear=cat["items"], runner=runner)
        mp = brain.env.catalog.maps["m04"]
        tiles = [[c, r, t.is_high] for (c, r), t in sorted(mp.tiles.items())]
        q = {
            "round": 8, "map": "m04", "level": 4, "money": 0, "hp": 25,
            "frozen": False, "free": 0, "upgrade": 12, "cap": 8, "promo": False,
            "band": "band_bonus", "bans": [], "layers": {},
            "tiles": tiles,
            "board": [
                _mate_unit(1, 3, 2, "镜匠"),
                _mate_unit(2, 4, 2, "空弦"),
            ],
            "bench": [], "bag": [], "unknown_bench": [], "unknown_bag": [],
            "trial": True, "search": True, "ms": 1000, "unite": True, "team_lp": 80,
            "mates": [
                {
                    "round": 8, "hp": 29, "level": 4, "cap": 8,
                    "board": [
                        _mate_unit(101, 0, 1, "涤火杰西卡"),
                        _mate_unit(102, 1, 1, "“暴躁铁皮”"),
                        _mate_unit(103, 2, 1, "盟约·辅助干员"),
                    ],
                    "layers": {},
                }
            ],
        }
        reply = brain._request_layout_with_mate_fallback(q)
        assert reply.get("source") == "prepfin"
        plan_by_uid = {int(p["uid"]): tuple(p["cell"]) for p in reply["plan"]}
        assert set(plan_by_uid) == {1, 2}
    finally:
        runner.close()
