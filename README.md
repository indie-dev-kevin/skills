# Skills

我日常在用、并且一直在改的 AI 工作流 Skill。每个目录是一个 Skill，可以直接装进 Claude Code。

配套的用法说明写在 [添达 AI](https://ai.tianda.studio)。

| Skill | 做什么 |
|---|---|
| [统筹 `tongchou`](tongchou/) | 让 Claude 只管目标、计划、复核和汇报，把写代码、调研、看图、写文案按路由派给 Codex、Gemini、Claude 无头模式等。额度用完自动换人，删除可恢复，复核自动换另一家模型 |

## 安装

```bash
git clone https://github.com/indie-dev-kevin/skills.git
mkdir -p ~/.claude/skills
ln -s "$PWD/skills/tongchou" ~/.claude/skills/tongchou
```

用软链接装，以后 `git pull` 就能拿到更新。装好后先看各 Skill 的 `SKILL.md` 里「第一次用」那一节。

## 要求

- Python 3.10+，`pip install pyyaml requests`
- 至少一个执行者：[Codex CLI](https://github.com/openai/codex)、Claude Code（`claude -p`）或 agy（Gemini）。没有的在 `routing.yaml` 里删掉就行

## 改动

每个 Skill 会随着实际使用不断调整。`main` 上的就是我当前在用的版本，改了什么看提交记录。

## 许可

MIT
