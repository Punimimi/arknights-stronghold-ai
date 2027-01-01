"""回归测试：PR 包 C（开源版 /api/uabq_gf/prefs 全局推演与首领覆盖可用、旧版预设一键停用、UI 持久化与 R4gain 固定权重护栏）。"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.error
import urllib.request
from unittest.mock import Mock

import pytest

from agent import alphaark_sim_rerank as asr
from agent import weight_bank
import web_ui


def _start_test_server(tmp_path: Path):
    ctrl = web_ui.StrongholdWebController(root_dir=tmp_path)
    server = web_ui.create_server("127.0.0.1", 0, controller=ctrl)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return ctrl, server, f"http://127.0.0.1:{port}", thread


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, origin: str = ""):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if origin:
        headers["Origin"] = origin
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. 无 BUNDLED_POLICIES 时，/api/uabq_gf/prefs 仍可读写全局推演与首领覆盖
# ---------------------------------------------------------------------------


def test_uabq_gf_prefs_endpoint_works_without_bundled_policies(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(web_ui, "BUNDLED_POLICIES", {})
    # 模拟仅安装 alphaark_v040 的开源环境，验证 bosses.json 也可从 alphaark_v040 回退加载
    bosses_path = tmp_path / "models" / "alphaark_v040" / "data" / "bosses.json"
    bosses_path.parent.mkdir(parents=True, exist_ok=True)
    bosses_path.write_text(json.dumps({
        "boss_1": {"name": "霜星", "hidden": False},
        "boss_14": {"name": "隐秘核心·甲", "hidden": True},
    }, ensure_ascii=False), encoding="utf-8")

    ctrl, server, base, _ = _start_test_server(tmp_path)
    try:
        # GET 默认配置应返回 200 并带出首领目录
        code, got = _http_json(f"{base}/api/uabq_gf/prefs?model=uabq_gf_split", origin=base)
        assert code == 200 and got["ok"] is True
        assert got["prefs"]["sim_rerank_backend"] == "rust"
        assert got["prefs"]["boss_deep_search"] is True
        assert {b["id"] for b in got["bosses"]} >= {"boss_1", "boss_14"}

        # POST 热更新推演引擎与 R14/R15 首领覆盖，应落盘到 config/uabq_gf_prefs.json
        patch_payload = {
            "model": "uabq_gf_split",
            "patch": {
                "sim_rerank_backend": "python",
                "boss_deep_search": False,
                "boss_override": "boss_1",
                "hidden_boss_override": "boss_14",
            },
        }
        code_p, saved = _http_json(f"{base}/api/uabq_gf/prefs", method="POST", body=patch_payload, origin=base)
        assert code_p == 200 and saved["ok"] is True
        assert saved["prefs"]["sim_rerank_backend"] == "python"
        assert saved["prefs"]["boss_deep_search"] is False
        assert saved["prefs"]["boss_override"] == "boss_1"
        assert saved["prefs"]["hidden_boss_override"] == "boss_14"

        prefs_file = tmp_path / "config" / "uabq_gf_prefs.json"
        assert prefs_file.is_file()
        loaded = asr.read_uabq_policy_prefs(prefs_file)
        assert loaded["sim_rerank_backend"] == "python"
        assert loaded["boss_deep_search"] is False
        assert loaded["boss_override"] == "boss_1"
        assert loaded["hidden_boss_override"] == "boss_14"

        # 未知策略键仍严格返回 400
        code_bad, _ = _http_json(f"{base}/api/uabq_gf/prefs?model=nonexistent_policy", origin=base)
        assert code_bad == 400
        code_bad_p, _ = _http_json(
            f"{base}/api/uabq_gf/prefs", method="POST",
            body={"model": "nonexistent_policy", "patch": {"boss_deep_search": False}}, origin=base,
        )
        assert code_bad_p == 400
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 2. 旧版自定义预设启用态在状态接口可见并可通过 /api/presets/activate 一键停用解锁
# ---------------------------------------------------------------------------


def test_legacy_enabled_preset_visible_in_status_and_deactivated_via_api(tmp_path: Path):
    ctrl, server, base, _ = _start_test_server(tmp_path)
    try:
        store = ctrl._ensure_preset_store()
        store.save_state({
            "enabled": True,
            "active_id": "p1",
            "presets": [{"id": "p1", "name": "旧版炎六核", "units": [{"name": "拜松", "col": 2, "row": 1}]}],
        })
        st = ctrl.get_status()
        assert st["preset_summary"]["enabled"] is True
        assert st["preset_summary"]["name"] == "旧版炎六核"

        code, resp = _http_json(f"{base}/api/presets/activate", method="POST", body={"enabled": False}, origin=base)
        assert code == 200 and resp["ok"] is True
        assert resp["summary"]["enabled"] is False

        st2 = ctrl.get_status()
        assert st2["preset_summary"]["enabled"] is False
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 3. weight_bank 对 alphaark_r4gain 标注 fixed_weights=True
# ---------------------------------------------------------------------------


def test_weight_bank_marks_alphaark_r4gain_as_fixed_weights(tmp_path: Path, monkeypatch):
    from agent import alphaark_r4gain, engine_profiles
    from agent.model_registry import ALPHAARK_R4GAIN_ID, ALPHAARK_V040_ID

    base_dir = tmp_path / "models" / ALPHAARK_V040_ID
    base_dir.mkdir(parents=True, exist_ok=True)
    econ_p, place_p = weight_bank.paths(ALPHAARK_V040_ID)
    for rel in (econ_p, place_p):
        target = base_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"0")

    monkeypatch.setattr(alphaark_r4gain, "installed", lambda _app: True)
    monkeypatch.setattr(alphaark_r4gain, "base_for", lambda _app: base_dir)
    monkeypatch.setattr(
        engine_profiles,
        "switches",
        lambda _k: {"arch": "attention", "econ": "0.4.0", "placement": "0.3.0"},
    )

    out = weight_bank.list_weights(tmp_path, {ALPHAARK_R4GAIN_ID})
    assert ALPHAARK_R4GAIN_ID in out["bases"]
    assert out["bases"][ALPHAARK_R4GAIN_ID]["fixed_weights"] is True


# ---------------------------------------------------------------------------
# 4. UI V2.1 接线完整性检查（旧预设停用横幅、信标等阶 syncCustomSelect、全部启用持久化）
# ---------------------------------------------------------------------------


def test_ui_v21_fixes_present_in_frontend_assets():
    ui_dir = Path(__file__).resolve().parents[1] / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    console_js = (ui_dir / "console.js").read_text(encoding="utf-8")
    models_js = (ui_dir / "models.js").read_text(encoding="utf-8")
    decision_js = (ui_dir / "decision.js").read_text(encoding="utf-8")
    lib_js = (ui_dir / "model_library.js").read_text(encoding="utf-8")

    assert 'id="legacyPresetBanner"' in html and "disableLegacyPreset()" in html
    assert "function disableLegacyPreset()" in console_js and "/api/presets/activate" in console_js
    assert "syncCustomSelect(selBeaconTier)" in console_js
    assert "saveLaunchChoices()" in models_js[models_js.index("function resetCoopFallbacks"):models_js.index("function toggleCoopFallbackStrategy")]
    assert "meta.fixed_weights" in decision_js and "保存推演配置失败" in decision_js
    assert "fixed_weights" in lib_js
