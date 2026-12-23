"""Anonymous diagnostic wire schema and bounded, read-only admin counts.

Keep the allowlists in this file in sync with the desktop registry at release.
This module imports no client code and never handles product or account text.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat


# Desktop core.error_codes.CODES and core.diagnostics.STAGES + PHASES.
CODES = frozenset("""
ADB-001 ADB-002 ADB-003 ADB-004 ADB-005 ADB-006 ADB-007 ADB-008 ADB-009 ADB-010 ADB-011 ADB-012
ADB-013 ADB-014 ADB-015 ADB-016 ADB-017 ADB-018 AUTH-001 AUTH-002 AUTH-003 BRAIN-001 BRAIN-002
BURN-001 BURN-002 CFG-001 CFG-002 CFG-003 DATA-001 DATA-002 DL-001 DL-002 DL-003 FILE-001
FILE-002 GEN-001 GEN-002 GEN-003 GEN-004 LOG-001 NET-001 NET-002 NET-003 NOTION-001 NOTION-002
R2-001 RPT-001 RPT-002 RPT-003 RPT-004 SET-001 SET-002 SET-003 SET-004 SET-005 SET-006 SET-007
SET-008 SET-009 SET-010 SET-011 SET-012 SET-013 SUB-001 SUB-002 SUB-003 SYS-001 VELO-001
VELO-002 VELO-003 VELO-004
""".split())
STAGES = frozenset("""
account account_tab affiliate audio caption_context captions check_again check_dialogue clean
cleanup config confirm connect coupon devices diagnostic download earnings editor find_affiliate
gallery generate_script history import import_confirm import_submit import_url initial_desktop
initial_home initial_open initial_package initial_probe initial_verify launch ledger likes_clear
likes_empty link load_products login loop media_check media_clean media_verify menu more
next_home next_launch notification notion_read notion_write poll post_check post_options
product_check product_select profile progress proof_after proof_before publish push quota
recheck reconcile render reservation reserve resume retry review review_cleanup review_guard
review_pass review_redo review_report review_save save_script script_service select_media
select_video settings_save share shorts stop_adb stop_dialog stop_precheck stop_readback
stop_settings storage submit sync_finish sync_read sync_verify sync_write title transcribe
upload validate_products worker
""".split())
OUTCOMES = frozenset(("failure", "warning", "retry", "skipped", "recovered"))
_FIELDS = frozenset(("event", "v", "ts", "mode", "error_class", "elapsed_ms", "details"))
_DETAIL_FIELDS = frozenset(("version", "stage", "outcome"))
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,5}")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])")
_MAX_BYTES = 8 * 1024 * 1024
_MAX_LINE = 4096
_MAX_GROUPS = 500


def clean_diagnostic(raw):
    """Return a new, strictly typed event or None. No extension fields allowed."""
    if type(raw) is not dict or raw.keys() != _FIELDS:
        return None
    details = raw["details"]
    if type(details) is not dict or details.keys() != _DETAIL_FIELDS:
        return None
    if (type(raw["v"]) is not int or raw["v"] != 1 or raw["mode"] is not None
            or type(raw["event"]) is not str or raw["event"] != "diagnostic"
            or type(raw["elapsed_ms"]) is not int or not 0 <= raw["elapsed_ms"] <= 10**12):
        return None
    stage, outcome, version = details["stage"], details["outcome"], details["version"]
    code, stamp = raw["error_class"], raw["ts"]
    if (type(stage) is not str or stage not in STAGES
            or type(outcome) is not str or outcome not in OUTCOMES
            or type(version) is not str or not _VERSION.fullmatch(version)
            or type(code) is not str or code not in CODES
            or type(stamp) is not str or not _STAMP.fullmatch(stamp)):
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        normalized = parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return None
    return {"event": "diagnostic", "v": 1, "ts": normalized, "mode": None,
            "error_class": code, "elapsed_ms": raw["elapsed_ms"],
            "details": {"version": version, "stage": stage, "outcome": outcome}}


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _tail(path, budget):
    """Refuse redirected files, pipes, devices and hard links before reading."""
    before = path.lstat()
    if _linked(before) or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise OSError
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0))
    try:
        current = os.fstat(fd)
        if not os.path.samestat(before, current) or current.st_nlink != 1:
            raise OSError
        start = max(0, current.st_size - budget)
        os.lseek(fd, start, os.SEEK_SET)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            chunk = stream.read(current.st_size - start)
        return chunk, start != 0, len(chunk) < current.st_size - start
    finally:
        os.close(fd)


def _unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def diagnostic_summary(directory, days=7):
    """Summarize UTC receipt files, newest first, never returning a row or an ID.

    Offline uploads are counted on receipt day. 'partial' flags limits, malformed
    diagnostics and skipped unsafe or unreadable files. Missing days are normal.
    """
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError("days must be an integer from 1 to 30")
    root = Path(directory)
    result = {"days": days, "total": 0, "partial": False, "groups": []}
    try:
        directory_info = root.lstat()
        if _linked(directory_info) or not stat.S_ISDIR(directory_info.st_mode):
            result["partial"] = True
            return result
    except FileNotFoundError:
        return result
    except OSError:
        result["partial"] = True
        return result

    groups = {}
    remaining = _MAX_BYTES
    today = datetime.now(timezone.utc).date()
    for offset in range(days):
        if remaining <= 0:
            result["partial"] = True
            break
        name = "logs-" + (today - timedelta(days=offset)).isoformat() + ".jsonl"
        try:
            chunk, cropped, short = _tail(root / name, remaining)
        except FileNotFoundError:
            continue
        except OSError:
            result["partial"] = True
            continue
        remaining -= len(chunk)
        if cropped or short:
            result["partial"] = True
        end = len(chunk)
        while end > 0:
            previous = chunk.rfind(b"\n", 0, end)
            if cropped and previous < 0:
                break
            begin, stop = previous + 1, end
            end = previous
            if stop == begin:
                continue
            if stop - begin > _MAX_LINE:
                result["partial"] = True
                continue
            try:
                row = json.loads(chunk[begin:stop].decode("utf-8"), object_pairs_hook=_unique_fields)
            except (ValueError, RecursionError):
                result["partial"] = True
                continue
            if type(row) is not dict or row.get("event") != "diagnostic":
                continue
            # The service adds this single storage field. Never use it as a grouping key.
            row.pop("install_id", None)
            clean = clean_diagnostic(row)
            if clean is None:
                result["partial"] = True
                continue
            details = clean["details"]
            key = (details["version"], details["stage"], clean["error_class"], details["outcome"])
            if key not in groups and len(groups) >= _MAX_GROUPS:
                result["partial"] = True
                remaining = 0
                break
            count, elapsed = groups.get(key, (0, 0))
            groups[key] = count + 1, elapsed + clean["elapsed_ms"]
            result["total"] += 1

    for key, (count, elapsed) in sorted(groups.items(), key=lambda pair: (-pair[1][0], pair[0])):
        version, stage, code, outcome = key
        result["groups"].append({"version": version, "stage": stage,
                                 "error_class": code, "outcome": outcome, "count": count,
                                 "avg_elapsed_ms": round(elapsed / count, 1)})
    return result
