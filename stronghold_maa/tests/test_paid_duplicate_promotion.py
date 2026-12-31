"""Paid twin offers disappear together when a third copy opens a free promotion."""
from copy import deepcopy
from dataclasses import replace

import pytest

from agent.packet_capture import StrongholdCatalogMapper
from agent.packet_fast import PacketMatchState
from agent.packet_receipts import PendingReceipt
from agent.packet_wait import ReceiptWait
from test_packet_ocr_review import game, sync  # noqa: F401


def _purchase(action="buy", on_bench=False):
    shared = dict(seat=2, my_seat=2, mode_id="mode_multi_abyss", round_num=4, level=3,
                  is_rest_phase=True, is_battle=False, frozen=False, shop_expanded=True,
                  roster_known=True, inventory_observed=True, equip_bag=[], overflow_bench=[])
    meteor = dict(name="陨星", elite=False, is_stand_in=False, equip_items=[])
    cards = [dict(kind="operator", price=2, name=name, slot=i, is_stand_in=False)
             for i, name in enumerate(("陨星", "陨星", "野鬃"), 3)]
    board = [dict(meteor, col=0, row=2, entity_id=101), dict(name="伺夜", col=2, row=2, entity_id=103)]
    bench = [dict(meteor, slot=9, entity_id=102), dict(name="阿米娅", slot=8, entity_id=104)]
    before = sync(629, **shared, source_msg=306, money=2, in_promo_pick=False,
                  units=board, bench=bench, shop_cards=cards)
    offers = [dict(kind="operator", price=0, name=name, slot=i)
              for i, name in enumerate(("截云", "铸铁", "蓝毒"), 3)]
    p = deepcopy(before.payload)
    p.update(source_msg=354, action=action, ack_seq=21, money=0, in_promo_pick=True,
             incremental=False, replace_shop=True, shop_cards=offers)
    p["bench" if on_bench else "units"][0].update(elite=True, entity_id=201)
    p["units" if on_bench else "bench"].pop(0)
    return before, replace(sync(630, **p), kind="action_ack")


def _mapped(before, after):
    mapper = StrongholdCatalogMapper()
    return [replace(e, payload=mapper.normalize_payload(e.kind, e.payload)) for e in (before, after)]


@pytest.mark.parametrize("action", ["buy", "receipt"])
@pytest.mark.parametrize("on_bench", [False, True])
def test_paid_promotion_does_not_retry_or_wait_for_reconnect(game, action, on_bench):
    before, after = _mapped(*_purchase(action, on_bench))
    pf = game.pf
    pf._consume_events([before])
    pf.state.shop_ack_seq = 20
    pending = PendingReceipt(pf.state, "buy", slot=3)
    game.batches[:] = [[after]]
    assert pf._wait_ack_with_retry(
        before.seq, "购买陨星", game.retry, retries=1, receipt=pending,
        stop_event=game.stop, on_status=game.log.append, pause_on_timeout=True,
    ) == (True, False)
    assert pf.state.money == 0 and pf.state.in_promo_pick and pf.trace.ack_timeouts == 0
    assert pf.state.shop_ack_seq == 21 and len(pf.state.shop_cards) == 3
    assert 201 in (pf.state.board_entity_ids | pf.state.bench_entity_ids).values()
    game.retry.assert_not_called()
    game.actor.ctrl.post_screencap.assert_not_called()
    game.owner._pause_control.assert_not_called()


def _confirmed(before, after):
    state = PacketMatchState()
    state.apply_event(before)
    state.shop_ack_seq = 20
    pending = PendingReceipt(state, "buy", slot=3, name="陨星")
    wait = ReceiptWait((state.match_epoch, state.round_num, state.my_seat),
                       state.mode_id, before.seq, receipt=pending)
    state.apply_event(after)
    wait.observe(after, state)
    assert wait.confirmed == pending.matches(after, state)
    return wait.confirmed


