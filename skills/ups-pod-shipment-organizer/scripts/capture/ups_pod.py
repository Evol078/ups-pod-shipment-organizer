"""本地 UPS 签收证明采集入口。只读 Excel；通过已安装的 ego 操作网页。"""
from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import math
from pathlib import Path, PureWindowsPath
import posixpath
import re
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager, ExitStack
from datetime import datetime
from zipfile import ZipFile, BadZipFile
import xml.etree.ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
BASE = SCRIPT_DIR.parent
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
TRACKING = re.compile(r"1Z[0-9A-Z]{16}\Z")


def ordered_numbers(sources, order="bottom-up"):
    """按物理行号排序；重复单号在最下方出现的位置领取一次。"""
    return sorted(sources, key=lambda n: max(sources[n]) if order == "bottom-up" else min(sources[n]),
                  reverse=order == "bottom-up")


@contextmanager
def output_lock(folder, name=".采集.lock"):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("此输出目录已有采集进程运行，请先停止另一个窗口") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def read_numbers(path: Path, sheet_name: str = "子转单号信息",
                 include_shipments: bool = False, shipment_header: str = "FBA SHIPMENT"):
    """Read tracking numbers and optionally their Shipment values from an XLSX worksheet."""
    sources, invalid, shipments = {}, [], {}
    with ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.findall(".//s:t", NS))
                      for si in root.findall("s:si", NS)]
        workbook = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = workbook.findall("s:sheets/s:sheet", NS)
        selected = [s for s in sheets if s.attrib["name"] == sheet_name]
        if not selected:
            raise ValueError(f"找不到工作表 {sheet_name}；现有表：{[s.attrib['name'] for s in sheets]}")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.attrib["Target"] for r in rels if r.attrib["Id"] == selected[0].attrib[RID])
        part = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
        tracking_column = shipment_column = None
        with z.open(part) as stream:
            for _, row in ET.iterparse(stream, events=("end",)):
                if row.tag != "{" + NS["s"] + "}row":
                    continue
                cells = {}
                rownum = int(row.attrib["r"])
                for cell in row.findall("s:c", NS):
                    col = re.match(r"[A-Z]+", cell.attrib["r"]).group()
                    value = cell.find("s:v", NS)
                    if cell.attrib.get("t") == "s" and value is not None:
                        text = shared[int(value.text)]
                    elif cell.attrib.get("t") == "inlineStr":
                        text = "".join(t.text or "" for t in cell.findall(".//s:t", NS))
                    else:
                        text = value.text if value is not None else ""
                    cells[col] = text.strip()
                if tracking_column is None:
                    tracking_columns = [c for c, v in cells.items() if v == "子转单号"]
                    shipment_columns = [c for c, v in cells.items() if v == shipment_header]
                    if len(tracking_columns) > 1 or len(shipment_columns) > 1:
                        raise ValueError("运单号或Shipment表头重复，请检查输入表")
                    if tracking_columns:
                        tracking_column = tracking_columns[0]
                        if include_shipments:
                            if not shipment_columns:
                                raise ValueError(f"找不到Shipment表头 {shipment_header}")
                            shipment_column = shipment_columns[0]
                else:
                    raw = cells.get(tracking_column, "")
                    if raw:
                        number = re.sub(r"\s+", "", raw).upper()
                        if TRACKING.fullmatch(number):
                            sources.setdefault(number, []).append(rownum)
                            if include_shipments:
                                shipments.setdefault(number, set()).add(cells.get(shipment_column, "").strip())
                        else:
                            invalid.append({"row": rownum, "value": raw})
                row.clear()
        if tracking_column is None:
            raise ValueError("未找到子转单号表头")
    if include_shipments:
        return sources, invalid, shipments
    return sources, invalid
