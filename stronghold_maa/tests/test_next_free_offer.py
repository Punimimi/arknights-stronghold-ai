"""A verified free pick can refill the last bench slot before the next page."""
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest

from agent.alphaark_policy import Choice
from agent.packet_receipts import PendingReceipt
from test_offer_review import offer
from test_packet_ocr_review import game, sync  # noqa: F401


def _cards(names, price=0):
    return [dict(slot=i, name=name, kind="operator", bought=False, uncertain=False,
                 price=price, is_stand_in=False) for i, name in enumerate(names, 6 - len(names))]


def _pick(game, *, source=354, promo=True, packet_sale=False, with_items=False):
    pf = game.pf
    pf.brain = Mock(is_alphaark=True)
    before = offer(629, sold=2, money=13, round_num=14, shop_expanded=True, shop_capacity=5,
                   shop_cards=_cards(("机械师", "阿米娅", "卡达")), frozen=False,
                   units=[dict(col=1, row=2, name="伊桑", entity_id=301, elite=False, equip_items=[])])
    if with_items:
        before.payload["equip_bag"] = [dict(name="寻呼模块", slot=0, entity_id=402)]
        before.payload["units"].append(dict(is_summon=True, name="伊桑·召唤物", col=4, row=0))
    pf._consume_events([before])
    st = pf.state
    st.shop_ack_seq = 20
    game.owner._alpha_offer_sale_round = st.round_num
    turn = st.match_epoch, st.round_num, st.my_seat, st.mode_id
    pf._offer_sale_turn = turn if packet_sale else None
    choice = Choice("offer", "免费领取", {"kind": "offer", "idx": 0}, slot=3)
    pending = PendingReceipt(st, "buy", slot=3)
    data = deepcopy(before.payload)
    data.update(source_msg=source, in_promo_pick=promo, incremental=False,
                shop_cards=_cards(("渡桥", "真理", "陨星")) if promo else
                _cards(("渡桥", "真理", "陨星", "卡达", "伊桑"), 2))
    data["bench"].append(dict(name="机械师", slot=2, entity_id=205, occupied=True, elite=False,
                              is_stand_in=False, is_summon=False, equips=[], equip_items=[]))
    if source == 354:
        data.update(replace_shop=True, action="buy", ack_seq=21)
    event = sync(630, **data)
    if source == 354:
        event = replace(event, kind="action_ack")
    return choice, pending, event


@pytest.mark.parametrize("source", [306, 354])
@pytest.mark.parametrize("promo", [True, False])
@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("packet_sale", [False, True])
def test_only_the_confirmed_pick_releases_sale_guards(game, source, promo, late, packet_sale):
    pf = game.pf
    choice, pending, event = _pick(game, source=source, promo=promo, packet_sale=packet_sale)
    if late:
        pf._guard_wait("pending", None, receipt=pending, choice=choice)
        assert pf._still_waiting(None)
        pf._consume_events([event])
        assert game.owner._alpha_offer_sale_round == 14
        assert not pf._still_waiting(None)
    else:
        game.batches[:] = [[event]]
        assert pf._wait_for_ack_or_delta(pending.before_seq, pending, timeout=0)
        assert game.owner._alpha_offer_sale_round == 14
        pf._record_alphaark_receipt(choice, pending)
    assert game.owner._alpha_offer_sale_round is None
    assert pf._offer_sale_turn is None
    assert pf.state.can_review_full_offer is promo
    pf.brain.apply_shadow_action.assert_called_once()
    game.actor.sell_bench_unit.assert_not_called()
    game.actor.click_ready.assert_not_called()


