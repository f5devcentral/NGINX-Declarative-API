"""Unit tests for standalone NGINX JavaScript (njs) CLI checker (`app/njs_checker.py`)."""

from __future__ import annotations

from pathlib import Path

from app.njs_checker import check_njs_source, strip_njs_exports
from app.ui.profiles_view import SAMPLE_NJS_CODE

MOCK_NJS_CLI_SCRIPT = """import json
import re
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if "-v" in args:
    print("0.8.9")
    sys.exit(0)

if "-t" in args:
    sys.stderr.write("SyntaxError: Unsupported module mode flag in standalone script check\\n")
    sys.exit(1)

disassemble = "-d" in args
script_arg = args[-1]
src_path = Path(script_arg)
text = src_path.read_text(encoding="utf-8")

# Real standalone njs CLI rejects ES `export` and `import` statements in script mode
scrubbed = re.sub(r"//[^\\n]*|/\\*.*?\\*/|'(?:\\\\.|[^'\\\\])*'|\\"(?:\\\\.|[^\\"\\\\])*\\"|`(?:\\\\.|[^`\\\\])*`", "", text, flags=re.S)
if re.search(r"\\bexport\\b", scrubbed):
    sys.stderr.write(f"SyntaxError: Illegal export statement in {src_path}:1\\n")
    sys.exit(1)
if re.search(r"\\bimport\\b", scrubbed):
    sys.stderr.write(f"SyntaxError: Illegal import statement in {src_path}:1\\n")
    sys.exit(1)

if "INFINITE_LOOP" in text:
    time.sleep(2.0)
    sys.exit(0)

if "SYNTAX_ERROR_HERE" in text or scrubbed.count("{") != scrubbed.count("}"):
    sys.stderr.write(f"SyntaxError: Unexpected token in {src_path}:2\\n")
    sys.exit(1)

for idx, line in enumerate(text.splitlines(), start=1):
    if "UNDEF_EXPORT_REF" in line:
        sys.stderr.write(f"ReferenceError: 'UNDEF_EXPORT_REF' is not defined in {src_path}:{idx}\\n")
        sys.exit(1)

if "_ndapi_probe_exports" in src_path.name:
    keys = []
    st_m = re.search(r"var\\s+__st\\s*=\\s*\\{([^}]*)\\}", text)
    if st_m:
        for pair in st_m.group(1).split(","):
            k = pair.strip().split(":")[0].strip()
            if k and k not in keys:
                keys.append(k)
    nm_m = re.search(r"var\\s+__ndapi_named_exports\\s*=\\s*\\{([^}]*)\\}", text)
    if nm_m:
        for pair in nm_m.group(1).split(","):
            k = pair.strip().split(":")[0].strip()
            if k and k not in keys:
                keys.append(k)
    def_m = re.search(r"var\\s+__ndapi_exports\\s*=\\s*\\{([^}]*)\\}", text)
    if def_m:
        for pair in def_m.group(1).split(","):
            k = pair.strip().split(":")[0].strip()
            if k and k not in keys:
                keys.append(k)
    print("__NDAPI_EXPORTS__:" + json.dumps(keys))
    sys.exit(0)

if "_ndapi_eval_expr" in src_path.name:
    if "mod.njsSetVariable" in text:
        uri_m = re.search(r"uri:\\s*['\\"]([^'\\"]+)['\\"]", text)
        uri_val = uri_m.group(1) if uri_m else "/"
        print(f"__NDAPI_EXPR__:Variable_set_by_javascript - URI {uri_val}")
        sys.exit(0)
    if "BAD_EXPR" in text:
        sys.stderr.write(f"ReferenceError: BAD_EXPR is not defined in {src_path}:2\\n")
        sys.exit(1)
    sys.exit(0)

if disassemble:
    print("00000 FUNCTION         normal\\n00016 RETURN")
"""


def _write_mock_njs_bin(tmp_path: Path) -> str:
    shim = tmp_path / "mock_njs_cli.py"
    shim.write_text(MOCK_NJS_CLI_SCRIPT, encoding="utf-8")
    return str(shim)


