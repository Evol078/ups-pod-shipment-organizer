---
name: ups-pod-shipment-organizer
description: Run the complete UPS proof-of-delivery workflow from a tracking workbook through EGO Lite capture and Shipment filing. Use when a user asks to collect UPS delivery proofs, organize them by Shipment, or both.
---

# UPS POD collection and Shipment filing

This skill covers the full workflow from the original tracking workbook through UPS proof capture and Shipment folders.

## Prepare

- Read the source workbook to identify the worksheet, tracking-number column, and Shipment column. Common values are worksheet 子转单号信息, column 子转单号, and column FBA SHIPMENT. Preserve exact Shipment values from the workbook.
- Read the installed ego-browser skill and follow it. Run ego-browser skill before browser operations. Use EGO Lite and its logged-in browser. Do not launch another browser or use Playwright.
- Confirm EGO Lite is initialized and UPS is reachable. If login, CAPTCHA, human verification, or browser handoff appears, hand control to the user and resume the same task after they finish.
- Use the bundled matched collector files in scripts/capture/. Keep all four files together. The collector requires Python 3.10 or later and the ego-browser CLI. The optional organizer for older flat collections requires Python and openpyxl.

## Capture UPS proofs

Use explicit workbook, worksheet, and output paths. Never use the skill installation directory for business data.

First run ups_pod.py with --inspect --by-shipment to check the tracking and Shipment mappings. Then capture a small sample of valid workbook tracking numbers with one worker. For example, run python scripts/capture/ups_pod.py --excel "PATH_TO_WORKBOOK.xlsx" --sheet "子转单号信息" --output "PATH_TO_OUTPUT/自动采集" --workers 1 --interval 1 --by-shipment --all --number "1Z...". Add one --number argument per sample tracking number. Use --shipment-column when the workbook header differs from FBA SHIPMENT. Check each run record, PDF, and matching metadata. Continue only when the sample shows that the printed proof tracking number matches the requested number and capture status is success.

Then run python scripts/capture/ups_long_run.py --excel "PATH_TO_WORKBOOK.xlsx" --sheet "子转单号信息" --output "PATH_TO_OUTPUT/自动采集" --batch-size 100 --workers 6 --by-shipment. Pass --shipment-column when needed. It skips verified successes and resumes from saved progress. Run only one collector per output directory. To stop after the current batch, run ups_long_run.py with the same --output and --stop. Remove 自动采集/停止采集.txt before resuming. Do not edit the workbook during collection. Inspect run records before resuming after a browser failure, incomplete batch, or unknown page. CAPTCHA, login prompts, and loss of EGO control require user handoff. The collector's temporary UPS retries are bounded. Do not loop indefinitely.

In Shipment mode, each successful PDF is written directly to 自动采集/Shipment/<FBA SHIPMENT>/<tracking number>.pdf as part of capture. Matching JSON metadata stays in 自动采集/元数据 and run evidence stays in 自动采集/运行记录. Keep these together. No post-capture filing step is needed.

Rows with missing or ambiguous Shipment values are captured into 自动采集/Shipment待确认, and Shipment待确认清单.csv records the source rows and candidate values. Do not guess their Shipment. The regular Shipment folders receive only rows with a valid unique mapping.

For an older flat PDF collection, organize_pdfs.py can file existing PDFs by Shipment. New capture runs already save into Shipment folders.

## Completion report

Report source row and unique tracking counts, captured proofs, deferred or failed lookups, output locations, Shipment folder and saved PDF counts, items in Shipment待确认, and PDF verification status. Distinguish proofs collected from numbers without an available proof or with an unresolved query. Do not report full completion when deferred or failed items remain.
