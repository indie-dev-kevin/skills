"""飞书电子表格适配器（lark-cli）。命令形状是在真实项目里实测过的写法：

  读值   lark-cli sheets +csv-get --spreadsheet-token T --sheet-name S --range A2:I201 --include-row-prefix=false
  取图   lark-cli sheets +workbook-export --spreadsheet-token T --output-path x.xlsx  → xlsx_images 抽 xl/media
  写格   lark-cli sheets +csv-put --spreadsheet-token T --sheet-name S --start-cell G5 --csv -
  回读   lark-cli sheets +cells-get --spreadsheet-token T --sheet-name S --range G5   （与写入不同的接口）
  建表   lark-cli sheets +workbook-create --title ... --sheets {...}

只支持电子表格；wiki 链接会解析到底层表格，底层是多维表格时报错。
"""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile

from adapters import xlsx_images

_SHEET_RE = re.compile(r"/sheets/([A-Za-z0-9]+)")
_WIKI_RE = re.compile(r"/wiki/([A-Za-z0-9]+)")
_TOKENS = {}


def _bin():
    b = os.environ.get("LARK_BIN") or shutil.which("lark-cli") or shutil.which("lark")
    if not b:
        raise RuntimeError("找不到 lark-cli。安装后执行 lark-cli auth login")
    return b


def _run(args, stdin=None, cwd=None):
    try:
        r = subprocess.run([_bin()] + args, input=stdin, capture_output=True, text=True, cwd=cwd, timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"lark-cli {' '.join(args[:2])} 超时")
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        hint = ""
        if re.search(r"login|auth|token|unauthor|401|403|permission", err, re.I):
            hint = "（可能没登录或没有这张表的权限：lark-cli auth login，或把表格共享给应用）"
        raise RuntimeError(f"lark-cli {' '.join(args[:2])} 失败{hint}：{err[:400]}")
    return r.stdout


def _json(out):
    out = out.strip()
    return json.loads(out) if out else {}


def token(cfg):
    url = cfg["url"]
    if url in _TOKENS:
        return _TOKENS[url]
    m = _SHEET_RE.search(url)
    if m:
        tok = m.group(1)
    else:
        m = _WIKI_RE.search(url)
        if not m:
            raise RuntimeError(f"看不出这是飞书表格链接：{url}")
        node = _json(_run(["api", "GET", "/open-apis/wiki/v2/spaces/get_node",
                           "--params", json.dumps({"token": m.group(1)})] + _as(cfg))).get("data", {}).get("node", {})
        if node.get("obj_type") != "sheet":
            raise RuntimeError(f"这个链接底层是 {node.get('obj_type')}，不是电子表格（不支持多维表格）")
        tok = node["obj_token"]
    _TOKENS[url] = tok
    return tok


def _as(cfg):
    """默认用用户本人身份（user），建出的表在他自己的云盘里；cfg["identity"] 可改成 bot。"""
    return ["--as", cfg.get("identity", "user")]


def _loc(cfg):
    return ["--spreadsheet-token", token(cfg), "--sheet-name", cfg["sheet"]] + _as(cfg)


def col_index(letter):
    n = 0
    for ch in letter.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def col_letter(idx):
    s = ""
    idx += 1
    while idx:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def _last_col(cfg):
    return col_letter(max(col_index(c) for c in cfg["columns"].values()))


def read_rows(cfg, root, shots_dir):
    first = cfg.get("header_row", 1) + 1
    last_col = _last_col(cfg)
    page, r0, matrix = 200, first, []
    while True:
        a1 = f"A{r0}:{last_col}{r0 + page - 1}"
        try:
            out = _json(_run(["sheets", "+csv-get"] + _loc(cfg) + ["--range", a1, "--include-row-prefix=false"]))
        except RuntimeError as e:
            if matrix and ("900015206" in str(e) or "900015047" in str(e) or "outside" in str(e)):
                break
            raise
        text = (out.get("data") or {}).get("annotated_csv") or ""
        rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
        if not any(any((v or "").strip() for v in row) for row in rows):
            break
        rows += [[]] * (page - len(rows))
        matrix.extend(rows[:page])
        r0 += page
    images = _images(cfg, shots_dir)
    out = []
    for i, row in enumerate(matrix):
        rownum = first + i
        cells = {}
        for key, letter in cfg["columns"].items():
            ci = col_index(letter)
            cells[key] = (row[ci] if ci < len(row) else "").strip()
        out.append({"row": rownum, "cells": cells, "images": images.get(rownum, [])})
    return out