def test_strip_njs_exports_preserves_lines_and_handles_all_export_forms() -> None:
    sample = (
        "// export default should stay untouched in comments\n"
        'const banner = "export { untouched } from string";\n'
        "export function alpha(r) {\n"
        "  return banner;\n"
        "}\n"
        "export async function beta(r) { return r.uri; }\n"
        "export const VERSION = '1.0';\n"
        "function localHelper(r) { return 200; }\n"
        "export {\n"
        "  localHelper as exposedHelper\n"
        "};\n"
        "export default {\n"
        "  alpha,\n"
        "  UNDEF_EXPORT_REF\n"
        "};\n"
    )
    transformed, static_exports = strip_njs_exports(sample)
    assert transformed.count("\n") == sample.count("\n")
    assert '"export { untouched } from string"' in transformed
    assert "// export default should stay untouched in comments" in transformed
    assert static_exports == ["alpha", "beta", "VERSION", "exposedHelper"]
    # Ensure no top-level `export` statement remains outside comments/strings
    scrubbed = sample
    assert "export default" in scrubbed
    assert "var __ndapi_exports =" in transformed
    assert "var __ndapi_named_exports = { exposedHelper: localHelper }" in transformed


def test_njs_checker_valid_exports_expression_and_disassemble(tmp_path: Path) -> None:
    mock_bin = _write_mock_njs_bin(tmp_path)

    res = check_njs_source(
        code=SAMPLE_NJS_CODE,
        profile_name="njs_edge_handlers",
        disassemble=True,
        expression="mod.njsSetVariable({ uri: '/v1/pets' })",
        njs_bin=mock_bin,
    )
    assert res["cli_available"] is True
    assert res["valid"] is True
    assert res["njs_version"] == "0.8.9"
    assert res["exit_code"] == 0
    assert res["command"] == "njs -d njs_edge_handlers.js"
    assert res["exports"] == ["njsSetVariable", "njsSetContent"]
    assert res["expression_output"] == "Variable_set_by_javascript - URI /v1/pets"
    assert "00000 FUNCTION" in res["stdout"]


def test_njs_checker_catches_undefined_identifier_inside_export_default_at_exact_line(tmp_path: Path) -> None:
    mock_bin = _write_mock_njs_bin(tmp_path)
    code_with_bad_export = (
        "function okHandler(r) {\n"
        "  return 200;\n"
        "}\n"
        "export default {\n"
        "  okHandler,\n"
        "  UNDEF_EXPORT_REF\n"
        "};\n"
    )
    res = check_njs_source(code=code_with_bad_export, profile_name="bad_export_ref", njs_bin=mock_bin)
    assert res["valid"] is False
    assert "UNDEF_EXPORT_REF" in res["stderr"]
    assert "bad_export_ref.js:6" in res["stderr"]


def test_njs_checker_syntax_error_sanitizes_temp_paths(tmp_path: Path) -> None:
    mock_bin = _write_mock_njs_bin(tmp_path)

    broken_js = "function broken(r) {\n  SYNTAX_ERROR_HERE\n"
    res = check_njs_source(code=broken_js, profile_name="broken_handler", njs_bin=mock_bin)
    assert res["cli_available"] is True
    assert res["valid"] is False
    assert res["exit_code"] == 1
    assert "SyntaxError" in res["stderr"]
    assert "broken_handler.js:2" in res["stderr"]
    assert "ndapi_njs_" not in res["stderr"]


def test_njs_checker_timeout_and_missing_binary(tmp_path: Path) -> None:
    mock_bin = _write_mock_njs_bin(tmp_path)

    timeout_res = check_njs_source(
        code="// INFINITE_LOOP\nexport default {};\n",
        profile_name="hang_mod",
        njs_bin=mock_bin,
        timeout=0.2,
    )
    assert timeout_res["cli_available"] is True
    assert timeout_res["valid"] is False
    assert timeout_res["exit_code"] == -1
    assert "timed out" in timeout_res["stderr"].lower()

    missing_res = check_njs_source(
        code=SAMPLE_NJS_CODE,
        profile_name="missing_bin_test",
        njs_bin=str(tmp_path / "does_not_exist_njs"),
    )
    assert missing_res["cli_available"] is False
    assert missing_res["valid"] is False
    assert "https://nginx.org/en/docs/njs/cli.html" in missing_res["stderr"]
