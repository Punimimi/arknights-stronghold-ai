"""Build the featured portable edition from verified public files only."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import zipfile

if __package__:
    from . import build_full_portable as full, build_portable_release as portable, release_check
else:
    import build_full_portable as full
    import build_portable_release as portable
    import release_check

from agent.build_identity import stamp_build
from agent.model_catalog import digest, require


INVENTORY = "模型许可/预装模型校验.json"
MARKER = "stronghold_maa/models.preinstalled"

# The 0.8.41 supply archive has two hardcoded version labels. Accept only those
# exact originals for conversion, and always verify the final pinned bytes.
_OLD_LABELS = {
    "runtime/check_apupai.py": (
        "ad48d6208e2ad6a566dff2e155d83d136dd9e170ea297d1693d9bf625f3671af",
        '    print("啊噗噜派 0.6  |  0.8.41 含模型完整版',
        '    version = (ROOT / "stronghold_maa" / "VERSION").read_text(encoding="utf-8-sig").strip()\n'
        '    print(f"啊噗噜派 0.6  |  {version} 含模型完整版',
    ),
    "模型许可/附加模型说明.md": (
        "80d309dcae7cc70c4665cf9c8f84638cd73bc38afe919261cbdb7bb02b879797",
        "0.8.41 的预装资源",
        "本版预装资源",
    ),
}


def read_pins() -> dict[str, str]:
    return json.loads(Path(__file__).with_name("featured_files.json").read_bytes())


def stage_models(archive: zipfile.ZipFile, stage: Path, pins: dict[str, str]) -> None:
    """Accept a clean supply ZIP or a previous full build. Only copy pinned paths."""
    expected = {name.casefold(): name for name in pins}
    require(len(expected) == len(pins), "预装资源清单中有重名项")
    selected = {}
    roots = set()
    for entry in archive.infolist():
        top, _, name = entry.filename.partition("/")
        if name.casefold() not in expected:
            continue
        roots.add(top)
        path = PurePosixPath(name)
        require(top not in ("", ".", "..") and expected[name.casefold()] == name
                and not path.is_absolute() and ".." not in path.parts and path.as_posix() == name
                and "\\" not in name and ":" not in name and entry.external_attr >> 28 != 10
                and name not in selected and not (stage / name).exists(),
                f"资源路径不规范、重名或与主程序冲突 {name}")
        selected[name] = entry
    require(len(roots) == 1 and selected.keys() == pins.keys(), "须提供同一发行包的完整预装资源")
    for name, entry in selected.items():
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(entry) as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        if name in _OLD_LABELS:
            legacy, old, new = _OLD_LABELS[name]
            if digest(target) == legacy:
                raw = target.read_bytes()
                require(raw.count(old.encode()) == 1, f"版本标签与原包不符 {name}")
                target.write_bytes(raw.replace(old.encode(), new.encode()))
        require(digest(target) == pins[name], f"预装资源校验失败 {name}")


def verify_files(path: Path, pins: dict[str, str]) -> None:
    """The model self-check also covers OCR, the GPU runtime and the base program's engine."""
    prefix = portable.FULL_EXPERIENCE_DIR + "/"
    with zipfile.ZipFile(path) as archive:
        def read(name):
            return archive.read(prefix + name)

        raw = read(INVENTORY)
        require(hashlib.sha256(raw).hexdigest() == pins[INVENTORY], "预装资源清单不符")
        expected = json.loads(raw)
        require(all(name not in pins or sha == pins[name] for name, sha in expected.items()),
                "预装资源清单相互矛盾")
        for name, sha in (expected | pins).items():
            require(hashlib.sha256(read(name)).hexdigest() == sha, f"发行包文件不符 {name}")
        require(read(MARKER).strip() == b"1" and read("60个策略技能表.md").replace(b"\r\n", b"\n")
                == (full.MAA / "docs/策略技能表.md").read_bytes().replace(b"\r\n", b"\n"), "预装标记或技能表不符")