def _images(cfg, shots_dir):
    tmp = tempfile.mkdtemp(prefix="yanshou-export-")
    try:
        _run(["sheets", "+workbook-export", "--spreadsheet-token", token(cfg), "--output-path", "export.xlsx"] + _as(cfg), cwd=tmp)
        xlsx = os.path.join(tmp, "export.xlsx")
        if not os.path.exists(xlsx):
            cands = [f for f in os.listdir(tmp) if f.endswith(".xlsx")]
            if not cands:
                raise RuntimeError("飞书导出没有产出 xlsx，取不到截图")
            xlsx = os.path.join(tmp, cands[0])
        by_sheet = xlsx_images.images_by_sheet(xlsx)
        found = {}
        import zipfile
        with zipfile.ZipFile(xlsx) as zf:
            for row0, _col0, media in by_sheet.get(cfg["sheet"], []):
                rownum = row0 + 1
                lst = found.setdefault(rownum, [])
                ext = os.path.splitext(media)[1] or ".png"
                os.makedirs(shots_dir, exist_ok=True)
                dst = os.path.join(shots_dir, f"row{rownum}-{len(lst) + 1}{ext}")
                with open(dst, "wb") as f:
                    f.write(zf.read(media))
                lst.append(dst)
        return found
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_cell(cfg, row, col, text):
    buf = io.StringIO()
    csv.writer(buf).writerow([text])
    _run(["sheets", "+csv-put"] + _loc(cfg) + ["--start-cell", f"{col}{row}", "--csv", "-"], stdin=buf.getvalue())


def _find_value(obj):
    """+cells-get 的返回里找第一个单元格值。"""
    if isinstance(obj, dict):
        for k in ("value", "text", "formatted_value", "cellText"):
            v = obj.get(k)
            if isinstance(v, str):
                return v
            if isinstance(v, (int, float)):
                return str(v)
        for v in obj.values():
            r = _find_value(v)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_value(v)
            if r is not None:
                return r
    return None


def read_cell(cfg, row, col):
    out = _json(_run(["sheets", "+cells-get"] + _loc(cfg) + ["--range", f"{col}{row}", "--include", "value"]))
    data = out.get("data", out)
    try:
        cell = data["ranges"][0]["cells"][0][0]
        v = cell.get("value", "")
        return ("" if v is None else str(v)).strip()
    except (KeyError, IndexError, TypeError):
        return (_find_value(data) or "").strip()


def create(cfg, title):
    header = cfg["header"]
    payload = {"sheets": [{"name": cfg["sheet"], "columns": header, "data": [[""] * len(header)]}]}
    out = _json(_run(["sheets", "+workbook-create", "--title", title, "--sheets", json.dumps(payload, ensure_ascii=False)] + _as(cfg)))
    data = out.get("data", out)
    url = data.get("url") or (data.get("spreadsheet") or {}).get("url")
    tok = data.get("spreadsheet_token") or (data.get("spreadsheet") or {}).get("spreadsheet_token")
    if not url and tok:
        url = f"https://feishu.cn/sheets/{tok}"
    if not url:
        raise RuntimeError(f"建表返回里找不到链接：{json.dumps(out, ensure_ascii=False)[:300]}")
    cfg = dict(cfg, url=url)
    loc = _loc(cfg)
    last = _last_col(cfg)
    _run(["sheets", "+dim-freeze"] + loc + ["--dimension", "row", "--count", str(cfg.get("header_row", 1))])
    _run(["sheets", "+cells-set-style"] + loc + ["--range", f"A1:{last}1", "--font-weight", "bold",
                                                 "--background-color", "#EEF2F7"])
    for key, width in cfg.get("widths", {}).items():
        c = cfg["columns"][key]
        _run(["sheets", "+cols-resize"] + loc + ["--range", c, "--type", "pixel", "--size", str(width)])
    rc = cfg["columns"]["recheck"]
    _run(["sheets", "+dropdown-set"] + loc + ["--range", f"{rc}2:{rc}2000",
                                              "--options", json.dumps(["确认", "仍有问题"], ensure_ascii=False),
                                              "--colors", json.dumps(["#2EA121", "#F54A45"])])
    aw = cfg["columns"]["ai_write"]
    _run(["sheets", "+cells-set-style"] + loc + ["--range", f"{aw}2:{aw}2000", "--word-wrap", "auto-wrap"])
    return url
