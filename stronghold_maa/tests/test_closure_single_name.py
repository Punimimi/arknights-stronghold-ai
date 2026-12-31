"""A missing one-character name must not move the other two free cards."""
from dataclasses import replace
from types import SimpleNamespace as Box
from unittest.mock import Mock

import cv2
import pytest

from agent.alphaark_live import AlphaArkTurn
from agent.geometry import PixelRect, StrongholdGeometry
from agent.onnx_brain import resolve_data_dir
from agent.refresh_recovery import _UnconfirmedShopAction
from agent.vision import OcrBox, StrongholdVision
from test_packet_closure_skin import closure


@pytest.fixture(scope="module")
def reader():
    data = resolve_data_dir()
    return StrongholdVision(StrongholdGeometry(data, roi_config_path=None), data)


def _offer(vis, monkeypatch, slot=3, width=960):
    k = .9
    image = closure(vis.geo, k, height=540)
    for i in (3, 4, 5):
        rect = vis.geo.shop_card_rect(i, 960, 540, k, theme="closure")
        center = round(rect.x + rect.w * .72), round(rect.y + rect.h * .05)
        cv2.ellipse(image, center, (3, 5), 0, 0, 360, (245, 242, 24), 1)
    height = width * 9 // 16
    image = cv2.resize(image, (width, height))
    assert vis._closure_free_slots(image, k) == {3, 4, 5}
    names = dict(zip((i for i in (3, 4, 5) if i != slot), ("烛煌", "机械师")))
    names[slot] = "遥"
    labels = {}
    for i, name in names.items():
        rect = vis.geo.shop_card_rect(i, width, height, k, theme="closure")
        x = round(rect.x + .27 * rect.w)
        y = round(rect.y + .80 * rect.h)
        labels[i] = OcrBox(name, x - 5, y - 6, 10 * len(name), 12, .99)
    rect = vis.geo.shop_card_rect(slot, width, height, k, theme="closure")
    band = PixelRect(round(rect.x + .16 * rect.w), round(rect.y + .70 * rect.h),
                     round(.74 * rect.w), round(.23 * rect.h))
    g = Box(visible=labels.copy(), focus=[labels[slot]], probes=[], names=names, image=image, round=12)

    def scan(_img, roi):
        if roi == band:
            g.probes.append(roi)
            return g.focus
        if roi == vis.geo.roi_top_banner(width, height):
            return [OcrBox("回合 " + str(g.round), roi.x + 5, roi.y + 1, 55, 15)]
        if roi == vis.geo.roi_ready_button(width, height):
            return [OcrBox("准备就绪", roi.x + 5, roi.y + 2, 53, 15)]
        if roi == vis.geo.roi_shop_strip(width, height):
            return list(g.visible.values())
        return []

    monkeypatch.setattr(vis, "_custom_ocr_fn", scan)
    monkeypatch.setattr(vis, "detect_shop_theme", lambda *a, **kw: "closure")
    monkeypatch.setattr(vis, "detect_occupied_bench_slots", Mock(return_value=list(range(10))))
    monkeypatch.setattr(vis, "read_money", Mock(return_value=1))
    monkeypatch.setattr(vis, "is_shop_expanded", Mock(return_value=True))
    monkeypatch.setattr(vis, "has_detail_panel", Mock(return_value=False))
    turn = g.turn = object.__new__(AlphaArkTurn)
    turn.owner = Box(vision=vis, _check_recovery_input=Mock(), _check_auto_input=Mock(),
                     _state_round_token=lambda s: s.round_num)
    turn.k, turn.context, turn.frame, turn.check = k, object(), lambda: image, Mock()
    turn.st = vis.read_state(turn.context, image, k=k, read_shop=True, read_covenants=False)
    assert turn.st.in_promo_pick and turn.st.round_num == 12
    assert {i: card.name for i, card in turn.st.shop_cards.items()} == names
    assert not g.probes
    del g.visible[slot]
    return g


@pytest.mark.parametrize("width", [960, 1280])
@pytest.mark.parametrize("slot", [3, 4, 5])
def test_one_missing_name_passes_original_promo_check(reader, monkeypatch, width, slot):
    g = _offer(reader, monkeypatch, slot, width)
    g.focus[0] = replace(g.focus[0], x=g.focus[0].x - 2)
    assert g.turn._promo_frame() is g.image
    assert len(g.probes) == 1


@pytest.mark.parametrize("fault", [
    "weak", "other", "long", "unknown", "empty", "multiple", "wide", "badge", "above", "movement",
    "other_round", "money", "paid", "panel", "not_full", "left_tag", "no_ring", "missing_two",
    "already_labeled", "weak_other", "duplicate_column", "button",
])
def test_missing_name_cannot_override_conflicting_or_incomplete_evidence(reader, monkeypatch, fault):
    g = _offer(reader, monkeypatch)
    label = g.focus[0]
    skip = True
    if fault == "not_full":
        reader.detect_occupied_bench_slots.return_value = list(range(9))
    elif fault == "panel":
        reader.has_detail_panel.return_value = True
    elif fault in ("left_tag", "no_ring"):
        tags = {2, 3, 4, 5} if fault == "left_tag" else {4, 5}
        monkeypatch.setattr(reader, "_closure_free_slots", lambda *args: tags)
    elif fault == "already_labeled":
        g.visible[3] = replace(label, text="未读")
    elif fault == "button":
        g.visible[3] = replace(label, text="确认购买")
    elif fault == "missing_two":
        del g.visible[4]
    elif fault == "weak_other":
        g.visible[4] = replace(g.visible[4], score=.82)
    elif fault == "duplicate_column":
        g.visible[4] = replace(g.visible[4], x=g.visible[5].x + 40)
    else:
        skip = False
        if fault == "other_round":
            g.round = 13
        elif fault == "money":
            reader.read_money.return_value = 2
        elif fault == "paid":
            g.visible[0] = OcrBox("2", 580, 405, 10, 12)
        elif fault == "empty":
            g.focus.clear()
        elif fault == "multiple":
            g.focus.append(replace(label, text="夕"))
        else:
            g.focus[0] = replace(label, **{
                "weak": dict(score=.94), "other": dict(text="夕"), "long": dict(text="伊桑"),
                "unknown": dict(text="?"), "wide": dict(w=30), "badge": dict(x=label.x - 14),
                "above": dict(y=label.y - 10), "movement": dict(x=label.x + 3),
            }[fault])
    with pytest.raises(_UnconfirmedShopAction):
        g.turn._promo_frame()
    if skip:
        assert not g.probes
