"""AutoCAD PDF normalisation, layer-aware merge and cross-checks."""

import re
import zipfile
from datetime import datetime

import pymupdf as fitz

fitz.TOOLS.mupdf_display_errors(False)
fitz.TOOLS.mupdf_display_warnings(False)

op = re.compile(
    rb"/OC /oc\d+ BDC|EMC|\nQ\s+q\s+[-0-9.]+ [-0-9.]+ m(?:\s+[-0-9.]+ [-0-9.]+ l){4} W n"
)


def align_ocgs(src):
    p = src[0]
    pieces = p.get_contents()
    raw = [src.xref_stream(j) for j in pieces]
    data = b" ".join(raw)
    if data != p.read_contents():
        return 0
    active = None
    edits = []
    for m in op.finditer(data):
        s = m[0]
        if s.startswith(b"/OC"):
            if active is not None:
                return 0
            active = s
        elif s == b"EMC":
            if active is None:
                return 0
            active = None
        elif active:
            edits.append((m.start(), b" EMC"))
            edits.append((m.end(), b" " + active))
    if active is not None:
        return 0
    pos = 0
    hits = 0
    for obj, s in zip(pieces, raw):
        end = pos + len(s)
        before = s
        for j, val in reversed(edits):
            if pos <= j < end:
                s = s[: j - pos] + val + s[j - pos :]
                hits += 1
        pos = end + 1
        if before != s:
            src.update_stream(obj, s, compress=True)
    if hits != len(edits):
        raise ValueError("PDF 图层标记位置异常。")
    return hits // 2


def digest(page):
    pix = page.get_pixmap(matrix=fitz.Matrix(0.92, 0.92), alpha=False)
    if not pix.is_unicolor:
        return pix.digest
    raise ValueError("检测到空白页")


def rebind(doc, p, src, layers):
    # PyMuPDF insert_pdf copies the page resources, not the document's layer catalog.
    for prop in ("VP", "Group"):
        kind, val = src.xref_get_key(src[0].xref, prop)
        if kind in ("dict", "array") and not re.search(r"\d+ 0 R", val):
            doc.xref_set_key(p.xref, prop, val)
    if not src.get_ocgs():
        return
    res = doc.xref_get_key(p.xref, "Resources/Properties")[1]
    remap = []
    for tag, xref in re.findall(r"/([^\s/]+) (\d+) 0 R", res):
        name = doc.xref_get_key(int(xref), "Name")[1]
        selected = layers.setdefault(name, int(xref))
        remap.append(f"/{tag} {selected} 0 R")
    if len(remap) != len(src.get_ocgs()):
        raise ValueError("PDF 图层结构与当前 AutoCAD 2026 打印驱动不匹配。")
    doc.xref_set_key(p.xref, "Resources/Properties", "<<" + " ".join(remap) + ">>")


def package(raw, dest, project, items, log):
    singles = dest / (project + "分图")
    singles.mkdir()
    count = len(items)
    name = f"{project}图纸合订本（{count}张）"
    merged = dest / (name + ".pdf")
    archive = dest / f"{project}图纸（{count}张独立PDF）.zip"
    combined = fitz.open()
    toc = []
    layers = {}
    files = []
    digests = []
    group = None
    warnings = []
    dt = datetime.now().astimezone()
    now = dt.strftime("D:%Y%m%d%H%M%S%z")
    now = now[:-2] + "'" + now[-2:] + "'"
    for i, item in enumerate(items, 1):
        title = item["name"]
        file = singles / (title + ".pdf")
        with fitz.open(raw / f"p{i}.pdf") as src:
            if (
                src.is_repaired
                or src.page_count != 1
                or sorted(src[0].rect[2:]) != [842, 1191]
            ):
                raise ValueError(f"第 {i} 张打印不完整或纸型异常。")
            dg = digest(src[0])
            fitz.TOOLS.mupdf_warnings()
            if dg in digests:
                warnings.append(
                    f"第 {i} 张与第 {digests.index(dg) + 1} 张显示相同，请复核。"
                )
            digests.append(dg)
            align_ocgs(src)
            src.del_xml_metadata()
            src.set_metadata(
                {
                    **src.metadata,
                    "title": title,
                    "subject": item["bookmark"],
                    "creationDate": now,
                    "modDate": now,
                }
            )
            src.set_toc([[1, title.replace("_", " · "), 1]])
            src.set_pagemode("UseNone")
            src.xref_set_key(src.pdf_catalog(), "PageLabels", "null")
            src.save(file, garbage=3, deflate=True)
            files.append(file)
            if group != item["group"]:
                group = item["group"]
                toc.append([1, group, i])
            toc.append([2, item["bookmark"], i])
            combined.insert_pdf(src, links=False, annots=False, widgets=False)
            rebind(combined, combined[-1], src, layers)
        with fitz.open(file) as part:
            if part.page_count != 1 or digest(part[0]) != dg:
                raise ValueError(f"第 {i} 张与打印原页不一致。")
        if i % 6 == 0 or i == count:
            log(f"核对独立 PDF · {i}/{count}")
    if layers:
        all_layers = "[ " + " ".join(f"{layers[k]} 0 R" for k in sorted(layers)) + " ]"
        combined.xref_set_key(
            combined.pdf_catalog(),
            "OCProperties",
            f"<< /OCGs {all_layers} /D << /BaseState /ON /Order {all_layers} /OFF [] >> >>",
        )
    combined.set_metadata(
        {
            "title": name,
            "subject": "、".join(dict.fromkeys(it["group"] for it in items)),
            "creator": "AutoCAD 2026",
            "producer": "AutoCAD PDF / PyMuPDF",
            "creationDate": now,
            "modDate": now,
        }
    )
    combined.set_toc(toc, collapse=0)
    combined.set_pagemode("UseOutlines")
    combined.set_pagelayout("SinglePage")
    combined.save(merged, garbage=4, deflate=True)
    combined.close()
    with fitz.open(merged) as pdf:
        if len(pdf) != count or len(pdf.get_toc()) != len(toc):
            raise ValueError("合订本页数或书签异常。")
        for i, p in enumerate(pdf):
            if digest(p) != digests[i]:
                raise ValueError(f"合订本第 {i + 1} 页显示与分图不一致。")
    with zipfile.ZipFile(
        archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2
    ) as z:
        for f in files:
            z.write(f, f.name)
    with zipfile.ZipFile(archive) as z:
        if len(z.namelist()) != count or any(
            z.read(f.name) != f.read_bytes() for f in files
        ):
            raise ValueError("压缩包内容校验失败。")
    log(f"合订本、分图和 ZIP 校验通过 · {count} 张")
    return warnings
