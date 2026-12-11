#!/usr/bin/env bash
# ============================================================================
# Echoic 一键本地验证（CI / 发布前自检入口）
#
# 覆盖：
#   1) 后端单元 + 集成测试（pytest）
#   2) 前端类型检查 + 生产构建（tsc + vite build）
#   3) 生产式启动服务（临时数据目录）并检查 /api/system/health
#   4) 若存在 e2e/smoke*.py，则以生产式临时服务运行端到端冒烟
#      （v0.1 / v0.2 / v0.3 / v0.3.10 / v1.0：视频分镜/审计日志/Qdrant(可用则)/注册资料回归 /
#       v1.1：链接导入 URL import），
#      日志写入临时目录，不会覆盖 e2e/last-run*.log
#
# 用法：
#   ./scripts/verify.sh                 # 全量
#   ./scripts/verify.sh --skip-tests    # 跳过 pytest
#   ./scripts/verify.sh --skip-build    # 跳过前端构建（复用现有 dist）
#   ./scripts/verify.sh --port 8100
#   VERIFY_KEEP_DATA=1 ./scripts/verify.sh   # 保留临时数据目录便于排查
#
# 退出码：0 = 全部通过；1 = 存在失败步骤。
# ============================================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$REPO_ROOT/backend"
FRONTEND_DIR="$REPO_ROOT/frontend"
VENV="$BACKEND_DIR/.venv"
PORT="${VERIFY_PORT:-8100}"

SKIP_TESTS=0
SKIP_BUILD=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --skip-tests) SKIP_TESTS=1; shift ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    --port) PORT="${2:?--port 需要端口号}"; shift 2 ;;
    --port=*) PORT="${1#--port=}"; shift ;;
    -h|--help) sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数：$1（可用：--skip-tests / --skip-build / --port N / --help）" >&2; exit 2 ;;
  esac
done

PASS=0
FAIL=0
SKIP=0
FAILED_STEPS=()
DATA_DIR="${VERIFY_DATA_DIR:-$(mktemp -d /tmp/echoic-verify-XXXXXX)}"
SERVER_PID=""

step() { printf '\n\033[1;36m== %s ==\033[0m\n' "$*"; }
ok() { PASS=$((PASS + 1)); printf '\033[1;32m[PASS]\033[0m %s\n' "$*"; }
fail() { FAIL=$((FAIL + 1)); FAILED_STEPS+=("$*"); printf '\033[1;31m[FAIL]\033[0m %s\n' "$*"; }
skip() { SKIP=$((SKIP + 1)); printf '\033[1;33m[SKIP]\033[0m %s\n' "$*"; }

cleanup() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  if [ "${VERIFY_KEEP_DATA:-0}" != "1" ] && [ -d "$DATA_DIR" ]; then
    rm -rf "$DATA_DIR"
  elif [ -d "$DATA_DIR" ]; then
    printf '[verify] 数据目录已保留：%s\n' "$DATA_DIR"
  fi
}
trap cleanup EXIT INT TERM

# ---------------------------------------------------------------------------
step "环境检查"
# ---------------------------------------------------------------------------
if [ -x "$VENV/bin/python" ]; then
  ok "backend/.venv Python $("$VENV/bin/python" -V 2>&1 | awk '{print $2}')"
else
  skip "backend/.venv 不存在（跳过后端测试；可运行 scripts/dev.sh 自动创建）"
fi
if command -v ffmpeg >/dev/null 2>&1; then
  ok "ffmpeg 可用（$(command -v ffmpeg)）"
else
  skip "ffmpeg 不可用（真实音视频处理用例应自动跳过）"
fi
if command -v node >/dev/null 2>&1; then
  ok "Node.js $(node -v)"
else
  skip "Node.js 不可用（跳过前端检查）"
fi

# ---------------------------------------------------------------------------
step "后端测试（pytest）"
# ---------------------------------------------------------------------------
if [ "$SKIP_TESTS" = 1 ]; then
  skip "后端测试（--skip-tests）"
elif [ ! -x "$VENV/bin/python" ]; then
  skip "后端测试（缺少 backend/.venv）"
else
  if ( cd "$BACKEND_DIR" && "$VENV/bin/python" -m pytest -q ); then
    ok "后端测试"
  else
    fail "后端测试"
  fi
fi

