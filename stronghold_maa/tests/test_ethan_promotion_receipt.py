"""M24 R11 – a third copy appears and merges in the same frame as the sale."""
from __future__ import annotations

from copy import deepcopy

import pytest

from agent.packet_fast import PacketMatchState
from agent.packet_receipts import PendingReceipt
from test_packet_ocr_review import game, sync  # noqa: F401


def _unit(slot, name, uid, elite=False):
    return dict(slot=slot, name=name, entity_id=uid, elite=elite, equips=[],
                equip_items=[], is_summon=False, occupied=True)


def _r11():
    cards = [_unit(2, "阿米娅", 790), _unit(3, "真理", 785), _unit(5, "真理", 886),
             _unit(6, "渡桥", 737), _unit(7, "伊桑", 884), _unit(8, "铃兰", 879),
             _unit(9, "卡达", 887)]
    base = dict(my_seat=4, seat=4, mode_id="mode_multi_abyss", source_msg=306,
                round_num=11, level=4, is_rest_phase=True, is_decision_phase=False,
                inventory_observed=True, roster_known=True, is_ready=False, is_battle=False,
                frozen=False, units=[dict(col=3, row=3, name="卡涅利安", elite=False)],
                equip_bag=[])
    before = sync(629, **base, money=0, bench=cards, shop_cards=[], in_promo_pick=False)
    offers = [dict(slot=i, name=name, kind="operator", price=0, bought=False, uncertain=False)
              for i, name in enumerate(("棘刺", "乌尔比安", "阿米娅"), 3)]
    after = sync(630, **deepcopy(base), money=1, in_promo_pick=True, shop_cards=offers,
                 bench=deepcopy([cards[0], cards[3], _unit(7, "真理", 888, True), *cards[5:]]))
    return before, after


def _snow_promotion(slot=8, rnd=9):
    """合成样本。棋盘本体和不参与合成的召唤物共用编号。"""
    before, after = _r11()
    for ev in (before, after):
        ev.payload.update(round_num=rnd, units=[dict(col=3, row=3, name="伺夜", entity_id=300)])
        ev.payload["bench"] = [_unit(1, "阿米娅", 100),
                               dict(_unit(2, "伺夜·召唤物", 300), is_summon=True)]
    before.payload["bench"].extend([_unit(4, "雪猎", 101), _unit(6, "伊桑", 102), _unit(8, "雪猎", 103)])
    after.payload["bench"].append(_unit(slot, "雪猎", 201, True))
    return before, after


@pytest.mark.parametrize("slot,rnd", [(8, 9), (4, 9), (6, 9), (8, 15)])
def test_merge_in_any_participant_slot_advances_on_personal_sync(game, slot, rnd):
    before, after = _snow_promotion(slot, rnd)
    pf = game.pf
    pf._consume_events([before])
    receipt = PendingReceipt(pf.state, "sell", slot=6)
    game.batches[:] = [[after]]
    assert pf._wait_ack_with_retry(
        before.seq, "卖出整备 #6「伊桑」", game.retry, retries=1, receipt=receipt,
        stop_event=game.stop, on_status=game.log.append, pause_on_timeout=True,
    ) == (True, False)
    assert pf.trace.ack_timeouts == 0
    assert pf.state.in_promo_pick and pf.state.money == 1
    assert pf.state.bench_entity_ids == {1: 100, 2: 300, slot: 201}
    assert pf.state.bench_units[slot]["elite"]
    game.actor.ctrl.post_screencap.assert_not_called()
    game.inspect.assert_not_called()
    game.retry.assert_not_called()
    game.owner._pause_control.assert_not_called()


@pytest.mark.parametrize("case", [
    "before_overflow", "copy_overflow", "elite_overflow", "copy_on_board", "copy_in_bag",
    "bag_replaced", "other_mode", "question", "uncertain", "old_id", "wrong_copy",
    "other_slot", "sold_slot_refilled", "second_change", "extra_loss", "not_elite",
    "paid", "wrong_seat", "not_306", "incremental", "no_promo", "wrong_price",
])
def test_copy_slot_merge_requires_a_complete_unambiguous_promotion(case):
    before, after = _snow_promotion()
    a, b = before.payload, after.payload
    if case == "before_overflow":
        a["overflow_bench"] = [dict(name="雪猎", entity_id=201, y=-10)]
    elif case in ("copy_overflow", "elite_overflow"):
        uid = 101 if case == "copy_overflow" else 201
        b["overflow_bench"] = [dict(name="雪猎", entity_id=uid, y=-10)]
    elif case == "copy_on_board":
        a["units"][0]["entity_id"] = b["units"][0]["entity_id"] = 101
    elif case in ("copy_in_bag", "bag_replaced"):
        for p, uid in ((a, 401), (b, 402)):
            p["equip_bag"] = [dict(slot=3, name="盟约之币", entity_id=101 if case == "copy_in_bag" else uid)]
    elif case == "other_mode":
        a["mode_id"] = "mode_single"
    elif case == "uncertain":
        a["bench"][2]["uncertain"] = True
    elif case == "wrong_copy":
        a["bench"][2]["name"] = "铃兰"
    elif case == "sold_slot_refilled":
        b["bench"].append(_unit(6, "伊桑", 202))
    elif case == "second_change":
        b["bench"][0]["entity_id"] = 202
    elif case == "extra_loss":
        b["bench"].pop(0)
    elif case in ("old_id", "other_slot", "not_elite"):
        b["bench"][-1].update({"old_id": dict(entity_id=101), "other_slot": dict(slot=5),
                              "not_elite": dict(elite=False)}[case])
    elif case == "wrong_price":
        b["shop_cards"][0]["price"] = 1
    else:
        b.update({"question": dict(is_question_round=True), "paid": dict(money=0),
                  "wrong_seat": dict(seat=2), "not_306": dict(source_msg=310),
                  "incremental": dict(incremental=True), "no_promo": dict(in_promo_pick=False)}[case])
    state = PacketMatchState()
    state.apply_event(before)
    pending = PendingReceipt(state, "sell", slot=6)
    state.apply_event(after)
    assert not pending.matches(after, state)


