"""Price inputs for CPU ranking must not subtract a resale or reapply a card discount."""
import pytest

from agent.alphaark_policy import AlphaArkBrain, AlphaArkPriceMismatch, BLOODWOLF_ID, Seat
from agent.alphaark_runtime import ROOT
from agent.vision import ShopSlotReading
from test_alphaark_live import demo, game, screen


@pytest.mark.parametrize("name", ["至简", "真理", "陨星"])
def test_kjerag_strategy_never_passes_through_unrelated_display_prices(demo, name):
    _, brain, _, _, _ = demo
    brain.variant = BLOODWOLF_ID
    brain.set_strategy("band_kjerag")
    for value in (0, 1, 3):
        card = ShopSlotReading(4, name, "operator", price=value)
        assert brain._shop_base_price(card, {"远见": 91}) is None


@pytest.mark.parametrize("layers, expected", [(0, None), (79, None), (80, 1), (91, 1),
                                             (149, 1), (150, 2), (201, 2)])
@pytest.mark.parametrize("name, price", [("寒檀", 3), ("空弦", 3), ("渡桥", 3), ("纯烬艾雅法拉", 4)])
def test_foresight_tiers_survive_a_cold_snapshot_without_active_bench(demo, layers, expected, name, price):
    _, brain, _, _, _ = demo
    card = ShopSlotReading(4, name, "operator", price=0)  # Deliberately wrong visual tag.
    for key in ("远见", "visiShip"):
        assert brain._shop_base_price(card, {key: layers}) == (None if expected is None else price - expected)


def test_discount_input_never_rewrites_unverified_observed_price(demo):
    _, brain, _, _, _ = demo
    brain.ops |= {"寒檀"}
    card = ShopSlotReading(4, "寒檀", "operator", price=1)
    st = screen(shop_cards={4: card})
    brain.sync_live_state(st, map_id="m10")
    seat = Seat(dict(promo=False, shop=[], level=1, money=4, bench=[], unknown_bench=[], layers={"远见": 91}))
    brain._read_shop(seat, st)
    [entry] = seat.state["shop"]
    assert entry["price"] == 2 and card.price == 1
    with pytest.raises(AlphaArkPriceMismatch) as reason:
        brain._candidate(dict(entry, kind="buy"), seat, st, (), (), True)
    assert (reason.value.name, reason.value.observed, reason.value.expected) == ("寒檀", 1, 2)


def test_kjerag_first_purchase_and_unconfirmed_or_other_cards(demo):
    _, brain, _, _, _ = demo
    brain.set_strategy("band_kjerag")
    assert brain._shop_base_price(ShopSlotReading(3, "角峰", "operator", price=1), {}) == 1
    for name, kind, price in (("角峰", "operator", 2), ("寒檀", "operator", None),
                              ("人事部记录", "equipment", 1)):
        assert brain._shop_base_price(ShopSlotReading(3, name, kind, price=price), {"远见": 91}) is None


@pytest.mark.skipif(not (ROOT / "alphaark_cpu.exe").is_file(), reason="optional CPU package not installed")
@pytest.mark.parametrize("variant", ["alphaark", "alphaark_bloodwolf"])
def test_native_rank_one_gold_and_foresight_are_independent(variant):
    brain = AlphaArkBrain(variant=variant)
    try:
        brain.set_strategy("band_kjerag")
        for count, discount in [(79, 0), (80, 1), (91, 1), (149, 1), (150, 2)]:
            items = [("至简", 1), ("真理", 1), ("寒檀", 3 - discount), ("空弦", 3 - discount),
                     ("纯烬艾雅法拉", 4 - discount)]
            cards = {i: ShopSlotReading(i, name, "operator", price=price)
                     for i, (name, price) in enumerate(items, 1)}
            st = screen(round_num=8, level=6, money=16, shop_cards=cards)
            brain.sync_live_state(st, map_id="m06")
            state = dict(round=8, map="m06", band="band_kjerag", hp=18, level=6, money=16, upgrade=999,
                         free=0, frozen=False, cap=8, bans=[], layers={"远见": count}, seed=8088, promo=False,
                         board=[], bench=[], bag=[], shop=[])
            seat = Seat(state)
            brain._read_shop(seat, st)
            result = brain.runner.request("rank", state)
            prices = {seat.slots[r["idx"]]: r["price"] for r in result["ranked"] if r["kind"] == "buy"}
            assert prices == {slot: c.price for slot, c in cards.items()}
            # A lossless resale still needs the full buy price in hand.
            for wallet in (0, 1, 2, 3):
                ranked = brain.runner.request("rank", dict(state, money=wallet))["ranked"]
                offers = {seat.slots[r["idx"]]: r["price"] for r in ranked if r["kind"] == "buy"}
                assert offers == {slot: price for slot, price in prices.items() if price <= wallet}
    finally:
        brain.runner.close()


