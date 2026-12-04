# Skills

我日常在用、并且一直在改的 AI 工作流 Skill。每个目录是一个 Skill，可以直接装进 Claude Code。

配套的用法说明写在 [添达 AI](https://ai.tianda.studio)。

| Skill | 做什么 |
|---|---|
| [统筹 `tongchou`](tongchou/) | 让 Claude 只管目标、计划、复核和汇报，把写代码、调研、看图、写文案按路由派给 Codex、Gemini、Claude 无头模式等。额度用完自动换人，删除可恢复，复核自动换另一家模型 |
| [设计 `sheji`](sheji/) | 固定 6 步做设计：简报 → 现场调研 → 2–3 个高保真方向让你挑 → 定稿规范 → 关键页 → 自检和独立看图复核。带截图、遮字并排检查的脚本，覆盖小程序、管理后台、iPhone App、静态网站 |
| [需求拆解 `xuqiu`](xuqiu/) | 开工前一次拆透：合同功能清单 + 方案 + 沟通记录 → 逐条需求 → PRD、决策账、结构化蓝图（流程 / 状态 / 字段 / 权限 / 接口，带稳定锚）→ 带断言的 ticket → 任务计划。维护期改口径只改正文、记决策账，不叠补丁 |
| [代码执行 `zhixing`](zhixing/) | 按 xuqiu 的 ticket 和任务计划执行：调度者先写验收测试并锁定（必须先红），代码派给 Codex 等执行者在独立 worktree 里并行写，调度者串行验证合并，阶段末独立 QA，返工只补测 |
| [验收测试 `yanshou`](yanshou/) | 甲方在在线表格（默认飞书电子表格）里提问题，AI 拉取、看截图复述、分类、批量修复、独立复核、部署，再在表格里写「已处理 / 待您确认 / 未解决」之一 |

五个可以单独用，也可以串成一条线：**需求拆解 → 设计 → 代码执行 → 验收测试**，统筹负责把写代码、调研、看图这些活分派给别的模型。

## 安装

```bash
git clone https://github.com/indie-dev-kevin/skills.git
mkdir -p ~/.claude/skills
for s in tongchou sheji xuqiu zhixing yanshou; do ln -s "$PWD/skills/$s" ~/.claude/skills/$s; done
```

用软链接装，以后 `git pull` 就能拿到更新。只想要其中几个，把循环里的名字删掉；zhixing 会调用同级目录下 xuqiu 的检查脚本，要一起装。装好后先读各 Skill 的 `SKILL.md`，统筹有一节「第一次用」。

## 要求

- 统筹、需求拆解、代码执行、验收测试：Python 3.10+，`pip install pyyaml requests`
- 验收测试的飞书适配器：飞书命令行 `lark-cli`（用别的表格平台就不需要）
- 设计的截图脚本：Node 22+，本机有 Chrome、Chromium 或 Edge
- 至少一个执行者：[Codex CLI](https://github.com/openai/codex)、Claude Code（`claude -p`）或 agy（Gemini）。没有的在 `routing.yaml` 里删掉就行

## 改动

每个 Skill 会随着实际使用不断调整。`main` 上的就是我当前在用的版本，改了什么看提交记录。

## 公开版怎么来的

这些 Skill 我本机一直在用，公开版是它们的脱敏副本：

- `publish.yaml` 写公开哪些 Skill、哪些文件不公开（旧版存档、真实项目实例、改动记录里的项目细节）。
- `scripts/sync.py` 从本机副本导出，按本机规则改写（名字、路径、项目名），再和公开版三方合并：源头的改动合进来，公开版手改过的地方保留，同一处两边都改就留冲突给人处理。
- `scripts/check-private.py` 在提交前（`.githooks/pre-commit`）和 CI 里查本机路径、邮箱、IP、密钥和自定义敏感词；CI 另用 gitleaks 扫全部提交历史。

## 许可

MIT
