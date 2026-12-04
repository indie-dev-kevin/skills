"""在线表格适配器。全局脚本只调用这里的五个函数，平台差异全部在各自模块里。

每个适配器模块实现：
  read_rows(cfg, root, shots_dir) -> [{"row": int(1-based 表格行号), "cells": {列键: 文本}, "images": [本地路径]}]
  write_cell(cfg, row, col_letter, text)
  read_cell(cfg, row, col_letter) -> str          # 必须和 write_cell 走不同的读取路径
  create(cfg, title) -> url                        # 按 cfg 的列建表
"""
import importlib

PLATFORMS = {
    "feishu_sheet": "feishu_sheet",
    "fake": "fake",
}
PLANNED = {
    "kdocs": "金山文档适配器还没做",
    "google_sheet": "谷歌表格适配器还没做：等第一个谷歌项目时实现",
}


def get(platform):
    if platform in PLANNED:
        raise RuntimeError(PLANNED[platform])
    if platform not in PLATFORMS:
        raise RuntimeError(f"未知平台 {platform}；可用：{sorted(PLATFORMS)}，计划中：{sorted(PLANNED)}")
    return importlib.import_module(f"adapters.{PLATFORMS[platform]}")
