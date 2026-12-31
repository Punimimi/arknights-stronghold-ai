"""The first roll after reopening a co-op drawer needs a current, settled screen."""
from unittest.mock import Mock

import pytest

from agent.alphaark_policy import Choice
from agent.geometry import StrongholdGeometry
from agent.onnx_brain import resolve_data_dir
from agent.packet_capture import PacketEvent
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