def test_full_native_354_can_confirm_without_a_slot_or_action_label():
    from agent.packet_capture import PacketEvent
    from agent.stronghold_proto import ProtoFrame, StrongholdBinaryDecoder
    from test_stronghold_proto import _build_306_payload, _build_354_payload

    decoder = StrongholdBinaryDecoder()
    decoder.my_seat, decoder.round_num = 2, 4
    decoder.mode_id, decoder.phase = "mode_multi_abyss", "prep"
    base = dict(seat=2, hp=16, round_num=4, level=3, price=4, items=[], bond_ids=decoder.catalog.bond_identifiers)
    inventory = _build_306_payload(
        **base, gold=2, offers=[(0, 2, 0, 0), (1, 2, 240, 0), (2, 2, 240, 0)],
        chars=[(101, 240, []), (102, 240, [])], units=[(101, 4, 4, 0, 0), (102, 0, 0, 0, 0)],
    )
    reply = _build_354_payload(
        **base, ack_seq=21, gold=0, offers=[(0, 0, 0, 0), (1, 0, 2, 0), (2, 0, 4, 0)],
        chars=[(201, 241, [])], units=[(201, 4, 4, 0, 0)],
    )

    def decode(seq, msg, data):
        frame = ProtoFrame(ts_ms=100 * seq, dir="s2c", msg=msg, data=data, role="battle")
        [(kind, payload, ts)] = decoder.feed_frame(frame)
        return PacketEvent(seq=seq, ts=ts, kind=kind, payload=payload)

    before, after = _mapped(decode(10, 306, inventory), decode(11, 354, reply))
    assert after.payload["action"] == "receipt" and "slot" not in after.payload
    assert _confirmed(before, after)


@pytest.mark.parametrize("change", [
    dict(ack_seq=20), dict(ack_seq=0), dict(duplicate_ack=True), dict(restored_from_cache=True),
    dict(slot=4), dict(action="refresh"), dict(seat=1), dict(my_seat=1), dict(view_seat=1),
    dict(round_num=5), dict(mode_id="mode_single_20"), dict(source_msg=306),
    dict(incremental=True), dict(replace_shop=False), dict(inventory_observed=False),
    dict(roster_known=False), dict(unknown_ids=[42]), dict(success=False), dict(error="failed"),
    dict(money=1), dict(is_rest_phase=False), dict(is_spectating=True), dict(is_battle=True),
    dict(is_ready=True), dict(is_question_round=True), dict(is_decision_phase=True),
    dict(level=4), dict(overflow_bench=[dict(y=-10, name="陨星", entity_id=101)]),
])
def test_incomplete_or_unrelated_ack_never_confirms(change):
    before, after = _purchase()
    after.payload.update(change)
    assert not _confirmed(before, after)


@pytest.mark.parametrize("case", [
    "cost", "uncertain", "stand_in", "item", "wrong_copy", "old_elite", "old_unknown",
    "other_name", "plain", "old_id", "missing_id", "other_cell", "bag_replaced",
    "extra_change", "extra_loss", "paid_offer", "duplicate_offer", "short_offer",
    "missing_bench", "lost_summon", "lost_gear", "new_gear", "id_collision",
])
def test_ambiguous_offers_or_unexplained_inventory_changes_stay_unconfirmed(case):
    before, after = _purchase()
    a, b = before.payload, after.payload
    if case in ("cost", "uncertain", "stand_in", "item"):
        a["shop_cards"][1].update({"cost": dict(price=3), "uncertain": dict(uncertain=True),
                                   "stand_in": dict(is_stand_in=True, canonical_name="灰喉"),
                                   "item": dict(kind="equipment")}[case])
    elif case in ("wrong_copy", "old_elite", "old_unknown", "lost_gear"):
        a["bench"][0].update({"wrong_copy": dict(name="灰喉"), "old_elite": dict(elite=True),
                              "old_unknown": dict(uncertain=True),
                              "lost_gear": dict(equip_items=[dict(name="盟约之币")])}[case])
    elif case in ("other_name", "plain", "old_id", "other_cell", "new_gear"):
        b["units"][0].update({"other_name": dict(name="灰喉"), "plain": dict(elite=False),
                              "old_id": dict(entity_id=102), "other_cell": dict(col=4),
                              "new_gear": dict(equip_items=[dict(name="盟约之币")])}[case])
    elif case == "missing_id":
        b["units"][0].pop("entity_id")
    elif case in ("bag_replaced", "id_collision"):
        for p, uid in ((a, 301), (b, 302)):
            p["equip_bag"] = [dict(name="盟约之币", slot=0, entity_id=102 if case == "id_collision" else uid)]
    elif case == "extra_change":
        b["units"][1]["entity_id"] = 107
    elif case == "extra_loss":
        b["bench"].clear()
    elif case == "paid_offer":
        b["shop_cards"][1]["price"] = 1
    elif case == "duplicate_offer":
        b["shop_cards"][1]["name"] = b["shop_cards"][0]["name"]
    elif case == "short_offer":
        b["shop_cards"].pop()
    elif case == "missing_bench":
        b.pop("bench")
    elif case == "lost_summon":
        a["summons"] = [dict(name="伺夜·召唤物", col=1, row=1, owner_entity_id=103)]
    assert not _confirmed(*_mapped(before, after))


