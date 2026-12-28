<div align="center">

# 🚀 JobPilot · 全国全行业通用求职自动化与 AI 匹配工具集

**全国任意城市 × 全行业全岗位通用**：画像驱动配置 → Agent 模型自动匹配与双能力实测 → 多源岗位采集 → 两阶段智能评分 → 差异化文案与人工审阅 → Fail-Closed 反风控节奏投递

`Python 3.9+ 纯标准库核心` · `全国 65+ 城市 + 远程` · `Agent 模型自动匹配 + 分析/视觉双实测` · `SQLite WAL 漏斗 CRM` · `默认 Dry-Run 安全门禁`

</div>

---

> 已由原「杭州 FDE 求职个人存档」彻底重构升级为**全国、全行业全岗位通用的现代工程化项目**：全部个人经历、杭州地域、FDE 专属规则、一次性数据快照与杂乱脚本均已剥离，所有业务规则统一由用户本地 `workspace/profile.json` 与 `workspace/companies.json` 驱动。

## ✨ 核心能力

1. **🌏 全国全行业全岗位通用（零地域/岗位硬编码）**：
   - 内置全国 65+ 城市（直辖市/省会/新一线/二三线 + 全国/远程办公）与主流平台城市码；
   - 支持任意行业与岗位（互联网/AI、生物医药、新能源制造、金融、供应链、运营、设计、职能等），完整解析 `15-25K`、`30-45万/年`、`1.5-2.5万`、`200-300元/天`、`8000-12000元/月` 全格式薪资。
2. **🤖 Agent 克隆一键启用 + 自动匹配模型 & 双能力实测**：
   - 自动检测宿主 AI Agent（Antigravity / Claude Code / Codex / Cursor / Gemini CLI / OpenCode / DSH / 本地 Ollama）与 `.env` / 环境变量 / Agent 配置，按 Agent 偏好自动匹配对应模型；
   - 纯标准库原生支持 **OpenAI / Anthropic / Gemini / Ollama** 四大协议；
   - 启动即实测两项真实能力：**① JD/简历分析能力**（含 ReAct Agent 消歧与否定语境语义陷阱 + 严格 JSON Schema），**② 视觉多模态能力**（纯标准库生成确定性 PNG 测试图，实测图像载荷接收与视觉特征识别），支持文本/视觉自动拆分路由。
3. **🎯 两阶段精准匹配引擎（告别脆弱关键词误杀）**：
   - Stage 1 规则快筛：词边界 + 否定语境识别（绝不把 `ReAct Agent` 误杀为前端 React、不把 `JavaScript` 误判为 Java、不把 `不要求 K8s` 误扣分、高薪不扣分）；
   - Stage 2 LLM 语义深度评分：结合完整简历画像输出 `score / grade(S/A/B/C/Skip) / matched_evidence / gaps / summary`，无 LLM 时优雅降级至规则评分。
4. **👁 视觉多模态实战能力**：
   - `jobpilot parse-image <poster.png>`：直接用 VLM 将招聘海报/长图 JD 抽取为结构化岗位入库；
   - `--vision-guard`：投递前对页面截图进行视觉风控/验证码/登录墙哨兵检测，第一时间触发熔断。
5. **🛡 工程级安全与反风控底线**：
   - **默认 Dry-Run**：`jobpilot send` 默认只做预演，实发必须经过 `draft → approve → send --execute` 三段门禁，且发前强制拦截任何 `<...>` / `example.com` / `TODO` 占位符；
   - **Fail-Closed 熔断器**：原子落盘（`tmp + fsync + os.replace`），状态文件损坏绝不静默放行，跨午夜自动切日但保留未解除熔断；
   - **安全加固版 CDP Relay**：多线程 WebSocket 写锁、RFC 6455 分片帧重组（支持 >64KB 高清截图）、断连立即唤醒等待队列、随机 `0600` Token + `/cmd` 鉴权 + 常量时间比对；
   - **跨平台输入原语**：零请求 DOM 读取 + PUA 字体薪资解码 + 真实坐标点击（`isTrusted=True`）+ `Input.insertText` 换行防误发 + macOS(`Cmd+A`)/Win/Linux(`Ctrl+A`) 自动适配。

---

## ⚡ 一键启用与快速开始

### 方式 A：一键脚本（含跨行业离线演练）

```bash
# 1. 一键初始化画像 + 自动匹配宿主 Agent 模型 + 实测分析与视觉双能力
./start.sh --city 成都 --role 产品经理

# 2. 零依赖离线体验全链路（导入跨行业样例 → 评分 → 生成草稿 → Dry-Run 预演）
./start.sh --city 全国 --no-verify --demo
```

