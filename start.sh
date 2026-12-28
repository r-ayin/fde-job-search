#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

CITIES=()
ROLES=()
VERIFY_FLAG="--verify"
RUN_DEMO=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --city) CITIES+=("$2"); shift 2 ;;
    --role) ROLES+=("$2"); shift 2 ;;
    --no-verify) VERIFY_FLAG="--no-verify"; shift ;;
    --demo) RUN_DEMO=1; shift ;;
    -h|--help)
      echo "用法: ./start.sh [--city 成都] [--role 产品经理] [--no-verify] [--demo]"
      exit 0
      ;;
    *) shift ;;
  esac
done

echo "=== JobPilot · 全国全行业通用求职工具一键启用 ==="
INIT_ARGS=(init --auto --non-interactive "$VERIFY_FLAG")
if [[ ${#CITIES[@]} -gt 0 ]]; then
  INIT_ARGS+=(--city "${CITIES[@]}")
fi
if [[ ${#ROLES[@]} -gt 0 ]]; then
  INIT_ARGS+=(--role "${ROLES[@]}")
fi

python3 -m jobpilot.cli "${INIT_ARGS[@]}"

if [[ "$RUN_DEMO" -eq 1 ]]; then
  echo ""
  echo "=== 运行跨行业样例离线演练（导入 → 评分 → 生成草稿 → Dry-Run） ==="
  python3 -m jobpilot.cli init --city 全国 --role 产品经理 AI应用工程师 临床研究项目经理 数据分析师 --skill Python SQL Agent 项目管理 --auto --no-verify
  python3 -m jobpilot.cli import "$ROOT/config/examples/jobs_sample.json"
  python3 -m jobpilot.cli score --no-llm
  python3 -m jobpilot.cli draft --no-llm --min-score 50
  python3 -m jobpilot.cli send --min-score 50
fi