def guide(version: str) -> str:
    return f"""卫戍助手 {version} · Windows x64 含模型完整版

首次使用

1. 完整解压到新的可写目录，保留旧版和设置。先运行「模型自检.cmd」，可离线验证预装文件、啊噗噜派 0.7（V8.2-Champion）与幻雨之秋 0.4.0 R4gain 的经济与摆位推理，无需连接设备。主动更新模型后，旧版出厂校验可能提示文件已更改。
2. 双击「启动桌面端控制台.bat」（抓包推荐「启动桌面端控制台(管理员·抓包推荐).bat」），在新版 V2.1 作战台选择模拟器并做画面自检。先演练再托管。
3. 在「设置抽屉」中可按「对局 / 托管 / 模型 / 高级」清晰分区管理常用与低频项；策略支持主盟约 / 副盟约标签筛选，目标主盟约、首领、核心与地图均由系统自动识别。

新版核心特性

- 「思考档位」滑条（自动 / 快速 / 均衡 / 深入）全模型通用：选择 AlphaArk 0.4.0 及幻雨 R4gain 时路由至原生试打搜索，选择啊噗噜派 0.7 等其他模型时路由至 4 线程 Rust 候选搜索，联机时间不足自动跳过。
- 阵型复盘视图：在「局内详情 → 阵型复盘」中对比推荐摆位与当前棋盘，并可点击「检查其余选项」反事实核验任意干员为何选择该格与该朝向。
- AI 自动部署免费召唤物：在抓包休整期自动识别整备区中的 17 种官方免费召唤物（含干员附属召唤物及装备/盟约/策略产出），按地形安全就位后继续推进。
- 准备前展开商店复核：确认「准备就绪」前若商店处于收起状态会自动展开并单帧核查，确认无需继续操作后再就绪。
- 联机队友阵营透视与自动信标送高本卡：实时展示 3 名队友主盟约与层数，在「托管」设置中默认开启「自动买信标送队友高本卡」（可调最低阶数 4 / 5 / 6 阶），严格避开自编干员、召唤物与己方主盟约。
- 联机自动表情（6 项触发）：支持开场、战斗胜利、战斗失利，以及新增的「队友掉血」「队友没掉血」「自己漏怪但队友成功兜住」三项联防事件，默认全部关闭。
- 默认使用全量 OCR，默认关闭「手操建议」与「纯规则兜底施放策略技能」（模型原生策略技能照常执行；需要时均可在托管设置中手动开启）。
- 「回执超时按影子继续」与「卡住自动重启实机」均可在托管设置中按需开关。

查看模拟成绩

打开「榜单」，默认显示「工作台可用」（2027.01.01 4,576 局评测数据）。点模型名可查看逐局分数与新种子复测。安装或更新模型后点「刷新榜单」。

预装模型（7 套正式模型）

- 啊噗噜派 0.7（V8.2-Champion-IT17 10.57M 经济 + V8-DeID IT20 摆位含 Boss 精准路径场重建，统一唯一主槽，支持盟约偏好引导与低血熔断）
- AlphaArk · 幻雨之秋 · 0.4.0 R4gain（最新榜单冠军经济权重，复用 0.4.0 摆位与统一引擎）
- AlphaArk 0.4.0、MetaV3 Split D2、幻雨之秋（原版）、叙拉古 V23、维多利亚 V1
- 使用前请阅读「模型许可」中的许可、署名和来源。各权重沿用各自的使用条件。更新程序或模型前请先结束托管。
"""


def build(program: Path, models: Path, out: Path) -> Path:
    version = portable.FULL_EXPERIENCE_VERSION
    require(program.with_suffix(".zip.sha256").read_text("utf8").split()
            == [digest(program), program.name], "按需便携包校验失败")
    head = release_check.require_sources()
    release_check.verify_archive(program, head)
    portable.audit_release_zip(program, portable.ON_DEMAND_DIR, allow_desktop=True)
    out.mkdir(parents=True, exist_ok=True)
    target = out / portable.FULL_EXPERIENCE_ZIP
    receipt = target.with_suffix(".zip.sha256")
    require(not target.exists() and not receipt.exists(), "请选择新的输出目录")
    pins = read_pins()
    with tempfile.TemporaryDirectory(prefix="full-", dir=out) as folder:
        tmp = Path(folder)
        stage = tmp / portable.FULL_EXPERIENCE_DIR
        with zipfile.ZipFile(program) as source:
            files = full.check_program(source, version)
            require(MARKER not in files and "先读我.txt" not in files, "需要空白按需版")
            docs = source.read(files.pop("使用说明.md")).decode("utf-8-sig").replace("\r\n", "\n")
            require("## 许可与源码" in docs, "原版缺少许可说明")
            for name, entry in files.items():
                file = stage / name
                file.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as src, file.open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        with zipfile.ZipFile(models) as source:
            stage_models(source, stage, pins)
        (stage / MARKER).write_bytes(b"1\n")
        text = guide(version)
        (stage / "先读我.txt").write_text(text, encoding="utf-8-sig", newline="\r\n")
        text += "\n## 许可与源码" + docs.split("## 许可与源码", 1)[1]
        (stage / "使用说明.md").write_text("# " + text, encoding="utf8", newline="\n")
        stamp_build(stage / "stronghold_maa", full.MAA)
        path = tmp / target.name
        _, checksum = portable._pack_zip_and_sha256(tmp, path, portable.FULL_EXPERIENCE_DIR)
        portable.audit_release_zip(path, portable.FULL_EXPERIENCE_DIR, allow_desktop=True)
        release_check.verify_archive(path, head)
        verify_files(path, pins)
        release_check.require_sources(expected=head)
        path.rename(target)
        path.with_suffix(".zip.sha256").rename(receipt)
    print(target.name, target.stat().st_size, checksum)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("--program", "--models", "--out"):
        parser.add_argument(option, required=True, type=Path)
    args = parser.parse_args()
    build(args.program, args.models, args.out)
