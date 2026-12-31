"""Synthetic Beacon exchange. The first two-card offer was not captured."""
from copy import deepcopy
from dataclasses import replace

import pytest

from agent.packet_fast import PacketMatchState
from agent.packet_receipts import PendingReceipt
from test_packet_ocr_review import game, sync


def unit(slot, name, uid):
    return dict(slot=slot, name=name, occupied=True, elite=False, entity_id=uid, equip_items=[])


def exchange(*, board=False):
    old = unit(3, "佩佩", 103)
    beacon = dict(slot=2, name="信标", elite=False, entity_id=502, occupied=True, kind="equipment")
    other = dict(beacon, slot=0, name="精准狙击镜", entity_id=500)
    offers = [dict(slot=i, name=n, price=0, kind="operator") for i, n in ((4, "迷迭香"), (5, "鸿雪"))]
    paid = [dict(slot=i, name=n, price=2, kind="operator") for i, n in
            enumerate(("角峰", "慕斯", "卡达", "拜松", "锡人", "深靛"))]
    common = dict(source_msg=306, my_seat=2, seat=2, mode_id="mode_multi_abyss",
                  round_num=13, inventory_observed=True, roster_known=True, money=0,
                  level=5, is_rest_phase=True, is_ready=False, is_battle=False, shop_capacity=6,
                  incremental=False, in_promo_pick=False, frozen=False, units=[], shop_cards=paid,
                  bench=[unit(1, "渡桥", 101)], equip_bag=[other])
    start = deepcopy(common)
    start["equip_bag"].append(beacon)
    if board:
        start["units"].append(dict(old, col=4, row=2, facing="down"))
    else:
        start["bench"].append(old)
    mid = dict(deepcopy(common), shop_cards=offers, removed_unbound_item_id=502)
    end = dict(deepcopy(common), source_msg=354, action="buy", replace_shop=True, ack_seq=8)
    end["bench"].append(unit(3, "迷迭香", 203))
    return sync(1, **start), sync(2, **mid), replace(sync(3, **end), kind="action_ack")


def prepare(game, start, board=False):
    pf = game.pf
    pf.state = PacketMatchState()
    game.batches.clear()
    pf._consume_events([start])
    pf.state.shop_ack_seq = 7
    return pf, PendingReceipt.for_equip(pf.state, 2, (4, 2) if board else 3, None)


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("stage", ["initial", "waiting", "picked", "before_wait", "both"])
def test_beacon_exchange_keeps_manual_pick_separate_from_equip(game, board, stage):
    start, offer, picked = exchange(board=board)
    pf, r = prepare(game, start, board)
    if stage == "initial":
        game.batches.append([offer])
        assert pf._wait_for_ack_or_delta(1, r, timeout=0)
    else:
        if stage == "before_wait":
            pf._consume_events([picked])
        pf._guard_wait("equip", None, receipt=r)
        if stage != "before_wait":
            pf._consume_events({"waiting": [offer], "picked": [picked], "both": [offer, picked]}[stage])
        confirmed = stage == "waiting"
        assert pf._receipt_wait.confirmed is confirmed
        assert pf._receipt_wait.resynced is not confirmed
        assert not pf._still_waiting(None)
    s = pf.state
    assert 2 not in s.equip_bag and s.money == 0
    if stage in ("initial", "waiting"):
        assert s.in_promo_pick and set(s.shop_cards) == {4, 5}
        pf._consume_events([replace(offer, seq=3)])
        assert s.in_promo_pick
    else:
        assert not s.in_promo_pick and s.bench_units[3]["name"] == "迷迭香"
    game.actor.buy_shop_card.assert_not_called()
    game.actor.click.assert_not_called()


