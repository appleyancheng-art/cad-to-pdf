"""Detect rectangular sheet borders from explicit edges, with block transforms."""

import re
from collections import Counter, defaultdict
from itertools import combinations, product
from math import cos, isfinite, pi, sin


def safe(s):
    s = re.sub(r'[/\\:*?"<>|\x00-\x1f]+', "-", s.strip()).strip(". -")
    s = "".join(c for c in s if c.isprintable())
    return (
        s[:45].encode("utf-8")[:110].decode("utf-8", errors="ignore").strip(" .-")
        or "图纸"
    )


def area(b):
    return (b[2] - b[0]) * (b[3] - b[1])


def box(pts):
    xs, ys = zip(*pts)
    return (min(xs), min(ys), max(xs), max(ys))


def shape(b):
    x, y, u, v = b
    return (
        min(u - x, v - y) > 1e-4
        and 1.15 <= max((u - x) / (v - y), (v - y) / (u - x)) <= 2.25
    )


def rect(nums):
    pts = list(zip(nums[::2], nums[1::2]))
    if len(pts) == 5:
        if pts[0] != pts[-1]:
            return
        pts.pop()
    if len(pts) != 4:
        return
    b = box(pts)
    if not shape(b):
        return
    eps = max(b[2] - b[0], b[3] - b[1]) * 0.00001
    if all(
        any(abs(x - a) < eps and abs(y - c) < eps for x, y in pts)
        for a, c in product(b[::2], b[1::2])
    ) and all(
        abs(x - u) < eps or abs(y - v) < eps
        for (x, y), (u, v) in zip(pts, pts[1:] + pts[:1])
    ):
        return b


def by_lines(lines):
    horiz = defaultdict(set)
    vert = set()
    raw = {}
    for x, y, u, v in lines:
        orig = (x, y, u, v)
        x, y, u, v = (round(d, 3) for d in (x, y, u, v))
        for a, b in zip((x, y, u, v), orig):
            raw.setdefault(a, b)
        if abs(y - v) < 0.002:
            horiz[(min(x, u), max(x, u))].add(y)
        elif abs(x - u) < 0.002:
            vert.add((x, min(y, v), max(y, v)))
    for (x, u), yy in horiz.items():
        for y, v in combinations(sorted(yy), 2):
            if (x, y, v) in vert and (u, y, v) in vert and shape((x, y, u, v)):
                yield tuple(raw[q] for q in (x, y, u, v))


def transform(b, v):
    x, y, s, t, rad = v
    if abs(rad - round(rad / (pi / 2)) * pi / 2) > 0.00001:
        return None
    # Border coordinates in some legacy blocks are many kilometres from the origin.
    c, d = round(cos(rad)), round(sin(rad))
    return box(
        [
            (x + c * s * a - d * t * q, y + d * s * a + c * t * q)
            for a, q in product(b[::2], b[1::2])
        ]
    )


def inside(b, outer):
    e = 0.002 * max(outer[2] - outer[0], outer[3] - outer[1])
    return (
        b[0] >= outer[0] - e
        and b[1] >= outer[1] - e
        and b[2] <= outer[2] + e
        and b[3] <= outer[3] + e
    )


def plain(txt):
    return " ".join(
        re.sub(r"\\[^;{}]*;", "", txt).replace("\\P", " ").strip("{}").split()
    )


def pick_title(b, texts, attributes):
    for tag, value in attributes:
        if re.search(
            "图名|图纸名称|标题|TITLE|SHEET_NAME|DRAWING_NAME", tag, re.IGNORECASE
        ) and plain(value):
            return safe(plain(value))
    x, y, u, v = b
    names = []
    for px, py, txt in texts:
        if not (x < px < u and y < py < v):
            continue
        if (px - x) / (u - x) < 0.67 and (py - y) / (v - y) > 0.22:
            continue
        if 3 <= len(txt) <= 33 and re.search(
            "图(纸)?$|图[（(].{1,8}[）)]$|平面布置|设计说明|图纸目录", txt
        ):
            names.append(txt)
    return safe(max(names, key=len)) if names else ""


