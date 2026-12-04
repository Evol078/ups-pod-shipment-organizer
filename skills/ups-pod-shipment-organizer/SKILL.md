---
name: ups-pod-shipment-organizer
description: Run the complete UPS proof-of-delivery workflow from a tracking workbook through EGO Lite capture and Shipment filing. Use when a user asks to collect UPS delivery proofs, organize them by Shipment, or both.
---

# UPS POD collection and Shipment filing

This skill covers the full workflow from the original tracking workbook through UPS proof capture and Shipment folders.

## First run and local files

- A fresh installation supplies the skill and scripts. Collection history lives in the output directory, including PDFs, matching metadata, and long-run state. If the user wants to resume on a new machine, use a copy of that whole directory.
- When the user asks to collect from an attached .xlsx, locate the actual attachment on disk. Copy it into an input folder under a persistent local working directory outside the skill and any Git checkout. Use the user’s chosen location, or choose a writable location under their home directory and report it. Keep the original intact and save each new attachment under a distinct filename. If the attachment is inaccessible to the local runner, ask for its saved local path. An explicitly supplied stable local path can be used directly.
- Use the selected .xlsx and the intended output directory as explicit arguments. For a fresh collection, create an empty output directory. To continue an existing collection, reuse its output directory and matching settings. Inspect the sheet and headers. The tracking header is 子转单号, the usual worksheet is 子转单号信息, and the default Shipment header is FBA SHIPMENT. Preserve the exact Shipment values.

## EGO Lite preflight

- Before a live collection, tell the user that EGO Lite is installed separately and check for Python 3.10+ and a working `ego-browser` on the local machine. Keep the four collector files in `scripts/capture/` together. The optional organizer for older flat collections uses openpyxl.
- If the ego-browser skill is installed, read it and follow its installation or troubleshooting reference as applicable. Always run `ego-browser skill` before browser operations. If the CLI or its usage guide is unavailable, read [EGO setup guidance](references/operation.md#ego-lite-installation) and walk the user through the steps in the current conversation. After they finish installation and first-run setup, recheck the runtime and resume the original task.
- Use the initialized EGO Lite session for UPS. If login, CAPTCHA, human verification, or browser handoff appears, have the user complete that step in EGO Lite, then verify access before resuming.

## Capture UPS proofs

Use explicit workbook, worksheet, and output paths. Never use the skill installation directory for business data.

First run ups_pod.py with --inspect --by-shipment to check the tracking and Shipment mappings. Then capture a small sample of valid workbook tracking numbers with one worker. For example, run python scripts/capture/ups_pod.py --excel "PATH_TO_WORKBOOK.xlsx" --sheet "子转单号信息" --output "PATH_TO_OUTPUT/自动采集" --workers 1 --interval 1 --by-shipment --all --number "1Z...". Add one --number argument per sample tracking number. Use --shipment-column when the workbook header differs from FBA SHIPMENT. Check each run record, PDF, and matching metadata. Continue only when the sample shows that the printed proof tracking number matches the requested number and capture status is success.

After verifying the sample, use [the long-run procedure](references/operation.md#long-collection-and-resume). For a request to start a long collection, start it in an independent local terminal when the environment supports that, verify startup, and report the saved workbook path, output path, and how to stop or check progress. The collector processes batches after handoff without requiring the agent to poll. For a request to monitor through completion, keep checking through the requested outcome.

In Shipment mode, each successful PDF is written directly to 自动采集/Shipment/<FBA SHIPMENT>/<tracking number>.pdf as part of capture. Matching JSON metadata stays in 自动采集/元数据 and run evidence stays in 自动采集/运行记录. Keep these together. No post-capture filing step is needed.

Rows with missing or ambiguous Shipment values are captured into 自动采集/Shipment待确认, and Shipment待确认清单.csv records the source rows and candidate values. Do not guess their Shipment. The regular Shipment folders receive only rows with a valid unique mapping.

For an older flat PDF collection, organize_pdfs.py can file existing PDFs by Shipment. New capture runs already save into Shipment folders.

## Completion report

Report source row and unique tracking counts, captured proofs, deferred or failed lookups, output locations, Shipment folder and saved PDF counts, items in Shipment待确认, and PDF verification status. Distinguish proofs collected from numbers without an available proof or with an unresolved query. Do not report full completion when deferred or failed items remain.
