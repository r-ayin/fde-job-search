# CLAUDE.md

请阅读并遵循同目录下的 `AGENTS.md`：
- 一键初始化与自动模型能力实测：`./start.sh --city 全国`
- 离线端到端样例演练：`./start.sh --city 全国 --no-verify --demo`
- 运行全量单测：`PYTHONPATH=src python3 -m unittest discover -s tests -v`
- `jobpilot send` 默认处于 `dry-run` 安全模式，严禁在未经用户明确授权与人工审核草稿的情况下附加 `--execute`。
