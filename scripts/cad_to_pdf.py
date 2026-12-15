"""Local AutoCAD 2026 for Mac publisher. Progress on stderr, one JSON result on stdout."""

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic, sleep

# Allow isolated execution (-I) from any working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from frames import detect, indices, safe
from selection import choose, position, read_profile


def parse_args(argv=None):
    cli = argparse.ArgumentParser(description="DWG → A3 彩色分图、书签合订本和 ZIP")
    cli.add_argument("dwg", nargs="?", type=Path)
    cli.add_argument(
        "-o", "--output", type=Path, help="结果父目录，默认当前目录下的 CAD出图"
    )
    cli.add_argument("--project", help="文件名前缀，默认用图纸文件名")
    cli.add_argument("--rows", help="从上到下，例如 1-3 或 1,4")
    cli.add_argument("--columns", help="每排从左到右，例如 1-5")
    cli.add_argument("--sheets", help="逐张指定，例如 1:2,3:1")
    cli.add_argument(
        "--all", action="store_true", help="忽略配置中的范围，选中所有识别到的图框"
    )
    cli.add_argument("--expected", type=int, help="打印前核对所选总张数，不一致则终止")
    cli.add_argument(
        "--require-titles",
        action="store_true",
        help="所选每个图框都必须在配置 titles 中有指定图名",
    )
    grp = cli.add_mutually_exclusive_group()
    grp.add_argument("--profile", type=Path, help="指定本地 JSON 命名和选区配置")
    grp.add_argument("--no-profile", action="store_true", help="忽略本机自动匹配的配置")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument(
        "--inspect", action="store_true", help="返回全部图框和所选名称，不打印"
    )
    mode.add_argument(
        "--doctor", action="store_true", help="检查系统和依赖，不操作 GUI"
    )
    args = cli.parse_args(argv)
    if args.doctor:
        return args
    if args.dwg is None:
        cli.error("缺少源 DWG。")
    if args.expected is not None and args.expected < 1:
        cli.error("--expected 必须为正整数。")
    if (
        sum(
            (
                args.all,
                args.sheets is not None,
                args.rows is not None or args.columns is not None,
            )
        )
        > 1
    ):
        cli.error("--all、--sheets、排/列范围三选一。")
    for spec in (args.rows, args.columns):
        if spec is not None:
            indices(spec)
    if args.sheets is not None:
        for pair in args.sheets.split(","):
            position(pair.strip())
    return args


def doctor():
    try:
        pymupdf = version("pymupdf")
    except PackageNotFoundError:
        pymupdf = None
    app = False
    if sys.platform == "darwin":
        from mac import APP

        app = APP.is_dir()
    errors = []
    if sys.version_info < (3, 11):  # noqa: UP036 - diagnose older host interpreters
        errors.append("需要 Python 3.11 或更高版本。")
    if sys.platform != "darwin" or not app:
        errors.append("需要装有 AutoCAD 2026 的 macOS 桌面。")
    if pymupdf != "1.26.7":
        errors.append("请使用 requirements.txt 指定的 PyMuPDF 版本。")
    return {
        "ok": not errors,
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "autocad_2026": app,
        "pymupdf": pymupdf,
        "errors": errors,
        "gui_permissions": "not tested",
    }


