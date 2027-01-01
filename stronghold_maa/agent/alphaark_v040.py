"""Official AlphaArk v0.4.0 data-only profile. One process for both play modes."""
from __future__ import annotations

import atexit
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from . import engine_profiles as profiles
from .alphaark_runtime import AlphaArkError, AlphaArkRuntime
from .model_registry import ALPHAARK_V040_ID as ID

ROOT = Path(__file__).resolve().parents[1] / "models" / ID
MANIFEST_SHA256 = "1d24c4a4b1f79292c1c9e0b9897b03f1b46103ab0da06b05b146b195630dd446"
VERSION = {"econ": "0.4.0", "placement": "0.3.0", "scorer": "prepfin"}


@lru_cache(maxsize=4)
def _verify(files: tuple) -> None:
    for path, digest, signature in files:
        profiles._check_digest.__wrapped__(path, digest, signature)


def check(*, root: Path = ROOT, force: bool = False, members=None) -> dict:
    profiles.validate_engine(force=force)
    manifest = root / "manifest.json"
    if not profiles._plain(root) or not profiles._plain(root.parent) or profiles._signature(manifest)[0] > 16384:
        raise AlphaArkError("AlphaArk 0.4.0 模型路径或清单无效")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise AlphaArkError("AlphaArk 0.4.0 清单不匹配，请重新安装官方模型")
    expected = json.loads(raw)["sha256"]
    if members is not None:
        allowed = {f"{ID}/{n}": d for n, d in expected.items()}
        allowed[f"{ID}/manifest.json"] = MANIFEST_SHA256
        if members != allowed:
            raise AlphaArkError("AlphaArk 0.4.0 模型库条目与固定清单不一致")
    # No per-model executables. Check directories as well as leaves for junctions.
    for folder in {p for n in expected for p in Path(n).parents}:
        if not profiles._plain(root / folder):
            raise AlphaArkError(f"模型目录不能使用链接 {folder}")
    legacy = root / profiles.OLD_RUNNER
    if legacy.exists() or legacy.is_symlink():
        raise AlphaArkError("AlphaArk 0.4.0 只使用工作台的统一引擎")
    files = tuple((root / n, d, profiles._signature(root / n)) for n, d in expected.items())
    (_verify.__wrapped__ if force else _verify)(files)
    if (root / profiles.PROFILE).read_bytes() != profiles.descriptor(ID):
        raise AlphaArkError("AlphaArk 0.4.0 引擎配置不匹配")
    return dict(VERSION)


def library_item(root: Path) -> dict:
    """Build the local registry entry exclusively from the pinned release."""
    check(root=root, force=True)
    entries = json.loads((root / "manifest.json").read_bytes())["sha256"]
    files = {f"{ID}/{name}": sha for name, sha in entries.items()}
    files[f"{ID}/manifest.json"] = MANIFEST_SHA256
    return dict(adapter="alphaark", version="0.4.0", play_mode="both",
                name="AlphaArk · v0.4.0（经济与叠层摆位）",
                description="六层经济网络，支持单人和联机备战换人、叠层摆位及 GenRS5 路线特征。", files=files)


def status(root: Path) -> dict:
    if root.resolve() != ROOT.resolve() or not (root / "manifest.json").is_file():
        return {"available": False, "error": "未安装 AlphaArk 0.4.0"}
    try:
        return {"available": True, "error": "", **check(root=root)}
    except (OSError, RuntimeError, ValueError) as exc:
        return {"available": False, "error": str(exc)}


