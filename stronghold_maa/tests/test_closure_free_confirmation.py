"""Only finish a selected three-way free offer on the original packet shelf."""
from unittest.mock import Mock

import pytest

from agent.alphaark_policy import Choice
from agent.packet_capture import PacketEvent
from agent.packet_receipts import PendingReceipt
from agent.vision import ShopSlotReading
from test_closure_paid_confirmation import _probe, _selected


def _offer(monkeypatch, slot=5):
    names = {3: "卡涅利安", 4: "复奏", 5: "薇薇安娜"}
    g = _selected(monkeypatch, slot=slot, name=names[slot], price=0, money=15)
    common = dict(seat=4, my_seat=4, mode_id="mode_multi_abyss", round_num=12, level=5, money=15,
                  roster_known=True, inventory_observed=True, is_rest_phase=True, units=[], equip_bag=[])
    cards = [dict(slot=i, name=name, kind="operator", price=0) for i, name in names.items()]
    before = dict(common, source_msg=306, bench=[], shop_cards=cards, in_promo_pick=True)
    g.pf._consume_events([PacketEvent(seq=405, ts=9., kind="round_sync", payload=before)])
    assert g.pf.state.in_promo_pick
    g.r = PendingReceipt(g.pf.state, "buy", slot=slot)
    after = dict(common, source_msg=354, action="buy", slot=slot, in_promo_pick=False,
                 bench=[dict(slot=1, name=names[slot], occupied=True, entity_id=321)],
                 shop_cards=[dict(slot=5, name="异客", price=3, kind="operator")])
    g.done = PacketEvent(seq=406, ts=11., kind="action_ack", payload=after)
    # Selection covers the original card and can hide the visual promo marker.
    g.screen.in_promo_pick = False
    g.screen.sold_shop_slots = [0, 1, 2]
    g.screen.uncertain_shop_slots = [slot]
    g.screen.shop_cards = {i: ShopSlotReading(i, name, "operator", confidence=.99)
                           for i, name in names.items() if i != slot}
    g.owner.vision._closure_free_slots = Mock(return_value=frozenset(names))
    g.owner.vision.closure_review_prices = Mock(side_effect=AssertionError("paid price reader"))
    return g


@pytest.mark.parametrize("slot", [3, 4, 5])
@pytest.mark.parametrize("visual_promo", [True, False])
def test_free_pick_only_needs_the_two_visible_names(monkeypatch, slot, visual_promo):
    g = _offer(monkeypatch, slot)
    g.screen.in_promo_pick = visual_promo
    if visual_promo:
        g.screen.uncertain_shop_slots = []
    assert _probe(g) == g.point
    g.owner.vision.closure_review_prices.assert_not_called()
    geo = g.owner.vision.geo
    assert (geo._mirrored_board_frame, geo._shifted_hand_frame, geo._right_goal_frame) == g.layout


@pytest.mark.parametrize("fault", [
    "other_theme", "not_free", "short", "equipment", "bought", "charged", "conflicting_price",
    "locked", "unknown", "short_tags", "extra_tags", "sold", "hidden", "shown", "other_uncertain",
    "other_name", "other_kind", "other_bought", "other_score", "other_flag", "title", "wallet",
    "phase", "full", "button", "swapped",
])
def test_reject_partial_or_conflicting_free_offers(monkeypatch, fault):
    g = _offer(monkeypatch)
    r, screen = g.r, g.screen
    if fault == "other_theme":
        g.theme = "ursus"
    elif fault == "not_free":
        r.promo = False
    elif fault == "short":
        del r.shop[3]
    elif fault in ("equipment", "bought", "charged", "locked", "unknown"):
        r.shop[3].update({"equipment": dict(kind="equipment"), "bought": dict(bought=True),
                          "charged": dict(price=1), "locked": dict(locked=True),
                          "unknown": dict(uncertain=True)}[fault])
    elif fault in ("short_tags", "extra_tags"):
        g.owner.vision._closure_free_slots.return_value = {4, 5} if fault == "short_tags" else {2, 3, 4, 5}
    elif fault == "sold":
        screen.sold_shop_slots = [0, 1]
    elif fault == "hidden":
        del screen.shop_cards[4]
    elif fault == "shown":
        screen.shop_cards[5] = ShopSlotReading(5, g.title, "operator")
    elif fault == "other_uncertain":
        screen.uncertain_shop_slots = [3]
    elif fault == "swapped":
        screen.shop_cards[3], screen.shop_cards[4] = screen.shop_cards[4], screen.shop_cards[3]
    elif fault == "full":
        r.bench = dict.fromkeys(range(10))
    elif fault in ("title", "wallet", "phase", "button"):
        vars(g).update({"title": dict(title="异客"), "wallet": dict(wallet=14),
                        "phase": dict(phase=False), "button": dict(label="无法购买")}[fault])
    else:
        vars(screen.shop_cards[3]).update({
            "other_name": dict(name="异客"), "other_kind": dict(kind="equipment"),
            "other_bought": dict(bought=True), "other_score": dict(confidence=.89),
            "other_flag": dict(uncertain=True), "conflicting_price": dict(price=1),
        }[fault])
    assert _probe(g) is None
    g.actor.click.assert_not_called()


@pytest.mark.parametrize("case", ["ok", "late", "missing", "takeover", "other_page", "disabled"])
def test_offer_dispatch_and_receipt_wait_do_not_repeat_selection(monkeypatch, case):
    g = _offer(monkeypatch)
    choice = Choice("offer", "领取", dict(kind="offer", idx=2), slot=5)
    st = g.pf.state.to_live_screen_state()
    ok, r = g.pf._execute_alphaark_choice(choice, st, None, dry_run=False)
    assert ok and r.kind == "buy" and r.promo and r.slot == 5

    def tags(*args):
        if g.actor.ctrl.post_screencap.call_count == 2:
            if case == "late":
                g.batches.append([g.done])
            elif case == "takeover":
                g.control["paused"] = True
            elif case == "other_page":
                g.screen.shop_cards[3].name = "异客"
        return frozenset({3, 4, 5})

    g.owner.vision._closure_free_slots.side_effect = tags
    if case == "ok":
        g.actor.click.side_effect = lambda *_: g.batches.append([g.done])
    if case == "disabled":
        g.control["click_inspect_uncertain"] = False
    result, _ = g.pf._settle_action(405, "领取", g.retry, receipt=r, choice=choice, live_state=st,
                                    retries=1, is_shop_action=True, pause_on_timeout=False,
                                    stop_event=g.stop, on_status=g.log.append)
    assert result == (case in ("ok", "late"))
    g.actor.buy_shop_card.assert_called_once()
    assert g.actor.click.call_count == int(case in ("ok", "missing"))
    assert r.confirm_sent == g.actor.click.called
    assert g.pf.state.money == 15
    if result:
        assert g.pf.state.bench_units[1]["name"] == "薇薇安娜"
    g.retry.assert_not_called()