def detect(file):
    rects = defaultdict(list)
    lines = defaultdict(list)
    attrs = defaultdict(list)
    inserts = []
    texts = []
    refs = []
    for line in file.read_text(encoding="utf-8-sig").splitlines():
        f = line.split("\t")
        if not f or not f[0]:
            continue
        if f[-1] == "":
            f.pop()
        t = f[0]
        k = f[1]
        if t == "I":
            inserts.append((k, tuple(map(float, f[2:7])), f[7]))
        if t == "R":
            b = rect(list(map(float, f[2:])))
            if b:
                rects[k].append(b)
        if t == "L":
            lines[k].append(list(map(float, f[2:6])))
        if t == "A":
            attrs[k].append((f[2], f[3]))
        if t == "T":
            texts.append((float(k), float(f[2]), plain(f[3])))
        if t == "X":
            refs.append(k)
    for k, segments in lines.items():
        rects[k].extend(by_lines(segments))
    blocks = {k: max(bb, key=area) for k, bb in rects.items() if k and bb}
    cand = []
    for k, a, h in inserts:
        if k not in blocks:
            continue
        b = transform(blocks[k], a)
        if b and shape(b) and all(map(isfinite, b)):
            cand.append((b, k, h))
    # A freestanding frame is usually an ISO A-series rectangle. Reject small
    # furniture-like outlines and keep the outer border when frames are nested.
    raw = [
        b
        for b in rects[""]
        if abs(max(b[2] - b[0], b[3] - b[1]) / min(b[2] - b[0], b[3] - b[1]) - 2**0.5)
        < 0.036
    ]
    largest = max([area(b) for b in raw] + [area(b) for b, _, _ in cand] + [0])
    for b in raw:
        if area(b) >= 0.12 * largest:
            cand.append((b, "矩形图框", ""))
    valid = []
    for item in sorted(cand, key=lambda q: -area(q[0])):
        b, k, h = item
        if area(b) < 0.025 * largest or any(inside(b, a[0]) for a in valid):
            continue
        valid.append(item)

    def mid(b):
        return 0.5 * (b[1] + b[3])

    rows = []
    for item in sorted(valid, key=lambda q: -mid(q[0])):
        b = item[0]
        if rows:
            a = rows[-1][0][0]
            if mid(a) - mid(b) < 0.34 * min(b[3] - b[1], a[3] - a[1]):
                rows[-1].append(item)
                continue
        rows.append([item])
    out = []
    for r, row in enumerate(rows, 1):
        for j, (b, k, h) in enumerate(sorted(row, key=lambda q: q[0][0]), 1):
            out.append(
                {
                    "row": r,
                    "col": j,
                    "box": b,
                    "block": k,
                    "handle": h,
                    "title": pick_title(b, texts, attrs[h]),
                }
            )
    return out, refs


def label(items, project):
    titles = Counter(x["title"] for x in items)
    for i, it in enumerate(items, 1):
        name = it["title"]
        origin = f"第{it['row']}排第{it['col']}张"
        if not name or titles[name] > 1:
            name = origin + ("_" + name if name else "")
        it["name"] = f"{i:02d}_{safe(project)}_{safe(name)}"
        it["bookmark"] = f"{i:02d}  {name.replace('_', '')}"
        it.setdefault("group", f"第{it['row']}排")
    return items


def indices(spec):
    ids = set()
    for s in spec.split(","):
        if not re.fullmatch(r"[1-9][0-9]*(?:-[1-9][0-9]*)?", s.strip()):
            raise ValueError("排号或列号应为正整数，例如 1-3 或 1,3")
        a, _, b = s.strip().partition("-")
        start, end = int(a), int(b or a)
        if not 1 <= start <= end <= 10000:
            raise ValueError("范围应类似 1-3 或 1,3")
        ids.update(range(start, end + 1))
    return ids