@pytest.mark.parametrize("uid,name,ok", [
    (103, "伺夜·召唤物", True), (103, "渡桥·召唤物", False), (102, "伺夜·召唤物", False),
])
def test_summon_aliases_must_belong_to_a_retained_operator(uid, name, ok):
    before, after = _purchase()
    for ev in (before, after):
        ev.payload["bench"].append(dict(slot=5, name=name, entity_id=uid, is_summon=True))
    assert _confirmed(*_mapped(before, after)) is ok


@pytest.mark.parametrize("case", ["missing_offer", "missing_copy", "missing_elite", "price_bool", "no_incremental"])
def test_incomplete_identity_or_invalid_types_are_not_proof(case):
    before, after = _purchase()
    if case == "missing_offer":
        before.payload["shop_cards"][1].pop("is_stand_in")
    elif case == "missing_copy":
        before.payload["bench"][0].pop("is_stand_in")
    elif case == "missing_elite":
        after.payload["units"][0].pop("is_stand_in")
    elif case == "price_bool":
        after.payload["shop_cards"][0]["price"] = False
    else:
        after.payload.pop("incremental")
    assert not _confirmed(before, after)


def test_same_inventory_can_confirm_a_late_ack_without_a_second_purchase():
    before, after = _purchase()
    for ev in (before, after):
        ev.payload["summons"] = [dict(name="伺夜·召唤物", col=1, row=1, owner_entity_id=103)]
        ev.payload["equip_bag"] = [dict(name="盟约之币", slot=0, entity_id=301)]
    before.payload["bench"][0]["equip_items"] = [dict(name="随身身份牌", elite=False)]
    after.payload["units"][0]["equip_items"] = [dict(name="随身身份牌", elite=False)]
    assert _confirmed(*_mapped(before, after))


@pytest.mark.parametrize("consumed", [3, 4])
def test_without_promotion_only_the_requested_slot_can_disappear(consumed):
    before, after = _purchase()
    before.payload["bench"].pop(0)
    after.payload.update(in_promo_pick=False, units=deepcopy(before.payload["units"]),
                         shop_cards=[c for c in before.payload["shop_cards"] if c["slot"] != consumed])
    after.payload["bench"].append(dict(slot=9, name="陨星", entity_id=205, elite=False, equip_items=[]))
    assert _confirmed(*_mapped(before, after)) == (consumed == 3)


def _open_slot_merge(action="buy"):
    before, after = _purchase(action, on_bench=True)
    a, b = before.payload, after.payload
    for p in (a, b):
        p.update(round_num=14, level=5)
        p["bench"][1]["slot"] = 7
        p["equip_bag"] = [dict(slot=0, name="盟约之币", entity_id=301)]
    a["units"].pop(0)
    a["bench"][0].update(slot=2, name="真理")
    a["bench"].append(dict(a["bench"][0], slot=3, entity_id=101))
    a["shop_cards"] = [dict(slot=i, name="真理", kind="operator", price=1, is_stand_in=False)
                       for i in (2, 3)]
    a["money"], b["money"] = 8, 7
    b["bench"][0].update(slot=8, name="真理")
    return before, after


