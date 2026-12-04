"""测试用适配器：表格存成本地 JSON 文件。cfg["fake_path"] 指向它。

文件形状：{"header": [...], "rows": {"2": {"E": "描述", ...}}, "images": {"2": ["/abs/a.png"]}}
"""
import json
import os
import shutil


def _load(cfg):
    with open(cfg["fake_path"], encoding="utf-8") as f:
        return json.load(f)


def _dump(cfg, data):
    with open(cfg["fake_path"], "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def read_rows(cfg, root, shots_dir):
    data = _load(cfg)
    cols = cfg["columns"]
    out = []
    for r in sorted(data.get("rows", {}), key=int):
        letters = data["rows"][r]
        imgs = []
        for i, src in enumerate(data.get("images", {}).get(r, []), 1):
            os.makedirs(shots_dir, exist_ok=True)
            dst = os.path.join(shots_dir, f"row{r}-{i}{os.path.splitext(src)[1] or '.png'}")
            shutil.copyfile(src, dst)
            imgs.append(dst)
        out.append({"row": int(r), "cells": {k: letters.get(v, "") for k, v in cols.items()}, "images": imgs})
    return out


def write_cell(cfg, row, col, text):
    data = _load(cfg)
    data.setdefault("rows", {}).setdefault(str(row), {})[col] = text
    data.setdefault("writes", []).append([row, col, text])
    _dump(cfg, data)


def read_cell(cfg, row, col):
    data = _load(cfg)
    if data.get("drop_writes"):
        return ""
    return data.get("rows", {}).get(str(row), {}).get(col, "")


def create(cfg, title):
    _dump(cfg, {"title": title, "header": cfg["header"], "rows": {}, "images": {}})
    return "fake://" + cfg["fake_path"]
