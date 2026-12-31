"""Manual picks during full-offer review. All inventory and gestures are synthetic."""
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest

from agent.alphaark_policy import Choice
from agent.packet_fast import BackgroundPacketBridge
from agent.muelsyse import MUELSYSE, packet_target
from test_packet_ocr_review import game, sync


def stream():
    old = [dict(slot=i, name=MUELSYSE if i == 8 else "妮芙" if i == 3 else "角峰",
                occupied=True, entity_id=200+i) for i in range(10)]
    old[9].update(name="打字机", is_summon=True, entity_id=300)
    other = [c for c in old if c["slot"] != 3]
    new = dict(slot=3, name=MUELSYSE, occupied=True, entity_id=401)
    offers = [dict(slot=i, name=n, kind="operator", price=0)
              for i, n in enumerate(("遥", MUELSYSE, "逻各斯"), 3)]
    paid = [dict(slot=i, name=n, kind="operator", price=2)
            for i, n in enumerate(("卡达", "霜叶", "角峰", "锡人", "伊桑", "渡桥"))]
    bag = [dict(slot=0, name="精准狙击镜", entity_id=500)]
    common = dict(mode_id="mode_multi_abyss", seat=2, my_seat=2, round_num=12,
                  level=5, hp=18, is_rest_phase=True, is_ready=False, shop_expanded=True,
                  inventory_observed=True, roster_known=True, incremental=False, frozen=False,
                  units=[dict(name="鸿雪", col=0, row=1, entity_id=300)], shop_capacity=6)
    promo = dict(**common, in_promo_pick=True, source_msg=306, equip_bag=bag, shop_cards=offers)
    before = sync(1, money=16, bench=old, **deepcopy(promo))
    sold = sync(2, money=17, bench=deepcopy(other), **deepcopy(promo))
    claimed = sync(3, money=17, bench=deepcopy(other)+[new], source_msg=354, action="buy",
                   ack_seq=3, replace_shop=True, in_promo_pick=False, shop_cards=paid,
                   equip_bag=deepcopy(bag)+[dict(slot=1, name="变形同构体", entity_id=501)],
                   **deepcopy(common))
    claimed = replace(claimed, kind="action_ack")
    return before, sold, claimed


def push(bridge, *events):
    bridge.pf._consume_events(list(events))
    bridge._handle_round_or_match_transition(list(events))


def setup(g, before):
    g.batches.clear()
    g.pf.source.open = Mock()
    g.control.update(force_continue=True, auto_sell_muelsyse=True, click_inspect_uncertain=True)
    b = BackgroundPacketBridge(g.pf.source, owner=g.owner)
    p = b.pf
    p.brain = Mock(is_alphaark=True, _override_locked_fields=set())
    p.brain.decide.return_value = Choice("end", "结束", {})
    p.actor = g.actor
    p._receipt_context = object()
    p.project_to_controller = Mock(side_effect=lambda **kw: p.state.to_live_screen_state())
    p._prepare_live_action_view = Mock(return_value=True)
    push(b, before)
    b._recover_turn((p.state.match_epoch, p.state.round_num), "promo_full", {})
    assert b._full_offer is not None
    return b


@pytest.mark.parametrize("case", ["bonus", "plain", "with_status", "previous_sale"])
def test_manual_claim_sells_only_the_new_slot_in_the_regular_decision_loop(game, case):
    start, sold, claim = stream()
    b = setup(game, start)
    p, s = b.pf, b.pf.state
    push(b, sold)
    assert b._manual_offer_before is not None
    if case == "plain":
        claim.payload["equip_bag"].pop()
    if case == "previous_sale":
        # A six-slot drawer may have five offers because slot 2 was already sold.
        claim.payload["shop_cards"].pop(2)
    if case == "with_status":
        push(b, sync(3, round_num=12, source_msg=310, seat=2, my_seat=2, level=5))
        claim = replace(claim, seq=4)
    push(b, claim)
    assert b._recovery_turn is None and p._manual_muelsyse
    assert packet_target(p._manual_muelsyse[0], s) == (3, MUELSYSE, 401)
    game.actor.sell_bench_unit.assert_not_called()
    result = deepcopy(claim.payload)
    result.update(source_msg=306, bench=result["bench"][:-1], money=18)
    for field in ("action", "ack_seq", "replace_shop"):
        result.pop(field)
    game.actor.sell_bench_unit.side_effect = lambda *a, **kw: game.batches.append([sync(5, **result)])
    p.execute_rest_turn_packet_fast(dict(mode="auto", auto_ready=False, round_entry_settle_sec=0,
                                         max_actions_per_round=1))
    game.actor.sell_bench_unit.assert_called_once_with(3, shop_expanded=True)
    assert s.money == 18 and 3 not in s.bench_units and s.bench_entity_ids[8] == 208
    assert p._take_manual_muelsyse() is None