### 方式 B：统一 CLI（支持 `pip install -e .` 安装 `jobpilot` 命令，也可 `PYTHONPATH=src python3 -m jobpilot.cli` 直接运行）

```bash
# 查看全国城市与平台城市码
PYTHONPATH=src python3 -m jobpilot.cli cities 四川

# 一键建档 + Agent 模型自动匹配 + 双能力实测
PYTHONPATH=src python3 -m jobpilot.cli init --city 北京 上海 --role 后端工程师 --skill Python SQL --auto --verify

# 随时复检分析与视觉双能力（加 --strict 作为部署强门禁）
PYTHONPATH=src python3 -m jobpilot.cli doctor --save

# 多源采集（企业官网北森 / MokaHR / 低频 BOSS CDP）或导入本地 JSON/JSONL
PYTHONPATH=src python3 -m jobpilot.cli import config/examples/jobs_sample.json
PYTHONPATH=src python3 -m jobpilot.cli collect --source beisen --city 深圳 --keyword 产品经理

# 视觉模型解析招聘海报图片 JD 并直接入库
PYTHONPATH=src python3 -m jobpilot.cli parse-image /path/to/jd_poster.png

# 匹配评分 → 生成差异化草稿 → 人工批准 → Dry-Run 预演 / 导出 CSV
PYTHONPATH=src python3 -m jobpilot.cli score --min-score 50
PYTHONPATH=src python3 -m jobpilot.cli draft --min-score 60
PYTHONPATH=src python3 -m jobpilot.cli approve --min-score 60
PYTHONPATH=src python3 -m jobpilot.cli send --min-score 60          # 默认 dry-run，不真实发送
PYTHONPATH=src python3 -m jobpilot.cli export --out jobs_export.csv
```

环境变量模板见 [`.env.example`](.env.example)，AI Agent 自动化操作协议见 [`AGENTS.md`](AGENTS.md)。

---

## 📁 项目结构

```text
├── start.sh / start.cmd              # 跨平台一键初始化 + 模型能力实测脚本
├── pyproject.toml                    # 标准 Python 包配置与 jobpilot CLI 入口
├── AGENTS.md / CLAUDE.md             # AI Agent 克隆部署与模型自检指南
├── .env.example                      # 多模型与 Relay 环境变量模板
├── config/examples/                  # 脱敏跨行业模板（profile / companies / jobs_sample）
├── src/jobpilot/
│   ├── cli.py                        # 统一 CLI 入口
│   ├── models.py                     # 统一岗位/画像 Schema + 全格式薪资解析
│   ├── china_cities.py               # 全国 65+ 城市与远程/多城匹配引擎
│   ├── config.py                     # 工作区隔离与反占位符发前硬门禁
│   ├── llm/
│   │   ├── resolver.py               # Agent 自动模型匹配 + 四协议客户端 + 分析/视觉双实测
│   │   ├── matcher.py                # 词边界 + 否定语境规则快筛 + LLM 语义评分
│   │   └── writer.py                 # 事实受控差异化打招呼文案生成
│   ├── browser/
│   │   ├── cdp.py                    # 跨平台 Chrome 探测与统一 RelayCDP
│   │   ├── relay.py                  # 加固版 CDP Relay（写锁/分片重组/断连唤醒/鉴权）
│   │   ├── dom.py                    # 零请求 DOM 读取 + PUA 薪资解码
│   │   ├── input_primitives.py       # 跨平台真实鼠标/键盘原语（防 Enter 误发）
│   │   └── pacing.py                 # 原子落盘 + Fail-Closed 熔断器 + 动态切日
│   ├── vision/
│   │   ├── analyzer.py               # VLM 图片 JD 抽取 + 视觉风控哨兵
│   │   └── boss_cards.py             # 岗位卡视觉解析（修复滚轮方向）
│   ├── collectors/                   # 参数化 MokaHR / 北森（真分页）/ BOSS CDP 采集器
│   ├── outreach/sender.py            # 默认 Dry-Run 的安全发送执行器
│   └── storage/store.py              # SQLite WAL 岗位库与投递漏斗 CRM
├── tests/                            # 离线全量单元测试套件
└── workspace/                        # .gitignore：用户个人画像、岗位库、草稿与状态文件
```

## 🧪 测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## ⚖️ 免责声明

本项目仅用于个人求职信息整理与效率辅助。使用者须遵守目标招聘平台的服务条款，合理控制请求频率并自行承担账号风控责任；系统内置的 Fail-Closed 熔断器与默认 Dry-Run 门禁旨在降低误操作风险，不用于绕过任何登录墙、验证码或平台访问限制。
