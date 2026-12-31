"""The first roll after reopening a co-op drawer needs a current, settled screen."""
from unittest.mock import Mock

import pytest

from agent.actions import NativeMaaActions
from agent.alphaark_policy import Choice
from agent.geometry import StrongholdGeometry
from agent.onnx_brain import resolve_data_dir
from agent.packet_capture import PacketEvent
from agent.packet_receipts import PendingReceipt
from test_packet_price_review import game  # noqa: F401
from test_solo_shop_controls import live  # noqa: F401


@pytest.mark.parametrize("case", [
    "ok", "already_open", "manual", "late_debit", "new_round", "closed", "unclear", "detail", "after_probe",
])
def test_real_choice_rechecks_drawer_before_the_only_refresh(game, monkeypatch, case):
    g, pf, s = game, game.pf, game.pf.state
    s.mode_id, s.my_seat, s.roster_known = "mode_multi_abyss", 2, True
    s.level, s.refresh_cost, s.theme = 3, 1, "closure"
    g.brain.decide.side_effect = [
        Choice("refresh", "刷新", dict(kind="refresh")), Choice("end", "结束", dict(kind="end")),
    ]
    g.actor.geo = pf.owner.geo = StrongholdGeometry(resolve_data_dir(), roi_config_path=None)
    g.vis.detect_shop_theme.return_value = "closure"
    g.vis.has_ready_button_fast.return_value = True
    g.vis._has_free_pick_prices.return_value = False
    g.vis.find_facing_cancel_button_fast.return_value = None
    events = []

    def expanded(*args, **kwargs):
        if "wait" in events:
            events.append("probe")
            if case == "after_probe":
                s.refresh_cost = 2
            if case == "unclear":
                return None
            if case == "closed":
                return False
        return case == "already_open" or "open" in events

    def sleep(seconds):
        if seconds != .18:
            return
        events.append("wait")
        if case == "manual":
            g.control["paused"] = True
        elif case == "detail":
            g.vis.has_detail_panel.return_value = True
        elif case in ("late_debit", "new_round"):
            data = dict(source_msg=306, my_seat=2, seat=2, is_rest_phase=True,
                        round_num=9 if case == "new_round" else 8, money=3 if case == "late_debit" else 4)
            g.packets.append([PacketEvent(seq=10, ts=1., kind="round_sync", payload=data)])

    g.vis.is_shop_expanded_fast.side_effect = expanded
    g.actor.ensure_shop_open.side_effect = lambda *_: events.append("open")
    g.actor.refresh_shop.side_effect = lambda **kw: events.append("refresh")
    pf.source.is_eof = lambda: False
    pf._wait_ack_with_retry = Mock(return_value=(True, False))
    monkeypatch.setattr("agent.packet_fast.time.sleep", sleep)
    g.run(auto_ready=False)
    expected = ["refresh"] if case == "already_open" else ["open", "wait"]
    if case in ("ok", "after_probe", "unclear", "closed", "detail"):
        expected.append("probe")
    if case == "ok":
        expected.append("refresh")
    assert events == expected
    assert g.actor.refresh_shop.call_count == int(case in ("ok", "already_open"))
    assert pf._wait_ack_with_retry.call_count == g.actor.refresh_shop.call_count
    if case == "late_debit":
        assert s.money == 3
    if case == "new_round":
        assert s.round_num == 9


@pytest.mark.parametrize("case", [
    "ok", "stop", "busy", "reward", "epoch", "seat", "roster", "shelf", "balance", "free",
    "battle", "ready", "spectating", "pending", "unreadable", "after", "after_decision",
])
def test_coop_open_refresh_wait_is_interruptible(live, case):
    a, s, p = live, live.s, live.pf
    s.mode_id, s.money, s.my_seat = "mode_multi_abyss", 4, 2
    p._ensure_live_shop_open_if_needed.return_value = True
    s.decision_active = case == "busy"

    def wait(seconds):
        assert seconds == .18
        if case == "shelf":
            s.shop_cards[2]["name"] = "真理"
        elif case == "pending":
            a.control["pending_commands"] = ["stop"]
        elif case == "unreadable":
            p._check_source_unreadable.return_value = object()
        else:
            for key, value in {
                "reward": dict(decision_active=True), "epoch": dict(match_epoch=s.match_epoch + 1),
                "seat": dict(my_seat=3), "roster": dict(roster_known=False), "balance": dict(money=3),
                "free": dict(free_refreshes=1), "battle": dict(is_battle=True),
                "ready": dict(is_ready=True), "spectating": dict(is_spectating=True),
            }.get(case, {}).items():
                setattr(s, key, value)
        return case == "stop"

    def probe():
        if case == "after":
            s.refresh_cost = 2
        elif case == "after_decision":
            s.decision_active = True
        return True

    a.stop.wait.side_effect = wait
    p._probe_live_shop_expanded.side_effect = probe
    assert a.prepare("refresh") is (case == "ok")
    assert a.stop.wait.call_count == int(case != "busy")
    assert p._probe_live_shop_expanded.call_count == int(case in ("ok", "after", "after_decision"))
    assert not p.trace.solo_shop_waits


