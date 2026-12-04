# EGO Lite and long collections

## EGO Lite installation

1. If the EGO CLI is missing, ask the user to open the [official EGO Lite download page](https://lite.ego.app/), download the installer for their operating system, install it, and open EGO Lite. If the machine has no supported installer, use a supported desktop machine with a local runner.
2. Ask the user to complete EGO Lite's first-run setup and tell you when it is ready. When setup finishes, open a new terminal so it picks up the updated PATH. Reopen the local agent app if it still sees the old PATH.
3. Verify `ego-browser nodejs -e "console.log('ego-browser ready')"` and read the guide printed by `ego-browser skill`. If the guide command is unavailable on an older EGO build, follow the installed ego-browser skill's upgrade guidance if available, or guide the user to the official installer for their OS and recheck. Confirm UPS is reachable in EGO Lite before sampling. The user completes any login or verification prompts in the browser.

## Long collection and resume

After verifying a small sample, use the following command. Substitute absolute paths and the actual worksheet, quote paths for the local shell, and pass `--shipment-column` when the header differs.

```powershell
python "PATH_TO_SKILL/scripts/capture/ups_long_run.py" --excel "PATH_TO_WORKBOOK.xlsx" --sheet "子转单号信息" --output "PATH_TO_OUTPUT/自动采集" --batch-size 100 --workers 6 --by-shipment
```

- For a start-and-handoff request, use a standalone local terminal that can stay open independently of the chat and that uses the same local user and EGO profile as the verified sample. If the agent cannot launch one, give the user the fully resolved command for their own terminal. Verify that the queue loads and a batch starts before reporting an agent-launched run as started. Keep the terminal, EGO Lite, and network available, and keep the computer awake. Timeouts, temporary UPS outages, verification prompts, or a closed browser or terminal can interrupt the run. Give the user the output path so they can check `运行记录`, `长期进度.json`, and `待补采.csv`.
- Run one collector per output directory. To stop after the current batch, run `python "PATH_TO_SKILL/scripts/capture/ups_long_run.py" --output "PATH_TO_OUTPUT/自动采集" --stop` from a separate terminal. Wait for the original process to exit, then remove the output directory's `停止采集.txt` before restarting.
- Keep the active workbook stable during collection. For an updated workbook with compatible settings, point `--excel` to the new copy and reuse the existing output directory. Each start reads the workbook again. New valid numbers enter the queue, and successes with verified matching PDFs and metadata are skipped. A changed Shipment mapping is checked against the new destination. Previously deferred numbers can be reopened with `--retry-failed` when the user asks for a review pass. Use bounded retries.
- After an interrupted run, check the latest run record and browser state, resolve the interruption, then restart with the same output directory. Move or back up the entire output directory together so progress, PDFs, and metadata remain available. Treat any remaining deferred or failed items as unresolved in the report.