def test_merge_keeps_slot_and_advances_to_free_offer_without_ocr(game):
    before, after = _r11()
    pf = game.pf
    pf._consume_events([before])
    pending = PendingReceipt(pf.state, "sell", slot=7)
    game.batches[:] = [[after]]
    result = pf._wait_ack_with_retry(629, "卖出整备 #7「伊桑」", game.retry, retries=1,
                                     receipt=pending, stop_event=game.stop, on_status=game.log.append,
                                     pause_on_timeout=True)
    assert result == (True, False)
    assert pf.trace.ack_timeouts == 0
    assert pf.state.money == 1 and pf.state.in_promo_pick
    assert pf.state.bench_units[7]["elite"] and pf.state.bench_entity_ids[7] == 888
    assert set(pf.state.bench_units) == {2, 6, 7, 8, 9}
    assert [c["name"] for c in pf.state.shop_cards.values()] == ["棘刺", "乌尔比安", "阿米娅"]
    game.actor.ctrl.post_screencap.assert_not_called()
    game.inspect.assert_not_called()
    game.retry.assert_not_called()
    game.owner._pause_control.assert_not_called()


@pytest.mark.parametrize("changes", [
    {"my_seat": 1}, {"seat": 3}, {"round_num": 12}, {"source_msg": 310},
    {"money": 0}, {"money": 2}, {"level": 3}, {"frozen": True},
    {"unknown_ids": [999]}, {"inventory_observed": False}, {"roster_known": False},
    {"incremental": True}, {"is_rest_phase": False}, {"is_battle": True}, {"is_ready": True},
    {"in_promo_pick": False}, {"is_decision_phase": True}, {"error": "fail"},
    {"success": False}, {"ok": False}, {"units": []}, {"shop_cards": []},
    {"equip_bag": [dict(slot=3, name="盟约之币", occupied=True)]},
])
def test_incomplete_or_conflicting_sync_cannot_resolve_sale(changes):
    before, after = _r11()
    after.payload.update(changes)
    state = PacketMatchState()
    state.apply_event(before)
    pending = PendingReceipt(state, "sell", slot=7)
    state.apply_event(after)
    assert not pending.matches(after, state)


@pytest.mark.parametrize("index,changes", [
    (4, {"name": "地灵"}), (4, {"equips": ["盟约之币"]}), (4, {"is_summon": True}),
    (4, {"elite": True}), (4, {"entity_id": 0}), (4, {"entity_id": 790}),
    (1, {"elite": True}), (1, {"is_summon": True}), (1, {"name": "渡桥"}),
    (2, {"name": "铃兰"}), (2, {"equips": ["盟约之币"]}),
])
def test_only_two_corresponding_ordinary_copies_can_merge(index, changes):
    before, after = _r11()
    before.payload["bench"][index].update(changes)
    state = PacketMatchState()
    state.apply_event(before)
    pending = PendingReceipt(state, "sell", slot=7)
    state.apply_event(after)
    assert not pending.matches(after, state)


@pytest.mark.parametrize("index,changes", [
    (2, {"name": "伊桑"}), (2, {"name": "地灵"}), (2, {"elite": False}),
    (2, {"equips": ["盟约之币"]}), (2, {"is_summon": True}),
    (2, {"entity_id": 884}), (2, {"entity_id": 785}), (2, {"entity_id": 0}),
    (2, {"entity_id": 790}), (0, {"entity_id": 888}), (0, {"entity_id": 789}),
    (0, {"name": "卡达"}), (0, {"slot": 4}),
])
def test_new_elite_must_be_new_instance_and_every_other_slot_must_match(index, changes):
    before, after = _r11()
    after.payload["bench"][index].update(changes)
    state = PacketMatchState()
    state.apply_event(before)
    pending = PendingReceipt(state, "sell", slot=7)
    state.apply_event(after)
    assert not pending.matches(after, state)


@pytest.mark.parametrize("change", [
    {"name": "棘刺"}, {"price": 1}, {"kind": "equip"}, {"uncertain": True}, {"bought": True},
])
def test_offer_must_have_three_distinct_free_operators(change):
    before, after = _r11()
    after.payload["shop_cards"][1].update(change)
    state = PacketMatchState()
    state.apply_event(before)
    pending = PendingReceipt(state, "sell", slot=7)
    state.apply_event(after)
    assert not pending.matches(after, state)


@pytest.mark.parametrize("case", ["positive", "already_free", "rejected", "spectator", "solo",
                                  "extra", "missing", "duplicate", "stale"])
def test_never_infer_from_an_unrelated_or_ambiguous_bench_change(case):
    before, after = _r11()
    if case == "already_free":
        before.payload["in_promo_pick"] = True
    if case == "solo":
        before.payload["mode_id"] = after.payload["mode_id"] = "mode_single"
    if case == "extra":
        after.payload["bench"].append(before.payload["bench"][1])
    if case == "missing":
        after.payload["bench"].pop()
    if case == "duplicate":
        after.payload["bench"].append(after.payload["bench"][2].copy())
    state = PacketMatchState()
    state.apply_event(before)
    pending = PendingReceipt(state, "sell", slot=7)
    pending.rejected = case == "rejected"
    state.apply_event(after)
    if case == "spectator":
        state.is_spectating = True
    if case == "stale":
        state.match_epoch += 1
    assert pending.matches(after, state) == (case == "positive")