@pytest.mark.parametrize("case", ["open", "unknown", "retry", "offer", "buy", "freeze", "level", "upgrade"])
def test_other_actions_do_not_take_a_coop_refresh_wait(live, case):
    a, s, p = live, live.s, live.pf
    s.mode_id = "mode_multi_abyss"
    s.in_promo_pick = a.st.in_promo_pick = case == "offer"
    p._ensure_live_shop_open_if_needed.return_value = None if case == "unknown" else case != "open"
    kind = "refresh" if case in ("open", "unknown", "retry") else case
    assert a.prepare(kind, retry=case == "retry") is (case != "unknown")
    a.stop.wait.assert_not_called()
    p._probe_live_shop_expanded.assert_not_called()


@pytest.mark.parametrize("first", ["refresh", "buy"])
@pytest.mark.parametrize("case,delay", [
    ("open", .375), ("reopened", .375), ("reopened_late", .18), ("boundary", 0.),
    ("expired", 0.), ("reset", 0.), ("epoch", 0.), ("round", 0.), ("seat", 0.),
    ("promo", 0.), ("interrupted", 0.), ("retry", 0.), ("buy", 0.), ("freeze", 0.),
])
def test_recent_coop_receipt_shares_the_drawer_deadline(live, first, case, delay):
    p, s = live.pf, live.s
    s.mode_id, s.money = "mode_multi_abyss", 4
    s.in_promo_pick = case == "promo"
    receipt = PendingReceipt(s, first, slot=2)
    s.in_promo_pick = False
    s.is_ready = case == "interrupted"
    p._record_boss_animation(receipt)
    s.is_ready = False
    if case == "reset":
        p._record_boss_animation(PendingReceipt(s, "freeze"))
    elif case == "epoch":
        s.match_epoch += 1
    elif case == "round":
        live.st.round_num = s.round_num = 5
    elif case == "seat":
        s.my_seat = 2
    live.clock[0] += {"reopened_late": .45, "boundary": .5, "expired": .7}.get(case, .125)
    p._ensure_live_shop_open_if_needed.return_value = case.startswith("reopened")
    assert live.prepare(case if case in ("buy", "freeze") else "refresh", retry=case == "retry")
    if delay:
        live.stop.wait.assert_called_once_with(pytest.approx(delay))
        p._probe_live_shop_expanded.assert_called_once()
    else:
        live.stop.wait.assert_not_called()
        p._probe_live_shop_expanded.assert_not_called()


@pytest.mark.parametrize("case", [
    "stop", "manual", "roster", "balance", "round", "seat", "ready", "battle", "pending",
    "missing", "unclear", "quote_after_probe", "shelf_after_probe",
])
def test_already_open_coop_refresh_cancels_on_change(live, case):
    p, s = live.pf, live.s
    s.mode_id, s.money = "mode_multi_abyss", 4
    p._record_boss_animation(PendingReceipt(s, "refresh"))

    def wait(seconds):
        assert seconds == .5
        if case == "manual":
            live.control["paused"] = True
        for key, value in {
            "roster": dict(roster_known=False), "balance": dict(money=3),
            "round": dict(round_num=5), "seat": dict(my_seat=2), "ready": dict(is_ready=True),
            "battle": dict(is_battle=True), "pending": dict(decision_active=True),
        }.get(case, {}).items():
            setattr(s, key, value)
        return case == "stop"

    def probe():
        if case == "quote_after_probe":
            s.refresh_cost = 2
        elif case == "shelf_after_probe":
            s.shop_cards[2]["name"] = "真理"
        return None if case == "unclear" else case != "missing"

    live.stop.wait.side_effect = wait
    p._probe_live_shop_expanded.side_effect = probe
    assert not live.prepare("refresh")
    live.stop.wait.assert_called_once()
    assert p._probe_live_shop_expanded.call_count == int(
        case in ("missing", "unclear", "quote_after_probe", "shelf_after_probe"))


