"""Cargo timing, fingerprint diagnostics, and bounded report retention helpers."""
import json
import os
from pathlib import Path
import re
import shutil

CARGO_FINGERPRINT_LOG = "cargo::compiler::fingerprint=info,cargo::core::compiler::fingerprint=info"
DEFAULT_KEEP_REPORTS = 20
DEFAULT_MAX_REPORT_BYTES = 256 * 1024 * 1024

RUST_ERROR = re.compile(rb"error\[(E[0-9]{4})\]")
CLIPPY_DOC = re.compile(
    rb"rust-clippy/(?:master|stable|rust-[0-9]+\.[0-9]+(?:\.[0-9]+)?)/index\.html#([a-z_][a-z0-9_]{0,79})(?=[^a-z0-9_])"
)
CLIPPY_LINT = re.compile(rb"\bclippy::([a-z_][a-z0-9_-]{0,79})(?<![_-])(?![a-z0-9_-])")

FINGERPRINT_LINE = re.compile(
    r"^\s*\d+\.\d+s\s+(?:INFO|DEBUG|TRACE|WARN|ERROR)\s+.*?\bcargo::(?:core::)?compiler::fingerprint:\s*(.*)$"
)
FINGERPRINT_CAUSED = re.compile(r"^Caused by:\s*$")
FINGERPRINT_NOENT = re.compile(r"^\s+No such file or directory \(os error 2\)\s*$")
UNIT_DATA_RE = re.compile(r"const\s+UNIT_DATA\s*=\s*(\[.*?\]);", re.S)
FRESH_UNITS_RE = re.compile(r"<td>Fresh units:</td>\s*<td>(\d+)</td>")
DIRTY_UNITS_RE = re.compile(r"<td>Dirty units:</td>\s*<td>(\d+)</td>")
TOTAL_UNITS_RE = re.compile(r"<td>Total units:</td>\s*<td>(\d+)</td>")
TOTAL_TIME_RE = re.compile(r"<td>Total time:</td>\s*<td>([0-9]+(?:\.[0-9]+)?)s</td>")


def diagnostic_codes(chunk, found):
    """Extract allowlisted Rust compiler error codes and Clippy lint identifiers."""
    for pattern, prefix in ((RUST_ERROR, ""), (CLIPPY_DOC, "clippy::"), (CLIPPY_LINT, "clippy::")):
        for match in pattern.finditer(chunk):
            if len(found) >= 32:
                return
            code = match[1].decode("ascii")
            if prefix:
                code = code.replace("-", "_")
            found.add(prefix + code)


def classify_diagnostics(codes, stage_name, exit_code):
    """Separate failures by stage and distinguish Rust errors from Clippy lints."""
    sorted_codes = sorted(codes)
    if exit_code is None or exit_code == 0:
        return sorted_codes, None
    has_rust_error = any(re.fullmatch(r"E[0-9]{4}", code) for code in sorted_codes)
    has_clippy_lint = any(code.startswith("clippy::") for code in sorted_codes)
    if stage_name == "clippy":
        if has_rust_error and has_clippy_lint:
            kind = "rust_error_and_clippy_lint"
        elif has_rust_error:
            kind = "rust_error"
        elif has_clippy_lint:
            kind = "clippy_lint"
        else:
            kind = "command_error"
    elif stage_name in ("compile-release", "compile", "test"):
        kind = "rust_error" if has_rust_error else "command_error"
    elif stage_name == "format":
        kind = "format_diff"
    else:
        kind = "command_error"
    return sorted_codes, kind


def sanitize_dirty_detail(text, root=None, target_dir=None):
    """Shorten workspace/target paths in a fingerprint reason without leaking host paths."""
    cleaned = text.strip()
    replacements = []
    if target_dir:
        replacements.append((str(Path(target_dir).resolve()), "<target>"))
    if root:
        replacements.append((str(Path(root).resolve()), "<workspace>"))
    home = str(Path.home())
    if home:
        replacements.append((home, "<home>"))
    for prefix, token in replacements:
        if prefix and prefix != "/":
            cleaned = cleaned.replace(prefix, token)
    return cleaned[:400]


