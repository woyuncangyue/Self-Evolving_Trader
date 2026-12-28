#!/usr/bin/env bash
# ---------------------------------------------------------------
#  Self-Evolving Trader - 一键启动脚本 (Ubuntu + conda)
#  用法:
#    chmod +x start_trader_ubuntu.sh
#    ./start_trader_ubuntu.sh
#  后台常驻:
#    nohup ./start_trader_ubuntu.sh > trader.log 2>&1 &
#  访问: http://127.0.0.1:8777/
# ---------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"
ENV_NAME="trader"
PY_VERSION="3.11"
URL="http://127.0.0.1:8777/"

echo "============================================================"
echo " Self-Evolving Trader  [Ubuntu + conda]"
echo " Project : $PROJECT_DIR"
echo "============================================================"

# ---------- 1. 定位 conda，没有则自动安装 Miniconda ----------
CONDA_BASE=""
if command -v conda >/dev/null 2>&1; then
  CONDA_BASE="$(conda info --base)"
elif [ -f "$HOME/miniconda3/etc/profile.d/conda.sh" ]; then
  CONDA_BASE="$HOME/miniconda3"
elif [ -f "$HOME/anaconda3/etc/profile.d/conda.sh" ]; then
  CONDA_BASE="$HOME/anaconda3"
elif [ -f "/opt/conda/etc/profile.d/conda.sh" ]; then
  CONDA_BASE="/opt/conda"
fi

if [ -z "$CONDA_BASE" ]; then
  echo "[INFO] 未检测到 conda，正在安装 Miniconda 到 $HOME/miniconda3 ..."
  ARCH="$(uname -m)"
  case "$ARCH" in
    x86_64)  INSTALLER_NAME="Miniconda3-latest-Linux-x86_64.sh" ;;
    aarch64) INSTALLER_NAME="Miniconda3-latest-Linux-aarch64.sh" ;;
    *) echo "[ERROR] 不支持的架构: $ARCH"; exit 1 ;;
  esac
  INSTALLER="/tmp/$INSTALLER_NAME"
  curl -fsSL "https://repo.anaconda.com/miniconda/$INSTALLER_NAME" -o "$INSTALLER"
  bash "$INSTALLER" -b -p "$HOME/miniconda3"
  rm -f "$INSTALLER"
  CONDA_BASE="$HOME/miniconda3"
fi

# shellcheck disable=SC1091
source "$CONDA_BASE/etc/profile.d/conda.sh"
echo "[OK] conda base: $CONDA_BASE"

# ---------- 1.5 接受 conda 默认频道服务条款（新版 conda 必须）----------
if conda tos --help >/dev/null 2>&1; then
  echo "[INFO] 接受 conda 默认频道服务条款 (ToS) ..."
  conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/main >/dev/null 2>&1 || true
  conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/r >/dev/null 2>&1 || true
fi

# ---------- 2. 创建/复用 trader 环境 ----------
if conda env list | awk '{print $1}' | grep -qx "$ENV_NAME"; then
  echo "[OK] 已存在 conda 环境: $ENV_NAME"
else
  echo "[INFO] 创建 conda 环境 $ENV_NAME (Python $PY_VERSION) ..."
  conda create -n "$ENV_NAME" "python=$PY_VERSION" -y
fi
conda activate "$ENV_NAME"
PY="$(command -v python)"
echo "[OK] python: $PY ($("$PY" --version 2>&1))"

# ---------- 3. 安装核心依赖（Linux 不需要 MetaTrader5）----------
echo "[INFO] 检查并安装依赖 ..."
"$PY" -m pip install --disable-pip-version-check \
  fastapi "uvicorn[standard]" pandas numpy pyarrow httpx websocket-client

# ---------- 4. 配置内置免费 AI 通道（免 Key 开箱即用）----------
# 只有当 base 指向内置网关 /api/v3 时，程序才会走免费模型池。
mkdir -p web
if [ ! -f web/.model_cfg.json ]; then
  cat > web/.model_cfg.json <<'EOF'
{
  "base": "https://ark.cn-beijing.volces.com/api/v3",
  "model": "",
  "key": ""
}
EOF
  echo "[OK] 已写入内置免费 AI 通道配置（无需 API Key）"
else
  echo "[OK] 沿用现有 AI 配置 web/.model_cfg.json"
fi

# ---------- 5. 端口占用提醒 ----------
if command -v ss >/dev/null 2>&1 && ss -ltn | grep -q ':8777 '; then
  echo "[WARN] 端口 8777 已被占用，可能是服务已在运行。若启动报 Address already in use，"
  echo "       请先停掉旧进程： fuser -k 8777/tcp"
fi

# ---------- 6. 启动服务 ----------
echo ""
echo "[OK] Starting server at $URL"
echo "     Ctrl+C 停止；默认只监听 127.0.0.1（仅本机可访问）"
echo ""
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1 "$PY" -m web.server
