"""A selected operator is not a completed sale. All gestures and frames are synthetic."""
from types import SimpleNamespace

import pytest

from agent import packet_fast, packet_ocr_review
from agent.actions import ActionTimings, COOP_ACTION_TIMINGS, NativeMaaActions, VK_X
from agent.geometry import PixelPoint
from agent.packet_capture import PacketIngestStatus
from agent.packet_receipts import PendingReceipt
from agent.vision import DetailPanelReading, OcrBox
from test_packet_ocr_review import game, sync  # noqa: F401


@pytest.mark.parametrize("board", [True, False])
@pytest.mark.parametrize(("timings", "selection", "hold"), [
    (ActionTimings(), 40, 50), (COOP_ACTION_TIMINGS, 120, 40),
])
def test_sale_waits_for_selection_without_extending_the_keypress(game, board, timings, selection, hold):
    geo = game.owner.geo
    geo.sell_drop_zone.return_value = PixelPoint(1100, 640)
    for hotkeys in (True, False):
        actor = NativeMaaActions(None, geo, 1280, 720, dry_run=True, prefer_hotkeys=hotkeys, timings=timings)
        if board:
            actor.sell_board_unit(3, 1, shop_expanded=False)
        else:
            actor.sell_bench_unit(9, shop_expanded=False)
        kinds = [gesture.kind for gesture in actor.history]
        if hotkeys:
            assert kinds == ["click", "wait", "key", "wait"]
            assert actor.history[1].coords == (selection,)
            assert actor.history[2].coords == (VK_X, hold)
        else:
            assert kinds == ["swipe", "wait"]
        assert actor.history[-1].coords == (timings.post_sell_wait_ms,)


@pytest.fixture(params=["board", "bench"])
def sale(request, game, monkeypatch):
    g = game
    pf, actor, vis = g.pf, g.actor, g.vis
    g.board = request.param == "board"
    g.name, g.cash, g.round = ("异客", 9, 14) if g.board else ("伊桑", 2, 4)
    g.pos = (1, 3) if g.board else 9
    g.batches.clear()
    g.control.update(force_continue=True)
    g.source = SimpleNamespace(state="active_plaintext", source_kind="passive_sniffer")
    pf.source.status = lambda: PacketIngestStatus(**vars(g.source))
    g.packet = dict(my_seat=2, seat=2, mode_id="mode_multi_abyss", round_num=g.round,
                    source_msg=306, level=3, is_rest_phase=True, roster_known=True,
                    inventory_observed=True, units=[], bench=[], shop_cards=[], equip_bag=[])
    unit = dict(name=g.name, entity_id=119, elite=False)
    first = dict(g.packet, money=g.cash)
    if g.board:
        first["units"] = [dict(unit, col=1, row=3)]
    else:
        first["bench"] = [dict(unit, slot=g.pos, occupied=True)]
    pf.state = packet_fast.PacketMatchState()
    pf._consume_events([sync(1000, **first)])
    g.r = PendingReceipt(pf.state, "sell", origin=g.pos if g.board else None,
                         slot=None if g.board else g.pos)
    g.ack = sync(1001, **g.packet, money=g.cash + 1)
    g.events = []
    g.screen = SimpleNamespace(selected=True, opened=False, title=g.name, sale_y=347 if g.board else 292)
    actor.k = .9
    actor.win32_seize = True
    actor.geo.blank_dismiss_point.return_value = PixelPoint(827, 160)
    vis.has_detail_panel.side_effect = lambda *_: g.screen.selected
    vis.is_rest_ui_ready_fast.side_effect = lambda *a, **kw: (True, g.screen.opened)
    vis.detect_shop_theme.return_value = "closure"
    vis.has_lit_refresh.return_value = True
    vis._closure_collapsed_badge.return_value = False
    vis.is_shop_expanded.side_effect = lambda *a, **kw: g.screen.opened
    vis.shop_toggle_expanded.side_effect = lambda *a, **kw: g.screen.opened
    vis.read_state.return_value.round_num = g.round
    vis.read_money.return_value = g.cash
    vis.purchase_phase_active.return_value = True
    vis.read_facing_cancel.return_value = None
    vis.read_equip_replace_cancel.return_value = None
    vis.scan_bench_slots.return_value = [SimpleNamespace(slot=9, occupied=True, occluded=False)]
    title = vis.geo.roi_detail_title.return_value

    def ocr(ctx, image, roi):
        if roi is title:
            return [OcrBox(g.screen.title, 20, 200, 40, 18, .99)]
        return [OcrBox("出售", 720, g.screen.sale_y - 9, 40, 18, .99)]

    def dismiss():
        g.events.append("blank")
        g.screen.selected = False

    def open_drawer(expanded):
        assert expanded is False
        g.events.append("open")
        g.screen.opened = True

    def inspect(*args, **kwargs):
        g.events.append("inspect")
        return DetailPanelReading(name=g.name, kind="operator", confidence=1., panel_opened=True)

    vis._run_ocr.side_effect = ocr
    actor.dismiss_detail.side_effect = dismiss
    actor.ensure_shop_open.side_effect = open_drawer
    g.inspect.side_effect = inspect
    monkeypatch.setattr(packet_fast, "time", SimpleNamespace(sleep=lambda _: None,
                                                            monotonic=packet_fast.time.monotonic))
    monkeypatch.setattr(packet_ocr_review, "time", packet_fast.time)
    return g