@pytest.mark.parametrize("change", [None, "equipment", "summon"])
def test_pick_with_existing_inventory_and_one_repeated_card(game, change):
    pf = game.pf
    choice, pending, event = _pick(game, packet_sale=True, with_items=True)
    assert pending.equip_entity_ids and pending.summons
    event.payload["shop_cards"] = _cards(("机械师", "真理", "陨星"))
    if change == "equipment":
        event.payload["equip_bag"][0]["entity_id"] = 403
    elif change == "summon":
        event.payload["units"].pop()
    pf._consume_events([event])
    pf._record_alphaark_receipt(choice, pending)
    assert (game.owner._alpha_offer_sale_round is None) == (change is None)
    assert (pf._offer_sale_turn is None) == (change is None)


@pytest.mark.parametrize("case", [
    "same_page", "same_cards", "wrong_pick", "old_id", "changed_bench", "board", "money",
    "extra_item", "stale_ack", "other_slot", "other_action", "other_seat", "other_round",
    "partial", "cached", "not_observed", "missing", "unknown", "short", "mixed_prices",
    "duplicate", "occupied", "overflow", "wrong_lock", "no_prior_promo", "rejected",
    "reshuffle", "duplicate_before", "uncertain_before", "overflow_before", "other_turn", "stale",
])
def test_sale_guard_survives_uncertain_or_unrelated_progress(game, case):
    pf = game.pf
    choice, pending, event = _pick(game, packet_sale=True)
    if case == "other_turn":
        pf._offer_sale_turn = (pf.state.match_epoch, 14, 1, pf.state.mode_id)
    lock = pf._offer_sale_turn
    p = event.payload
    if case in ("same_page", "same_cards"):
        p["shop_cards"] = _cards(("机械师", "阿米娅", "卡达"))
        if case == "same_cards":
            p["shop_cards"].reverse()
    elif case == "reshuffle":
        p["shop_cards"] = _cards(("卡达", "机械师", "阿米娅"))
    elif case == "duplicate_before":
        pending.shop[5]["name"] = pending.shop[4]["name"]
    elif case == "uncertain_before":
        pending.shop[5]["uncertain"] = True
    elif case == "overflow_before":
        pending.gear_overflow = True
    elif case == "wrong_pick":
        p["bench"][-1]["name"] = "卡达"
    elif case == "old_id":
        p["bench"][-1]["entity_id"] = 100
    elif case == "changed_bench":
        p["bench"][0]["entity_id"] = 310
    elif case == "board":
        p["units"][0]["entity_id"] = 302
    elif case == "extra_item":
        p["equip_bag"] = [dict(name="盟约之币", slot=3, entity_id=402)]
    elif case == "missing":
        p.pop("units")
    elif case == "short":
        p["shop_cards"].pop()
    elif case == "mixed_prices":
        p["shop_cards"][1]["price"] = 2
    elif case == "duplicate":
        p["shop_cards"][1]["name"] = "渡桥"
    elif case == "occupied":
        p["bench"][-1]["slot"] = 0
    elif case == "wrong_lock":
        game.owner._alpha_offer_sale_round = 13
    elif case == "no_prior_promo":
        pending.promo = False
    elif case == "rejected":
        pending.rejected = True
    elif case not in ("other_turn", "stale"):
        p.update({
            "money": dict(money=12), "stale_ack": dict(ack_seq=20), "other_slot": dict(slot=4),
            "other_action": dict(action="refresh"), "other_seat": dict(seat=1), "other_round": dict(round_num=15),
            "partial": dict(incremental=True), "cached": dict(restored_from_cache=True),
            "not_observed": dict(inventory_observed=False), "unknown": dict(unknown_ids=[99]),
            "overflow": dict(overflow_bench=[dict(y=-10, name="卡达", entity_id=310)]),
        }[case])
    pf._consume_events([event])
    if case == "stale":
        pf._consume_events([sync(631, source_msg=306, money=13, round_num=14)])
    pf._record_alphaark_receipt(choice, pending)
    assert game.owner._alpha_offer_sale_round == (13 if case == "wrong_lock" else 14)
    assert pf._offer_sale_turn == lock
    game.actor.sell_bench_unit.assert_not_called()