def layout_options(control, state, now: float) -> tuple[dict, str]:
    from .alphaark_sim_rerank import normalize_battle_sim_level
    from .coop_support import coop_turn_prep_limit_sec

    settings = control.read_control() if control.read_control else {}
    enabled = settings.get("battle_sim_rerank", True) is True
    level = normalize_battle_sim_level(settings.get("battle_sim_level"))
    options = {"trial": enabled, "search": False}
    if not enabled or level in ("auto", "fast"):
        return options, ""

    limit = 4_000 if level == "balanced" else 10_000
    if control.is_coop:
        start = control.turn_started
        if start is None or start > now:
            return options, "休整起点未知"
        if level == "deep":
            if state.get("round") in (14, 15):
                limit = 30_000
            elif state.get("mates"):
                limit = 15_000
        # Leave room for the preceding trial, verification, drags and ready.
        left = coop_turn_prep_limit_sec(state.get("round")) - (now - start)
        reserve = max(12, 5 + len(state.get("board") or ()))
        budget = int((left - reserve) * 1000)
        if budget < 500:
            return options, "余时不足"
        limit = min(limit, budget)
        options["unite"] = True
    options.update(search=True, ms=limit)
    return options, ""


def layout_note(options, reply, skipped):
    def summary(key):
        if not options.get(key):
            return "关"
        data = reply.get(key) or {}
        if "error" in data:
            return "失败，保留原方案"
        if data.get("why"):
            return {"mates": "缺队友棋盘", "solo": "单人首领", "time": "余时不足"}.get(data["why"], data["why"])
        if not data:
            return "无候选"
        return f'{data.get("fights", 0)} 场'
    search = skipped or summary("search")
    if options.get("search"):
        search += f'（预算 {options["ms"]} 毫秒）'
    return f'[AlphaArk 0.4.0] 试打 {summary("trial")}，搜索 {search}'


class _SharedRuntime(AlphaArkRuntime):
    coop = False
    rain = False
    r4gain = False

    def _assets(self):
        if self.r4gain:
            from . import alphaark_r4gain, weight_bank
            path = alphaark_r4gain.verified_weight_for_base(self._root)
            return self._weights.enter_context(
                weight_bank.mount(self._root, None, candidate=("economy", path)))
        if not self.rain:
            return super()._assets()
        from . import rain040, weight_bank
        spec = rain040.runtime_weights(self._root.parents[1])
        return self._weights.enter_context(weight_bank.mount(self._root, spec))

    def _launch_spec(self, expected_version):
        argv, expected = super()._launch_spec(expected_version)
        if self.coop:
            argv.insert(3, "--coop")
        return argv, {**expected, "coop": self.coop}

    def for_mode(self, coop, op, state, *, rain=False, r4gain=False):
        # Both the layer table and the economic network are process constants.
        # Switch them under the same lock, including when reusing a cached brain.
        with self._lock:
            if (self.coop, self.rain, self.r4gain) != (coop, rain, r4gain):
                self.close()
                self.coop, self.rain, self.r4gain = coop, rain, r4gain
            previous = self.timeout
            try:
                if op == "layout" and state and state.get("search") is True:
                    self.timeout = min(35, max(5, state.get("ms", 30_000) / 1000 + 5))
                return super().request(op, state)
            finally:
                self.timeout = previous


_worker = _SharedRuntime(root=ROOT, checker=check, expected_version=VERSION)
atexit.register(_worker.close)

_r4gain_worker = None


def _r4gain_runtime():
    global _r4gain_worker
    if _r4gain_worker is None:
        from . import alphaark_r4gain
        _r4gain_worker = _SharedRuntime(root=alphaark_r4gain.BASE, checker=alphaark_r4gain.check_runtime,
                                        expected_version=VERSION)
        _r4gain_worker.r4gain = True
        atexit.register(_r4gain_worker.close)
    return _r4gain_worker


@dataclass(frozen=True)
class Runner:
    coop: bool
    rain: bool = False
    r4gain: bool = False

    def request(self, op: str, state: dict | None = None) -> dict:
        return _worker.for_mode(self.coop, op, state, rain=self.rain, r4gain=self.r4gain)

    def close(self):
        _worker.close()


@dataclass(frozen=True)
class R4gainRunner:
    coop: bool

    def request(self, op: str, state: dict | None = None) -> dict:
        return _r4gain_runtime().for_mode(self.coop, op, state, rain=False, r4gain=True)

    def close(self):
        if _r4gain_worker is not None:
            _r4gain_worker.close()
