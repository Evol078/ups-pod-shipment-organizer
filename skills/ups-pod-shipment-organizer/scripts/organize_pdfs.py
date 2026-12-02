#!/usr/bin/env python3
"""Copy UPS POD PDFs into Shipment folders using an Excel tracking-number map."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath
from typing import Iterable

try:
    from openpyxl import load_workbook
except ImportError as exc:
    raise SystemExit("Missing dependency: openpyxl. Install it in the Python environment used by the agent.") from exc

DEFAULT_TRACKING_HEADERS = ("子转单号", "tracking number", "tracking_number", "tracking")
DEFAULT_SHIPMENT_HEADERS = ("fba shipment", "shipment", "fba_shipment")
INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def clean(value: object) -> str:
    return str(value or "").strip()


def normalized(value: object) -> str:
    return clean(value).upper()


def header_key(value: object) -> str:
    return re.sub(r"[\s_-]+", " ", normalized(value)).strip().lower()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_shipment_name(name: str) -> bool:
    return bool(name) and name not in {".", ".."} and not INVALID_NAME_RE.search(name) and not name.endswith((" ", ".")) and not PureWindowsPath(name).is_reserved()


def find_column(headers: list[object], requested: str | None, candidates: tuple[str, ...]) -> int:
    keys = [header_key(value) for value in headers]
    if requested:
        requested_key = header_key(requested)
        if requested_key not in keys:
            raise ValueError(f"Column not found: {requested}")
        return keys.index(requested_key)
    for candidate in candidates:
        key = header_key(candidate)
        if key in keys:
            return keys.index(key)
    raise ValueError(f"Could not find a required column. Headers: {headers}")


def read_mapping(workbook_path: Path, sheet: str | None, tracking_column: str | None, shipment_column: str | None):
    book = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        worksheet = book[sheet] if sheet else book.active
        rows = worksheet.iter_rows(values_only=True)
        headers = list(next(rows, ()))
        tracking_index = find_column(headers, tracking_column, DEFAULT_TRACKING_HEADERS)
        shipment_index = find_column(headers, shipment_column, DEFAULT_SHIPMENT_HEADERS)
        mapping: dict[str, set[str]] = defaultdict(set)
        row_count = 0
        for row in rows:
            row_count += 1
            tracking = normalized(row[tracking_index] if tracking_index < len(row) else "")
            shipment = clean(row[shipment_index] if shipment_index < len(row) else "")
            if tracking:
                mapping[tracking].add(shipment)
        return worksheet.title, headers, mapping, row_count
    finally:
        book.close()


def iter_pdfs(pdf_dir: Path, recursive: bool) -> Iterable[Path]:
    paths = pdf_dir.rglob("*.pdf") if recursive else pdf_dir.glob("*.pdf")
    return sorted(path for path in paths if path.is_file())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--pdf-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sheet")
    parser.add_argument("--tracking-column")
    parser.add_argument("--shipment-column")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--recursive", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    workbook = args.workbook.resolve()
    pdf_dir = args.pdf_dir.resolve()
    output_dir = args.output_dir.resolve()
    if not workbook.is_file():
        raise ValueError(f"Workbook does not exist: {workbook}")
    if not pdf_dir.is_dir():
        raise ValueError(f"PDF directory does not exist: {pdf_dir}")
    if output_dir.exists():
        raise ValueError(f"Output directory already exists. Choose a new directory: {output_dir}")
    if output_dir == pdf_dir or output_dir in pdf_dir.parents or pdf_dir in output_dir.parents:
        raise ValueError("Output directory and source PDF directory must be separate.")

    sheet, headers, mapping, workbook_rows = read_mapping(workbook, args.sheet, args.tracking_column, args.shipment_column)
    files = list(iter_pdfs(pdf_dir, args.recursive))
    conflicts: dict[str, list[str]] = {}
    unmatched: list[str] = []
    invalid: dict[str, str] = {}
    jobs: list[tuple[Path, str]] = []
    for source in files:
        tracking = normalized(source.stem)
        values = mapping.get(tracking, set())
        if len(values) != 1:
            if not values:
                unmatched.append(source.name)
            else:
                conflicts[tracking] = sorted(values)
            continue
        shipment = next(iter(values))
        if not safe_shipment_name(shipment):
            invalid[tracking] = shipment
            continue
        jobs.append((source, shipment))

    shipment_counts = Counter(shipment for _, shipment in jobs)
    report_path = (args.report or output_dir.parent / f"{output_dir.name}-整理报告.json").resolve()
    report = {
        "workbook": str(workbook),
        "sheet": sheet,
        "headers": headers,
        "workbook_rows": workbook_rows,
        "pdf_dir": str(pdf_dir),
        "output_dir": str(output_dir),
        "source_pdf_count": len(files),
        "matched_pdf_count": len(jobs),
        "shipment_folder_count": len(shipment_counts),
        "shipment_counts": dict(sorted(shipment_counts.items())),
        "unmatched_files": sorted(unmatched),
        "mapping_conflicts": conflicts,
        "invalid_shipment_names": invalid,
        "copied_pdf_count": 0,
        "verified_pdf_count": 0,
    }
    print(json.dumps({k: report[k] for k in ("source_pdf_count", "matched_pdf_count", "shipment_folder_count")}, ensure_ascii=False))
    if unmatched or conflicts or invalid:
        print(f"Exceptions: unmatched={len(unmatched)}, conflicts={len(conflicts)}, invalid_names={len(invalid)}")
    if args.dry_run:
        report["dry_run"] = True
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    if unmatched or conflicts or invalid:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        raise ValueError(f"Exceptions found. Review report before copying: {report_path}")

    staging = output_dir.with_name(output_dir.name + ".整理中")
    if staging.exists():
        raise ValueError(f"Staging directory already exists. Remove or inspect it first: {staging}")
    try:
        for shipment in shipment_counts:
            (staging / shipment).mkdir(parents=True, exist_ok=False)
        for source, shipment in jobs:
            shutil.copy2(source, staging / shipment / source.name)
        for source, shipment in jobs:
            destination = staging / shipment / source.name
            if source.stat().st_size != destination.stat().st_size or sha256(source) != sha256(destination):
                raise ValueError(f"Verification failed: {source.name}")
            report["verified_pdf_count"] += 1
        staging.rename(output_dir)
        report["copied_pdf_count"] = len(jobs)
        report["dry_run"] = False
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Completed: {output_dir}")
        print(f"Report: {report_path}")
        return 0
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2)
