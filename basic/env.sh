#!/usr/bin/env bash
# llm-d guides 共享环境变量（从 llm-d/guides/env.sh 拷贝，加了中文注释，仅供学习参考）
# 官方用法：在执行任何 guide 命令前 source 此文件
#   source ${REPO_ROOT}/guides/env.sh

# 仓库根目录的绝对路径：所有后续命令拼路径的基础
export REPO_ROOT=${REPO_ROOT:-$(realpath "$(git rev-parse --show-toplevel 2>/dev/null)" 2>/dev/null)}

### 下载 CRD 用的各组件发布版本
# 注意：*_URL 变量每次 source 时都会重新计算；预先 export 的 *_URL 会被丢弃。
# 想锁定某个版本，export 对应的 *_VERSION 后再 source 本文件。

# Gateway API 标准 CRD 的版本与下载 URL（Gateway 模式才需要，Standalone 不用装核心 CRD）
# 这段 if 只做一件事：把版本号翻译成 GitHub release 下载路径，存进 GATEWAY_API_URL，
# 供后面的 kubectl apply -f https://github.com/kubernetes-sigs/gateway-api/${GATEWAY_API_URL}/xxx.yaml 使用。
# - 填具体版本（v1.6.2）→ URL = releases/download/v1.6.2（GitHub 固定版本下载路径）
# - 填 "latest"        → URL = releases/latest/download（GitHub "总是最新 release" 跳转路径）
# 注意：这里只是拼字符串，不下载任何东西；真正下载发生在引用此变量的 kubectl apply/curl。
# 这是 Gateway API"标准 CRD"（Gateway/HTTPRoute/GatewayClass 等 *.gateway.networking.k8s.io），
# 仅 Gateway 模式的指南引用它；并排的 GAIE_URL 结构相同但管 InferencePool CRD（两种模式都要）。
export GATEWAY_API_VERSION=v1.6.2
if [[ $GATEWAY_API_VERSION == "latest" ]]; then
  export GATEWAY_API_URL=releases/latest/download
else
  export GATEWAY_API_URL=releases/download/${GATEWAY_API_VERSION}
fi

# GAIE（Gateway API Inference Extension）CRD 的版本与下载 URL
# 提供 InferencePool / InferenceModel 等资源类型 —— 两种模式下都需要！
# （Quickstart 第 1 步 kubectl apply 的 CRD 就来自这个 URL）
export GAIE_VERSION=v1.6.2
if [[ $GAIE_VERSION == "latest" ]]; then
  export GAIE_URL=releases/latest/download
else
  export GAIE_URL=releases/download/${GAIE_VERSION}
fi

# llm-d/llm-router 自身 CRD 的版本与下载 URL（flowcontrol 指南会用到）
export ROUTER_RELEASE_VERSION=v1.0.0
if [[ $ROUTER_RELEASE_VERSION == "latest" ]]; then
  export ROUTER_RELEASE_URL=releases/latest/download
else
  export ROUTER_RELEASE_URL=releases/download/${ROUTER_RELEASE_VERSION}
fi

# LeaderWorkerSet 的发布版本：部署 DisaggregatedSet（P/D 分离拓扑）的指南会安装它
export LWS_VERSION="1.0.0"

### Router chart 的版本号与 OCI 仓库坐标
# helm install 的 --version 参数用 ROUTER_CHART_VERSION；
# Standalone 模式装 ROUTER_STANDALONE_CHART，Gateway 模式装 ROUTER_GATEWAY_CHART
export ROUTER_CHART_VERSION=v1.0.0
export ROUTER_STANDALONE_CHART=${ROUTER_STANDALONE_CHART:-oci://ghcr.io/llm-d/charts/llm-d-router-standalone}
export ROUTER_GATEWAY_CHART=${ROUTER_GATEWAY_CHART:-oci://ghcr.io/llm-d/charts/llm-d-router-gateway}

### Router chart 里的容器镜像坐标与 tag
# EPP（Endpoint Picker）镜像 —— Router 的核心决策组件
export ROUTER_EPP_VERSION=v1.0.0
export ROUTER_EPP_IMAGE=${ROUTER_EPP_IMAGE:-ghcr.io/llm-d/llm-d-router-endpoint-picker}

# router coordinator（异步 broker 前门）镜像
export ROUTER_COORDINATOR_VERSION=v1.0.0
export ROUTER_COORDINATOR_IMAGE=${ROUTER_COORDINATOR_IMAGE:-ghcr.io/llm-d/llm-d-router-coordinator}

# guide 验证步骤（发测试请求）用的临时 curl 测试镜像
export CURL_TEST_IMAGE=${CURL_TEST_IMAGE:-cfmanteiga/alpine-bash-curl-jq:latest}

### 加速器 / 模型引擎 守卫
# 在 guide.yaml 里声明了 support 矩阵的指南，会按
# guides/<guide>/modelserver/<ACCELERATOR_TYPE>/<MODEL_SERVER>/
# 的路径提供 overlay。
# 这段逻辑的作用：提前失败（并列出可用选项），而不是等到后面
# kubectl apply -k 时才因为目录不存在而报错。
if [[ -n "${GUIDE_NAME:-}" && -n "${ACCELERATOR_TYPE:-}" && -n "${MODEL_SERVER:-}" && -n "${REPO_ROOT:-}" ]]; then
  _llmd_guide_dir="${REPO_ROOT}/guides/${GUIDE_NAME}"
  # guide 也可能放在 guides/models/<guide> 下
  [[ ! -d "${_llmd_guide_dir}" && -d "${REPO_ROOT}/guides/models/${GUIDE_NAME}" ]] && _llmd_guide_dir="${REPO_ROOT}/guides/models/${GUIDE_NAME}"
  # 把 overlay 放在别处的指南（如 multimodal-serving 按拓扑分子目录）没有顶层
  # modelserver/ 目录，跳过检查
  if [[ -f "${_llmd_guide_dir}/guide.yaml" ]] && grep -q '^support:' "${_llmd_guide_dir}/guide.yaml" \
      && [[ -d "${_llmd_guide_dir}/modelserver" ]] \
      && [[ ! -d "${_llmd_guide_dir}/modelserver/${ACCELERATOR_TYPE}/${MODEL_SERVER}" ]]; then
    # 列出该加速器下实际支持的推理引擎（vllm/sglang/trtllm/vllmomni）
    _llmd_engines=$(cd "${_llmd_guide_dir}/modelserver/${ACCELERATOR_TYPE}" 2>/dev/null \
      && for d in vllm sglang trtllm vllmomni; do [[ -d "$d" ]] && printf '%s ' "$d"; done)
    echo "error: ${GUIDE_NAME} does not support MODEL_SERVER=${MODEL_SERVER} on ACCELERATOR_TYPE=${ACCELERATOR_TYPE}." >&2
    if [[ -n "${_llmd_engines}" ]]; then
      echo "       supported MODEL_SERVER values on ${ACCELERATOR_TYPE}: ${_llmd_engines}" >&2
    else
      echo "       ${ACCELERATOR_TYPE} has no configuration in this guide; see the support table in ${_llmd_guide_dir#"${REPO_ROOT}/"}/README.md" >&2
    fi
    unset _llmd_guide_dir _llmd_engines
    return 1 2>/dev/null || exit 1
  fi
  unset _llmd_guide_dir
fi
