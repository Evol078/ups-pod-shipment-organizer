"""分批长期运行：从Excel底部领取，保存成功项，暂缓无证明项，异常停机。"""
from __future__ import annotations
import argparse
import csv
import json
from pathlib import Path
import shutil
import sys
import time
from datetime import datetime
import ups_pod as pod

DEFERRED = {"not_found", "not_delivered", "pod_unavailable", "number_mismatch",
            "query_unavailable", "query_page_unrecognized", "no_pod_or_timeout"}
TEMPORARY = {"query_unavailable", "query_page_unrecognized", "no_pod_or_timeout"}

SHIPMENT_DEFERRED = {
    **dict.fromkeys(("delayed", "on the way", "on the way: delayed", "label created",
                     "out for delivery", "we have your package", "unable to deliver",
                     "returning to sender"), "not_delivered"),
    **dict.fromkeys(("claim issued", "investigation opened"), "pod_unavailable"),
}


def reclassify_deferred(state):
    """仅纠正已保存明确物流状态的旧超时项；不访问浏览器、不重置次数。"""
    changed = 0
    for item in state["deferred"].values():
        shipment = item.get("shipment_status", "")
        status = SHIPMENT_DEFERRED.get(shipment.strip().casefold())
        if item["status"] in TEMPORARY and status:
            item["previous_status"] = item["status"]
            item["status"] = status
            item["message"] = f"已按保存的UPS物流状态重新分类：{shipment}；暂缓补采，原采集时间与次数保留"
            changed += 1
    return changed


