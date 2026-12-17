"""Standalone NGINX JavaScript (njs) CLI syntax, module, and troubleshooting runner.

Standalone ``njs`` CLI executes entry scripts in script mode and rejects ES ``export``
statements (`SyntaxError: Illegal export statement`).  ``strip_njs_exports`` rewrites
top-level ``export`` directives into plain ``var`` bindings while preserving exact line
numbers, comments, strings, and identifier reference checks so ``njs <file.js>`` validates
100% of the JavaScript source code.

See https://nginx.org/en/docs/njs/cli.html for CLI flags and standalone execution details.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_IDENT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")


def _is_ident_char(ch: str) -> bool:
    return ch in _IDENT_CHARS


def _skip_ws_and_comments(code: str, idx: int) -> int:
    """Advance *idx* past whitespace, ``//`` line comments, and ``/* ... */`` block comments."""
    n = len(code)
    while idx < n:
        ch = code[idx]
        if ch in " \t\r\n":
            idx += 1
        elif code.startswith("//", idx):
            nl = code.find("\n", idx + 2)
            idx = n if nl == -1 else nl
        elif code.startswith("/*", idx):
            end = code.find("*/", idx + 2)
            idx = n if end == -1 else end + 2
        else:
            break
    return idx


def _read_identifier(code: str, idx: int) -> tuple[str, int]:
    n = len(code)
    start = idx
    while idx < n and _is_ident_char(code[idx]):
        idx += 1
    return code[start:idx], idx