# ---------------------------------------------------------------------------
step "前端类型检查 + 构建"
# ---------------------------------------------------------------------------
if [ "$SKIP_BUILD" = 1 ]; then
  skip "前端构建（--skip-build）"
elif ! command -v npm >/dev/null 2>&1; then
  skip "前端构建（缺少 npm）"
elif [ ! -d "$FRONTEND_DIR/node_modules" ]; then
  skip "前端构建（frontend/node_modules 缺失，先运行 scripts/dev.sh）"
else
  export npm_config_cache="${NPM_CACHE:-$REPO_ROOT/.cache/npm}"
  export npm_config_logs_dir="${NPM_LOGS_DIR:-$REPO_ROOT/.cache/npm-logs}"
  mkdir -p "$npm_config_cache" "$npm_config_logs_dir"
  if ( cd "$FRONTEND_DIR" && npm run typecheck ); then
    ok "前端类型检查（tsc --noEmit）"
  else
    fail "前端类型检查（tsc --noEmit）"
  fi
  if ( cd "$FRONTEND_DIR" && npm run build ); then
    ok "前端构建（vite build）"
  else
    fail "前端构建（vite build）"
  fi
fi

# ---------------------------------------------------------------------------
step "启动服务并健康检查（端口 $PORT，临时数据目录）"
# ---------------------------------------------------------------------------
if [ ! -x "$VENV/bin/python" ]; then
  skip "服务健康检查（缺少 backend/.venv）"
elif [ ! -f "$FRONTEND_DIR/dist/index.html" ]; then
  skip "服务健康检查（缺少 frontend/dist，先构建前端）"
