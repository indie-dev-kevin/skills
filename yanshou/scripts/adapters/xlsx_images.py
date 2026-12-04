"""标准 OOXML (.xlsx) 内嵌图抽取 —— 飞书渠道取图门用。

对齐 extract_dispimg.extract（WPS DISPIMG 专用）的角色，但走**标准 xlsx** 那套：
飞书 `+workbook-export --format xlsx` 导出的是标准 OOXML，单元格图 / 浮动图都落成
xl/media/*.png + xl/drawings/drawing*.xml 的 anchor（非 WPS 的 DISPIMG 公式 + objId）。

OOXML 图定位链（本文件顺着走）：
  xl/workbook.xml            <sheet name="流程性问题" r:id="rId1"/>            → 名 → workbook rId
  xl/_rels/workbook.xml.rels rId → worksheets/sheet1.xml
  xl/worksheets/sheet1.xml   <drawing r:id="rIdN"/>                          → 该 sheet 的 drawing
  xl/worksheets/_rels/sheetN.xml.rels  rIdN → ../drawings/drawing1.xml
  xl/drawings/drawing1.xml   <xdr:twoCellAnchor><xdr:from><xdr:col>/<xdr:row> + <a:blip r:embed="rIdM"/>
  xl/drawings/_rels/drawing1.xml.rels  rIdM → ../media/image1.png
  xl/media/image1.png        图字节

产出命名对齐 sync_shots：<sheet>-row<excel_row>.png（excel_row = 0-based row + 1；
同 row 多图加 -2/-3 后缀）。extract(xlsx, out_dir) 返回落盘路径列表（镜像 extract_dispimg.extract）。

纯 stdlib（zipfile + xml.etree），无第三方依赖。
"""
import os
import posixpath
import xml.etree.ElementTree as ET
import zipfile

_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _local(tag):
    """去命名空间取 localname（'{ns}sheet' → 'sheet'）。"""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _iter_local(elem, name):
    """递归找所有 localname == name 的后代（命名空间无关）。"""
    for e in elem.iter():
        if _local(e.tag) == name:
            yield e


def _rels(zf, rels_path):
    """读某 .rels → {Id: Target}。缺失返 {}。Target 是相对 rels 所在目录的上一层的路径（OOXML 约定）。"""
    if rels_path not in zf.namelist():
        return {}
    root = ET.fromstring(zf.read(rels_path))
    out = {}
    for rel in _iter_local(root, "Relationship"):
        rid = rel.get("Id")
        tgt = rel.get("Target")
        if rid and tgt:
            out[rid] = tgt
    return out


def _resolve(base_dir, target):
    """相对 base_dir 归一 OOXML Target（含 ../）为 zip 内绝对 posix 路径。"""
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, target))


def _sheet_rid_map(zf):
    """xl/workbook.xml → [(sheet_name, r:id)]，保序（对齐 sheet 在簿内顺序）。"""
    if "xl/workbook.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/workbook.xml"))
    pairs = []
    for s in _iter_local(root, "sheet"):
        name = s.get("name")
        rid = s.get(f"{{{_R_NS}}}id") or s.get("id")
        if name and rid:
            pairs.append((name, rid))
    return pairs


def _images_in_drawing(zf, drawing_path):
    """解析一个 drawing*.xml → [(from_row0, from_col0, media_zip_path)]。"""
    if drawing_path not in zf.namelist():
        return []
    root = ET.fromstring(zf.read(drawing_path))
    base_dir = posixpath.dirname(drawing_path)                       # xl/drawings
    rels = _rels(zf, posixpath.join(base_dir, "_rels",
                                    posixpath.basename(drawing_path) + ".rels"))
    out = []
    # 每个 anchor（twoCellAnchor / oneCellAnchor）：<xdr:from> 给 col/row，<a:blip r:embed> 给图 rId
    for anchor in root:
        if _local(anchor.tag) not in ("twoCellAnchor", "oneCellAnchor"):
            continue
        frm = next((c for c in anchor if _local(c.tag) == "from"), None)
        row0 = col0 = 0
        if frm is not None:
            for c in frm:
                if _local(c.tag) == "row":
                    row0 = int((c.text or "0").strip() or 0)
                elif _local(c.tag) == "col":
                    col0 = int((c.text or "0").strip() or 0)
        blip = next(_iter_local(anchor, "blip"), None)
        if blip is None:
            continue
        embed = blip.get(f"{{{_R_NS}}}embed") or blip.get("embed")
        tgt = rels.get(embed)
        if not tgt:
            continue
        out.append((row0, col0, _resolve(base_dir, tgt)))
    return out


def images_by_sheet(xlsx_path):
    """{sheet_name: [(row0, col0, media_zip_path)]}。空图/无 drawing 的 sheet 不出现。"""
    result = {}
    with zipfile.ZipFile(xlsx_path) as zf:
        names = zf.namelist()
        wb_rels = _rels(zf, "xl/_rels/workbook.xml.rels")
        for sheet_name, rid in _sheet_rid_map(zf):
            ws_target = wb_rels.get(rid)
            if not ws_target:
                continue
            ws_path = _resolve("xl", ws_target)                      # xl/worksheets/sheetN.xml
            if ws_path not in names:
                continue
            ws_root = ET.fromstring(zf.read(ws_path))
            drawing_els = list(_iter_local(ws_root, "drawing"))
            if not drawing_els:
                continue
            ws_dir = posixpath.dirname(ws_path)                      # xl/worksheets
            ws_rels = _rels(zf, posixpath.join(ws_dir, "_rels",
                                               posixpath.basename(ws_path) + ".rels"))
            imgs = []
            for d in drawing_els:
                drid = d.get(f"{{{_R_NS}}}id") or d.get("id")
                dtgt = ws_rels.get(drid)
                if not dtgt:
                    continue
                imgs.extend(_images_in_drawing(zf, _resolve(ws_dir, dtgt)))
            if imgs:
                result[sheet_name] = imgs
    return result


def extract(xlsx_path, out_dir):
    """抽 xlsx 内嵌图落 out_dir，文件名 <sheet>-row<excel_row>[-N].png。返回落盘路径列表。
    镜像 extract_dispimg.extract 的签名与命名约定（sync_shots 两条支路命名一致，去重不撞）。
    增量：目标已存在则跳过（保留已下载/已抽的）。"""
    os.makedirs(out_dir, exist_ok=True)
    saved = []
    with zipfile.ZipFile(xlsx_path) as zf:
        by_sheet = images_by_sheet(xlsx_path)
        for sheet_name, imgs in by_sheet.items():
            seen_row = {}
            for row0, _col0, media_path in imgs:
                excel_row = row0 + 1
                idx = seen_row.get(excel_row, 0)
                seen_row[excel_row] = idx + 1
                suffix = "" if idx == 0 else f"-{idx + 1}"
                ext = os.path.splitext(media_path)[1] or ".png"
                fn = os.path.join(out_dir, f"{sheet_name}-row{excel_row}{suffix}{ext}")
                if os.path.exists(fn):
                    saved.append(fn)
                    continue
                try:
                    data = zf.read(media_path)
                except KeyError:
                    continue
                with open(fn, "wb") as f:
                    f.write(data)
                saved.append(fn)
    return saved


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("usage: python3 extract_xlsx_std.py <xlsx> <out_dir>")
        sys.exit(1)
    paths = extract(sys.argv[1], sys.argv[2])
    print(f"抽出 {len(paths)} 张 → {sys.argv[2]}")
    for p in paths:
        print("  " + os.path.basename(p))
