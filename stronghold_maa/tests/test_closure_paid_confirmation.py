"""Selected paid cards on the Closure skin. Synthetic frames and packet events only."""
from types import SimpleNamespace as Box
from unittest.mock import Mock

import numpy as np
import pytest

from agent import classic_shop, packet_ocr_review
from agent.geometry import PixelPoint, StrongholdGeometry
from agent.onnx_brain import resolve_data_dir
from agent.vision import OcrBox, StrongholdVision
from test_fast_buy_confirmation import purchase, run


def _selected(monkeypatch, *, slot=5, price=2, name="蕾缪安", money=8, mirrored=True):
    g = purchase(monkeypatch, promo=False)
    g.r.slot, g.r.money = slot, money
    g.r.shop[slot].update(name=name, price=price)
    g.actor.w, g.actor.h, g.actor.k = 960, 540, .9
    geo = StrongholdGeometry(resolve_data_dir(), roi_config_path=None)
    geo.set_board_layout(960, 540, mirrored=mirrored, shifted=not mirrored)
    vis = g.owner.vision = StrongholdVision(geo, resolve_data_dir())
    rect = geo.shop_card_rect(slot, 960, 540, .9, theme="closure")
    g.point = PixelPoint(rect.center.x, rect.y + round(rect.h * .78))
    g.layout = (geo._mirrored_board_frame, geo._shifted_hand_frame, geo._right_goal_frame)
    frame = np.zeros((540, 960, 3), dtype=np.uint8)
    frame[rect.y:rect.y + rect.h:2, rect.x:rect.x + rect.w] = (200, 165, 30)
    job = Mock(succeeded=True)
    job.wait.return_value = job
    job.get.return_value = frame
    g.actor.ctrl.post_screencap.return_value = job
    g.screen = Box(level=5, in_promo_pick=False, is_ready=False, is_battle=False,
                   shop_expanded=True, shop_layout_conflict="")
    g.theme, g.wallet, g.label, g.title, g.prices = "closure", money, "确认购买", name, [price]
    g.phase, g.facing = True, False

    def read_state(self, _ctx, image, **kwargs):
        # Even preserve_camera=True can reach a viewport update during hand detection.
        self.is_hand_full(image, k=kwargs["k"])
        if g.screen is None:
            raise RuntimeError("unavailable")
        return g.screen

    def ocr(_ctx, image, roi):
        if image.shape[:2] == (66, 7 * classic_shop.TAG_PITCH):
            center = round((slot + 1.5) * classic_shop.TAG_PITCH)
            assert image[:, center - 20:center + 20].any()
            return [OcrBox(str(p), center - 5, 23, 10, 20, .99) for p in g.prices]
        if roi == geo.roi_detail_title(960, 540):
            return [OcrBox(g.title, 5, 140, 40, 15, .99)]
        assert roi.x <= g.point.x < roi.x + roi.w and roi.y <= g.point.y < roi.y + roi.h
        return [OcrBox(g.label, g.point.x - 25, g.point.y - 7, 50, 14, .99)]

    monkeypatch.setattr(vis, "detect_shop_theme", lambda *a, **kw: g.theme)
    monkeypatch.setattr(vis, "is_rest_ui_ready_fast", lambda *a, **kw: (True, True))
    monkeypatch.setattr(vis, "has_detail_panel", lambda *a: True)
    monkeypatch.setattr(StrongholdVision, "read_state", read_state)
    monkeypatch.setattr(vis, "read_money", lambda *a, **kw: g.wallet)
    monkeypatch.setattr(vis, "purchase_phase_active", lambda *a, **kw: g.phase)
    monkeypatch.setattr(vis, "has_facing_prompt", lambda *a, **kw: g.facing)
    monkeypatch.setattr(vis, "_run_ocr", ocr)
    return g


def _probe(g):
    return packet_ocr_review.pending_buy_button(
        g.r, owner=g.owner, actor=g.actor, context=g.pf._receipt_context, trace=g.pf.trace)


@pytest.mark.parametrize(("slot", "name", "price", "money"), [(4, "真理", 1, 11), (5, "铃兰", 4, 12)])
@pytest.mark.parametrize("mirrored", [True, False])
def test_confirm_original_paid_slot_without_changing_boss_camera(monkeypatch, slot, name, price, money, mirrored):
    g = _selected(monkeypatch, slot=slot, name=name, price=price, money=money, mirrored=mirrored)
    assert _probe(g) == g.point
    geo = g.owner.vision.geo
    assert (geo._mirrored_board_frame, geo._shifted_hand_frame, geo._right_goal_frame) == g.layout


@pytest.mark.parametrize("fault", [
    "wrong_price", "conflict", "no_price", "wrong_name", "wrong_label", "other_skin", "wrong_balance",
    "phase", "facing", "equipment", "full", "free", "bought", "no_state",
    "level", "in_promo_pick", "is_ready", "is_battle", "shop_expanded", "shop_layout_conflict",
])
def test_ambiguous_paid_card_never_finishes_the_purchase(monkeypatch, fault):
    g = _selected(monkeypatch)
    if fault in vars(g.screen):
        setattr(g.screen, fault, {"level": 4, "shop_expanded": False}.get(fault, True))
    elif fault == "equipment":
        g.r.shop[g.r.slot]["kind"] = "equipment"
    elif fault == "full":
        g.r.bench = dict.fromkeys(range(10))
    elif fault == "bought":
        g.r.shop[g.r.slot]["bought"] = True
    elif fault == "free":
        g.r.promo = True
        for card in g.r.shop.values():
            card["price"] = 0
    elif fault == "no_state":
        g.screen = None
        with pytest.raises(RuntimeError, match="unavailable"):
            _probe(g)
    else:
        vars(g).update({
            "wrong_price": dict(prices=[3]), "conflict": dict(prices=[2, 3]), "no_price": dict(prices=[]),
            "wrong_name": dict(title="真理"), "wrong_label": dict(label="无法购买"),
            "other_skin": dict(theme="ursus"), "wrong_balance": dict(wallet=7),
            "phase": dict(phase=False), "facing": dict(facing=True),
        }[fault])
    if fault != "no_state":
        assert _probe(g) is None
    geo = g.owner.vision.geo
    assert (geo._mirrored_board_frame, geo._shifted_hand_frame, geo._right_goal_frame) == g.layout
    g.actor.click.assert_not_called()


@pytest.mark.parametrize("case", ["paid", "late", "missing", "changed_price", "manual"])
def test_paid_selection_has_one_confirmation_and_no_reselection(monkeypatch, case):
    g = _selected(monkeypatch)
    vis = g.owner.vision
    prices = vis.closure_review_prices

    def read_prices(*args):
        if g.actor.ctrl.post_screencap.call_count == 2:
            if case == "late":
                g.batches.append([g.done])
            elif case == "changed_price":
                g.prices = [3]
            elif case == "manual":
                g.control["paused"] = True
        return prices(*args)

    monkeypatch.setattr(vis, "closure_review_prices", read_prices)
    if case == "paid":
        g.actor.click.side_effect = lambda *_: g.batches.append([g.done])
    g.pf._review_timeout = Mock(return_value=False)
    assert run(g)[0] == (case in ("paid", "late"))
    assert g.actor.click.call_count == int(case in ("paid", "missing"))
    if g.actor.click.called:
        assert g.actor.click.call_args.args[0] == g.point
    g.retry.assert_not_called()
