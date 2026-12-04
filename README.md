# UPS POD Shipment Organizer

从 UPS 运单工作簿出发，通过 EGO Lite 查询并保存签收证明 PDF，采集时按工作簿中的 Shipment 归档。未匹配到唯一 Shipment 的记录会进入待确认目录。

## Skill 内容

- `skills/ups-pod-shipment-organizer/` 包含完整 Skill 与采集脚本。
- `packages/ups-pod-shipment-organizer-workbuddy.zip` 可在 WorkBuddy 的技能管理页面通过「上传技能」导入。

## 发给 Codex Agent 的一句话

同事可把下面这句话直接发给 Codex Agent：

```text
请使用内置 skill-installer，从 GitHub 仓库 Evol078/ups-pod-shipment-organizer 安装 skills/ups-pod-shipment-organizer 目录中的 Skill。
```

## 导入到 WorkBuddy

WorkBuddy 的对话安装仅支持技能市场中的技能。导入这个自定义 Skill 时，在技能板块选择「添加技能」→「上传技能」，上传 [WorkBuddy 安装包](packages/ups-pod-shipment-organizer-workbuddy.zip)。

## 首次运行

本机需要 Python 3.10 或以上，以及单独安装并完成首次设置的 EGO Lite。首次使用时，Agent 会检查环境。如果缺少 EGO Lite，会在对话中引导你从[官网](https://lite.ego.app/)下载安装，完成设置后再继续。

把原始 `.xlsx` 发给本机 Agent，或提供文件的本机路径。可以同时指定签收证明的保存位置。Agent 会把能访问的附件复制到持久的本机工作目录，检查表头并试采。新设备使用空输出目录会从头采集。需要续跑时，把之前的输出目录连同 PDF、元数据和进度一起迁移。

## 长时间采集

试采通过后，可以让 Agent 启动本机独立终端运行脚本。脚本自行分批写入结果和进度，对话无需一直进行。运行期间保持电脑唤醒、终端与 EGO Lite 打开。遇到登录、验证码或中断时，可以处理后在原输出目录续跑。

更新 Excel 时，先等当前采集停下来，再把新文件发给 Agent，并说明沿用原输出目录。脚本会读取新表并跳过已校验的成功项。[查看安装验证、停止和续跑步骤](skills/ups-pod-shipment-organizer/references/operation.md)。