def saved_success(folder: Path, number: str, shipment: str | None = None) -> bool:
    try:
        meta = json.loads((folder / "元数据" / f"{number}.pdf.json").read_text(encoding="utf-8"))
        if shipment is not None:
            if (meta.get("shipment") or "") != shipment:
                return False
            pdf_dir = folder / "Shipment待确认" if not shipment else folder / "Shipment" / shipment
            pdf_path = pdf_dir / f"{number}.pdf"
        else:
            pdf_path = Path(meta.get("pdf") or folder / "PDF" / f"{number}.pdf")
            if not pdf_path.is_absolute():
                pdf_path = folder / pdf_path
        folder_resolved = folder.resolve()
        pdf_resolved = pdf_path.resolve()
        if folder_resolved not in pdf_resolved.parents:
            return False
        data = pdf_resolved.read_bytes()
        return (meta.get("status") == "success" and
                meta.get("capture_version") == 3 and meta.get("format") == "pdf" and
                meta.get("tracking_number") == number and
                meta.get("proof_tracking_number") == number and
                len(data) > 1000 and data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:] and
                meta.get("sha256") == hashlib.sha256(data).hexdigest())
    except (OSError, ValueError):
        return False


def write_shipment_review(output: Path, sources: dict, shipment_values: dict) -> int:
    output.mkdir(parents=True, exist_ok=True)
    issues = []
    for number, rows in sources.items():
        values = shipment_values.get(number, set())
        value = next(iter(values), "")
        if len(values) != 1 or not safe_shipment_name(value):
            issues.append((number, ",".join(map(str, rows)), json.dumps(sorted(values), ensure_ascii=False)))
    report = output / "Shipment待确认清单.csv"
    with report.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["子转单号", "Excel来源行", "表内Shipment候选值"])
        writer.writerows(issues)
    return len(issues)


def safe_shipment_name(name: str) -> bool:
    return (bool(name) and name not in {".", ".."} and
            not re.search(r'[<>:"/\\|?*\x00-\x1f]', name) and
            not name.endswith((" ", ".")) and not PureWindowsPath(name).is_reserved())
def migrate_output(folder: Path, by_shipment: bool = False) -> int:
    """将旧布局文件分类移入子目录；先检查全部目标，避免覆盖同名文件。"""
    moves = []
    metadata = []
    if folder.exists():
        for source in folder.iterdir():
            if not source.is_file():
                continue
            if re.fullmatch(r"1Z[0-9A-Z]{16}\.pdf", source.name):
                moves.append((source, folder / "PDF" / source.name))
            elif re.fullmatch(r"1Z[0-9A-Z]{16}\.pdf\.json", source.name):
                meta = json.loads(source.read_text(encoding="utf-8"))
                moves.append((source, folder / "元数据" / source.name))
                metadata.append((folder / "元数据" / source.name, meta))
    for source, destination in moves:
        if destination.exists():
            raise ValueError(f"分类保存时发现同名文件，未覆盖：{destination}")
    if moves or not by_shipment:
        (folder / "PDF").mkdir(parents=True, exist_ok=True)
    (folder / "元数据").mkdir(parents=True, exist_ok=True)
    for source, destination in moves:
        shutil.move(str(source), str(destination))
    for destination, meta in metadata:
        if "pdf" in meta:
            meta.setdefault("original_pdf_path", meta["pdf"])
        meta["pdf"] = str((folder / "PDF" / destination.name.removesuffix(".json")).resolve())
        temporary = destination.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(destination)
    return len(moves)


def find_ego(explicit: str | None) -> Path:
    candidates = [explicit, shutil.which("ego-browser"),
                  str(Path.home() / ".local/share/ego/active_version_dir/ego-browser.exe")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate).resolve()
    raise ValueError("未找到 ego-browser。请完成 ego lite 初始化，或使用 --ego 指定程序路径")


def main(argv=None, outcome=None):
    with ExitStack() as stack:
        return _main(argv, outcome, stack)


