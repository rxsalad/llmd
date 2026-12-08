#!/usr/bin/env bash
# load-dashboards.sh —— dashboard 的一次成型安装流水线（适配 + ConfigMap 注入）
#
# 原则：先适配后安装，装完即好——不做"先装再补丁"。
# 背景：grafana.com/官方仓库的面板 JSON 面向 UI Import（占位符 ${DS_PROMETHEUS}
# 等），ConfigMap 路线不解析它们；patch-datasource.py 一次性完成全部适配。
#
# 用法：
#   bash monitoring/load-dashboards.sh <dashboard_json 目录> [目标ns，默认 monitoring]
# 例：
#   # llm-d 官方 12 个
#   bash monitoring/load-dashboards.sh llm-d/guides/recipes/observability/grafana/dashboards
#   # 以后装任何 grafana.com 面板：先下载到某目录，再
#   bash monitoring/load-dashboards.sh /tmp/new-dashs
set -euo pipefail

SRC_DIR="${1:?用法: load-dashboards.sh <dashboard 目录> [ns]}"
NS="${2:-monitoring}"
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT_DIR=$(mktemp -d /tmp/dash-adapted.XXXXXX)
trap 'rm -rf "$OUT_DIR"' EXIT

# ① 适配（数据源硬写 + 删 __inputs/孤儿变量 + 变量默认 All）
python3 "${HERE}/patch-datasource.py" "$SRC_DIR" "$OUT_DIR" prometheus

# ② 注入 ConfigMap（打 grafana_dashboard 标签，sidecar 30 秒自动加载）
for f in "$OUT_DIR"/*.json; do
  name=$(basename "$f" .json)
  kubectl create configmap "$name" --from-file="$name.json=$f" -n "$NS" \
    --dry-run=client -o yaml | \
  kubectl label --local -f - grafana_dashboard=1 --dry-run=client -o yaml | \
  kubectl apply -f - >/dev/null
done

echo "✓ $(ls "$OUT_DIR" | wc -l) 个 dashboard 已适配并注入 ${NS} ns（sidecar ~30s 自动加载）"
echo "  验证：Grafana UI 搜面板名，或浏览器 Ctrl+F5 后打开"