@pytest.mark.parametrize("name", ["寒檀", "空弦"])
@pytest.mark.parametrize("source, observed, expected", [
    ("packet", 3, 3), ("packet", 2, 2), ("packet", 1, 2), ("ocr", 3, 2),
])
def test_inactive_foresight_preserves_verified_full_price_only(demo, name, source, observed, expected):
    from agent.packet_fast import PacketEvent, PacketMatchState

    _, brain, _, _, _ = demo
    brain.ops |= {name}
    state = PacketMatchState()
    shop = [dict(slot=4, name=name, kind="operator", price=observed, is_stand_in=False)]
    payload = dict(seat=2, my_seat=2, round_num=15, is_rest_phase=True, money=4, level=5,
                   source_msg=306, shop_cards=shop, covenant_layers={"远见": 82})
    state.apply_event(PacketEvent(1, 1, "round_sync", payload))
    st = state.to_live_screen_state()
    if source == "ocr":
        st.shop_cards[4] = ShopSlotReading(4, name, "operator", price=observed, inspect_status="confirmed")
    brain.sync_live_state(st, map_id="m10")
    seat = Seat(dict(promo=False, shop=[], level=5, money=4, bench=[], unknown_bench=[],
                     layers=st.covenant_layers))
    brain._read_shop(seat, st)
    [entry] = seat.state["shop"]
    assert entry["price"] == expected and st.shop_cards[4].price == observed
    assert st.covenant_layers == {"远见": 82}
    row = dict(entry, kind="buy")
    if observed != expected:
        with pytest.raises(AlphaArkPriceMismatch):
            brain._candidate(row, seat, st, (), (), True)
    else:
        assert brain._candidate(row, seat, st, (), (), True).slot == 4
        seat.state["money"] = expected - 1
        assert brain._candidate(row, seat, st, (), (), True) == "余额不足"


@pytest.mark.parametrize("name, base", [("寒檀", 3), ("空弦", 3), ("渡桥", 3), ("纯烬艾雅法拉", 4)])
def test_retained_layers_do_not_override_identity_or_apply_a_partial_discount(demo, name, base):
    from dataclasses import replace

    _, brain, _, _, _ = demo
    brain.ops |= {name}
    card = ShopSlotReading(4, name, "operator", price=base, canonical_name=name,
                           is_stand_in=False, inspect_status="confirmed")
    for key in ("远见", "visiShip"):
        for count, discount in ((79, 0), (80, 1), (149, 1), (150, 2), (201, 2)):
            layers = {key: count}
            assert brain._shop_base_price(card, layers) == (base if discount else None)
            for change in (dict(is_stand_in=True), dict(is_stand_in=None), dict(canonical_name=""),
                           dict(inspect_status="none"), dict(uncertain=True), dict(bought=True),
                           dict(price=base - 1), dict(price=0), dict(price=float(base))):
                assert brain._shop_base_price(replace(card, **change), layers) == (
                    base - discount if discount else None
                )
