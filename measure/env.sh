# Source from the repository root. All runtime files stay under measure/.
export UV_CACHE_DIR="$PWD/measure/.runtime/cache/uv"
export UV_PYTHON_INSTALL_DIR="$PWD/measure/.runtime/python"
export XDG_CACHE_HOME="$PWD/measure/.runtime/cache"
export XDG_DATA_HOME="$PWD/measure/.runtime/data"
export HF_HOME="$PWD/measure/.runtime/cache/huggingface"
export HF_HUB_CACHE="$HF_HOME/hub"
export TORCH_HOME="$PWD/measure/.runtime/cache/torch"
export PIP_CACHE_DIR="$PWD/measure/.runtime/cache/pip"
export TMPDIR="$PWD/measure/.runtime/tmp"
export SIE_DATA_DIR="$PWD/measure/.runtime/data/sie"
export NUMBA_CACHE_DIR="$PWD/measure/.runtime/cache/numba"
export MPLCONFIGDIR="$PWD/measure/.runtime/cache/matplotlib"
export DO_NOT_TRACK=1
export SIE_TELEMETRY_DISABLED=1
export CUDA_VISIBLE_DEVICES=""
export OMP_NUM_THREADS=2
export MKL_NUM_THREADS=2
export TOKENIZERS_PARALLELISM=false
mkdir -p "$TMPDIR" "$XDG_CACHE_HOME" "$SIE_DATA_DIR"
export SIE_IPC_SOCKET_PATH="${SIE_IPC_SOCKET_PATH:-$PWD/measure/.runtime/sie.sock}"
export SIE_TOKENIZER_STAGING_DIR="$PWD/measure/.runtime/tokenizers"
export HF_HUB_DISABLE_PROGRESS_BARS=1
export PYTHONPYCACHEPREFIX="$PWD/measure/.runtime/cache/pycache"
