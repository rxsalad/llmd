#!/usr/bin/env bash
# Gateway 模式端到端验证脚本（在 NUC 上运行）
# 用法：bash medium/verify-gateway.sh [--ext-only]
#   --ext-only 只跑外部 API 测试（跳过 kubectl 集群检查）
set -uo pipefail

NAMESPACE=llm-d-medium1
GATEWAY_URL="http://162.243.66.67:30080"   # 任一节点外网 IP + NodePort 30080
PASS=0; FAIL=0

ok()   { PASS=$((PASS+1)); echo "  ✅ $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  ❌ $1"; }
check() {  # check "描述" "期望值" "实际值"
  if [ "$2" = "$3" ]; then ok "$1"; else bad "$1（期望 $2，实际 $3）"; fi
}

echo "════ A. 集群状态 ════"
if [ "${1:-}" != "--ext-only" ]; then
  # 1) Gateway 就绪
  prog=$(kubectl get gateway medium1-inference-gateway -n $NAMESPACE \
    -o jsonpath='{.status.conditions[?(@.type=="Programmed")].status}' 2>/dev/null)
  check "Gateway PROGRAMMED" "True" "$prog"

  # 2) 7 个业务 Pod 全 Running
  total=$(kubectl get pods -n $NAMESPACE --no-headers 2>/dev/null | wc -l)
  running=$(kubectl get pods -n $NAMESPACE --field-selector=status.phase=Running --no-headers 2>/dev/null | wc -l)
  check "Pod Running（$running/$total）" "$total" "$running"

  # 3) InferencePool ×2 + HTTPRoute Accepted ×2
  pools=$(kubectl get inferencepool -n $NAMESPACE --no-headers 2>/dev/null | wc -l)
  check "InferencePool 数量" "2" "$pools"
  routes=$(kubectl get httproute -n $NAMESPACE -o jsonpath='{range .items[*]}{.status.parents[0].conditions[?(@.type=="Accepted")].status}{" "}{end}' 2>/dev/null | tr -d ' ' | wc -c)
  check "HTTPRoute Accepted（2 条）" "TrueTrue" "$(kubectl get httproute -n $NAMESPACE -o jsonpath='{.items[*].status.parents[0].conditions[?(@.type=="Accepted")].status}' 2>/dev/null | tr -d ' ')"
else
  echo "  （跳过，--ext-only）"
fi

echo "════ B. 外部 API（${GATEWAY_URL}）════"

# 4) GET /v1/models → 404 是预期（GET 无 body，IPP 不注入 header）
code=$(curl -s -m 5 -o /dev/null -w "%{http_code}" "${GATEWAY_URL}/v1/models")
check "GET /v1/models = 404（预期）" "404" "$code"

# 5) 两模型各自响应正确（max_tokens 给大：Qwen3 默认开思考模式会先耗 token）
for MODEL in "Qwen/Qwen3-8B" "Qwen/Qwen3-32B"; do
  R=$(curl -s -m 120 -X POST "${GATEWAY_URL}/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"${MODEL}\",\"messages\":[{\"role\":\"user\",\"content\":\"你是什么模型？一句话\"}],\"max_tokens\":800}")
  GOT=$(echo "$R" | python3 -c "import json,sys; print(json.load(sys.stdin)['model'])" 2>/dev/null)
  CONTENT=$(echo "$R" | python3 -c "
import json,sys
c=json.load(sys.stdin)['choices'][0]['message'].get('content') or ''
print(c[:40].replace(chr(10),' '))" 2>/dev/null)
  check "路由到 ${MODEL}" "$MODEL" "$GOT"
  echo "      回答：${CONTENT}"
done

# 6) 混发 6 请求（两模型交替，每个都应路由正确）
MIX_OK=0
for i in 1 2 3 4 5 6; do
  if [ $((i % 2)) -eq 0 ]; then WANT="Qwen/Qwen3-32B"; else WANT="Qwen/Qwen3-8B"; fi
  GOT=$(curl -s -m 120 -X POST "${GATEWAY_URL}/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"${WANT}\",\"messages\":[{\"role\":\"user\",\"content\":\"Say ${i}\"}],\"max_tokens\":2000}" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['model'])" 2>/dev/null)
  [ "$WANT" = "$GOT" ] && MIX_OK=$((MIX_OK+1)) || echo "      请求 ${i}：期望 ${WANT}，实际 ${GOT:-无响应}"
done
check "混发 6 请求全对" "6" "$MIX_OK"

echo
echo "════ 结果：${PASS} 通过 / ${FAIL} 失败 ════"
[ $FAIL -eq 0 ] && echo "🎉 全部通过" || exit 1