else
  export ECHOIC_DATA_DIR="$DATA_DIR"
  export ECHOIC_STATIC_DIR="$FRONTEND_DIR/dist"
  export ECHOIC_DEMO_SEED="${ECHOIC_DEMO_SEED:-true}"
  export ECHOIC_EMBEDDED_WORKER="${ECHOIC_EMBEDDED_WORKER:-true}"
  export ECHOIC_SECRET_KEY="${ECHOIC_SECRET_KEY:-verify-secret-key}"
  # v0.2 consume 自动导入：隔离目录（与脚本同 shell，e2e 可直接投放文件）
  export ECHOIC_CONSUME_ENABLED="${ECHOIC_CONSUME_ENABLED:-true}"
  export ECHOIC_CONSUME_DIR="${ECHOIC_CONSUME_DIR:-$DATA_DIR/consume}"
  mkdir -p "$ECHOIC_CONSUME_DIR"
  # v0.3 实时转写（mock provider，无需 Key）与向量检索（hot 配置由 e2e 写入 mock embedding）
  export ECHOIC_LIVE_ENABLED="${ECHOIC_LIVE_ENABLED:-true}"
  export ECHOIC_LIVE_PROVIDER="${ECHOIC_LIVE_PROVIDER:-mock}"
  # v1.1 链接导入（URL import）：e2e 用本地 http fixture（127.0.0.1），需放开私网限制；
  # verify 环境用不可用的 yt-dlp 路径，让站点链接分支确定性返回 503（不访问外网）。
  # 如需验证真实站点下载，可自行覆盖 ECHOIC_YTDLP_PATH 并保证服务有外网。
  export ECHOIC_URL_IMPORT_ENABLED="${ECHOIC_URL_IMPORT_ENABLED:-true}"
  export ECHOIC_URL_IMPORT_ALLOW_PRIVATE="${ECHOIC_URL_IMPORT_ALLOW_PRIVATE:-true}"
  export ECHOIC_YTDLP_PATH="${ECHOIC_YTDLP_PATH:-/nonexistent/yt-dlp-for-offline-verify}"
  (
    cd "$BACKEND_DIR" && exec "$VENV/bin/uvicorn" app.main:app \
      --host 127.0.0.1 --port "$PORT" --proxy-headers
  ) >"$DATA_DIR/server.log" 2>&1 &
  SERVER_PID=$!

  HEALTH_URL="http://127.0.0.1:${PORT}/api/system/health"
  READY=0
  for _ in $(seq 1 60); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      break
    fi
    if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 1
  done
  if [ "$READY" = 1 ]; then
    ok "GET /api/system/health 返回 200"
    if curl -fsS --max-time 5 "$HEALTH_URL" | grep -q '"status"'; then
      ok "健康检查响应包含 status 字段"
    else
      fail "健康检查响应格式异常"
    fi
  else
    fail "服务启动/健康检查失败（日志：$DATA_DIR/server.log）"
    tail -n 30 "$DATA_DIR/server.log" 2>/dev/null || true
  fi

  # ---- 可选：e2e 冒烟 ----
  if [ "$READY" = 1 ] && [ -f "$REPO_ROOT/e2e/smoke.py" ]; then
    step "E2E 冒烟（e2e/smoke.py）"
    if ( cd "$REPO_ROOT" && ECHOIC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
           ECHOIC_E2E_LOG="$DATA_DIR/smoke.log" "$VENV/bin/python" e2e/smoke.py ); then
      ok "E2E v0.1 冒烟（30 项）"
    else
      fail "E2E v0.1 冒烟（详情见 $DATA_DIR/smoke.log）"
    fi
  else
    skip "E2E v0.1 冒烟（e2e/smoke.py 不存在或服务未就绪）"
  fi

  # ---- 可选：v0.2 e2e（角色/权限、分享、consume）----
  if [ "$READY" = 1 ] && [ -f "$REPO_ROOT/e2e/smoke_v02.py" ]; then
    step "E2E v0.2 冒烟（e2e/smoke_v02.py）"
    if ( cd "$REPO_ROOT" && ECHOIC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
           ECHOIC_E2E_LOG_V02="$DATA_DIR/smoke-v02.log" \
           ECHOIC_E2E_CONSUME_DIR="$ECHOIC_CONSUME_DIR" \
           "$VENV/bin/python" e2e/smoke_v02.py ); then
      ok "E2E v0.2 冒烟（34 项）"
    else
      fail "E2E v0.2 冒烟（详情见 $DATA_DIR/smoke-v02.log）"
    fi
  else
    skip "E2E v0.2 冒烟（e2e/smoke_v02.py 不存在或服务未就绪）"
  fi

  # ---- 可选：v0.3 e2e（回收站/批量、实时 mock WS、向量检索）----
  if [ "$READY" = 1 ] && [ -f "$REPO_ROOT/e2e/smoke_v03.py" ]; then
    step "E2E v0.3 冒烟（e2e/smoke_v03.py）"
    if ( cd "$REPO_ROOT" && ECHOIC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
           ECHOIC_E2E_LOG_V03="$DATA_DIR/smoke-v03.log" \
           ECHOIC_E2E_DATA_DIR="$DATA_DIR" \
           ECHOIC_E2E_CONSUME_DIR="$ECHOIC_CONSUME_DIR" \
           "$VENV/bin/python" e2e/smoke_v03.py --data-dir "$DATA_DIR" ); then
      ok "E2E v0.3 冒烟"
    else
      fail "E2E v0.3 冒烟（详情见 $DATA_DIR/smoke-v03.log）"
    fi
  else
    skip "E2E v0.3 冒烟（e2e/smoke_v03.py 不存在或服务未就绪）"
  fi

  # ---- 可选：v0.3.10 e2e（sqlite-vec / 注册+资料 / 描述自动生成）----
  if [ "$READY" = 1 ] && [ -f "$REPO_ROOT/e2e/smoke_v0310.py" ]; then
    step "E2E v0.3.10 冒烟（e2e/smoke_v0310.py）"
    if ( cd "$REPO_ROOT" && ECHOIC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
           ECHOIC_E2E_LOG_V0310="$DATA_DIR/smoke-v0310.log" \
           ECHOIC_E2E_DATA_DIR="$DATA_DIR" \
           ECHOIC_E2E_VECTOR_BACKEND="${ECHOIC_E2E_VECTOR_BACKEND:-sqlite_vec}" \
           "$VENV/bin/python" e2e/smoke_v0310.py --data-dir "$DATA_DIR" ); then
      ok "E2E v0.3.10 冒烟"
    else
      fail "E2E v0.3.10 冒烟（详情见 $DATA_DIR/smoke-v0310.log）"
    fi
  else
    skip "E2E v0.3.10 冒烟（e2e/smoke_v0310.py 不存在或服务未就绪）"
  fi

  # ---- 可选：v1.0 e2e（视频分镜 / 审计日志 / Qdrant(可用则) / 注册资料回归 / 分享）----
  # 说明：默认 verify 服务为 sqlite_vec 后端，Qdrant 专项校验会自动 SKIP（不影响其它项）；
  #       需要覆盖真实 Qdrant 时，启动服务前设置 ECHOIC_VECTOR_BACKEND=qdrant、ECHOIC_QDRANT_URL，
  #       并传入 ECHOIC_E2E_VECTOR_BACKEND=qdrant ECHOIC_E2E_QDRANT_URL=... 等环境变量。
  if [ "$READY" = 1 ] && [ -f "$REPO_ROOT/e2e/smoke_v1.py" ]; then
    step "E2E v1.0 冒烟（e2e/smoke_v1.py）"
    if ( cd "$REPO_ROOT" && ECHOIC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
           ECHOIC_E2E_LOG_V1="$DATA_DIR/smoke-v1.log" \
           ECHOIC_E2E_DATA_DIR="$DATA_DIR" \
           ECHOIC_E2E_VECTOR_BACKEND="${ECHOIC_E2E_VECTOR_BACKEND:-}" \
           ECHOIC_E2E_QDRANT_URL="${ECHOIC_E2E_QDRANT_URL:-}" \
           ECHOIC_E2E_QDRANT_API_KEY="${ECHOIC_E2E_QDRANT_API_KEY:-}" \
           ECHOIC_E2E_CONTEXT_OUT="${ECHOIC_E2E_CONTEXT_OUT:-$DATA_DIR/e2e-v1-context.json}" \
           "$VENV/bin/python" e2e/smoke_v1.py --data-dir "$DATA_DIR" ); then
      ok "E2E v1.0 冒烟"
    else
      fail "E2E v1.0 冒烟（详情见 $DATA_DIR/smoke-v1.log）"
    fi
  else
    skip "E2E v1.0 冒烟（e2e/smoke_v1.py 不存在或服务未就绪）"
  fi

  # ---- 可选：v1.1 e2e（链接导入 URL import：本地 fixture 直链/预览/负例，离线可跑）----
  # 说明：smoke_v11 自带 127.0.0.1 本地 HTTP 服务与 ffmpeg 素材，不访问外部网络；
  #       verify 服务已设置 ECHOIC_URL_IMPORT_ALLOW_PRIVATE=true 与不可用 ECHOIC_YTDLP_PATH，
  #       因此直链导入走真实下载/管线，站点链接走 503 分支，均可在 CI/local 稳定复现。
  if [ "$READY" = 1 ] && [ -f "$REPO_ROOT/e2e/smoke_v11.py" ]; then
    step "E2E v1.1 冒烟（e2e/smoke_v11.py）"
    if ( cd "$REPO_ROOT" && ECHOIC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
           ECHOIC_E2E_LOG_V11="$DATA_DIR/smoke-v11.log" \
           ECHOIC_E2E_CONTEXT_OUT_V11="$DATA_DIR/e2e-v11-context.json" \
           "$VENV/bin/python" e2e/smoke_v11.py ); then
      ok "E2E v1.1 冒烟"
    else
      fail "E2E v1.1 冒烟（详情见 $DATA_DIR/smoke-v11.log）"
    fi
  else
    skip "E2E v1.1 冒烟（e2e/smoke_v11.py 不存在或服务未就绪）"
  fi
fi

# ---------------------------------------------------------------------------
printf '\n\033[1m验证结果：\033[0m%d 通过 / %d 失败 / %d 跳过\n' "$PASS" "$FAIL" "$SKIP"
if [ "$FAIL" -gt 0 ]; then
  printf '失败步骤：\n'
  for s in "${FAILED_STEPS[@]}"; do printf '  - %s\n' "$s"; done
  exit 1
fi
printf '\033[1;32m全部检查通过 ✔\033[0m\n'
printf 'e2e 冒烟日志（如已运行）：%s/smoke.log（v0.1）、%s/smoke-v02.log（v0.2）、%s/smoke-v03.log（v0.3）、%s/smoke-v0310.log（v0.3.10）、%s/smoke-v1.log（v1.0）、%s/smoke-v11.log（v1.1）\n' "$DATA_DIR" "$DATA_DIR" "$DATA_DIR" "$DATA_DIR" "$DATA_DIR" "$DATA_DIR"
exit 0