@pytest.mark.parametrize("action", ["buy", "receipt"])
def test_bench_merge_into_a_third_open_slot_confirms_without_retry(game, action):
    before, after = _mapped(*_open_slot_merge(action))
    pf = game.pf
    pf._consume_events([before])
    pf.state.shop_ack_seq = 20
    pending = PendingReceipt(pf.state, "buy", slot=3)
    assert 8 not in pf.state.bench_units
    game.batches[:] = [[after]]
    assert pf._wait_ack_with_retry(
        before.seq, "购买真理", game.retry, retries=1, receipt=pending,
        stop_event=game.stop, on_status=game.log.append, pause_on_timeout=True,
    ) == (True, False)
    assert pf.state.money == 7 and pf.state.in_promo_pick and pf.trace.ack_timeouts == 0
    assert pf.state.bench_entity_ids == {7: 104, 8: 201}
    assert pf.state.bench_units[8]["elite"]
    game.retry.assert_not_called()
    game.actor.ctrl.post_screencap.assert_not_called()
    game.owner._pause_control.assert_not_called()


@pytest.mark.parametrize("case", [
    "late", "from_board", "both_board", "new_board_cell", "extra_move", "missing_unit",
    "reused_id", "missing_id", "unequal_price", "no_debit", "wrong_seat", "wrong_slot",
    "stale", "cache", "plain", "other_name", "gear", "bag_replaced", "short", "duplicate",
    "other_copy", "out_of_range",
])
def test_late_open_slot_merge_requires_both_sources_and_destination_on_bench(case):
    before, after = _open_slot_merge()
    a, b = before.payload, after.payload
    if case in ("from_board", "both_board"):
        for col in range(2 if case == "both_board" else 1):
            unit = a["bench"].pop(-1 if col == 0 else 0)
            unit.pop("slot")
            a["units"].append(dict(unit, col=col, row=1))
    elif case == "new_board_cell":
        unit = b["bench"].pop(0)
        unit.pop("slot")
        b["units"].append(dict(unit, col=0, row=1))
    elif case == "extra_move":
        b["bench"][1]["slot"] = 6
    elif case == "missing_unit":
        b["units"].clear()
    elif case == "missing_id":
        b["bench"][0].pop("entity_id")
    elif case == "unequal_price":
        a["shop_cards"][0]["price"] = 2
    elif case == "other_copy":
        a["bench"][0]["name"] = "灰喉"
    elif case == "bag_replaced":
        b["equip_bag"][0]["entity_id"] = 302
    elif case == "short":
        b["shop_cards"].pop()
    elif case == "duplicate":
        b["shop_cards"][0]["name"] = b["shop_cards"][1]["name"]
    elif case in ("no_debit", "wrong_seat", "wrong_slot", "stale", "cache"):
        b.update({"no_debit": dict(money=8), "wrong_seat": dict(seat=1), "wrong_slot": dict(slot=2),
                  "stale": dict(ack_seq=20), "cache": dict(restored_from_cache=True)}[case])
    elif case != "late":
        b["bench"][0].update({"reused_id": dict(entity_id=101), "plain": dict(elite=False),
                              "other_name": dict(name="灰喉"), "out_of_range": dict(slot=10),
                              "gear": dict(equip_items=[dict(name="盟约之币")])}[case])
    before, after = _mapped(before, after)
    state = PacketMatchState()
    state.apply_event(before)
    state.shop_ack_seq = 20
    pending = PendingReceipt(state, "buy", slot=3)
    wait = ReceiptWait.begin(state, pending)
    state.apply_event(after)
    wait.observe(after, state)
    assert wait.confirmed == pending.matches(after, state) == (case == "late")