def write_deferred_csv(output, state):
    with (output / "待补采.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["子转单号", "状态", "记录时间", "原因"])
        writer.writerows((n, v["status"], v.get("at"), v.get("message", ""))
                         for n, v in state["deferred"].items())


def save_state(path, state):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def pending_numbers(sources, output, deferred, shipments=None):
    return [n for n in pod.ordered_numbers(sources)
            if n not in deferred and not pod.saved_success(output, n, shipments.get(n) if shipments else None)]

def record_batch(state, rows):
    for row in rows:
        n, status = row["tracking_number"], row["status"]
        if status in DEFERRED:
            attempts = state["deferred"].get(n, {}).get("attempts", 0) + 1
            state["deferred"][n] = {"status": status, "at": row.get("captured_at")}
            state["deferred"][n]["attempts"] = attempts
            state["deferred"][n]["message"] = row.get("message", "")
            if row.get("shipment_status"):
                state["deferred"][n]["shipment_status"] = row["shipment_status"]
        elif status == "success":
            state["deferred"].pop(n, None)


def must_stop(outcome, code):
    rows = outcome.get("rows", [])
    return (code not in (0, 2) or outcome.get("timed_out", False) or
            outcome.get("process_code", 0) != 0 or
            len(rows) != len(outcome.get("requested", [])) or
            any(r["status"] not in DEFERRED | {"success"} for r in rows))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--excel", type=Path, default=pod.BASE / "运单号批次记录表.xlsx")
    p.add_argument("--output", type=Path, default=pod.BASE / "签收证明" / "自动采集")
    p.add_argument("--sheet", default="子转单号信息")
    p.add_argument("--by-shipment", action="store_true", help="采集成功后直接保存到Shipment文件夹")
    p.add_argument("--shipment-column", default="FBA SHIPMENT")
    p.add_argument("--batch-size", type=int, default=100)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--batch-timeout", type=int, default=10800)
    p.add_argument("--review-rounds", type=int, default=2, choices=range(0, 4),
                   help="主队列完成后临时失败项的额外补采次数，默认2，进度跨重启保留")
    p.add_argument("--retry-failed", action="store_true", help="开始一轮补采：允许重新领取此前暂缓的号码")
    p.add_argument("--persistent-retry", action="store_true", help="仅UPS临时服务错误持续退避重试；未知页面仍受review-rounds限制")
    p.add_argument("--max-batches", type=int, help="只执行指定批数，用于小批量验证")
    p.add_argument("--ego")
    p.add_argument("--space-id", type=int, help="复用指定ego空间继续采集")
    p.add_argument("--stop", action="store_true", help="请求正在运行的采集在当前批结束后停止")
    args = p.parse_args(argv)
    if not 1 <= args.batch_size <= 500 or not 1 <= args.workers <= 8 or args.batch_timeout < 30:
        p.error("batch-size范围1至500；workers范围1至8；batch-timeout至少30秒")
    if args.max_batches is not None and args.max_batches < 1:
        p.error("max-batches必须为正数")
    output = args.output.resolve()
    if args.stop:
        output.mkdir(parents=True, exist_ok=True)
        (output / "停止采集.txt").write_text("请在批次结束后停止\n", encoding="utf-8")
        print("已请求停止；当前批完成后停止。下次续跑前删除输出目录的停止采集.txt。")
        return 0
    with pod.output_lock(output, ".长期运行.lock"):
        pod.migrate_output(output, args.by_shipment)
        if args.by_shipment:
            sources, invalid, shipment_values = pod.read_numbers(args.excel, args.sheet, True, args.shipment_column)
            shipments = {}
            shipment_errors = {}
            for number in sources:
                values = shipment_values.get(number, set())
                if len(values) != 1 or not pod.safe_shipment_name(next(iter(values), "")):
                    shipment_errors[number] = sorted(values)
                    shipments[number] = ""
                else:
                    shipments[number] = next(iter(values))
            pod.write_shipment_review(output, sources, shipment_values)
            if shipment_errors:
                print(f"Shipment映射待确认 {len(shipment_errors)} 个，PDF将保存在Shipment待确认目录", flush=True)
        else:
            sources, invalid = pod.read_numbers(args.excel, args.sheet)
            shipments = {}
        state_path = output / "长期进度.json"
        identity = {"sheet": args.sheet, "column": "子转单号", "order": "bottom-up"}
        if args.by_shipment:
            identity.update(by_shipment=True, shipment_column=args.shipment_column)
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"identity": identity, "deferred": {}}
        if state.get("identity") != identity:
            raise ValueError("长期进度与工作表不匹配，请使用独立输出目录")
        changed = reclassify_deferred(state)
        if changed:
            print(f"已按保存的物流状态纠正{changed}个旧超时项；不重新查询这些号码", flush=True)
        # Keep failed attempts deferred until the explicit review pass.
        if args.retry_failed:
            state["deferred"] = {}
        save_state(state_path, state)
        write_deferred_csv(output, state)
        queue = pending_numbers(sources, output, state["deferred"], shipments)
        print(f"从下往上；待处理{len(queue)}；暂缓{len(state['deferred'])}；无效值{len(invalid)}", flush=True)
        batches = 0
        offset = 0
        while True:
            if offset >= len(queue):
                retry = {n for n, v in state["deferred"].items()
                         if v["status"] in TEMPORARY and
                         ((args.persistent_retry and v["status"] == "query_unavailable") or
                          v.get("attempts", 1) < 1 + args.review_rounds)}
                queue = [n for n in pod.ordered_numbers(sources)
                         if n in retry and not pod.saved_success(output, n, shipments.get(n) if shipments else None)]
                offset = 0
                if not queue:
                    break
                if args.persistent_retry:
                    max_attempts = max((state["deferred"].get(n, {}).get("attempts", 1) for n in queue), default=1)
                    delay = min(300, 60 * (2 ** min(max_attempts - 1, 2)))
                    print(f"检测到 UPS/网络临时失败；等待 {delay} 秒后继续补采，成功后自动恢复", flush=True)
                    for _ in range(delay):
                        if (output / "停止采集.txt").exists():
                            print("发现停止采集.txt，已停止长期重试", flush=True)
                            return 0
                        time.sleep(1)
                print(f"主队列已结束，开始补采临时失败项：{len(queue)}单", flush=True)
            if (output / "停止采集.txt").exists():
                print("发现停止采集.txt，已在批次边界停止；下次启动前移走此文件。")
                return 0
            if shutil.disk_usage(output).free < 1024 ** 3:
                raise ValueError("输出盘可用空间不足1GB，已停止；清理空间后重启续跑")
            chunk = queue[offset:offset + args.batch_size]
            print(f"\n批次{batches+1}：本轮队列{offset+1}至{offset+len(chunk)}/{len(queue)}", flush=True)
            cli = ["--excel", str(args.excel.resolve()), "--sheet", args.sheet, "--output", str(output),
                   "--all", "--workers", str(args.workers), "--interval", "0", "--batch-timeout", str(args.batch_timeout)]
            if args.by_shipment:
                cli += ["--by-shipment", "--shipment-column", args.shipment_column]
            if args.ego:
                cli += ["--ego", args.ego]
            if args.space_id is not None:
                cli += ["--space-id", str(args.space_id)]
            for n in chunk:
                cli += ["--number", n]
            outcome = {}
            code = pod.main(cli, outcome)
            record_batch(state, outcome.get("rows", []))
            state.update(updated_at=datetime.now().isoformat(), last_run=outcome.get("run_dir"))
            save_state(state_path, state)
            write_deferred_csv(output, state)
            if must_stop(outcome, code):
                print("本批遇到访问限制、浏览器异常、中断或记录不完整，已停止。请检查ego和运行记录后再启动；未自动重试。")
                return code if code not in (0, 2) else 2
            batches += 1
            offset += len(chunk)
            if args.max_batches and batches >= args.max_batches:
                print("已达到指定批数；再次启动将自动续跑。")
                return 0
        print(f"本轮可领取号码已处理完毕；暂缓{len(state['deferred'])}个，详见待补采.csv。")
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("已停止，成功PDF保留；重启可续跑。")
        raise SystemExit(130)
    except (OSError, ValueError, pod.BadZipFile, pod.ET.ParseError) as exc:
        print(f"已停止：{exc}", file=sys.stderr)
        raise SystemExit(2)
