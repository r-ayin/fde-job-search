# AI Agent 快速部署与运行指南（AGENTS.md）

本仓库（`JobPilot`）为**全国、全行业全岗位通用的求职自动化与 AI 智能匹配工具集**（Python 3.9+ 纯标准库核心，零强制第三方依赖）。

## Agent 克隆后一键启用与模型能力自检协议

1. **一键初始化 + 自动匹配宿主 Agent 模型 + 双能力实测**：
   ```bash
   PYTHONPATH=src python3 -m jobpilot.cli init --city <目标城市或全国> --role <目标岗位> --auto --verify
   ```
   或直接运行 `./start.sh --city 成都 --role 产品经理`。
   - `jobpilot.llm.resolver` 自动探测当前宿主 Agent（Antigravity / Claude Code / Codex / Cursor / Gemini CLI / OpenCode / DSH / 本地 Ollama）与 `.env` / 环境变量 / Agent 配置，按 Agent 原生优先级匹配文本分析与视觉多模态模型；
   - 自动运行两项实证能力探针：
     1. **运行分析探针**：含「ReAct Agent（非前端 React）」「不要求 Java（否定语境）」语义陷阱的 JD/简历评分测试，校验严格 JSON 输出与推理准确性；
     2. **视觉多模态探针**：纯标准库生成确定性 PNG 测试图，校验接口接受图像载荷、视觉特征识别与非风控判断，支撑图片 JD 解析与视觉风控哨兵；
   - 若主模型仅支持文本（如 DeepSeek），自动继续扫描并匹配支持视觉的备选模型实现拆分路由；
   - 路由配置保存在 `workspace/model_config.json`（`0600` 权限，**绝不落盘任何明文 API Key**）。

2. **核验能力与健康状态**：
   ```bash
   PYTHONPATH=src python3 -m jobpilot.cli doctor --save
   ```
   如需部署强门禁（分析与视觉均通过实测才返回 0），加 `--strict`。

3. **标准工作流（全行业通用）**：
   - 编辑 `workspace/profile.json`（填入真实城市、岗位、行业、技能与经历亮点）；
   - `import` 或 `collect` 采集岗位 → `score` 两阶段匹配评分 → `draft` 生成差异化招呼语 → `approve` 人工审核批准 → `send`（**默认 dry-run 预演**，仅显式传 `--execute` 才真实发送）。
   - 图片招聘海报可直接用 `parse-image <poster.png>` 由视觉模型抽取入库。

4. **安全与合规红线**：
   - 严禁将 `workspace/` 内任何个人简历、配置、数据库、投递记录或密钥提交进 Git；
   - 遇登录墙、验证码或风控弹窗立即熔断（Fail-Closed），严禁绕过；
   - 严禁向真实招聘方发送包含占位符或 `example.com` 的文本（已内置发前硬门禁）。