@pytest.mark.parametrize("case", [
    "no_sale", "peer", "wrong_round", "wrong_mode", "old", "partial", "old_balance", "missing_id",
    "old_card_moved", "offer_changed", "off", "paused", "blocked", "not_bought", "wrong_slot",
    "stale", "duplicate", "seat", "no_inventory", "paid", "old_bag", "new_bag", "extra_item",
    "same_id", "elite", "equipped", "different", "new_board", "battle", "cache", "later",
    "moved", "turn", "pending", "ready", "empty_bag", "missing_offer", "recycled", "malformed",
    "duplicate_slot", "disabled_before_sale", "wrong_view", "change_bag_id",
    "duplicate_bag", "same_sale_id", "sale_bag_change", "cached_sale", "non_offer",
    "unknown", "missing_gear_id", "same_batch", "unrelated", "second_354", "double_name",
])
def test_incomplete_or_stale_evidence_does_not_sell(game, case):
    start, sold, claim = stream()
    if case == "double_name":
        for event in (start, sold):
            event.payload["shop_cards"][0]["name"] = MUELSYSE
    b = setup(game, start)
    p, s = b.pf, b.pf.state
    a, c = sold.payload, claim.payload
    a.update({
        "peer": dict(seat=1), "wrong_round": dict(round_num=11), "wrong_mode": dict(mode_id="mode_single_20"),
        "old": dict(restored_from_cache=True), "partial": dict(incremental=True),
        "old_balance": dict(money=16), "wrong_view": dict(view_seat=3),
        "cached_sale": dict(inventory_observed=False), "non_offer": dict(in_promo_pick=False),
    }.get(case, {}))
    c.update({
        "not_bought": dict(action="sell"), "wrong_slot": dict(slot=3), "stale": dict(ack_seq=0),
        "duplicate": dict(duplicate_ack=True), "seat": dict(seat=1), "no_inventory": dict(inventory_observed=False),
        "paid": dict(money=16), "cache": dict(restored_from_cache=True),
        "battle": dict(is_battle=True), "empty_bag": dict(equip_bag=[]),
        "unknown": dict(unknown_ids={"chess_ids": [9999]}),
    }.get(case, {}))
    game.control.update({
        "off": dict(auto_sell_muelsyse=False), "paused": dict(paused=True),
        "blocked": dict(pending_commands=["stop"]),
    }.get(case, {}))
    if case == "missing_id":
        a["bench"][0].pop("entity_id")
    if case == "old_card_moved":
        a["bench"][7]["entity_id"] += 1
    if case == "same_sale_id":
        a["bench"][0]["entity_id"] = a["bench"][1]["entity_id"]
    if case == "sale_bag_change":
        a["equip_bag"][0]["entity_id"] += 33
    if case == "duplicate_bag":
        c["equip_bag"].append(dict(c["equip_bag"][0]))
    if case == "missing_gear_id":
        c["equip_bag"][1].pop("entity_id")
    if case == "offer_changed":
        a["shop_cards"][2]["name"] = "折桠"
    if case == "missing_offer":
        a["shop_cards"].pop()
    if case == "old_bag":
        c["equip_bag"][0]["name"] = "寻呼模块"
    if case == "change_bag_id":
        c["equip_bag"][0]["entity_id"] += 55
    if case == "new_bag":
        c["equip_bag"][1]["name"] = "寻呼模块"
    if case == "extra_item":
        c["equip_bag"].append(dict(slot=2, name="变形同构体", entity_id=502))
    c["bench"][-1].update({
        "same_id": dict(entity_id=208), "elite": dict(elite=True), "recycled": dict(entity_id=203),
        "equipped": dict(equips=["精准狙击镜"]), "different": dict(name="伊桑"),
    }.get(case, {}))
    if case == "new_board":
        c["units"][0]["name"] = "提丰"
    if case == "malformed":
        c["bench"].append(dict(c["bench"][0]))
    if case == "duplicate_slot":
        c["shop_cards"].append(dict(c["shop_cards"][0]))
    if case == "same_batch":
        push(b, sold, claim)
    else:
        if case != "no_sale":
            push(b, sold)
        if case == "unrelated":
            push(b, sync(3, source_msg=310, round_num=12, seat=1, my_seat=2, money=16))
            claim = replace(claim, seq=4)
        if case == "second_354":
            push(b, replace(claim, payload=dict(c, incremental=True)))
            claim = replace(claim, seq=4)
        push(b, claim)
    if case == "later":
        push(b, replace(claim, seq=4))
    if case == "moved":
        s.bench_entity_ids[3] += 1
    if case == "turn":
        s.round_num += 1
    if case == "pending":
        p._receipt_wait = object()
    if case == "ready":
        s.is_ready = True
    if case == "disabled_before_sale":
        game.control["auto_sell_muelsyse"] = False
        p.execute_rest_turn_packet_fast(dict(mode="auto", auto_ready=False, round_entry_settle_sec=0,
                                             max_actions_per_round=1))
    assert p._take_manual_muelsyse() is None
    game.actor.sell_bench_unit.assert_not_called()


@pytest.mark.parametrize("case", ["sale_hold", "reload", "moved", "no_ack", "no_gain"])
def test_sale_still_checks_live_target_and_own_receipt(game, case):
    start, sold, claim = stream()
    b = setup(game, start)
    p, s = b.pf, b.pf.state
    push(b, sold)
    push(b, claim)
    assert p._manual_muelsyse
    if case == "sale_hold":
        p._sale_hold = (s.match_epoch, s.round_num)
    if case == "moved":
        def change(*args, **kw):
            s.bench_entity_ids[3] += 1
            return True
        p._prepare_live_action_view.side_effect = change
    if case == "reload":
        p._prepare_live_action_view.side_effect = lambda *a, **kw: game.control.update(paused=True) or True
    if case in ("no_ack", "no_gain"):
        p._settle_action = Mock(return_value=(case == "no_gain", False))
    result = p.execute_rest_turn_packet_fast(dict(mode="auto", auto_ready=False, round_entry_settle_sec=0,
                                                  max_actions_per_round=1))
    if case in ("no_ack", "no_gain"):
        assert not result["ok"] and result["failed_kind"] == "sell"
        game.actor.sell_bench_unit.assert_called_once_with(3, shop_expanded=True)
        p.brain.decide.assert_not_called()
    else:
        game.actor.sell_bench_unit.assert_not_called()
    assert p._take_manual_muelsyse() is None and s.bench_entity_ids[8] == 208
