"""AlphaArk · 幻雨之秋 · 0.4.0 R4gain 独立模型加载器。

默认复用工作台共享的 models/alphaark_v040 基础资产（摆位、叠层表、运行数据），
避免重复存放 36.6 MB 副本；若模型目录下存在 models/alphaark_r4gain/alphaark_v040
则自动作为回退基础资产。经济权重固定使用 models/alphaark_r4gain/econ-v0.4.0-r4gain.bin。
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path

from . import alphaark_v040
from .model_catalog import require
from .model_registry import ALPHAARK_R4GAIN_ID, ALPHAARK_V040_ID

ID = ALPHAARK_R4GAIN_ID
APP = Path(__file__).resolve().parents[1]
ROOT = APP / "models" / ID
SHA256 = "ba7aaa9fc8c426d2ce249091db5fbed5f5634e0ac2c77845133ee5bbf430bd6e"
TITLE = "AlphaArk · 幻雨之秋 · 0.4.0 R4gain"
WEIGHT_FILE = "econ-v0.4.0-r4gain.bin"
META_FILE = "econ-v0.4.0-r4gain.json"
MANIFEST_FILE = "manifest.json"


def root_for(app: Path) -> Path:
    return Path(app) / "models" / ID


def base_for(app: Path) -> Path:
    app = Path(app)
    shared = app / "models" / ALPHAARK_V040_ID
    if (shared / "manifest.json").is_file():
        return shared
    bundled = root_for(app) / ALPHAARK_V040_ID
    if (bundled / "manifest.json").is_file():
        return bundled
    return shared


BASE = base_for(APP)


def _app_from_base(base: Path) -> Path:
    p = Path(base)
    if p.parent.name == ID and len(p.parents) >= 3 and p.parents[1].name == "models":
        return p.parents[2]
    return p.parents[1]


def economy_rel() -> str:
    return f"models/{ID}/{WEIGHT_FILE}"


def weight_path(app: Path) -> Path:
    return root_for(app) / WEIGHT_FILE


def installed(app: Path) -> bool:
    root = root_for(app)
    base = base_for(app)
    return (root.is_dir() and (root / MANIFEST_FILE).is_file()
            and (root / META_FILE).is_file() and (root / WEIGHT_FILE).is_file()
            and base.is_dir() and (base / "manifest.json").is_file())


def active(app: Path, key: str) -> bool:
    return key == ID and installed(app)


@lru_cache(maxsize=4)
def _verify_files(weight: str, meta: str, manifest: str, base: str,
                  size: int, w_mtime: int, meta_mtime: int, manifest_mtime: int) -> None:
    from . import weight_bank
    weight_p = Path(weight)
    raw = weight_p.read_bytes()
    require(len(raw) == size, "R4gain 权重长度异常")
    require(hashlib.sha256(raw).hexdigest() == SHA256, "R4gain 权重摘要不符，请重新覆盖模型文件")
    doc = json.loads(Path(meta).read_bytes())
    require(isinstance(doc, dict) and doc.get("schema") == 1 and doc.get("id") == ID
            and doc.get("kind") == "economy" and doc.get("base") == ALPHAARK_V040_ID
            and doc.get("name") == TITLE and doc.get("sha256") == SHA256
            and doc.get("file") == WEIGHT_FILE, "R4gain 权重描述无效")
    man = json.loads(Path(manifest).read_bytes())
    require(isinstance(man, dict) and man.get("schema") == 1 and man.get("id") == ID
            and man.get("display_name") == TITLE and man.get("base_profile") == ALPHAARK_V040_ID
            and man.get("bundled_base_assets") == "alphaark_v040"
            and man.get("economy_file") == WEIGHT_FILE and man.get("economy_spec") == META_FILE
            and man.get("economy_sha256") == SHA256, "R4gain 模型清单无效")
    weight_bank._validate(raw, "economy", weight_bank._plain_file(Path(base)), key=ALPHAARK_V040_ID)


def check(app: Path, *, force: bool = False) -> dict:
    app = Path(app)
    root = root_for(app)
    base = base_for(app)
    # 复用官方 0.4.0 校验（固定清单摘要和全部基础资产文件）。
    versions = alphaark_v040.check(root=base, force=force)
    weight = root / WEIGHT_FILE
    meta = root / META_FILE
    manifest = root / MANIFEST_FILE
    from . import weight_bank
    for item in (weight, meta, manifest):
        weight_bank._plain_file(item)
    w_stat, m_stat, j_stat = weight.stat(), meta.stat(), manifest.stat()
    verifier = _verify_files.__wrapped__ if force else _verify_files
    verifier(str(weight), str(meta), str(manifest), str(base / "econ-v0.4.0"),
             w_stat.st_size, w_stat.st_mtime_ns, m_stat.st_mtime_ns, j_stat.st_mtime_ns)
    return dict(versions, r4gain=True, economy_sha256=SHA256)


def check_runtime(*, force: bool = False) -> dict:
    """运行时校验器：返回引擎 status 需要的版本字段。"""
    result = check(APP, force=force)
    return {key: result[key] for key in ("econ", "placement", "scorer")}


def verified_weight(app: Path) -> Path:
    check(app)
    return weight_path(app)


def verified_weight_for_base(base: Path) -> Path:
    """从基础资产目录（共享 models/alphaark_v040 或回退目录）反推工作台根目录并校验。"""
    app = _app_from_base(base)
    check(app)
    return weight_path(app)


def status(app: Path) -> dict:
    app = Path(app)
    if not installed(app):
        return {"available": False, "error": "未安装 AlphaArk · 幻雨之秋 · 0.4.0 R4gain"}
    try:
        return {"available": True, "error": "", **check(app)}
    except Exception as exc:
        return {"available": False, "error": str(exc)}