def _find_matching_brace(code: str, open_idx: int) -> int:
    """Given ``code[open_idx] == '{'``, return index of the matching ``'}'`` (or ``len(code) - 1``)."""
    n = len(code)
    depth = 0
    i = open_idx
    while i < n:
        ch = code[i]
        if code.startswith("//", i):
            nl = code.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if code.startswith("/*", i):
            end = code.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if code[i] == "\\":
                    i += 2
                    continue
                if code[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n - 1


def _preserve_newlines_comment(segment: str) -> str:
    """Replace *segment* with spaces and the exact same newline characters so line numbers never shift."""
    return "".join("\n" if ch == "\n" else " " for ch in segment)


def strip_njs_exports(code: str) -> tuple[str, list[str]]:
    """Rewrite top-level ES ``export`` directives into valid standalone ``njs`` script bindings.

    Returns ``(transformed_code, discovered_static_export_names)`` with identical line numbers.
    """
    out: list[str] = []
    named_exports: list[str] = []
    n = len(code)
    i = 0
    brace_depth = 0

    while i < n:
        ch = code[i]

        # 1. Single-line comment
        if code.startswith("//", i):
            nl = code.find("\n", i + 2)
            end = n if nl == -1 else nl
            out.append(code[i:end])
            i = end
            continue

        # 2. Multi-line block comment
        if code.startswith("/*", i):
            end_c = code.find("*/", i + 2)
            end = n if end_c == -1 else end_c + 2
            out.append(code[i:end])
            i = end
            continue

        # 3. String / template literals
        if ch in ("'", '"', "`"):
            quote = ch
            start = i
            i += 1
            while i < n:
                if code[i] == "\\":
                    i += 2
                    continue
                if code[i] == quote:
                    i += 1
                    break
                i += 1
            out.append(code[start:i])
            continue

        # 4. Track brace depth
        if ch == "{":
            brace_depth += 1
            out.append(ch)
            i += 1
            continue
        if ch == "}":
            brace_depth = max(0, brace_depth - 1)
            out.append(ch)
            i += 1
            continue

        # 5. Top-level `export` keyword detection
        if (
            brace_depth == 0
            and code.startswith("export", i)
            and (i == 0 or (not _is_ident_char(code[i - 1]) and code[i - 1] != "."))
            and (i + 6 >= n or not _is_ident_char(code[i + 6]))
        ):
            after_export = _skip_ws_and_comments(code, i + 6)
            next_word, after_next_word = _read_identifier(code, after_export)

            # 5a. `export default <expr_or_decl>` -> `var __ndapi_exports = <expr_or_decl>`
            if next_word == "default":
                skipped_between = code[i:after_next_word]
                nl_pad = "\n" * skipped_between.count("\n")
                out.append(f"var __ndapi_exports ={nl_pad} ")
                i = after_next_word
                continue

            # 5b. `export [async] function|const|let|var|class <Name> ...` -> drop `export` keyword
            if next_word in ("function", "async", "const", "let", "var", "class"):
                decl_pos = after_next_word
                if next_word == "async":
                    decl_pos = _skip_ws_and_comments(code, decl_pos)
                    kw2, decl_pos = _read_identifier(code, decl_pos)
                    if kw2 != "function":
                        out.append(code[i : i + 6])
                        i += 6
                        continue
                name_pos = _skip_ws_and_comments(code, decl_pos)
                if name_pos < n and code[name_pos] == "*":
                    name_pos = _skip_ws_and_comments(code, name_pos + 1)
                decl_name, _ = _read_identifier(code, name_pos)
                if decl_name and decl_name not in named_exports:
                    named_exports.append(decl_name)
                out.append("      ")  # 6 spaces replacing 'export' -> preserves column & line numbers
                i += 6
                continue

            # 5c. `export { a, b as c } [from '...'];`
            if after_export < n and code[after_export] == "{":
                close_brace = _find_matching_brace(code, after_export)
                after_brace = _skip_ws_and_comments(code, close_brace + 1)
                maybe_from, after_from = _read_identifier(code, after_brace)
                if maybe_from == "from":
                    # Re-export from external module: blank out up to ';' or newline preserving '\n'
                    end_stmt = after_from
                    while end_stmt < n and code[end_stmt] not in (";", "\n"):
                        end_stmt += 1
                    if end_stmt < n and code[end_stmt] == ";":
                        end_stmt += 1
                    out.append(_preserve_newlines_comment(code[i:end_stmt]))
                    i = end_stmt
                    continue

                inner_raw = code[after_export + 1 : close_brace]
                pairs: list[str] = []
                for part in inner_raw.split(","):
                    cleaned_part = re.sub(r"//[^\n]*|/\*.*?\*/", "", part, flags=re.S).strip()
                    if not cleaned_part:
                        continue
                    as_match = re.match(r"^([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)$", cleaned_part)
                    if as_match:
                        local_id, exported_id = as_match.group(1), as_match.group(2)
                    else:
                        local_id = exported_id = cleaned_part
                    if re.match(r"^[A-Za-z_$][\w$]*$", local_id) and re.match(r"^[A-Za-z_$][\w$]*$", exported_id):
                        pairs.append(f"{exported_id}: {local_id}")
                        if exported_id not in named_exports:
                            named_exports.append(exported_id)

                total_nls = code[i : close_brace + 1].count("\n")
                obj_expr = "var __ndapi_named_exports = { " + ", ".join(pairs) + " }" + ("\n" * total_nls)
                out.append(obj_expr)
                i = close_brace + 1
                continue

            # 5d. `export * from '...'`
            if after_export < n and code[after_export] == "*":
                end_stmt = after_export + 1
                while end_stmt < n and code[end_stmt] not in (";", "\n"):
                    end_stmt += 1
                if end_stmt < n and code[end_stmt] == ";":
                    end_stmt += 1
                out.append(_preserve_newlines_comment(code[i:end_stmt]))
                i = end_stmt
                continue

        out.append(ch)
        i += 1

    return "".join(out), named_exports


def find_njs_binary(configured_path: str = "") -> str | None:
    """Resolve the standalone ``njs`` CLI executable from explicit config, env, or PATH."""
    explicit = (configured_path or os.getenv("NJS_BIN") or "").strip()
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        resolved_exp = shutil.which(explicit)
        if resolved_exp:
            return resolved_exp
        return None

    found = shutil.which("njs")
    if found:
        return found
    if os.path.isfile("/usr/bin/njs") and os.access("/usr/bin/njs", os.X_OK):
        return "/usr/bin/njs"
    return None


def _run_njs_cmd(
    njs_bin: str,
    args: list[str],
    cwd: str,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Invoke *njs_bin* safely without a shell; supports Python helper shims in tests on Windows."""
    cmd = [sys.executable, njs_bin, *args] if njs_bin.lower().endswith(".py") else [njs_bin, *args]
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def get_njs_version(njs_bin: str, timeout: float = 3.0) -> str | None:
    """Return the ``njs -v`` version string if available."""
    try:
        proc = _run_njs_cmd(njs_bin, ["-v"], cwd=tempfile.gettempdir(), timeout=timeout)
        ver = (proc.stdout or proc.stderr or "").strip().splitlines()
        return ver[0].strip() if ver else None
    except Exception:
        return None


def _sanitize_output(text: str, temp_dir: str, script_filename: str, display_name: str) -> str:
    if not text:
        return ""
    cleaned = text
    for variant in {
        str(Path(temp_dir) / script_filename),
        (Path(temp_dir) / script_filename).as_posix(),
        temp_dir,
        Path(temp_dir).as_posix(),
        script_filename,
    }:
        if variant:
            cleaned = cleaned.replace(variant, display_name)
    return cleaned.strip()


def check_njs_source(
    code: str,
    profile_name: str = "module",
    disassemble: bool = False,
    expression: str = "",
    njs_bin: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Validate and optionally dry-run NGINX JavaScript source via ``njs`` CLI excluding ``export`` directives."""
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", (profile_name or "module").strip()).strip("_") or "module"
    display_file = f"{safe_stem}.js"
    script_filename = f"_ndapi_check_{safe_stem}.js"
    cli_flags = [* (["-d"] if disassemble else []), display_file]
    display_cmd = " ".join(["njs", *cli_flags])

    if not (code or "").strip():
        return {
            "valid": False,
            "cli_available": bool(find_njs_binary(njs_bin or "")),
            "njs_version": None,
            "command": display_cmd,
            "exit_code": None,
            "stdout": "",
            "stderr": "JavaScript source code is empty.",
            "exports": [],
            "expression_output": "",
            "duration_ms": 0.0,
        }

    resolved_bin = find_njs_binary(njs_bin or "")
    if not resolved_bin:
        return {
            "valid": False,
            "cli_available": False,
            "njs_version": None,
            "command": display_cmd,
            "exit_code": None,
            "stdout": "",
            "stderr": (
                "The standalone 'njs' CLI binary was not found on PATH (or NJS_BIN). "
                "Install 'njs' (e.g. 'apt-get install njs' — see https://nginx.org/en/docs/njs/cli.html) "
                "or run the Web UI container image where '/usr/bin/njs' is pre-installed."
            ),
            "exports": [],
            "expression_output": "",
            "duration_ms": 0.0,
        }

    njs_ver = get_njs_version(resolved_bin)
    transformed_code, static_named_exports = strip_njs_exports(code)
    t0 = time.perf_counter()

    try:
        with tempfile.TemporaryDirectory(prefix="ndapi_njs_") as tmp_dir:
            script_path = Path(tmp_dir) / script_filename
            script_path.write_text(transformed_code, encoding="utf-8")

            run_args = [* (["-d"] if disassemble else []), str(script_path)]
            proc = _run_njs_cmd(resolved_bin, run_args, cwd=tmp_dir, timeout=timeout)

            stdout_clean = _sanitize_output(proc.stdout, tmp_dir, script_filename, display_file)
            stderr_clean = _sanitize_output(proc.stderr, tmp_dir, script_filename, display_file)
            exports: list[str] = list(static_named_exports)
            expr_output = ""
            is_valid = proc.returncode == 0

            if is_valid:
                # Inspect runtime default/named export keys without ES `import`/`export`
                probe_name = "_ndapi_probe_exports.js"
                probe_path = Path(tmp_dir) / probe_name
                static_bindings = ", ".join(f"{nm}: {nm}" for nm in static_named_exports)
                probe_footer = (
                    "\n;(function() {\n"
                    "  var __m = {};\n"
                    f"  var __st = {{ {static_bindings} }};\n"
                    "  for (var k in __st) { __m[k] = __st[k]; }\n"
                    "  if (typeof __ndapi_named_exports === 'object' && __ndapi_named_exports !== null) {\n"
                    "    var nk = Object.keys(__ndapi_named_exports);\n"
                    "    for (var i = 0; i < nk.length; i++) { __m[nk[i]] = __ndapi_named_exports[nk[i]]; }\n"
                    "  }\n"
                    "  if (typeof __ndapi_exports !== 'undefined' && __ndapi_exports !== null) {\n"
                    "    if (typeof __ndapi_exports === 'object') {\n"
                    "      var dk = Object.keys(__ndapi_exports);\n"
                    "      for (var j = 0; j < dk.length; j++) { __m[dk[j]] = __ndapi_exports[dk[j]]; }\n"
                    "    } else if (typeof __ndapi_exports === 'function' && __ndapi_exports.name) {\n"
                    "      __m[__ndapi_exports.name] = __ndapi_exports;\n"
                    "    }\n"
                    "  }\n"
                    "  console.log('__NDAPI_EXPORTS__:' + JSON.stringify(Object.keys(__m)));\n"
                    "})();\n"
                )
                probe_path.write_text(transformed_code + probe_footer, encoding="utf-8")
                probe_proc = _run_njs_cmd(resolved_bin, [str(probe_path)], cwd=tmp_dir, timeout=timeout)
                if probe_proc.returncode == 0:
                    for ln in reversed((probe_proc.stdout or "").splitlines()):
                        if ln.strip().startswith("__NDAPI_EXPORTS__:"):
                            raw_json = ln.strip().split("__NDAPI_EXPORTS__:", 1)[1]
                            try:
                                parsed_keys = json.loads(raw_json)
                                if isinstance(parsed_keys, list):
                                    exports = [str(k) for k in parsed_keys]
                            except Exception:
                                pass
                            break

                # Optional user-provided troubleshooting expression (`mod` bound to exported handlers)
                clean_expr = (expression or "").strip()
                if clean_expr:
                    eval_name = "_ndapi_eval_expr.js"
                    eval_path = Path(tmp_dir) / eval_name
                    eval_footer = (
                        "\n;(function() {\n"
                        f"  var mod = (typeof __ndapi_exports === 'object' && __ndapi_exports !== null) "
                        f"? __ndapi_exports : {{ {static_bindings} }};\n"
                        "  if (typeof __ndapi_named_exports === 'object' && __ndapi_named_exports !== null) {\n"
                        "    var nk = Object.keys(__ndapi_named_exports);\n"
                        "    for (var i = 0; i < nk.length; i++) { mod[nk[i]] = __ndapi_named_exports[nk[i]]; }\n"
                        "  }\n"
                        f"  var __res = ({clean_expr});\n"
                        "  if (__res !== undefined) {\n"
                        "    console.log('__NDAPI_EXPR__:' + (typeof __res === 'object' ? JSON.stringify(__res) : String(__res)));\n"
                        "  }\n"
                        "})();\n"
                    )
                    eval_path.write_text(transformed_code + eval_footer, encoding="utf-8")
                    eval_proc = _run_njs_cmd(resolved_bin, [str(eval_path)], cwd=tmp_dir, timeout=timeout)
                    if eval_proc.returncode != 0:
                        is_valid = False
                        raw_eval_err = _sanitize_output(
                            eval_proc.stderr or eval_proc.stdout,
                            tmp_dir,
                            eval_name,
                            "<expression>",
                        )
                        raw_eval_err = _sanitize_output(raw_eval_err, tmp_dir, script_filename, display_file)
                        stderr_clean = "\n".join(p for p in (stderr_clean, raw_eval_err) if p)
                    else:
                        out_lines: list[str] = []
                        for ln in (eval_proc.stdout or "").splitlines():
                            if ln.startswith("__NDAPI_EXPR__:"):
                                out_lines.append(ln.split("__NDAPI_EXPR__:", 1)[1])
                        expr_output = "\n".join(out_lines).strip()

            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            return {
                "valid": is_valid,
                "cli_available": True,
                "njs_version": njs_ver,
                "command": display_cmd,
                "exit_code": proc.returncode,
                "stdout": stdout_clean,
                "stderr": stderr_clean,
                "exports": exports,
                "expression_output": expr_output,
                "duration_ms": elapsed_ms,
            }
    except subprocess.TimeoutExpired:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "valid": False,
            "cli_available": True,
            "njs_version": njs_ver,
            "command": display_cmd,
            "exit_code": -1,
            "stdout": "",
            "stderr": f"njs CLI execution timed out after {timeout:.1f}s (check for infinite loops in top-level code).",
            "exports": [],
            "expression_output": "",
            "duration_ms": elapsed_ms,
        }
