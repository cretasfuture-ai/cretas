#!/usr/bin/env bash
set -euo pipefail

if (( $# < 4 )); then
  echo '用法 offline.sh <Python 绝对路径> <依赖目录> <工作目录> <运行用户> [runner 参数]'
  exit 2
fi
python=$1
dependencies=$2
work=$3
run_user=$4
shift 4
lab=$(cd -- "$(dirname -- "$0")" && pwd -P)
umask 077
install -d -m 0700 -o "$run_user" -- "$work/isolated-home"
parent_namespace=$(readlink /proc/self/ns/net)
exec unshare --net --fork --kill-child /usr/bin/env -i PATH=/usr/bin:/bin \
  /bin/bash -c '
    set -euo pipefail
    ip link set lo up
    cd -- "$1"
    exec setpriv --reuid "$5" --regid "$(id -g "$5")" --clear-groups \
      --bounding-set=-all --inh-caps=-all --ambient-caps=-all --no-new-privs \
      /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 TZ=Europe/Rome HOME="$1/isolated-home" \
      I18N_LAB_PARENT_NETNS="$6" \
      HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
      TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=6 OPENBLAS_NUM_THREADS=1 \
      "$2" -I -B -X utf8 "$3/run.py" --work "$1" --dependencies "$4" "${@:7}"
  ' isolated "$work" "$python" "$lab" "$dependencies" "$run_user" "$parent_namespace" "$@"