def test_three_coop_refresh_choices_use_the_latest_receipt(game, monkeypatch):
    g, p, s = game, game.pf, game.pf.state
    s.mode_id, s.my_seat, s.roster_known = "mode_multi_abyss", 2, True
    s.level, s.refresh_cost, s.theme = 2, 1, "closure"
    g.actor.geo = p.owner.geo = StrongholdGeometry(resolve_data_dir(), roi_config_path=None)
    g.vis.detect_shop_theme.return_value = "closure"
    g.vis.has_ready_button_fast.return_value = g.vis.is_shop_expanded_fast.return_value = True
    g.vis._has_free_pick_prices.return_value = False
    g.vis.find_facing_cancel_button_fast.return_value = None
    p.source.is_eof = lambda: False
    clicks, acks, now = [], [], [50.]

    def choose(*args, **kw):
        now[0] += .125
        kind = "refresh" if len(clicks) < 3 else "end"
        return Choice(kind, kind, dict(kind=kind))

    def confirm(*args, **kw):
        assert kw["receipt"].kind == "refresh"
        now[0] += .0625
        s.money -= 1
        acks.append(now[0])
        return True, False

    g.brain.decide.side_effect = choose
    g.actor.refresh_shop.side_effect = lambda **kw: clicks.append(now[0])
    monkeypatch.setattr("agent.packet_fast.time.sleep", lambda t: now.__setitem__(0, now[0] + t))
    monkeypatch.setattr("agent.packet_fast.time.monotonic", lambda: now[0])
    p._wait_ack_with_retry = confirm
    g.run(auto_ready=False)
    assert len(clicks) == len(acks) == 3
    assert [clicks[i] - acks[i-1] for i in (1, 2)] == pytest.approx([.5, .5])
    assert all(c.kwargs.get("force_pointer") is True for c in g.actor.refresh_shop.call_args_list)


@pytest.mark.parametrize("case", [
    "paid", "no_quote", "zero_no_quote", "no_money", "zero_quote", "credit", "other_cost",
    "closed", "no_button", "no_seat", "decision", "spectator", "ready", "battle", "not_rest",
    "promo", "solo", "dry",
])
def test_first_paid_coop_roll_uses_one_pointer_and_keeps_hotkeys(live, case):
    p, s, st = live.pf, live.s, live.st
    s.mode_id, s.money, s.refresh_cost = "mode_multi_abyss", 4, 1
    for key, value in {
        "no_quote": dict(refresh_cost=None), "zero_no_quote": dict(refresh_cost=None, money=0),
        "no_money": dict(refresh_cost=None, money=None), "zero_quote": dict(refresh_cost=0),
        "credit": dict(free_refreshes=1), "other_cost": dict(refresh_cost=2),
        "no_seat": dict(my_seat=None), "decision": dict(decision_active=True),
        "spectator": dict(is_spectating=True), "ready": dict(is_ready=True),
        "battle": dict(is_battle=True), "not_rest": dict(is_rest_phase=False),
        "promo": dict(in_promo_pick=True), "solo": dict(mode_id="mode_single_20"),
    }.get(case, {}).items():
        setattr(s, key, value)
    geo = StrongholdGeometry(resolve_data_dir(), roi_config_path=None)
    center = geo.refresh_btn(1280, 720, k=.9)
    st.shop_expanded = case != "closed"
    st.refresh_button_center = None if case == "no_button" else (center.x, center.y)
    actor = p.actor = NativeMaaActions(None, geo, 1280, 720, prefer_hotkeys=True, ui_scale=.9)
    actor.press_key = Mock(return_value=True)
    actor.click, actor.ensure_shop_open, actor._sleep = Mock(), Mock(), Mock()
    actor.refresh_shop = Mock(wraps=actor.refresh_shop)
    ok, receipt = p._execute_alphaark_choice(Choice("refresh", "刷新", {}), st, dry_run=case == "dry")
    assert ok and actor.prefer_hotkeys
    if case == "dry":
        actor.refresh_shop.assert_not_called()
        assert receipt is None
        return
    assert receipt.kind == "refresh" and not receipt.refresh_retry_sent
    if case in ("paid", "no_quote"):
        actor.click.assert_called_once_with(center, "刷新商店")
        actor.press_key.assert_not_called()
        actor.refresh_shop.assert_called_once_with(
            shop_expanded=True, button_center=st.refresh_button_center, force_pointer=True)
    else:
        actor.click.assert_not_called()
        actor.press_key.assert_called_once()
        actor.refresh_shop.assert_called_once_with(
            shop_expanded=st.shop_expanded, button_center=st.refresh_button_center)
