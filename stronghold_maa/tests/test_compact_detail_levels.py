"""A compact detail panel can clarify a level, never authorize a blind sale."""
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np
import pytest

from agent.alphaark_live import _PromoSlotReview, _UnconfirmedShopAction
from agent.geometry import StrongholdGeometry
from agent.onnx_brain import resolve_data_dir
from agent.vision import DetailPanelReading, OcrBox, StrongholdVision
from test_alphaark_live import demo, game  # noqa: F401
from test_alphaark_receipts import make_turn


@pytest.mark.parametrize("width", [960, 1280])
@pytest.mark.parametrize("case", [
    "normal", "elite", "weak", "bad_level", "mixed", "extra", "plain", "no_panel", "prior_conflict",
])
def test_compact_level_requires_two_consistent_full_numbers(width, case):
    data = resolve_data_dir()
    geo = StrongholdGeometry(data, roi_config_path=None)
    vis = StrongholdVision(geo, data)
    initial, elite = vis.get_operator_level_rule("机械师")
    h = width * 9 // 16
    image = np.zeros((h, width, 3), dtype=np.uint8)
    if case != "plain":
        image[round(172*h/540):round(188*h/540), round(70*width/960):round(83*width/960)] = 240
    vis.has_detail_panel = Mock(return_value=case != "no_panel")
    roi = geo.roi_detail_level(width, h)
    prior = [OcrBox(str(v), roi.x, roi.y, 20, 12, .99) for v in (initial, elite)]
    sizes = []

    def recognize(context, img, area):
        if img.shape[:2] not in ((108, 188), (104, 168)):
            return []
        sizes.append(img.shape[:2])
        text = str(elite if case == "elite" or (case == "mixed" and len(sizes) == 2) else initial)
        hit = OcrBox("99" if case == "bad_level" else text, 30, 10, 28, 60, .96 if case == "weak" else .99)
        return [hit, hit] if case == "extra" else [hit]

    vis._run_ocr = recognize
    result = vis._parse_detail_level_and_elite(object(), image, "机械师", prior if case == "prior_conflict" else [])
    if case in ("normal", "elite"):
        assert sizes == [(108, 188), (104, 168)]
        assert result == ((1, elite) if case == "elite" else (0, initial))
    else:
        assert result == (None, None)


@pytest.mark.parametrize("patch", [
    {}, dict(name="伊桑"), dict(level=60), dict(equips=["精准狙击镜"]), dict(panel_rechecked=False),
    dict(exact_title=False), dict(confidence=.8), dict(kind="equipment"), dict(elite=1, exact_title=False),
])
def test_an_unreadable_level_only_quarantines_a_rechecked_exact_match(demo, monkeypatch, patch):
    owner, brain, _, st, _ = demo
    turn = make_turn(demo, monkeypatch)
    owner._is_force_continue = Mock(return_value=True)
    owner._alpha_offer_sale_round = None
    owner.live_bench_slots = [(5, "机械师")]
    owner.live_bench_meta = {5: {"uncertain": False}}
    st.hand_full = st.in_promo_pick = True
    piece = dict(name="机械师", slot=5, uid=105)
    seat = Obj(state={"bench": [piece], "board": [{"name": "寒檀"}]})
    brain.promo_bench_sale = Mock(return_value=(piece, Obj(label="免费领取")))
    turn._promo_frame = Mock()
    rd = DetailPanelReading("机械师", "operator", 1., panel_opened=True, panel_rechecked=True, exact_title=True)
    owner.inspect_point_via_detail = Mock(return_value=replace(rd, **patch))
    with pytest.raises(_UnconfirmedShopAction) as reason:
        turn._free_promo_slot(seat, set())
    assert isinstance(reason.value, _PromoSlotReview) == (not patch)
    if not patch:
        assert not reason.value.updated
        rnd, sig = owner._state_round_token(st), turn._shop_sig(st)
        assert turn._promo_unverified_blocked(rnd, sig, None) == {("unverified", 105)}
        assert not turn._promo_unverified_blocked(rnd, (), None)
    assert owner._alpha_offer_sale_round is None
    assert owner.live_bench_slots == [(5, "机械师")]
    turn.actor.sell_bench_unit.assert_not_called()
    turn.actor.sell_board_unit.assert_not_called()
