"""Sheet selection and optional local, data-only naming profiles."""

import hashlib
import json
import re
from pathlib import Path

from frames import indices, label, safe

PROFILES = Path.home() / "Library/Application Support/cad-to-pdf/profiles"


def position(text):
    if not isinstance(text, str) or not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", text):
        raise ValueError("单张图框请用 排:列，例如 2:3")
    return tuple(map(int, text.split(":")))


def validate(profile):
    keys = {
        "project",
        "rows",
        "columns",
        "expected",
        "column_names",
        "row_names",
        "titles",
    }
    if not isinstance(profile, dict) or set(profile) - keys:
        raise ValueError("配置字段不正确，请核对 README 的配置示例。")
    for key in ("project", "rows", "columns"):
        if key in profile and (
            not isinstance(profile[key], str) or not profile[key].strip()
        ):
            raise ValueError(f"配置的 {key} 必须为非空字符串。")
    for key in ("rows", "columns"):
        if key in profile:
            indices(profile[key])
    n = profile.get("expected", 1)
    if type(n) is not int or n < 1:
        raise ValueError("expected 必须为正整数。")
    for key in ("column_names", "row_names"):
        names = profile.get(key, [])
        if not isinstance(names, list) or not all(
            isinstance(s, str) and s.strip() for s in names
        ):
            raise ValueError(f"{key} 应为名称列表。")
    titles = profile.get("titles", {})
    if not isinstance(titles, dict):
        raise TypeError("titles 应为图框坐标到标题的映射。")
    for key, title in titles.items():
        position(key)
        if not isinstance(title, str) or not title.strip():
            raise ValueError("图名应为非空字符串。")
    return profile


def read_profile(dwg, args):
    if args.no_profile:
        return {}, "none"
    path = args.profile
    kind = "explicit"
    if path is None:
        if not PROFILES.is_dir():
            return {}, "none"
        with dwg.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        path = PROFILES / (digest + ".json")
        if not path.is_file():
            return {}, "none"
        kind = "local"
    return validate(json.loads(path.expanduser().read_text(encoding="utf-8-sig"))), kind


def choose(frames, args, profile, project):
    """An explicit scope replaces the complete profile scope, including its count."""
    explicit = (
        args.all
        or args.rows is not None
        or args.columns is not None
        or args.sheets is not None
    )
    expected = (
        args.expected
        if args.expected is not None or explicit
        else profile.get("expected")
    )
    selected = []
    if args.sheets is not None:
        wanted = {position(s.strip()) for s in args.sheets.split(",")}
        selected = [f.copy() for f in frames if (f["row"], f["col"]) in wanted]
        if len(selected) != len(wanted):
            raise ValueError("有指定的排、列未找到，请核对图框。")
    else:
        rs, cs = (
            (args.rows, args.columns)
            if explicit
            else (profile.get("rows"), profile.get("columns"))
        )
        rows = indices(rs) if rs is not None else {f["row"] for f in frames}
        cols = indices(cs) if cs is not None else None
        selected = [
            f.copy()
            for f in frames
            if f["row"] in rows and (cols is None or f["col"] in cols)
        ]
        if {f["row"] for f in selected} != rows:
            raise ValueError("未找到全部指定排号。")
        if cols is not None and any(
            {f["col"] for f in selected if f["row"] == r} != cols for r in rows
        ):
            raise ValueError("所选排中存在缺失的列，请检查图框。")
    if not selected:
        raise ValueError("没有选中图框。")
    if expected is not None and len(selected) != expected:
        raise ValueError(
            f"预期 {expected} 张，实际选中 {len(selected)} 张，已停止打印。"
        )
    if args.require_titles:
        missing = [
            f"{f['row']}:{f['col']}"
            for f in selected
            if f"{f['row']}:{f['col']}" not in profile.get("titles", {})
        ]
        if missing:
            raise ValueError("配置缺少所选图框的指定图名 · " + "、".join(missing))
    rows = profile.get("row_names", [])
    columns = profile.get("column_names", [])
    for f in selected:
        r, c = f["row"], f["col"]
        title = profile.get("titles", {}).get(f"{r}:{c}")
        if r <= len(rows):
            f["group"] = safe(rows[r - 1])
            if c <= len(columns):
                f["title"] = safe(columns[c - 1] + "_" + rows[r - 1])
        if title:
            f["title"] = safe(title)
    return label(selected, project)