class FingerprintTracker:
    """Capture first dirty fingerprint reason and optionally filter injected CARGO_LOG lines."""

    def __init__(self, strip_injected=False, keep_trace=False, root=None, target_dir=None):
        self.strip_injected = strip_injected
        self.keep_trace = keep_trace
        self.root = root
        self.target_dir = target_dir
        self.first_dirty_reason = None
        self.first_cold_reason = None
        self.trace_lines = [] if keep_trace else None
        self._pending_error_cause = False
        self._skip_noent = False
        self._current_unit = None

    def _record_reason(self, body):
        if body.startswith("fingerprint dirty for "):
            self._current_unit = body.removeprefix("fingerprint dirty for ").split("/Build/", 1)[0].strip()
        elif body.startswith("fingerprint error for "):
            self._current_unit = body.removeprefix("fingerprint error for ").split("/Build/", 1)[0].strip()
        elif body.startswith(("dirty:", "stale:")):
            if self.first_dirty_reason is None:
                prefix = f"{self._current_unit}: " if self._current_unit else ""
                self.first_dirty_reason = sanitize_dirty_detail(prefix + body, self.root, self.target_dir)
        elif body.startswith("err:") and self.first_cold_reason is None:
            prefix = f"{self._current_unit}: " if self._current_unit else ""
            self.first_cold_reason = sanitize_dirty_detail(prefix + body, self.root, self.target_dir)

    def process_line(self, raw_line):
        """Process one stderr line (bytes including optional newline); return bytes to emit."""
        text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        match = FINGERPRINT_LINE.match(text)
        if match:
            body = match.group(1)
            self._record_reason(body)
            self._pending_error_cause = body.startswith("err:")
            self._skip_noent = False
            if self.trace_lines is not None and len(self.trace_lines) < 5000:
                self.trace_lines.append(sanitize_dirty_detail(text, self.root, self.target_dir))
            return b"" if self.strip_injected else raw_line
        if self._pending_error_cause and not text.strip():
            if self.trace_lines is not None and len(self.trace_lines) < 5000:
                self.trace_lines.append(text)
            return b"" if self.strip_injected else raw_line
        if self._pending_error_cause and FINGERPRINT_CAUSED.match(text):
            self._pending_error_cause = False
            self._skip_noent = True
            if self.trace_lines is not None and len(self.trace_lines) < 5000:
                self.trace_lines.append(text)
            return b"" if self.strip_injected else raw_line
        if self._skip_noent:
            self._skip_noent = False
            if FINGERPRINT_NOENT.match(text):
                if self.trace_lines is not None and len(self.trace_lines) < 5000:
                    self.trace_lines.append(text)
                return b"" if self.strip_injected else raw_line
        self._pending_error_cause = False
        self._skip_noent = False
        return raw_line

    def summary_reason(self):
        return self.first_dirty_reason or self.first_cold_reason


def snapshot_timings(target_dir):
    """Snapshot existing Cargo timing HTML filenames and (mtime_ns, size) before a stage."""
    if not target_dir:
        return {}
    timings_dir = Path(target_dir) / "cargo-timings"
    if not timings_dir.is_dir():
        return {}
    seen = {}
    try:
        for path in timings_dir.iterdir():
            if (path.name.startswith("cargo-timing") and path.name.endswith(".html")
                    and path.is_file() and not path.is_symlink()):
                st = path.stat()
                seen[path.name] = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    return seen


