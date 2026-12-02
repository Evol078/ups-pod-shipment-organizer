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

WorkBuddy 的对话安装仅支持技能市场中的技能。导入这个自定义 Skill 时，在技能板块选择「添加技能」→「上传技能」，上传下面的 ZIP。

## 本机 WorkBuddy 测试

1. 在 WorkBuddy 的「专家 · 技能 · 连接器」打开「技能」页面。
2. 选择「添加技能」→「上传技能」，导入上面的 ZIP。
3. 新开会话，先让 Agent 读取并解释 Skill 的执行步骤。
4. 用一份小型副本工作簿和独立输出目录，按 Skill 中的单号样例流程做小批量验证。

运行完整采集前，确认已安装 EGO Lite、UPS 页面已登录，且 Python 3.10+ 与 ego-browser CLI 可用。不要把含真实业务数据的工作簿或 PDF 放进本仓库。
