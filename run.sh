#!/usr/bin/env bash
set -euo pipefail
loop_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

# Release archives carry their complete runtime beside this launcher. Keep this
# branch independent of the development cache so an extracted build is portable
# between current x86-64 Omarchy installations.
if [[ -x "$loop_dir/bin/superwhisper" ]]; then
  export SUPERWHISPER_APP_DIR="$loop_dir"
  export SUPERWHISPER_RUNTIME="${SUPERWHISPER_RUNTIME:-${XDG_RUNTIME_DIR:?XDG_RUNTIME_DIR is required}/superwhisper}"
  export SW_SERVICE_UNIT="${SW_SERVICE_UNIT:-superwhisper.service}"
  export SW_ASR_WORKER="${SW_ASR_WORKER:-$loop_dir/bin/asr-worker}"
  if [[ -x "$loop_dir/bin/cloud-worker" ]]; then
    export SW_CLOUD_WORKER="${SW_CLOUD_WORKER:-$loop_dir/bin/cloud-worker}"
  fi
  export SW_CLEANUP_WORKER="${SW_CLEANUP_WORKER:-$loop_dir/bin/cleanup-worker}"
  if [[ -x "$loop_dir/bin/cleanup-worker-vulkan" ]]; then
    export SW_CLEANUP_GPU_WORKER="${SW_CLEANUP_GPU_WORKER:-$loop_dir/bin/cleanup-worker-vulkan}"
  fi
  export SW_CHAT_TEMPLATE="${SW_CHAT_TEMPLATE:-$loop_dir/templates/qwen3.jinja}"
  export ORT_DYLIB_PATH="${ORT_DYLIB_PATH:-$loop_dir/lib/libonnxruntime.so}"
  export LD_LIBRARY_PATH="$loop_dir/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  if [[ "${1:-}" == doctor ]]; then
    shift
    exec python3 "$loop_dir/scripts/doctor.py" "$@"
  fi
  if [[ "${1:-}" == update ]]; then
    shift
    exec python3 "$loop_dir/scripts/update.py" "$@"
  fi
  exec "$loop_dir/bin/superwhisper" "$@"
fi

# The merge gate runs the binary it built, without the development cache.
if [[ -n "${SW_TEST_BIN:-}" ]]; then
  export SUPERWHISPER_APP_DIR="$loop_dir"
  export SW_CHAT_TEMPLATE="${SW_CHAT_TEMPLATE:-$loop_dir/../development/templates/qwen3.jinja}"
  if [[ "${1:-}" == doctor ]]; then
    shift
    exec python3 "$loop_dir/scripts/doctor.py" "$@"
  fi
  exec "$SW_TEST_BIN" "$@"
fi

source "$loop_dir/../development/env.sh"
export SUPERWHISPER_APP_DIR="$loop_dir"
export SW_CHAT_TEMPLATE="$loop_dir/../development/templates/qwen3.jinja"
acoustic_ort="$SPIKE_TOOLCHAIN/onnxruntime-linux-x64-gpu_cuda13-1.24.2/lib"
# Compatibility with the original development cache's archive layout.
if [[ ! -f "$acoustic_ort/libonnxruntime.so" ]]; then
  acoustic_ort="$SPIKE_TOOLCHAIN/onnxruntime-linux-x64-gpu-1.24.2/lib"
fi
export ORT_DYLIB_PATH="${ORT_DYLIB_PATH:-$acoustic_ort/libonnxruntime.so}"
export LD_LIBRARY_PATH="$acoustic_ort:$SPIKE_TOOLCHAIN/cudnn/nvidia/cudnn/lib:$LD_LIBRARY_PATH"
if [[ "${1:-}" == doctor ]]; then
  shift
  exec python3 "$loop_dir/scripts/doctor.py" "$@"
fi
exec "$SPIKE_CACHE/build/linux-loop/release/superwhisper-loop" "$@"