def process(base, args, profile, project, log, warnings):
    from mac import write_plan

    progress = base / "progress"
    seen = count = 0
    last = monotonic()
    frames = None
    items = []
    while True:
        lines = progress.read_text(encoding="utf-8", errors="replace").splitlines(
            keepends=True
        )
        for msg in lines[seen:]:
            if not msg.endswith("\n"):
                break
            line = msg.strip()
            seen += 1
            last = monotonic()
            if line.startswith("ERROR"):
                raise RuntimeError("AutoCAD 报错 · " + line[6:])
            if line == "scanned":
                if frames is not None:
                    raise RuntimeError("重复的扫描回执。")
                frames, refs = detect(base / "items.tsv")
                if refs:
                    warnings.append(
                        "副本中有未载入的外部参照，请核对图面 · " + "、".join(refs)
                    )
                if not frames:
                    raise ValueError(
                        "没有识别到模型空间图框，请检查块名和边界，或确认是否为布局空间图纸。"
                    )
                log(f"识别到 {frames[-1]['row']} 排，共 {len(frames)} 个图框")
                items = choose(frames, args, profile, project)
                write_plan(base, [] if args.inspect else items)
                last = monotonic()
            elif line.startswith("printing "):
                log(f"开始打印 · {len(items)} 张")
            elif line.startswith("page "):
                count += 1
                if (
                    int(line.split()[1]) != count
                    or count > len(items)
                    or not (base / f"p{count}.pdf").is_file()
                ):
                    raise RuntimeError("打印顺序或文件异常。")
                log(f"已打印 {count}/{len(items)}")
            elif line.startswith("done "):
                if (
                    not items
                    or count != int(line.split()[1])
                    or count != (0 if args.inspect else len(items))
                ):
                    raise RuntimeError("打印回执数量不符。")
                return frames, items
        if monotonic() - last > 90:
            raise RuntimeError(
                "连续 90 秒没有收到回执，请核对 AutoCAD 当前窗口和弹窗。"
            )
        sleep(0.09)


def run(args):
    if args.doctor:
        return doctor()
    check = doctor()
    if not check["ok"]:
        raise RuntimeError(" ".join(check["errors"]))
    from mac import session
    from pack import package

    dwg = args.dwg.expanduser().resolve()
    if not dwg.is_file() or dwg.suffix.lower() != ".dwg":
        raise ValueError("请选择可读取的 DWG 文件。")
    with dwg.open("rb") as src:
        if src.read(2) != b"AC":
            raise ValueError("文件头不是 DWG 格式。")
    profile, source = read_profile(dwg, args)
    project = safe(args.project or profile.get("project") or dwg.stem)
    parent = (args.output or Path("CAD出图")).expanduser().resolve()
    if not args.inspect:
        parent.mkdir(parents=True, exist_ok=True)
        if not os.access(parent, os.W_OK):
            raise ValueError("结果目录不可写。")
    start = monotonic()
    steps = []
    warnings = []

    def log(message):
        text = f"{monotonic() - start:5.1f} 秒　{message}"
        if message.startswith(("AutoCAD 打开提示", "保留临时副本", "未关闭副本")):
            warnings.append(message)
        steps.append(text)
        print(text, file=sys.stderr, flush=True)

    with tempfile.TemporaryDirectory(
        prefix=".cadpdf-", dir=None if args.inspect else parent
    ) as tmp:
        dest = Path(tmp) / "result"
        with session(dwg, log) as base:
            frames, items = process(base, args, profile, project, log, warnings)
            if not args.inspect:
                dest.mkdir()
                log("原生打印完成，正在逐张核对")
                warnings.extend(package(base, dest, project, items, log))
        summary = {
            "ok": True,
            "project": project,
            "profile": source,
            "detected": len(frames),
            "selected": len(items),
            "seconds": round(monotonic() - start, 2),
            "warnings": warnings,
        }
        if args.inspect:
            return dict(summary, mode="inspect", frames=frames, selection=items)
        report = {
            "项目": project,
            "数量": len(items),
            "图框数": len(frames),
            "配置": source,
            "耗时（秒）": summary["seconds"],
            "提示": warnings,
            "步骤": steps,
            "图纸": [
                {
                    "排": e["row"],
                    "列": e["col"],
                    "文件": e["name"] + ".pdf",
                    "范围": e["box"],
                }
                for e in items
            ],
        }
        log_file = "出图记录.json"
        (dest / log_file).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = parent / f"{project}_{stamp}"
        suffix = 1
        while os.path.lexists(out):
            suffix += 1
            out = parent / f"{project}_{stamp}_{suffix}"
        book = next(dest.glob("*.pdf")).name
        archive = next(dest.glob("*.zip")).name
        dest.rename(out)
        return dict(
            summary,
            mode="export",
            directory=str(out),
            pdf=str(out / book),
            zip=str(out / archive),
            singles=str(out / (project + "分图")),
            manifest=str(out / log_file),
        )


def main():
    try:
        result = run(parse_args())
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - JSON boundary for the CLI
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