def find_timing_report(target_dir, since_epoch=None, previous=None):
    """Return the newest Cargo timing HTML created or updated during the stage."""
    if not target_dir:
        return None
    timings_dir = Path(target_dir) / "cargo-timings"
    if not timings_dir.is_dir():
        return None

    def is_fresh(path, st):
        if previous is not None:
            return previous.get(path.name) != (st.st_mtime_ns, st.st_size)
        if since_epoch is not None:
            return st.st_mtime >= since_epoch - 1.0
        return True

    candidates = []
    try:
        for path in timings_dir.glob("cargo-timing-*.html"):
            if path.is_file() and not path.is_symlink():
                st = path.stat()
                if is_fresh(path, st):
                    candidates.append((st.st_mtime_ns, path))
        if not candidates:
            fallback = timings_dir / "cargo-timing.html"
            if fallback.is_file() and not fallback.is_symlink():
                st = fallback.stat()
                if is_fresh(fallback, st):
                    candidates.append((st.st_mtime_ns, fallback))
    except OSError:
        return None
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _safe_float(value, default=0.0):
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_timings_html(html_text):
    """Extract compact unit, package, target, and phase timings from Cargo HTML."""
    def int_match(pattern):
        found = pattern.search(html_text)
        return int(found.group(1)) if found else None

    fresh = int_match(FRESH_UNITS_RE)
    dirty = int_match(DIRTY_UNITS_RE)
    total = int_match(TOTAL_UNITS_RE)
    time_match = TOTAL_TIME_RE.search(html_text)
    cargo_total_time_s = float(time_match.group(1)) if time_match else None

    units_match = UNIT_DATA_RE.search(html_text)
    units = []
    if units_match:
        try:
            parsed = json.loads(units_match.group(1))
            if isinstance(parsed, list):
                units = parsed
        except ValueError:
            units = []

    packages = sorted({u["name"] for u in units if isinstance(u, dict) and u.get("name")})
    targets = {
        (u.get("name"), u.get("version"), (u.get("target") or "").strip(), u.get("mode"))
        for u in units if isinstance(u, dict) and u.get("name")
    }
    section_totals = {}
    slowest = []
    for unit in units:
        if not isinstance(unit, dict):
            continue
        sections = unit.get("sections") or []
        unit_sections = {}
        if isinstance(sections, list):
            for entry in sections:
                if isinstance(entry, list) and len(entry) == 2 and isinstance(entry[1], dict):
                    sec_name, bounds = entry[0], entry[1]
                    sec_dur = max(0.0, _safe_float(bounds.get("end")) - _safe_float(bounds.get("start")))
                    section_totals[sec_name] = round(section_totals.get(sec_name, 0.0) + sec_dur, 4)
                    unit_sections[sec_name] = round(sec_dur, 4)
        slowest.append({
            "name": unit.get("name"),
            "version": unit.get("version"),
            "target": (unit.get("target") or "").strip() or "lib",
            "mode": unit.get("mode"),
            "start_s": unit.get("start"),
            "duration_s": unit.get("duration"),
            **({"sections": unit_sections} if unit_sections else {}),
        })
    slowest.sort(key=lambda item: _safe_float(item.get("duration_s")), reverse=True)
    return {
        "fresh_units": fresh,
        "dirty_units": dirty if dirty is not None else (len(units) if units_match else None),
        "total_units": total,
        "cargo_total_time_s": cargo_total_time_s,
        "compiled_units": len(units) if units_match else None,
        "compiled_packages": packages,
        "compiled_package_count": len(packages) if units_match else None,
        "compiled_target_count": len(targets) if units_match else None,
        "section_totals_s": section_totals or None,
        "slowest_units": slowest[:10],
    }


def _env_int(name, default):
    value = os.environ.get(name, "")
    return int(value) if value.isascii() and value.isdecimal() and int(value) > 0 else default


def prune_reports(reports_dir, keep_runs=None, max_bytes=None, preserve_run_id=None):
    """Bound report retention independently of ordinary job log retention."""
    reports_dir = Path(reports_dir)
    if not reports_dir.is_dir():
        return
    keep_runs = keep_runs if keep_runs is not None else _env_int("BILIBI_BUILD_HISTORY_KEEP_REPORTS", DEFAULT_KEEP_REPORTS)
    max_bytes = max_bytes if max_bytes is not None else _env_int("BILIBI_BUILD_HISTORY_MAX_REPORT_BYTES", DEFAULT_MAX_REPORT_BYTES)
    entries = []
    for folder in reports_dir.iterdir():
        if not folder.is_dir() or folder.is_symlink():
            continue
        try:
            mtime = folder.stat().st_mtime
            size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file() and not f.is_symlink())
        except OSError:
            continue
        entries.append((mtime, size, folder))
    # Newest first.
    entries.sort(key=lambda item: item[0], reverse=True)
    kept_bytes = 0
    for idx, (_mtime, size, folder) in enumerate(entries):
        if folder.name == preserve_run_id:
            kept_bytes += size
            continue
        if idx < keep_runs and kept_bytes + size <= max_bytes:
            kept_bytes += size
            continue
        shutil.rmtree(folder, ignore_errors=True)


def save_report_and_trace(reports_dir, run_id, stage_name, timing_html_path=None, trace_lines=None):
    """Persist timing HTML and optional trace log on disk under a bounded report store."""
    if not run_id or not reports_dir:
        return None, None
    report_rel = None
    trace_rel = None
    try:
        run_dir = Path(reports_dir) / run_id
        if timing_html_path and Path(timing_html_path).is_file():
            run_dir.mkdir(parents=True, exist_ok=True)
            dest = run_dir / f"{stage_name}.html"
            shutil.copy2(timing_html_path, dest)
            report_rel = f"{run_id}/{stage_name}.html"
        if trace_lines:
            run_dir.mkdir(parents=True, exist_ok=True)
            dest = run_dir / f"{stage_name}.trace.log"
            dest.write_text("\n".join(trace_lines) + "\n", encoding="utf-8")
            trace_rel = f"{run_id}/{stage_name}.trace.log"
        prune_reports(reports_dir, preserve_run_id=run_id)
    except OSError:
        pass
    return report_rel, trace_rel