@pytest.mark.parametrize("case", ["tier", "duplicate", "target", "bag", "partial", "mixed"])
def test_invalid_first_offer_is_not_a_promotion(game, case):
    a, offer, _ = exchange()
    pf, r = prepare(game, a)
    data = offer.payload
    if case == "tier":
        data["shop_cards"][1]["name"] = "妮芙"
    if case == "duplicate":
        data["shop_cards"][1]["name"] = "迷迭香"
    if case == "target":
        data["bench"].append(a.payload["bench"][1])
    if case == "bag":
        data["equip_bag"].append(a.payload["equip_bag"][1])
    if case == "partial":
        data["inventory_observed"] = False
    if case == "mixed":
        data["shop_cards"][1]["price"] = 1
    game.batches.append([offer])
    assert not pf._wait_for_ack_or_delta(1, r, timeout=0)
    assert not pf.state.in_promo_pick


@pytest.mark.parametrize("case", ["tier", "elite", "gear", "none", "uncertain", "missing_mode"])
def test_wrong_paid_result_does_not_retire_beacon(game, case):
    a, _, picked = exchange()
    pf, r = prepare(game, a)
    data = picked.payload
    data["bench"][1].update({
        "tier": dict(name="妮芙"), "elite": dict(elite=True),
        "gear": dict(equip_items=[dict(name="精准狙击镜", elite=False)]),
    }.get(case, {}))
    if case == "none":
        data["shop_cards"][0]["price"] = None
    if case == "uncertain":
        data["shop_cards"][1]["uncertain"] = True
    if case == "missing_mode":
        data.pop("mode_id")
    pf._guard_wait("equip", None, receipt=r)
    pf._consume_events([picked])
    assert not pf._receipt_wait.resynced and not pf._receipt_wait.confirmed


@pytest.mark.parametrize("picked", [False, True])
@pytest.mark.parametrize("fault", [
    "seat", "mode", "view", "round", "battle", "cache", "partial", "not_ok", "wrong_gear",
    "unknown", "wallet", "level", "changed_board", "changed_bench", "changed_bag", "wrong_item",
    "retained", "duplicate_slot", "no_id", "stand_in", "stale", "wearable",
])
def test_beacon_receipt_requires_the_original_target_and_item(game, picked, fault):
    start, offer, result = exchange()
    event = result if picked else offer
    data = event.payload
    if fault == "wearable":
        start.payload["equip_bag"][1]["name"] = "精准狙击镜"
    if fault == "stand_in":
        start.payload["bench"][1].update(is_stand_in=True, canonical_name="佩佩")
    pf, receipt = prepare(game, start)
    data.update({
        "seat": dict(seat=3), "mode": dict(mode_id="mode_single_20"), "view": dict(view_seat=1),
        "round": dict(round_num=14), "battle": dict(is_battle=True),
        "cache": dict(restored_from_cache=True), "partial": dict(incremental=True),
        "not_ok": dict(ok=False), "unknown": dict(unknown_ids=[999]),
        "wallet": dict(money=1), "level": dict(level=6), "wrong_item": dict(removed_unbound_item_id=500),
    }.get(fault, {}))
    if fault == "wrong_gear":
        data["equip_bag"] = [start.payload["equip_bag"][1]]
    if fault == "retained":
        data["bench"].append(start.payload["bench"][1])
    if fault == "duplicate_slot":
        data["shop_cards"].append(dict(data["shop_cards"][0]))
    if fault == "no_id":
        data["bench"][0].pop("entity_id")
    if fault == "changed_bench":
        data["bench"][0]["entity_id"] += 40
    if fault == "changed_board":
        data["units"].append(dict(unit(1, "山", 401), col=1, row=3, facing="down"))
    if fault == "changed_bag":
        data["equip_bag"][0]["entity_id"] += 7
    if fault == "stale":
        if picked:
            data["ack_seq"] = 7
        else:
            event = replace(event, seq=1)
    pf._guard_wait("equip", None, receipt=receipt)
    pf._consume_events([event])
    assert not pf._receipt_wait.resynced and not pf._receipt_wait.confirmed
    game.actor.click.assert_not_called()