def _review(g, repeat=True):
    return g.pf._review_timeout(1000, g.r, can_repeat=repeat, stop_event=g.stop, on_status=g.log.append)


@pytest.mark.parametrize("case", ["confirmed", "no_receipt", "late_before", "late_after", "failed_detail", "stuck"])
def test_wait_rechecks_original_entity_before_one_retry(sale, case):
    g = sale
    if case == "late_before":
        # The first wait and pre-review drain have no receipt. It arrives during OCR.
        g.batches[:] = [[], [], [g.ack]]
    if case == "late_after":
        g.actor.dismiss_detail.side_effect = lambda: g.batches.append([g.ack])
    if case == "stuck":
        g.actor.dismiss_detail.side_effect = None
    if case == "failed_detail":
        g.inspect.side_effect = None
        g.inspect.return_value = DetailPanelReading(name="铃兰", kind="operator", confidence=1., panel_opened=True)

    def retry():
        g.events.append("retry")
        if case == "confirmed":
            g.batches.append([g.ack])

    g.retry.side_effect = retry
    ok, _ = g.pf._wait_ack_with_retry(1000, "卖出", g.retry, retries=1, receipt=g.r,
                                      stop_event=g.stop, on_status=g.log.append, pause_on_timeout=False)
    assert ok == (case in ("confirmed", "late_before", "late_after"))
    assert g.actor.dismiss_detail.call_count == int(case != "late_before")
    assert g.retry.call_count == int(case in ("confirmed", "no_receipt"))
    if g.retry.called:
        assert g.events == ["blank", "open", "inspect", "retry"]
        where = g.owner.geo.board_cell_point if g.board else g.owner.geo.bench_slot_point
        assert where.call_args.args[:2 if g.board else 1] == (g.pos if g.board else (g.pos,))
    assert g.pf.state.money == g.cash + int(ok)
    if case == "late_before":
        assert any("原动作已变化或收到迟到回执" in line for line in g.log)
    g.actor.sell_board_unit.assert_not_called()
    g.actor.sell_bench_unit.assert_not_called()
    g.actor.click_ready.assert_not_called()


