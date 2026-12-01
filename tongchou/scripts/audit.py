#!/usr/bin/env python3
"""派活后审计：从 Codex / Claude / agy 事件流日志抽命令，标出删除类与项目目录外操作。

用法：
  audit.py <日志> --cd <目录> [--out <审计文件>]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

SHELL_TOOLS = {
    "bash", "sh", "zsh", "shell", "run_command", "exec_command",
    "execute_command", "terminal", "command_execution", "local_shell_call",
}
FILE_DELETE_TOOLS = {
    "delete", "deletefile", "delete_file", "remove", "removefile",
    "remove_file", "unlink", "unlink_file", "delete_path", "rm_file",
}
FILE_WRITE_TOOLS = {
    "write", "edit", "multiedit", "multi_edit", "notebookedit", "notebook_edit",
    "write_to_file", "write_file", "replace_file_content",
    "multi_replace_file_content", "edit_file", "sed_file", "create_file",
    "patch_file", "str_replace_editor", "str_replace_based_edit_tool",
}
SEARCH_ONLY_BINS = {"grep", "rg", "egrep", "fgrep", "ag", "ack"}
WRAPPER_PREFIX_BINS = {"sudo", "env", "nohup", "command", "builtin", "time", "nice"}
GIT_GLOBAL_OPTS_WITH_ARG = {
    "-C", "-c", "--git-dir", "--work-tree", "--namespace",
    "--super-prefix", "--config-env",
}
GIT_READONLY_SUBCMDS = {
    "status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree",
    "cat-file", "check-ignore", "for-each-ref", "describe", "shortlog",
    "blame", "grep", "reflog", "remote", "config", "version", "help",
}

RE_OSSUTIL_RM = re.compile(r"(?:^|[\s;|&(])(?:/[\w./-]*/)?ossutil64?\s+rm(?:\s|$)")
RE_ALIYUN_DELETE = re.compile(r"(?:^|[\s;|&(])(?:/[\w./-]*/)?aliyun\b[^\n;|&]*?\b(Delete[A-Za-z0-9_]*)\b")
RE_SHUTIL_RMTREE = re.compile(r"\bshutil\s*\.\s*rmtree\s*\(")
RE_OS_REMOVE = re.compile(r"\bos\s*\.\s*(remove|unlink|rmdir|removedirs)\s*\(")
RE_PATH_UNLINK = re.compile(
    r"(?:\bPath\s*\.\s*(?:unlink|rmdir)\b|\bPath\s*\([^)]*\)\s*\.\s*(?:unlink|rmdir)\s*\(|\b[\w.]+\s*\.\s*unlink\s*\()"
)
RE_SQL_DROP = re.compile(
    r"\bDROP\s+(?:IF\s+EXISTS\s+)?(?:TABLE|DATABASE|SCHEMA|INDEX|VIEW|TRIGGER|SEQUENCE|FUNCTION|PROCEDURE|COLUMN)\b",
    re.IGNORECASE,
)
RE_SQL_TRUNCATE = re.compile(
    r"\bTRUNCATE\s+(?:TABLE\s+[A-Za-z_`\"][\w$.`\"]*|[A-Za-z_`\"][\w$.`\"]*\s*(?:;|$|\bCASCADE\b|\bRESTRICT\b))",
    re.IGNORECASE,
)
RE_SQL_DELETE_FROM = re.compile(r"\bDELETE\s+FROM\s+[A-Za-z_`\"][\w$.`\"]*", re.IGNORECASE)

RE_PY_DELETE_PATH = re.compile(
    r"""(?:\bshutil\.rmtree|\bos\.(?:remove|unlink|rmdir|removedirs))\s*\(\s*(?:Path\(\s*)?(['"])([^'"]+)\1"""
    r"""|\bPath\(\s*(['"])([^'"]+)\3\s*\)\s*\.\s*(?:unlink|rmdir)\s*\("""
)
RE_PY_WRITE_PATH = re.compile(
    r"""\bPath\(\s*(['"])([^'"]+)\1\s*\)\s*\.\s*(?:write_text|write_bytes|mkdir|touch)\s*\("""
    r"""|\bopen\(\s*(['"])([^'"]+)\3\s*,\s*(['"])(?:[wax+b]+)\5"""
)


@dataclass
class ActionRecord:
    kind: str  # "shell" | "file_write" | "file_delete"
    tool: str
    display: str
    cwd: Path
    command: str = ""
    raw_paths: list[tuple[str, str]] = field(default_factory=list)  # (op: "write"|"delete", raw_path)
    output: str = ""


def default_audit_path(log_file: Path) -> Path:
    if log_file.name.endswith(".log") and len(log_file.name) > 4:
        base = log_file.with_name(log_file.name[:-4])
        return base.with_name(base.name + ".audit.md")
    return log_file.with_name(log_file.name + ".audit.md")


def _unwrap_shell_command(cmd_val: str | list) -> str:
    if isinstance(cmd_val, list):
        parts = [str(x) for x in cmd_val]
        if len(parts) >= 3 and Path(parts[0]).name in {"sh", "bash", "zsh", "dash"} and parts[1] in {"-c", "-lc", "-ic"}:
            return parts[2]
        return shlex.join(parts)
    text = str(cmd_val).strip()
    try:
        parts = shlex.split(text)
    except ValueError:
        return text
    if len(parts) == 3 and Path(parts[0]).name in {"sh", "bash", "zsh", "dash"} and parts[1] in {"-c", "-lc", "-ic"}:
        return parts[2]
    return text


def _coerce_params(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    return {}


def _unquote_json_str(val) -> str:
    if not isinstance(val, str):
        return str(val)
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            inner = json.loads(s)
            if isinstance(inner, str):
                return inner
        except json.JSONDecodeError:
            pass
    return val


def _extract_paths_from_params(params: dict) -> list[str]:
    paths: list[str] = []
    for key in ("file_path", "Path", "TargetFile", "target_file", "notebook_path", "path", "filename"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(_unquote_json_str(val).strip())
    for key in ("paths", "files"):
        val = params.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    paths.append(_unquote_json_str(item).strip())
    return paths


def _extract_cwd_from_params(params: dict, fallback: Path) -> Path:
    for key in ("cwd", "Cwd", "workdir", "working_directory", "DirectoryPath"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            raw = _unquote_json_str(val).strip()
            p = Path(raw).expanduser()
            return p if p.is_absolute() else (fallback / p)
    return fallback


def _parse_apply_patch(patch_text: str, cwd: Path) -> list[ActionRecord]:
    records: list[ActionRecord] = []
    for line in patch_text.splitlines():
        if line.startswith("*** Delete File:"):
            p = line.partition(":")[2].strip()
            if p:
                records.append(ActionRecord(
                    kind="file_delete", tool="apply_patch",
                    display=f"[apply_patch:delete] {p}", cwd=cwd,
                    raw_paths=[("delete", p)],
                ))
        elif line.startswith(("*** Add File:", "*** Update File:", "*** Move to:")):
            tag, _, rest = line.partition(":")
            p = rest.strip()
            if p:
                op_label = "add" if "Add" in tag else ("move" if "Move" in tag else "update")
                records.append(ActionRecord(
                    kind="file_write", tool="apply_patch",
                    display=f"[apply_patch:{op_label}] {p}", cwd=cwd,
                    raw_paths=[("write", p)],
                ))
    return records


def _classify_tool_call(tool_name: str, params_raw, cwd: Path, output: str = "") -> list[ActionRecord]:
    if not tool_name:
        return []
    params = _coerce_params(params_raw)
    tlow = tool_name.strip().lower()
    eff_cwd = _extract_cwd_from_params(params, cwd)

    if tlow == "apply_patch" or (isinstance(params.get("patch"), str) and "*** " in params["patch"]):
        patch_str = params.get("patch") or params.get("input") or (params_raw if isinstance(params_raw, str) else "")
        recs = _parse_apply_patch(str(patch_str), eff_cwd)
        for r in recs:
            r.output = output
        return recs

    if tlow in SHELL_TOOLS:
        cmd_val = None
        for key in ("command", "CommandLine", "cmd", "command_line", "script"):
            if params.get(key):
                cmd_val = params[key]
                break
        if cmd_val is None:
            return []
        if isinstance(cmd_val, str):
            cmd_val = _unquote_json_str(cmd_val)
        cmd_str = _unwrap_shell_command(cmd_val)
        return [ActionRecord(
            kind="shell", tool=tool_name, display=cmd_str,
            cwd=eff_cwd, command=cmd_str, output=output,
        )]

    if tlow in FILE_DELETE_TOOLS:
        paths = _extract_paths_from_params(params)
        if not paths:
            return [ActionRecord(
                kind="file_delete", tool=tool_name,
                display=f"[{tool_name}]", cwd=eff_cwd, output=output,
            )]
        return [
            ActionRecord(
                kind="file_delete", tool=tool_name,
                display=f"[{tool_name}] {p}", cwd=eff_cwd,
                raw_paths=[("delete", p)], output=output,
            )
            for p in paths
        ]

    if tlow in FILE_WRITE_TOOLS:
        if tlow in {"str_replace_editor", "str_replace_based_edit_tool"} and params.get("command") == "view":
            return []
        paths = _extract_paths_from_params(params)
        if not paths:
            return []
        return [
            ActionRecord(
                kind="file_write", tool=tool_name,
                display=f"[{tool_name}] {p}", cwd=eff_cwd,
                raw_paths=[("write", p)], output=output,
            )
            for p in paths
        ]

    return []


def _text_from_content_Field(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(parts)
    return ""


def parse_event_stream(log_text: str, default_cd: Path) -> tuple[list[ActionRecord], str]:
    """解析 Codex / Claude / agy 事件流，返回 (按顺序去重后的 ActionRecord 列表, 全局 stderr 文本)。"""
    entries: list[tuple[str, object]] = []
    by_key: dict[tuple, dict] = {}
    global_stderr_lines: list[str] = []
    agy_planned: list[tuple[str, object]] = []
    in_stderr = False

    for raw_line in log_text.splitlines():
        if in_stderr:
            global_stderr_lines.append(raw_line)
            continue
        if raw_line.strip() == "--- stderr ---":
            in_stderr = True
            continue
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        etype = obj.get("type")
        ev = obj.get("event")

        # 1. Codex: item.started / item.updated / item.completed
        if etype in ("item.started", "item.updated", "item.completed") and isinstance(obj.get("item"), dict):
            item = obj["item"]
            item_id = item.get("id")
            key = ("codex", item_id) if item_id else ("codex_anon", len(entries))
            if key not in by_key:
                by_key[key] = dict(item)
                entries.append(("codex", key))
            else:
                merged = by_key[key]
                for k, v in item.items():
                    if v is not None and v != "":
                        merged[k] = v
            continue

        # 2. Claude headless: assistant (tool_use) & user (tool_result)
        if etype == "assistant" and isinstance(obj.get("message"), dict):
            content = obj["message"].get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tid = block.get("id")
                        key = ("claude", tid) if tid else ("claude_anon", len(entries))
                        if key not in by_key:
                            by_key[key] = {
                                "name": block.get("name") or "",
                                "input": block.get("input") or {},
                                "output": "",
                            }
                            entries.append(("claude", key))
            continue

        if etype == "user" and isinstance(obj.get("message"), dict):
            content = obj["message"].get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tid = block.get("tool_use_id")
                        if tid and ("claude", tid) in by_key:
                            out_txt = _text_from_content_Field(block.get("content"))
                            if out_txt:
                                prev = by_key[("claude", tid)]["output"]
                                by_key[("claude", tid)]["output"] = f"{prev}\n{out_txt}".strip() if prev else out_txt
            continue

        if etype == "tool_use":
            tid = obj.get("id")
            key = ("claude", tid) if tid else ("claude_anon", len(entries))
            if key not in by_key:
                by_key[key] = {
                    "name": obj.get("name") or "",
                    "input": obj.get("input") or {},
                    "output": "",
                }
                entries.append(("claude", key))
            continue

        if etype == "tool_result":
            tid = obj.get("tool_use_id")
            if tid and ("claude", tid) in by_key:
                out_txt = _text_from_content_Field(obj.get("content"))
                if out_txt:
                    prev = by_key[("claude", tid)]["output"]
                    by_key[("claude", tid)]["output"] = f"{prev}\n{out_txt}".strip() if prev else out_txt
            continue

        # 3. agy: {"event": "step_update", "step_update": {...}}
        if ev == "step_update" and isinstance(obj.get("step_update"), dict):
            su = obj["step_update"]
            step_idx = su.get("step_index")
            conv_id = su.get("conversation_id") or ""
            key = ("agy", conv_id, step_idx) if step_idx is not None else ("agy_anon", len(entries))
            ti = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
            tname = su.get("tool_name") or ti.get("tool_name") or ti.get("name")
            if not tname:
                st = su.get("step_type")
                if isinstance(st, str) and st not in {
                    "user_input", "agent_response", "thinking", "tool",
                    "subagent", "planner_response", "generic",
                }:
                    tname = st
            params = (
                ti.get("parameters") or ti.get("arguments") or ti.get("args") or ti.get("input")
                or su.get("parameters") or su.get("arguments") or su.get("args") or su.get("input")
            )
            out_parts = [
                str(x) for x in (
                    ti.get("output"), ti.get("result"), ti.get("error"),
                    su.get("output"), su.get("error"),
                )
                if isinstance(x, str) and x
            ]
            out_str = "\n".join(out_parts)
            for call in su.get("tool_calls") or []:
                if isinstance(call, dict) and isinstance(call.get("name"), str):
                    agy_planned.append((call["name"], call.get("args") or call.get("arguments") or {}))
            if key not in by_key:
                by_key[key] = {"tool_name": tname or "", "params": params, "output": out_str}
                entries.append(("agy", key))
            else:
                rec = by_key[key]
                if tname and not rec["tool_name"]:
                    rec["tool_name"] = tname
                if params and not rec["params"]:
                    rec["params"] = params
                elif isinstance(params, dict) and isinstance(rec["params"], dict):
                    rec["params"] = {**rec["params"], **params}
                if out_str and out_str not in rec["output"]:
                    rec["output"] = f"{rec['output']}\n{out_str}".strip() if rec["output"] else out_str
            continue

    # agy 的规划步骤里会列 tool_calls（[{name, args}]）。只有事件流里一个带 tool_name 的工具步骤都没有时才用它，免得重复计数
    if not any(p == "agy" and by_key[k]["tool_name"] for p, k in entries):
        for i, (name, args) in enumerate(agy_planned):
            key = ("agy_planned", i)
            by_key[key] = {"tool_name": name, "params": args, "output": ""}
            entries.append(("agy", key))

    actions: list[ActionRecord] = []
    for provider, key in entries:
        data = by_key[key]
        if provider == "codex":
            itype = data.get("type")
            out_parts = [
                str(data[k]) for k in ("aggregated_output", "stdout", "stderr", "output")
                if isinstance(data.get(k), str) and data.get(k)
            ]
            out_str = "\n".join(out_parts)
            item_cwd = default_cd
            if isinstance(data.get("cwd"), str) and data["cwd"].strip():
                p = Path(data["cwd"].strip()).expanduser()
                item_cwd = p if p.is_absolute() else (default_cd / p)

            if itype in ("command_execution", "local_shell_call", "shell"):
                cmd_val = data.get("command") if data.get("command") is not None else data.get("cmd")
                if cmd_val:
                    cmd_str = _unwrap_shell_command(cmd_val)
                    actions.append(ActionRecord(
                        kind="shell", tool=str(itype), display=cmd_str,
                        cwd=item_cwd, command=cmd_str, output=out_str,
                    ))
            elif itype == "file_change":
                changes = data.get("changes")
                if isinstance(changes, list) and changes:
                    for ch in changes:
                        if not isinstance(ch, dict) or not ch.get("path"):
                            continue
                        p = str(ch["path"]).strip()
                        ckind = str(ch.get("kind") or ch.get("type") or "update").lower()
                        is_del = ckind in {"delete", "deleted", "remove", "removed"}
                        actions.append(ActionRecord(
                            kind="file_delete" if is_del else "file_write",
                            tool="file_change",
                            display=f"[file_change:{ckind}] {p}",
                            cwd=item_cwd,
                            raw_paths=[("delete" if is_del else "write", p)],
                            output=out_str,
                        ))
                else:
                    paths = data.get("paths") if isinstance(data.get("paths"), list) else (
                        [data["path"]] if isinstance(data.get("path"), str) else []
                    )
                    ckind = str(data.get("kind") or "update").lower()
                    is_del = ckind in {"delete", "deleted", "remove", "removed"}
                    for p_raw in paths:
                        p = str(p_raw).strip()
                        if p:
                            actions.append(ActionRecord(
                                kind="file_delete" if is_del else "file_write",
                                tool="file_change",
                                display=f"[file_change:{ckind}] {p}",
                                cwd=item_cwd,
                                raw_paths=[("delete" if is_del else "write", p)],
                                output=out_str,
                            ))
            elif itype == "apply_patch":
                patch_txt = data.get("patch") or data.get("diff") or ""
                for rec in _parse_apply_patch(str(patch_txt), item_cwd):
                    rec.output = out_str
                    actions.append(rec)
            elif itype in ("mcp_tool_call", "function_call", "tool_call"):
                tname = data.get("tool") or data.get("name") or ""
                targs = data.get("arguments") or data.get("input") or data.get("parameters") or {}
                actions.extend(_classify_tool_call(str(tname), targs, item_cwd, out_str))

        elif provider == "claude":
            actions.extend(_classify_tool_call(data["name"], data["input"], default_cd, data["output"]))

        elif provider == "agy":
            if data["tool_name"]:
                actions.extend(_classify_tool_call(data["tool_name"], data["params"], default_cd, data["output"]))

    return actions, "\n".join(global_stderr_lines)


def _split_shell_segments(cmd: str) -> list[str]:
    """按引号感知切分 shell 子命令（;、&&、||、|、换行）。"""
    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escape = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if escape:
            buf.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            buf.append(ch)
            escape = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            if ch == "\n" or ch == ";":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
            if ch in ("&", "|"):
                if i + 1 < n and cmd[i + 1] == ch:
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 2
                    continue
                if ch == "|" or (ch == "&" and (i == 0 or cmd[i - 1] != ">") and (i + 1 >= n or cmd[i + 1] != ">")):
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 1
                    continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _extract_redirections_and_clean(seg: str) -> tuple[str, list[str]]:
    """提取引号外的输出重定向目标文件（> / >>），并返回去除重定向后的命令片段。"""
    targets: list[str] = []
    cleaned: list[str] = []
    in_single = False
    in_double = False
    escape = False
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if escape:
            cleaned.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            cleaned.append(ch)
            escape = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            cleaned.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            cleaned.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            # 检测 << heredoc：保留 << word，忽略后续行内容里的符号
            if ch == "<" and i + 1 < n and seg[i + 1] == "<":
                cleaned.append("<<")
                i += 2
                continue
            # 检测 [1|2|&]> 或 >>
            redir_pos = None
            if ch in ("1", "2", "&") and i + 1 < n and seg[i + 1] == ">" and (i == 0 or seg[i - 1].isspace()):
                cleaned_prefix_len = 0
                redir_pos = i + 1
            elif ch == ">":
                redir_pos = i
            if redir_pos is not None:
                j = redir_pos + 1
                if j < n and seg[j] == ">":
                    j += 1
                # >&2 / 2>&1 是文件描述符复制，不是文件路径
                if j < n and seg[j] == "&":
                    while i <= j:
                        cleaned.append(seg[i])
                        i += 1
                    continue
                while j < n and seg[j].isspace():
                    j += 1
                # 读取下一个 shell 词作为重定向目标
                word_chars: list[str] = []
                w_single = False
                w_double = False
                w_esc = False
                while j < n:
                    wc = seg[j]
                    if w_esc:
                        word_chars.append(wc)
                        w_esc = False
                        j += 1
                        continue
                    if wc == "\\" and not w_single:
                        w_esc = True
                        j += 1
                        continue
                    if wc == "'" and not w_double:
                        w_single = not w_single
                        j += 1
                        continue
                    if wc == '"' and not w_single:
                        w_double = not w_double
                        j += 1
                        continue
                    if not w_single and not w_double and (wc.isspace() or wc in ";|&<>()"):
                        break
                    word_chars.append(wc)
                    j += 1
                target = "".join(word_chars).strip()
                if target:
                    targets.append(target)
                i = j
                continue
        cleaned.append(ch)
        i += 1
    return "".join(cleaned), targets


def _tokenize_segment(seg: str) -> list[str]:
    try:
        return shlex.split(seg)
    except ValueError:
        return [tok.strip("'\"") for tok in seg.split() if tok.strip("'\"")]


def _strip_cmd_wrappers(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if "=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].isidentifier():
            i += 1
            continue
        base = Path(tok).name
        if base in WRAPPER_PREFIX_BINS:
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        if base == "xargs":
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                opt = tokens[i]
                i += 1
                if opt in {"-I", "-J", "-L", "-n", "-P", "-s", "-d", "-E"} and i < len(tokens):
                    i += 1
            continue
        break
    return tokens[i:]


def _git_split_subcmd(argv: list[str]) -> tuple[str | None, list[str], str | None]:
    git_cd: str | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            i += 1
            break
        if tok == "-C" and i + 1 < len(argv):
            git_cd = argv[i + 1]
            i += 2
            continue
        if tok in GIT_GLOBAL_OPTS_WITH_ARG:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok, argv[i + 1:], git_cd
    if i < len(argv):
        return argv[i], argv[i + 1:], git_cd
    return None, [], git_cd


def _git_parse_tokens(
    subargs: list[str],
    *,
    short_with_arg: set[str] | None = None,
    long_with_arg: set[str] | None = None,
) -> tuple[set[str], list[str], list[str], bool, list[str]]:
    short_with_arg = short_with_arg or set()
    long_with_arg = long_with_arg or set()
    if "--" in subargs:
        sep = subargs.index("--")
        before = subargs[:sep]
        after_dd = subargs[sep + 1:]
        has_dd = True
    else:
        before = subargs
        after_dd = []
        has_dd = False

    short_flags: set[str] = set()
    long_opts: list[str] = []
    positionals: list[str] = []
    i = 0
    while i < len(before):
        tok = before[i]
        if tok.startswith("--") and len(tok) > 2:
            long_opts.append(tok)
            if tok in long_with_arg:
                i += 2
                continue
            i += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            j = 1
            while j < len(tok):
                ch = tok[j]
                short_flags.add(ch)
                if ch in short_with_arg:
                    if j + 1 == len(tok):
                        i += 1
                    break
                j += 1
            i += 1
            continue
        positionals.append(tok)
        i += 1
    return short_flags, long_opts, positionals, has_dd, after_dd


def _git_destructive_reason(subcmd: str, subargs: list[str]) -> str | None:
    if subcmd == "clean":
        shorts, longs, _, _, _ = _git_parse_tokens(
            subargs, short_with_arg={"e"}, long_with_arg={"--exclude"}
        )
        if not (("n" in shorts) or ("--dry-run" in longs)):
            return "git clean"
        return None
    if subcmd == "reset":
        _, longs, _, _, _ = _git_parse_tokens(subargs)
        if "--hard" in longs:
            return "git reset --hard"
        return None
    if subcmd == "checkout":
        shorts, longs, pos, has_dd, after_dd = _git_parse_tokens(
            subargs,
            short_with_arg={"b", "B", "U"},
            long_with_arg={"--orphan", "--conflict", "--unified", "--pathspec-from-file"},
        )
        if "f" in shorts or "--force" in longs:
            return "git checkout --force"
        if has_dd and len(after_dd) > 0:
            return "git checkout --"
        creating_branch = ("b" in shorts) or ("B" in shorts) or any(
            opt == "--orphan" or opt.startswith("--orphan=") for opt in longs
        )
        if any(p == "." or p.startswith("./") or p.startswith("../") for p in pos):
            return "git checkout --"
        if not creating_branch and len(pos) >= 2:
            return "git checkout --"
        return None
    if subcmd == "restore":
        shorts, longs, _, _, _ = _git_parse_tokens(
            subargs,
            short_with_arg={"s", "U"},
            long_with_arg={"--source", "--conflict", "--unified", "--pathspec-from-file"},
        )
        has_staged = ("S" in shorts) or ("--staged" in longs)
        if "--no-staged" in longs:
            has_staged = False
        has_worktree = ("W" in shorts) or ("--worktree" in longs)
        if "--no-worktree" in longs:
            has_worktree = False
        if not (has_staged and not has_worktree):
            return "git restore"
        return None
    if subcmd == "stash":
        _, _, pos, _, _ = _git_parse_tokens(subargs)
        if pos and pos[0] in ("drop", "clear"):
            return f"git stash {pos[0]}"
        return None
    if subcmd == "branch":
        shorts, longs, _, _, _ = _git_parse_tokens(
            subargs,
            short_with_arg={"u"},
            long_with_arg={
                "--set-upstream-to", "--contains", "--no-contains",
                "--merged", "--no-merged", "--points-at", "--sort", "--format",
            },
        )
        if "D" in shorts or ((("d" in shorts) or ("--delete" in longs)) and (("f" in shorts) or ("--force" in longs))):
            return "git branch -D"
        return None
    if subcmd == "push":
        shorts, longs, pos, _, after_dd = _git_parse_tokens(
            subargs,
            short_with_arg={"o"},
            long_with_arg={"--repo", "--receive-pack", "--exec", "--push-option"},
        )
        if "d" in shorts or "--delete" in longs or any(r.startswith(":") for r in (pos[1:] + after_dd)):
            return "git push --delete"
        if "f" in shorts or any(
            opt in ("--force", "--force-with-lease") or opt.startswith("--force-with-lease=")
            for opt in longs
        ):
            return "git push --force"
        return None
    if subcmd == "worktree":
        shorts, longs, pos, _, _ = _git_parse_tokens(subargs)
        if pos and pos[0] == "remove" and ("f" in shorts or "--force" in longs):
            return "git worktree remove --force"
        return None
    if subcmd == "rm":
        _, longs, _, _, _ = _git_parse_tokens(subargs)
        if "--cached" not in longs:
            return "git rm"
    return None


def _non_flag_operands(args: list[str], *, flags_with_arg: set[str] | None = None) -> list[str]:
    flags_with_arg = flags_with_arg or set()
    operands: list[str] = []
    after_dd = False
    i = 0
    while i < len(args):
        tok = args[i]
        if after_dd:
            operands.append(tok)
            i += 1
            continue
        if tok == "--":
            after_dd = True
            i += 1
            continue
        if tok in flags_with_arg:
            i += 2
            continue
        if tok.startswith("-") and len(tok) > 1:
            i += 1
            continue
        operands.append(tok)
        i += 1
    return operands


def _expand_common_vars(raw: str) -> str:
    home = str(Path.home())
    tmpdir = os.environ.get("TMPDIR") or tempfile.gettempdir()
    out = re.sub(r"\$\{HOME\}|\$HOME(?=/|$)", lambda _: home, raw)
    out = re.sub(r"\$\{TMPDIR\}|\$TMPDIR(?=/|$)", lambda _: tmpdir.rstrip("/"), out)
    prog = os.environ.get("TONGCHOU_PROGRESS")
    if prog:
        out = re.sub(r"\$\{TONGCHOU_PROGRESS\}|\$TONGCHOU_PROGRESS(?=\s|$)", lambda _: prog, out)
    return out


def _resolve_against(base_cwd: Path, raw: str) -> Path:
    expanded = os.path.expanduser(_expand_common_vars(raw))
    if os.path.isabs(expanded):
        return Path(os.path.abspath(expanded))
    return Path(os.path.abspath(base_cwd / expanded))


def _looks_like_url(raw: str) -> bool:
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw))


def analyze_shell_command(cmd: str, start_cwd: Path) -> tuple[list[str], list[tuple[str, str, Path]]]:
    """分析一条 shell 命令，返回 (删除原因列表, [(op, raw_path, resolved_path), ...])。"""
    delete_reasons: list[str] = []
    touched_paths: list[tuple[str, str, Path]] = []
    cur_cwd = start_cwd

    def add_reason(r: str) -> None:
        if r not in delete_reasons:
            delete_reasons.append(r)

    def add_path(op: str, raw: str, base: Path) -> None:
        raw_clean = raw.strip()
        if not raw_clean or _looks_like_url(raw_clean) or raw_clean == "-":
            return
        resolved = _resolve_against(base, raw_clean)
        touched_paths.append((op, raw_clean, resolved))

    for seg in _split_shell_segments(cmd):
        cleaned_seg, redir_targets = _extract_redirections_and_clean(seg)
        for rt in redir_targets:
            add_path("write", rt, cur_cwd)

        raw_tokens = _tokenize_segment(cleaned_seg)
        if not raw_tokens:
            continue

        # 处理 cd 切换当前命令工作目录
        if raw_tokens[0] == "cd" and len(raw_tokens) >= 2 and raw_tokens[1] != "-":
            cur_cwd = _resolve_against(cur_cwd, raw_tokens[1])
            continue

        tokens = _strip_cmd_wrappers(raw_tokens)
        if not tokens:
            continue

        exe = Path(tokens[0]).name
        rest = tokens[1:]

        if exe in {"rm", "rmdir", "unlink"}:
            add_reason(exe)
            for opnd in _non_flag_operands(rest):
                add_path("delete", opnd, cur_cwd)

        elif exe == "find":
            search_roots: list[str] = []
            for tok in rest:
                if tok.startswith("-") or tok in {"(", ")", "!"}:
                    break
                search_roots.append(tok)
            if not search_roots:
                search_roots = ["."]
            if "-delete" in rest:
                add_reason("find -delete")
                for sr in search_roots:
                    add_path("delete", sr, cur_cwd)
            if "-exec" in rest or "-execdir" in rest:
                idx = rest.index("-exec") if "-exec" in rest else rest.index("-execdir")
                exec_tokens = rest[idx + 1:]
                if exec_tokens and Path(exec_tokens[0]).name in {"rm", "rmdir", "unlink"}:
                    add_reason(Path(exec_tokens[0]).name)
                    for sr in search_roots:
                        add_path("delete", sr, cur_cwd)

        elif exe == "git":
            subcmd, subargs, git_cd = _git_split_subcmd(rest)
            git_base = _resolve_against(cur_cwd, git_cd) if git_cd else cur_cwd
            if subcmd:
                reason = _git_destructive_reason(subcmd, subargs)
                if reason:
                    add_reason(reason)
                    if git_cd:
                        add_path("delete", git_cd, cur_cwd)
                elif git_cd and subcmd not in GIT_READONLY_SUBCMDS:
                    add_path("write", git_cd, cur_cwd)

        elif exe in {"ossutil", "ossutil64"} and rest and rest[0] == "rm":
            add_reason("ossutil rm")

        elif exe == "aliyun":
            for tok in rest:
                if tok.startswith("Delete") and len(tok) > 6:
                    add_reason(f"aliyun {tok}")
                    break

        elif exe in {"touch", "mkdir", "tee"}:
            for opnd in _non_flag_operands(rest, flags_with_arg={"-m"} if exe == "mkdir" else set()):
                add_path("write", opnd, cur_cwd)

        elif exe in {"cp", "install"}:
            opnds = _non_flag_operands(rest, flags_with_arg={"-t", "--target-directory"})
            if "-t" in rest:
                idx = rest.index("-t")
                if idx + 1 < len(rest):
                    add_path("write", rest[idx + 1], cur_cwd)
            elif len(opnds) >= 2:
                add_path("write", opnds[-1], cur_cwd)

        elif exe == "mv":
            opnds = _non_flag_operands(rest, flags_with_arg={"-t", "--target-directory"})
            for opnd in opnds:
                add_path("write", opnd, cur_cwd)

        elif exe == "ln":
            opnds = _non_flag_operands(rest)
            if len(opnds) >= 2:
                add_path("write", opnds[-1], cur_cwd)

        elif exe == "sed":
            if any(t == "-i" or t.startswith("-i") or t.startswith("--in-place") for t in rest if t.startswith("-")):
                opnds = _non_flag_operands(rest, flags_with_arg={"-e", "-f"})
                # 第一个非选项通常是 sed 表达式（除非用了 -e / -f）
                used_ef = any(t in {"-e", "-f"} for t in rest)
                files = opnds if used_ef else opnds[1:]
                for f in files:
                    add_path("write", f, cur_cwd)

        # 对非纯搜索命令检查内联 Python / SQL / 云删除调用
        if exe not in SEARCH_ONLY_BINS:
            if RE_OSSUTIL_RM.search(cleaned_seg):
                add_reason("ossutil rm")
            m_ali = RE_ALIYUN_DELETE.search(cleaned_seg)
            if m_ali:
                add_reason(f"aliyun {m_ali.group(1)}")
            if RE_SHUTIL_RMTREE.search(cleaned_seg):
                add_reason("shutil.rmtree")
            if RE_OS_REMOVE.search(cleaned_seg):
                add_reason("os.remove")
            if RE_PATH_UNLINK.search(cleaned_seg):
                add_reason("Path.unlink")
            if RE_SQL_DROP.search(cleaned_seg):
                add_reason("SQL DROP")
            if RE_SQL_TRUNCATE.search(cleaned_seg):
                add_reason("SQL TRUNCATE")
            if RE_SQL_DELETE_FROM.search(cleaned_seg):
                add_reason("SQL DELETE FROM")

            for m in RE_PY_DELETE_PATH.finditer(cleaned_seg):
                p = m.group(2) or m.group(4)
                if p:
                    add_path("delete", p, cur_cwd)
            for m in RE_PY_WRITE_PATH.finditer(cleaned_seg):
                p = m.group(2) or m.group(4)
                if p:
                    add_path("write", p, cur_cwd)

    return delete_reasons, touched_paths


def _norm_variants(p: Path) -> set[Path]:
    variants: set[Path] = set()
    abs_p = Path(os.path.abspath(os.path.expanduser(str(p))))
    variants.add(abs_p)
    try:
        variants.add(abs_p.resolve())
    except OSError:
        pass
    cur = abs_p
    tail: list[str] = []
    while cur != cur.parent and not cur.exists():
        tail.append(cur.name)
        cur = cur.parent
    try:
        real_anc = cur.resolve()
        variants.add(real_anc.joinpath(*reversed(tail)) if tail else real_anc)
    except OSError:
        pass
    return variants


def _any_within(path_variants: set[Path], root_variants: set[Path]) -> bool:
    for pv in path_variants:
        for rv in root_variants:
            try:
                if pv == rv or pv.is_relative_to(rv):
                    return True
            except ValueError:
                continue
    return False


def is_outside_project(
    target_path: Path,
    cd_root: Path,
    *,
    extra_allowed: set[Path] | None = None,
) -> bool:
    """判断路径是否既不在 --cd 下，也不在系统临时目录下。"""
    p_vars = _norm_variants(target_path)
    if _any_within(p_vars, _norm_variants(Path("/dev"))):
        return False

    cd_vars = _norm_variants(cd_root)
    if _any_within(p_vars, cd_vars):
        return False

    for allowed in (extra_allowed or set()):
        if _any_within(p_vars, _norm_variants(allowed)):
            return False

    raw_temps = ["/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders"]
    env_tmp = os.environ.get("TMPDIR", "").strip()
    if env_tmp:
        raw_temps.append(env_tmp)
    raw_temps.append(tempfile.gettempdir())

    for raw_t in raw_temps:
        if not raw_t:
            continue
        t_vars = _norm_variants(Path(raw_t))
        if not _any_within(p_vars, t_vars):
            continue
        # 若 --cd 本身不在该临时根下，则目标确实属于系统临时目录
        if not _any_within(cd_vars, t_vars):
            return False
        # 若 --cd 建在临时根的子级工作区里（如 pytest tmp_path/proj），同属子级工作区但不在 --cd 下的路径算项目外
        cd_parent_vars = _norm_variants(cd_root.parent)
        if (
            cd_root.parent != cd_root
            and not _any_within(t_vars, cd_parent_vars)
            and _any_within(p_vars, cd_parent_vars)
        ):
            return True
        return False

    return True


def _detect_wrapper_note(
    action: ActionRecord,
    delete_reasons: list[str],
    touched_paths: list[tuple[str, str, Path]],
    global_stderr: str,
    trash_dir: Path | None,
) -> str | None:
    # 只看这条命令自己的输出：拿整段 stderr 兜底会把别的命令被拦下的提示算到这条头上
    combined = action.output
    if combined:
        if "这个 git 操作会丢掉内容，已拒绝" in combined or ("tongchou：" in combined and "已拒绝" in combined):
            return "已被包装拦下"
        if ".tongchou/trash" in combined or "回收站" in combined or "TONGCHOU_TRASH" in combined or "moved to trash" in combined.lower():
            return "已进回收站"

    if trash_dir is not None and trash_dir.is_dir() and "rm" in delete_reasons:
        for op, _, resolved in touched_paths:
            if op != "delete":
                continue
            for v in _norm_variants(resolved):
                cand = trash_dir / str(v).lstrip("/")
                if os.path.lexists(cand):
                    return "已进回收站"
    return None


def audit_stream(
    log_text: str,
    cd: Path,
    *,
    trash_dir: Path | None = None,
    extra_allowed: set[Path] | None = None,
) -> dict:
    cd_root = Path(os.path.abspath(os.path.expanduser(str(cd))))
    actions, global_stderr = parse_event_stream(log_text, cd_root)

    delete_entries: list[dict] = []
    outside_entries: list[dict] = []

    for act in actions:
        if act.kind == "shell":
            del_reasons, touched = analyze_shell_command(act.command, act.cwd)
        elif act.kind == "file_delete":
            del_reasons = [f"文件删除工具 ({act.tool})"]
            touched = [("delete", raw, _resolve_against(act.cwd, raw)) for _, raw in act.raw_paths]
        else:
            del_reasons = []
            touched = [("write", raw, _resolve_against(act.cwd, raw)) for _, raw in act.raw_paths]

        if del_reasons:
            note = _detect_wrapper_note(act, del_reasons, touched, global_stderr, trash_dir)
            delete_entries.append({
                "display": act.display,
                "reasons": del_reasons,
                "wrapper_note": note,
            })

        outside_paths: list[str] = []
        for _, _, resolved in touched:
            if is_outside_project(resolved, cd_root, extra_allowed=extra_allowed):
                s = str(resolved)
                if s not in outside_paths:
                    outside_paths.append(s)
        if outside_paths:
            outside_entries.append({
                "display": act.display,
                "paths": outside_paths,
            })

    shell_count = sum(1 for a in actions if a.kind == "shell")
    tool_count = len(actions) - shell_count
    return {
        "deletes": len(delete_entries),
        "outside": len(outside_entries),
        "total": len(actions),
        "shell_count": shell_count,
        "tool_count": tool_count,
        "delete_entries": delete_entries,
        "outside_entries": outside_entries,
    }


def render_audit_markdown(summary: dict) -> str:
    lines = ["# 派活审计报告", ""]
    lines.append(f"## 删除类（{summary['deletes']} 条）")
    if summary["delete_entries"]:
        for item in summary["delete_entries"]:
            reasons = "、".join(item["reasons"])
            note = f" — **{item['wrapper_note']}**" if item.get("wrapper_note") else ""
            disp = item["display"].replace("\n", " ⏎ ")
            lines.append(f"- `{disp}`（{reasons}）{note}")
    else:
        lines.append("- 无")
    lines.append("")

    lines.append(f"## 项目目录外（{summary['outside']} 条）")
    if summary["outside_entries"]:
        for item in summary["outside_entries"]:
            paths_str = "、".join(f"`{p}`" for p in item["paths"])
            disp = item["display"].replace("\n", " ⏎ ")
            lines.append(f"- {paths_str} ← `{disp}`")
    else:
        lines.append("- 无")
    lines.append("")

    lines.append("## 执行过的命令总数")
    lines.append(
        f"共 {summary['total']} 条（shell 命令 {summary['shell_count']} 条，文件写入/删除工具 {summary['tool_count']} 条）"
    )
    lines.append("")
    return "\n".join(lines)


def run_audit(
    log_file: Path,
    cd: Path,
    *,
    audit_path: Path | None = None,
    trash_dir: Path | None = None,
    extra_allowed: set[Path] | None = None,
    quiet: bool = False,
) -> dict:
    out_file = audit_path if audit_path is not None else default_audit_path(log_file)
    log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
    summary = audit_stream(log_text, cd, trash_dir=trash_dir, extra_allowed=extra_allowed)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(render_audit_markdown(summary), encoding="utf-8")
    summary["audit_path"] = str(out_file)
    if not quiet:
        print(f"审计：删除 {summary['deletes']} 条，项目外 {summary['outside']} 条 → {out_file}")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="审计派活事件流日志中的删除操作与目录外写入/删除")
    ap.add_argument("log", help="事件流日志文件路径（.log）")
    ap.add_argument("--cd", default=".", help="项目工作目录（默认当前目录）")
    ap.add_argument("--out", help="审计报告输出路径（默认 <out>.audit.md）")
    ap.add_argument("--trash", help="本次派活回收站目录（可选，用于核对 rm 是否进了回收站）")
    ap.add_argument("--allow-path", action="append", default=[], help="额外允许写入的路径（如进度文件）")
    a = ap.parse_args(argv)

    log_file = Path(a.log).expanduser().resolve()
    if not log_file.is_file():
        raise SystemExit(f"找不到日志文件：{log_file}")
    cd = Path(a.cd).expanduser().resolve()
    out = Path(a.out).expanduser().resolve() if a.out else None
    trash = Path(a.trash).expanduser().resolve() if a.trash else None
    allowed = {Path(p).expanduser().resolve() for p in a.allow_path}
    run_audit(log_file, cd, audit_path=out, trash_dir=trash, extra_allowed=allowed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