def _main(argv, outcome, stack):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--excel", type=Path, default=BASE / "运单号批次记录表.xlsx")
    parser.add_argument("--sheet", default="子转单号信息")
    parser.add_argument("--by-shipment", action="store_true", help="保存PDF时直接写入Shipment文件夹")
    parser.add_argument("--shipment-column", default="FBA SHIPMENT")
    parser.add_argument("--output", type=Path, default=BASE / "签收证明" / "自动采集")
    parser.add_argument("--inspect", action="store_true", help="只检查Excel，不查询网站")
    parser.add_argument("--number", action="append", help="只处理指定的表内运单号，可重复")
    parser.add_argument("--order", choices=["bottom-up", "top-down"], default="bottom-up", help="默认按Excel物理行从下往上")
    parser.add_argument("--batch-timeout", type=int, default=1800, help="单批总时限秒数，默认1800；超时停止并检查ego")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--limit", type=int, default=3, help="本次最多查询数，默认3")
    group.add_argument("--all", action="store_true", help="明确选择全部待处理单号")
    parser.add_argument("--interval", type=float, default=0, help="每个查询页面两单间额外等待秒数，默认0；允许小数")
    parser.add_argument("--workers", type=int, default=6, help="独立查询页面数，默认6；允许1至8，1为串行")
    parser.add_argument("--legacy", action="store_true", help="使用保留的原版串行采集流程")
    parser.add_argument("--prefetch", action="store_true", help="实验性会话预取（实测未提速，不建议日常使用），固定一个UPS渲染页面")
    parser.add_argument("--requests", type=int, default=4, help="预取模式并行请求数，默认4；范围1至6")
    parser.add_argument("--ego", help="ego-browser程序路径")
    parser.add_argument("--current", action="store_true", help="仅保存现有页面已打开的证明")
    parser.add_argument("--space-id", type=int, help="--current对应的ego空间ID")
    args = parser.parse_args(argv)
    if args.batch_timeout < 30:
        parser.error("batch-timeout至少30秒")
    if args.limit < 1 or not math.isfinite(args.interval) or args.interval < 0:
        parser.error("limit必须大于0；interval必须是大于等于0的有限秒数")
    if not 1 <= args.workers <= 8:
        parser.error("workers必须在1至8之间")
    if not 1 <= args.requests <= 6:
        parser.error("requests必须在1至6之间")
    if args.prefetch and (args.legacy or args.current):
        parser.error("prefetch不能与legacy或current同时使用")
    if args.current and (args.space_id is None or not args.number or len(args.number) != 1):
        parser.error("--current需同时提供--space-id和一个--number")
    if args.by_shipment:
        sources, invalid, shipment_values = read_numbers(args.excel, args.sheet, True, args.shipment_column)
        shipments = {}
        shipment_errors = {}
        for number, values in shipment_values.items():
            if len(values) != 1 or not safe_shipment_name(next(iter(values), "")):
                shipment_errors[number] = sorted(values)
                shipments[number] = ""
            else:
                shipments[number] = next(iter(values))
        if args.inspect and shipment_errors:
            print(f"待确认Shipment映射 {len(shipment_errors)} 个；这些PDF将进入Shipment待确认目录", flush=True)
    else:
        sources, invalid = read_numbers(args.excel, args.sheet)
        shipments = {}
    print(f"有效来源行 {sum(map(len, sources.values()))}；唯一单号 {len(sources)}；无效值 {len(invalid)}", flush=True)
    if args.inspect:
        print(f"读取顺序：{args.order}；前3个单号及全部来源行：", [(n, sources[n]) for n in ordered_numbers(sources,args.order)[:3]])
        return 0
    selected = [re.sub(r"\s+", "", n).upper() for n in args.number] if args.number else ordered_numbers(sources,args.order)
    selected = list(dict.fromkeys(selected))
    if any(n not in sources for n in selected):
        parser.error("--number必须是所选工作表中存在的有效子转单号")
    output = args.output.resolve()
    stack.enter_context(output_lock(output))
    migrated = migrate_output(output, args.by_shipment)
    if migrated:
        print(f"已分类整理旧文件 {migrated} 个：PDF与元数据分别保存", flush=True)
    successful = {n for n in selected if saved_success(output, n, shipments.get(n) if args.by_shipment else None)}
    skipped = len(successful)
    pending = [n for n in selected if n not in successful]
    if not args.all:
        pending = pending[:args.limit]
    print(f"已有成功文件跳过 {skipped}；本次查询 {len(pending)}", flush=True)
    if not pending:
        return 0
    ego = find_ego(args.ego)
    output.mkdir(parents=True, exist_ok=True)
    shipment_review_count = write_shipment_review(output, sources, shipment_values) if args.by_shipment else 0
    if shipment_review_count:
        print(f"Shipment映射待确认 {shipment_review_count} 个，PDF将保存在Shipment待确认目录", flush=True)
    run_dir = output / "运行记录" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_dir.mkdir(parents=True)
    config = {"numbers": pending, "sources": {n: sources[n] for n in pending},
              "sheet": args.sheet, "excel": str(args.excel.resolve()),
              "output": str(output), "runDir": str(run_dir), "interval": args.interval * 1000,
              "current": args.current, "spaceId": args.space_id, "byShipment": args.by_shipment,
              "shipments": {n: shipments[n] for n in pending} if args.by_shipment else {},
              "shipmentMappings": {n: sorted(shipment_values.get(n, set())) for n in pending} if args.by_shipment else {},
              "workers": 1 if args.current or args.prefetch else args.workers,
              "prefetch": args.prefetch, "requests": args.requests}
    config["order"] = args.order
    (run_dir / "输入.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    with (run_dir / "来源行.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["工作表", "Excel行号", "子转单号"])
        writer.writerows((args.sheet, r, n) for n in pending for r in sources[n])
    if invalid:
        (run_dir / "无效单号.json").write_text(json.dumps(invalid, ensure_ascii=False, indent=2), encoding="utf-8")
    worker = (SCRIPT_DIR / ("ups_pod_worker_串行备份.mjs" if args.legacy else "ups_pod_worker.mjs")).as_uri()
    # UTF-8 module avoids PowerShell native-argument quoting and Chinese corruption.
    entry = run_dir / "entry.mjs"
    entry.write_text(f"const {{run}} = await import({json.dumps(worker)});\nawait run({json.dumps(config, ensure_ascii=False)});\n", encoding="utf-8")
    command = [str(ego), "nodejs", "-e", f"await import('{entry.as_uri()}')"]
    with (run_dir / "浏览器日志.txt").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   encoding="utf-8", errors="replace")
        expired = threading.Event()
        def timeout():
            expired.set()
            process.terminate()
        watchdog = threading.Timer(args.batch_timeout, timeout)
        watchdog.daemon = True
        watchdog.start()
        try:
            for line in process.stdout:
                log.write(line)
                log.flush()
                print(line, end="", flush=True)
            code = process.wait()
        except KeyboardInterrupt:
            process.terminate()
            process.wait(timeout=10)
            print("已停止本地进程；请在ego中检查浏览器控制状态。", file=sys.stderr)
            return 130
        finally:
            watchdog.cancel()
    if expired.is_set():
        print("单批已超时，已停止本地进程；请检查ego，未自动重试。", flush=True)
    report = run_dir / "结果.jsonl"
    rows = [json.loads(line) for line in report.read_text(encoding="utf-8").splitlines()] if report.exists() else []
    if outcome is not None:
        outcome.update(rows=rows, run_dir=str(run_dir), requested=pending, process_code=code,
                       timed_out=expired.is_set())
    with (run_dir / "结果.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = ["tracking_number", "status", "proof_tracking_number", "captured_at", "pdf", "message"]
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print("本次结果：", dict(collections.Counter(r["status"] for r in rows)))
    print("运行记录：", run_dir)
    if code or len(rows) != len(pending) or any(r["status"] != "success" for r in rows):
        print("存在未成功记录，详见结果.csv；可重跑，已保存成功项会跳过。")
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        raise SystemExit(2)