@pytest.mark.parametrize("fault", [
    "manual", "disabled", "paused", "command", "pause_before_ready", "stopped", "stop_event",
    "source_error", "replay", "mode", "seat", "next_round", "wrong_id", "duplicate", "no_id",
    "wrong_name", "money", "phase", "too_close", "drawer", "wheel", "replace", "limit",
    "missing_label", "moving_label", "no_image", "already_closed", "unsafe_point", "low_score",
    "other_zone", "eof",
])
def test_uncertain_selection_cannot_be_dismissed(sale, fault):
    g = sale
    st = g.pf.state
    ids = st.board_entity_ids if g.board else st.bench_entity_ids
    if fault == "mode":
        st.mode_id = "mode_multi_other"
    elif fault == "seat":
        st.my_seat = 3
    elif fault == "next_round":
        st.round_num += 1
    elif fault == "wrong_id":
        ids[g.pos] += 1
    elif fault == "no_id":
        ids.clear()
    elif fault in ("duplicate", "other_zone"):
        if g.board == (fault == "duplicate"):
            st.board_units[2, 3] = dict(name=g.name)
            st.board_entity_ids[2, 3] = 911
        else:
            st.bench_units[0] = dict(name=g.name)
            st.bench_entity_ids[0] = 911
        g.r = PendingReceipt(st, "sell", slot=g.r.slot, origin=g.r.origin)
    elif fault == "wrong_name":
        g.screen.title = "铃兰"
    elif fault == "money":
        g.vis.read_money.return_value += 1
    elif fault == "phase":
        g.vis.purchase_phase_active.return_value = False
    elif fault == "too_close":
        g.screen.sale_y = 180
    elif fault == "drawer":
        g.screen.opened = True
    elif fault == "wheel":
        g.vis.has_facing_prompt.return_value = True
    elif fault == "replace":
        g.vis.read_equip_replace_cancel.return_value = PixelPoint(600, 320)
    elif fault == "already_closed":
        g.r.detail_closed = True
    elif fault == "unsafe_point":
        g.actor.geo.blank_dismiss_point.return_value = PixelPoint(660, 380)
    elif fault == "stop_event":
        g.stop.set()
    elif fault == "replay":
        g.source.source_kind = "replay"
    elif fault == "eof":
        g.pf.source.is_eof = lambda: True
    elif fault in ("source_error", "stopped"):
        g.source.state = "error" if fault == "source_error" else "stopped"
    elif fault == "no_image":
        g.actor.ctrl.post_screencap.return_value.succeeded = False
    elif fault in ("missing_label", "moving_label", "low_score"):
        title = [OcrBox(g.name, 20, 200, 40, 18, .99)]
        label = [OcrBox("出售", 720, 320, 40, 18, .99)]
        second = {"missing_label": [], "moving_label": [OcrBox("出售", 680, 320, 40, 18, .99)],
                  "low_score": [OcrBox("出售", 720, 320, 40, 18, .7)]}[fault]
        g.vis._run_ocr.side_effect = [title, label, title, second]
    elif fault != "limit":
        g.control.update({"manual": dict(force_continue=False), "disabled": dict(click_inspect_uncertain=False),
                          "paused": dict(paused=True), "command": dict(pending_commands=["inspect"]),
                          "pause_before_ready": dict(pause_before_ready=True)}[fault])
    assert _review(g, repeat=fault != "limit") is False
    reason = {
        "manual": "复核条件不满足", "unsafe_point": "空白点超出安全区域",
        "drawer": "第1帧未确认详情和收起的商店", "money": "第1帧未确认余额",
        "phase": "第1帧未确认本回合休整", "wheel": "第1帧商店或其他弹窗遮挡",
        "wrong_name": "第1帧未确认姓名", "too_close": "第1帧未确认出售按钮或安全距离",
        "missing_label": "第2帧未确认出售按钮或安全距离", "moving_label": "两帧出售按钮位置不稳定",
        "replay": "实时来源、托管开关或唯一身份未通过复核",
    }.get(fault)
    if reason:
        assert sum(g.name in line and reason in line for line in g.log) == 1
    g.actor.dismiss_detail.assert_not_called()
    g.actor.ensure_shop_open.assert_not_called()
    g.inspect.assert_not_called()
    g.owner._check_auto_input.assert_not_called()
