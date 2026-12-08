# llm-d Standalone 系列实验

> 以 Standalone 模式为主线，从最简单的 Optimized Baseline 开始，逐步做一系列 llm-d 实验。
> 目标集群：rs-nyc2-solutions（DOKS，3×CPU + 3×H100 + 1×H200）。
> 实验过程记录在本文件；相关概念沉淀在 concepts.md、nfs.md、monitoring.md。

**目录**

- [第一部分：环境准备](#第一部分环境准备)（[0.1 集群](#01-集群已完成) · [0.2 克隆仓库](#02-克隆-llm-d-仓库已完成) · [0.3 环境变量](#03-设置指南环境变量已完成) · [0.4 安装 CRD](#04-安装-crd已完成) · [0.5 namespace+Secret](#05-创建-namespace-和-hf-token-secret已完成) · [0.6 监控栈](#06-安装-prometheus--grafana-监控栈promstack已完成2026-12-06)（→monitoring.md））
- [实验一：Quickstart（Optimized Baseline）](#实验一llm-d-quickstartoptimized-baseline)
  - [1. 部署 Router](#1-部署-llm-d-routerstandalone-模式已完成)
  - [2. 部署模型服务器](#2-部署模型服务器方案-bqwen3-8b--nfs-共享缓存)（2.1 定义 · 2.2 命令 · 2.3 检查点）
  - [3. 验证](#3-验证已完成2026-12-06) · [4. 对外暴露 NodePort](#4-对外暴露nodeport-30080已完成2026-12-06) · [5. 清理](#5-清理)
  - [观察点](#观察点结果回填) · [实验一总结：核心原理](#实验一总结核心原理)
- [实验二：Prefix Cache 亲和实测](#实验二prefix-cache-亲和实测已完成2026-12-06)
  - [方法](#方法) · [结果：两轮对比](#结果两轮对比正好演示亲和的建立过程) · [解读](#解读) · [结论](#结论)
- [实验三：可观测性（已建立）](#实验三可观测性已建立2026-12-06)
  - [三层观测面](#三层观测面全部已通) · [面板指南](#面板指南重点看哪几个怎么看) · [让曲线动起来](#让曲线动起来观测验证工具) · [剩余观察任务](#剩余观察任务后续实验)

**进度一览**

- [x] 第一部分：环境准备（0.1 集群 ~ 0.6 监控栈，全部完成）
- [x] 实验一 · 1. 部署 Router
- [x] 实验一 · 2. 部署模型服务器（Qwen3-8B + NFS 缓存，双副本零下载 2m47s）
- [x] 实验一 · 3. 验证（链路全通、均衡分布 20/31、命中率 ~60%）
- [x] 实验一 · 4. 对外暴露（NodePort 30080）+ 5. 清理流程验证（含 ns 卡 finalizer 手法）
- [x] 实验二：Prefix Cache 亲和实测（冷启动均摊 → 热请求粘住，hit rate 0→32%）
- [x] 实验三：可观测性（三层观测面全通：vLLM/EPP/GPU 名册与面板就绪）
- [x] Standalone 清理（2026-12-07）：Router/vLLM/NodePort/缓存 PVC 已删，监控栈保留
      ——Gateway 模式实验（others.md 实验四）就绪，详见文末「清理记录」
- [ ] 后续实验（others.md）：三套算法对比、Gateway 模式、认证/多租户、P/D 分离、KEDA…

---

# 第一部分：环境准备

> 全部完成（2026-12-06）。0.1~0.3 是任何实验的前置；0.4/0.5 是 llm-d 实验的地基；
> 0.6 是监控栈（平台级，Router 之前装好可让 monitoring 开关一步生效）。

## 0.1 集群（已完成）

创建（一次性；复现场景集群已存在，只需下方 kubeconfig 下载 + export 两行）：

```bash
doctl kubernetes cluster create rs-nyc2-solutions \
  --region nyc2 \
  --version 1.37.2-do.0 \
  --node-pool "name=rs-cpu-pool;size=s-4vcpu-16gb-320gb-intel;count=1" \
  --node-pool "name=rs-h100-pool;size=gpu-h100x1-80gb;count=1" \
  --tag "rs-test"

# kubeconfig 写独立文件（多集群互不污染）
doctl kubernetes cluster kubeconfig show rs-nyc2-solutions > ~/.kube/rs-nyc2-solutions.yaml

# ⚠️ 每个 Bash 调用/新 shell 都要重新 export KUBECONFIG！
# 默认 context 指向 sfo2 集群，漏设会把资源装错集群（踩过坑）
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
```

节点池调整（按需追加的历史命令，日后调规模照抄改 count 即可）：

```bash
doctl kubernetes cluster node-pool update rs-nyc2-solutions rs-h100-pool --count 3   # H100 1→3
doctl kubernetes cluster node-pool update rs-nyc2-solutions rs-cpu-pool --count 3    # CPU 1→3（监控栈用）
doctl kubernetes cluster node-pool create rs-nyc2-solutions \
  --name rs-h200-pool --size gpu-h200x1-141gb --count 1                             # 新建 H200 池
```

集群终态拓扑（2026-12-06）：

| 节点池 | 规格 | 数量 | 用途 |
|---|---|---|---|
| rs-cpu-pool | s-4vcpu-16gb（4核/16G） | 3 | Router（Envoy+EPP）、监控栈 |
| rs-h100-pool | gpu-h100x1-80gb（单卡 H100） | 3 | vLLM 模型服务器 |
| rs-h200-pool | gpu-h200x1-141gb（单卡 H200） | 1 | 预留（实验用） |

注意：GPU 节点带 `nvidia.com/gpu:NoSchedule` taint——CPU 负载（Router/监控）进不去（是好事），
GPU 负载（模型服务器）必须带 toleration（实验一 patch 里有）。

## 0.2 克隆 llm-d 仓库（已完成）

```bash
# 为什么克隆：实验的"配方"（env.sh 版本变量、router values、
# modelserver kustomize 目录、wait-for-pods-ready.sh）只在仓库的 guides/ 目录里，
# 不在任何 chart/镜像中。chart 装"软件"，repo guides 装"部署知识"。
# --depth 1 浅克隆省时省磁盘；-b release-1.0 锁定稳定分支，
# 保证 guides、chart 版本（v1.0.0）、文档三者一致。
cd ~/work/llmd
git clone --depth 1 -b release-1.0 https://github.com/llm-d/llm-d.git
cd llm-d
```

## 0.3 设置指南环境变量（已完成）

```bash
# source env.sh —— 做三件事：
# 1) 集中定义所有组件版本（CRD、chart、镜像），保证互相兼容；
#    每个 shell 都要重新 source。*_VERSION 是旋钮，改版本只动它
# 2) GUIDE_NAME/NAMESPACE：本次部署的名字和地盘——派生资源名（basic1-epp）、
#    隔离实验、方便整包删除
# 3) 守卫：提前检查 kustomize 目录是否存在，避免 apply 到一半才失败
export REPO_ROOT=$(realpath $(git rev-parse --show-toplevel))
source ${REPO_ROOT}/guides/env.sh
export GUIDE_NAME="basic1"
export NAMESPACE=llm-d-basic1

export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
```

`env.sh` 关键变量（已确认；中文注释版拷贝在 basic/env.sh）：
- `GAIE_URL=releases/download/v1.6.2`（Gateway API Inference Extension 版本）
- `ROUTER_STANDALONE_CHART=oci://ghcr.io/llm-d/charts/llm-d-router-standalone`
- `ROUTER_CHART_VERSION=v1.0.0`

## 0.4 安装 CRD（已完成）

GAIE 的 CRD，提供 InferencePool / InferenceModel 等资源类型：

```bash
kubectl apply -f https://github.com/kubernetes-sigs/gateway-api-inference-extension/releases/download/v1.6.2/v1-manifests.yaml
# → customresourcedefinition.apiextensions.k8s.io/inferencepools.inference.networking.k8s.io created

# 验证
kubectl get crd | grep inference.networking.k8s.io
# 实际结果：inferencepools.inference.networking.k8s.io  v1  v1.6.2
```

版本疑问：GAIE v1.6.2 与集群预装的 Gateway 标准 CRD v1.6.1（DOKS）不一致——**没问题**。
两者是不同 API 组（inference.networking.k8s.io vs gateway.networking.k8s.io），互不相干；
GAIE 全新安装不覆盖任何东西，标准 CRD 我们根本没碰；Standalone 模式下标准 CRD 也不参与。
只有将来走 Gateway 模式、需要 apply 标准 CRD 时才要先检查已有版本（见 concepts.md 的
CRD 版本检查 Topic）。另：v1-manifests.yaml 只含 InferencePool 一个 CRD
（v1 GA 阶段，InferenceModel 还未进 v1 manifests）。

## 0.5 创建 namespace 和 HF token Secret（已完成）

```bash
kubectl create namespace llm-d-basic1

# token 放在 ~/work/llmd/.env（格式：HF_TOKEN=hf_xxx），不写进文档
set -a; source ~/work/llmd/.env; set +a
kubectl create secret generic llm-d-hf-token \
  --from-literal=HF_TOKEN=${HF_TOKEN} -n ${NAMESPACE}

# 验证：llm-d-hf-token Opaque 1 ...
kubectl get secret llm-d-hf-token -n ${NAMESPACE}
```

## 0.6 安装 Prometheus + Grafana 监控栈（promstack）（已完成，2026-12-06）

已部署（完整安装命令、踩坑五则、dashboard 体系全部 **移入 monitoring.md**）。
要点速记：

- 栈：kube-prometheus-stack 装在独立 `monitoring` ns；Prometheus 50Gi + Grafana 10Gi
  均 NFS 持久化（storageClassName=prometheus-nfs，详见 nfs.md）
- 访问：Grafana `http://<节点IP>:30300`（admin + ~/.ssh/password）；
  Prometheus UI 用 port-forward 9090（Service Discovery 看 targets）
- 面板：40+ dashboards（promstack 预置 28 + llm-d 官方 12 + 手工 2：
  Views/Global + NVIDIA DCGM）——llm-d 官方面板用官方脚本装完即好（自带运行时
  数据源变量，无需适配）；grafana.com 单文件导出的面板才需要先适配
  （monitoring/dashboards/load-dashboards.sh 一条命令），详见 monitoring.md 第 6/7 节
- 指标接入：EPP（ServiceMonitor，Router install 时 --set 开启）；vLLM PodMonitor
  在 basic/vllm-podmonitor.yaml（实验材料）；DCGM GPU PodMonitor 在
  monitoring/targets/（平台级）——两者同样装在 monitoring ns
- **为什么 Router 之前装**：先有 ServiceMonitor CRD + Operator，Router install 才能一步
  带 monitoring 开关（顺序坑详见 monitoring.md 第 1 节）

---

# 实验一：llm-d Quickstart（Optimized Baseline）

> 官方文档：https://llm-d.ai/docs/getting-started/quickstart （release-1.0 分支）
> 场景：最简单的 Standalone 模式——Router（Envoy + EPP）+ 2 副本 vLLM
> 模型：初版 Qwen2.5-3B → 方案 B 升级为 Qwen3-8B + NFS 共享缓存（见第 2 步）
> 依赖：第一部分环境准备

## 1. 部署 llm-d Router（Standalone 模式）（已完成）

**具体安装的是什么**：

- chart：`llm-d-router-standalone` v1.0.0（OCI 拉取）——Envoy+EPP、SA/RBAC、Service、ConfigMap、InferencePool 的模板
- 配置：base.values.yaml（通用底座）+ optimized-baseline.values.yaml（配方覆盖层），注释版都在 `basic/`
- EPP 实际生效的调度插件链（optimized-baseline 的**硬亲和 prefix-aware 路由**，覆盖 chart 缺省的软亲和打分式插件；对比见 concepts.md 插件链 Topic）：

  ```
  approx-prefix-cache-producer   # 维护"前缀 → Pod"映射
  inflight-load-producer         # 采集各 Pod 在途负载
  → prefix-cache-affinity-filter # 先按前缀亲和硬过滤候选 Pod
  → token-load-scorer            # 再按 token 负载打分选最优
  ```

- InferencePool `basic1`：selector `llm-d.ai/guide=qwen3b`（第 2 步的 vLLM Pod 打此标签自动入池；本实验用 --set 把官方默认的 optimized-baseline 改成了 qwen3b，Pod 侧同步覆盖），endpointPickerRef → EPP
- peakPrefillThroughput=15928 按官方参考环境标定；本实验模型/TP 与标定环境不同，**失配**（可用，解读路由行为时注意）

创建的资源：

| 资源 | 作用 |
|---|---|
| Deployment（Envoy + EPP） | Envoy 数据面转发；EPP 决策面选 Pod |
| Service basic1-epp | 流量入口（第 3 步 curl 验证打的就是它） |
| InferencePool basic1 | 定义 vLLM 后端池：selector + endpointPickerRef |
| ServiceAccount + RBAC | EPP watch Pod / InferencePool 的权限 |
| ConfigMap | Envoy 配置 + EPP 调度插件配置 |

时序重点：装完时 InferencePool 是**空的**（selector 匹配不到 Pod），EPP 处于"就绪但没后端"状态，
直到第 2 步的 vLLM Pod 打标签自动入池——两边通过 label 解耦。Router 是轻量 CPU 负载，不占 GPU。

```bash
# 一步 install（所有 --set 一次到位，不需要事后 upgrade）：
#   qwen3b       —— InferencePool selector（官方默认 optimized-baseline，本实验改专属标识）
#   资源调小     —— 官方默认 EPP/Envoy 各 4CPU/8Gi，4 核 CPU 节点塞不下（Pod 必须整体落单节点）
#   monitoring   —— 开 EPP 指标出口（0.6 的栈就绪后可一步带上，ServiceMonitor 当场创建；
#                   装栈前开这个会报 no matches for kind "ServiceMonitor"，见 monitoring.md）
#   注意 --set 里 key 带点（llm-d.ai）必须 \. 转义且外层用单引号
helm install ${GUIDE_NAME} ${ROUTER_STANDALONE_CHART} \
  -f guides/recipes/router/base.values.yaml \
  -f guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set 'router.modelServers.matchLabels.llm-d\.ai/guide=qwen3b' \
  --set router.epp.resources.requests.cpu=500m \
  --set router.epp.resources.requests.memory=1Gi \
  --set router.proxy.resources.requests.cpu=500m \
  --set router.proxy.resources.requests.memory=1Gi \
  --set router.monitoring.prometheus.enabled=true \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}

# 验证
helm list -n ${NAMESPACE}
kubectl get deploy,svc,inferencepool -n ${NAMESPACE}
kubectl get inferencepool ${GUIDE_NAME} -n ${NAMESPACE} -o jsonpath='{.spec.selector}'
# monitoring 开启后验证抓取：Prometheus UI → Service Discovery 看 basic1-epp 9090 target up
```

**踩坑记录**：初次按官方 values 直接 install，EPP Pod 一直 Pending——生产规格默认值
（EPP 4CPU/8Gi + Envoy 4CPU/8Gi = Pod 合计 8CPU/16Gi）塞不进 4 核 CPU 节点
（Pod 必须整体落在单节点，扩节点也救不了），H100 节点又有 GPU taint 进不去。
解决：--set 调小请求（如上）。

**实际结果**（2026-12-06，监控栈就绪后重跑——本次带 monitoring 开关）：

```
deployment.apps/basic1-epp   1/1 Running（Pod 2/2，Envoy+EPP）
service/basic1-epp          ClusterIP 10.100.67.43  9002,9090,80/TCP
service/basic1-epp-model-servers  ClusterIP  None  8000/TCP（headless）
inferencepool/basic1        selector: llm-d.ai/guide=qwen3b，endpointPickerRef → basic1-epp
servicemonitor/basic1-epp-monitor  ← 本次新增（monitoring 开关的产物）：
  抓 basic1-epp:9090/metrics（10s，Bearer token 认证，chart 附带建了
  cluster-scoped RBAC + metrics-reader Secret）；Prometheus target **up** ✓
```

**结果说明**：`2/2` = **Envoy 和 EPP 运行在同一个 Pod 的两个容器里**（sidecar 模式）：

```
basic1-epp-5dd4cc588b-clsx7
  envoy-proxy  docker.io/envoyproxy/envoy:distroless-v1.33.2
              8081（流量入口，Service 80 → 8081）、19001（指标）
  epp          ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0
              9002（gRPC 决策接口，不对 Service 暴露）、9003（健康检查）、9090（指标）
```

- 为什么同 Pod：Envoy 每请求都要问 EPP"发给谁"（ext-proc），走 localhost loopback 微秒级；
  分开放两个 Pod 就多一次网络 RTT；且两者生命周期绑定（同滚动、同驱逐）
- `basic1-epp-model-servers`（headless 8000）：模型服务器服务发现用的内部 Service
- Service 只对外暴露 Envoy（80）；9002/9090 是 Pod 内/自用端口

## 2. 部署模型服务器（方案 B：Qwen3-8B + NFS 共享缓存）

> 2026-12-06 初版用 Qwen2.5-3B + hostPath 缓存（实验记录见 2.3/3 节）；
> 后升级为方案 B：**NFS 共享 HF 缓存，模型 Qwen3-8B**——NFS 上已有现成权重
> （h100-server 下过的 /workspace/data/hf），两个副本**零下载**直接加载，
> 这也是官方 model-cache 组件要求的 RWX 场景。换模型代价：加回
> --reasoning-parser=qwen3（Qwen3 有 thinking 模式）。

部署目标：**2 个 Qwen/Qwen3-8B vLLM 副本，每副本 1 张 H100（TP=1），8000 端口**，
模型权重走 NFS 共享缓存（hf-cache PVC），Pod 带 `llm-d.ai/guide=qwen3b` 标签
自动加入 InferencePool basic1。

实现方式：kustomize overlay（`basic/modelserver-qwen3-8b/`，两个文件）——
直接引用底座+组件（不引用官方 overlay），名字带本实验的 qwen3b- 前缀。

### 2.1 部署定义

**配置一览**：

| 项 | 值 |
|---|---|
| 模型 | Qwen/Qwen3-8B（NFS 缓存现成，零下载；bf16 约 16G，单卡 H100 宽裕） |
| 副本 / TP / GPU | 2 / TP=1 / 每副本 1 张 H100 |
| 端口 | 8000（对应 InferencePool targetPorts） |
| 资源 requests | 8CPU / 48Gi，shm 8Gi |
| 显存上限 | --gpu-memory-utilization=0.9（90%） |
| vLLM 参数 | --enable-auto-tool-choice --tool-call-parser=hermes --reasoning-parser=qwen3 --shutdown-timeout=45 |
| 凭证 | HF_TOKEN 取自 llm-d-hf-token Secret |
| 探针 | /health、/v1/models（startup 宽至 60 分钟等模型加载） |
| 调度 | nodeSelector 挑 H100 + toleration nvidia.com/gpu（DOKS taint，官方配方没有） |
| 模型缓存 | **NFS 共享 PVC hf-cache**（30Gi，挂 /workspace/data/hf）——多副本/新节点零下载 |
| 入池标签 | llm-d.ai/guide=qwen3b（与 InferencePool selector 两侧同步） |

**文件 1 `kustomization.yaml`**（不引用官方 overlay——直接引用它的下层，自己打前缀）：

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  # 底座：空模型服务器（Deployment 骨架 + 探针 + 公共 SA）
  - ../../llm-d/guides/recipes/modelserver/base/single-host/default
components:
  - ../../llm-d/guides/recipes/modelserver/components/images/gpu-vllm/release   # 占位镜像 → vllm-openai
  - ../../llm-d/guides/recipes/modelserver/components/graceful-shutdown          # SIGTERM 优雅退出
namePrefix: qwen3b-   # 渲染后资源名：qwen3b-decode、qwen3b-sa
labels:
  - pairs:
      llm-d.ai/guide: qwen3b       # 覆盖官方 optimized-baseline——本实验专属的入池标识
      llm-d.ai/model: Qwen3-8B     # 本实验的模型标识（NFS 缓存现成）
      llm-d.ai/accelerator-variant: gpu      # 原官方 overlay 的硬件标签，自行声明
      llm-d.ai/accelerator-vendor: nvidia
    includeSelectors: true
    includeTemplates: true
patches:
  - path: patch-vllm.yaml
```

**为什么不引用官方 overlay**：官方 overlay 会给资源打
`optimized-baseline-nvidia-gpu-vllm-` namePrefix，而 kustomize 的层级规则是
**只叠加、不能剥离下层前缀**——引用它名字就对不上实验标识。我们的 patch 是全量的
（模型/TP/GPU/资源/探针/卷全在内），不需要官方 patch，所以直接引用底座+组件、
自己打 `qwen3b-` 前缀，渲染产物：Deployment `qwen3b-decode`、SA `qwen3b-sa`。

**入池标签两侧同步**：InferencePool 的 selector 在第 1 步 helm install 时已用
`--set 'router.modelServers.matchLabels.llm-d\.ai/guide=qwen3b'` 指定为 qwen3b；
Pod 侧由本文件的 labels 区块覆盖。两侧一致（label/端口/命名空间三处对齐）——
这也是关联契约的体现：Pod 侧（kustomize labels）和池侧（helm values）各改各的。

resources 路径说明：相对路径的**起点是本文件（kustomization.yaml）所在的目录**，
即 `~/work/llmd/basic/modelserver-qwen3-8b/`；每 `../` 上爬一级：

```
~/work/llmd/basic/modelserver-qwen3-8b/    ← 本文件所在目录（起点）
../    → ~/work/llmd/basic/               ← 上爬 1 级
../../ → ~/work/llmd/                      ← 上爬 2 级（我们的 overlay 与仓库是兄弟目录）
../../llm-d/guides/recipes/modelserver/base/single-host/default
       └── 即仓库里的底座目录（components 两条同理）——上方文件1实际引用的就是这三条
```

kustomize 发现 resources/components 指向**目录**时，读该目录的 kustomization.yaml
并**递归**渲染整条引用链（底座 + 组件），把结果作为本层输入，再叠加本层的 labels/patches。
推论：这个 overlay 目录挪动位置会破坏相对路径，渲染即报错——位置是约定的一部分。

**文件 2 `patch-vllm.yaml`**（strategic merge patch，相对官方的全部差异）：

- 模型 args → `Qwen/Qwen3-8B`、`--tensor-parallel-size=1`、
  `--gpu-memory-utilization=0.9`（显存用量上限 90%，vLLM 默认也是 0.9，显式写出更清晰）
- 保留 `--reasoning-parser=qwen3`（Qwen3 有 thinking 模式需要解析；
  初版 Qwen2.5 时曾删——换回 Qwen3 就加回）
- `nvidia.com/gpu: 1`（requests+limits 两处）；memory 96Gi→48Gi / 128Gi→64Gi；shm 8Gi
- **toleration + nodeSelector（DOKS 专属，官方配方没有）**：H100 节点有
  `nvidia.com/gpu:NoSchedule` taint，不加 toleration 调度不进去（参考 default 命名空间
  h100-server Pod 的写法：`operator: Exists`）；
  nodeSelector `gpu-brand: nvidia` + `gpu-model: h100` 主动挑 H100 节点
  （上 H200 只改一个值：gpu-model: h200，toleration 不用动——同为 nvidia.com/gpu taint）
- **模型缓存（方案 B 核心）**：NFS PVC `hf-cache`（30Gi）挂到 `/workspace/data/hf`，
  `HF_HOME=/workspace/data/hf`——**指向 NFS 上现成的 HF 缓存**（h100-server 下过
  Qwen3-8B），两副本零下载直接加载。对比 hostPath：每节点一份→集群一份；新副本/
  新节点重新下载→零下载。这就是官方 model-cache 组件要求的 RWX 场景
  （官方组件走动态 RWX PVC；我们用静态 NFS PV 实现，PV/PVC 见 basic/storage/）
- 权限注意：NFS 缓存目录由 h100-server（root→nobody）创建，vLLM 容器 root 在
  root_squash 下同为 nobody → 同属主可写；HF 的 .locks 机制处理并发下载锁
- 保留：hermes 工具调用、HF_TOKEN env、探针、卷、replicas 2
- 注意：args 数组在 SMP 中**整体替换**不合并——官方的 args 必须完整抄进来再改，
  漏抄任何一条（如 --shutdown-timeout=45）该参数就静默消失

### 2.2 部署命令

```bash
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml   # 每个 shell 都要！

# ── 前置：模型缓存的 NFS PV + PVC（静态供给，basic/storage/；模型服务器不是
#    operator 部署，PVC 没人替建，两个都要手动 apply）──
kubectl apply -f ~/work/llmd/basic/storage/hf-cache-pv.yaml
kubectl apply -f ~/work/llmd/basic/storage/hf-cache-pvc.yaml
kubectl get pvc hf-cache -n llm-d-basic1          # Bound（30Gi 绑 hf-cache-nfs-pv）

# 渲染自检——apply 前的"打印预览"：只本地计算，不连集群、不创建任何资源
# kubectl kustomize <目录> 做的事：读该目录的 kustomization.yaml → 递归拉入引用链
# （官方 overlay → 组件 → 底座）→ 自底向上合并 → 把最终 manifests（SA + Deployment）
# 打到 stdout。渲染有错（路径断、YAML 缩进坏、patch 匹配键错）当场报错，
# 而不是等 apply 到一半才炸。
# grep 从输出里只捞关键断言：
#   Qwen/Qwen3-8B（模型对）、--tensor-parallel-size=1（TP 对）、
#   nvidia.com/gpu: 1（GPU 数对）、replicas: 2（副本对）、claimName: hf-cache（NFS 缓存对）
# 全部符合 → patch 没写坏，放心 apply；有缺 → 停下来修，集群一个字节没被碰
kubectl kustomize ~/work/llmd/basic/modelserver-qwen3-8b | \
  grep -E "Qwen|tensor-parallel|gpu:|replicas:|claimName"

# 部署：-k = 先渲染（与 kubectl kustomize 完全相同的计算），再把结果提交给集群 API
#   1) 读该目录 kustomization.yaml，递归拉入官方 overlay → 组件 → 底座，逐层合并出最终 manifests
#   2) 把渲染结果发给 API server 创建资源（没有就创建；改 patch 后再 apply 即滚动更新）
#   渲染自检时看到的内容 = 这里实际提交的内容
kubectl apply -n llm-d-basic1 -k ~/work/llmd/basic/modelserver-qwen3-8b

# 等 Pod 就绪（NFS 缓存现成，免下载，主要时间是权重加载）
bash ${REPO_ROOT}/guides/scripts/wait-for-pods-ready.sh \
  -l llm-d.ai/guide=qwen3b -n ${NAMESPACE}

# 或手动观察
kubectl get pods -n llm-d-basic1 -w
kubectl logs -n llm-d-basic1 -l llm-d.ai/guide=qwen3b -f

# ── vLLM 指标接入 Prometheus（0.6 的栈已就绪）──
# 为什么：vLLM Pod 在 :8000/metrics 一直吐指标（hit rate/KV cache/Running 数），
# 但 Prometheus 只抓"有名册"的目标——Router 有 chart 开关自动建名册，
# vLLM 没有（官方配方无监控开关），名册要自己写 = basic/vllm-podmonitor.yaml。
# 不部署它 → Grafana 的 llm-d vLLM Overview 面板 No data，实验二/三的
# hit rate 曲线、KEDA 扩缩依据全部不可见
kubectl apply -f ~/work/llmd/basic/vllm-podmonitor.yaml
# 验证：Prometheus UI → Service Discovery 出现 qwen3b Pod targets up；
# Grafana 的 llm-d vLLM Overview 面板出数据（面板与指标的对照见 2.3）
```

### 2.3 就绪后的检查点（方案 B 已验证，2026-12-06）

```bash
# 两个 vLLM Pod Ready、各占一台 H100
kubectl get pods -n llm-d-basic1 -o wide

# EPP 是否认领了后端：inflight-load-producer 注入 endpoint = 已入池
kubectl logs -n llm-d-basic1 deploy/basic1-epp -c epp | grep -c "Injected dynamic attribute into endpoint"

# vLLM 指标接入 Prometheus（PodMonitor；文件是实验材料放 basic/，
# 但 apply 到 monitoring ns——PodMonitor 须与 Prometheus 同 ns 才被 Operator 收）
kubectl apply -f ~/work/llmd/basic/vllm-podmonitor.yaml
# 验证：kubectl get podmonitor qwen3b-vllm -n monitoring；
# Prometheus 查询 vllm:prefix_cache_hits_total —— 两个 Pod 各一个序列
```

实际结果（2026-12-06，方案 B：Qwen3-8B + NFS 缓存）：

```
qwen3b-decode-...-vt9dt  1/1 Running  rs-h100-pool-3tqwvx   ← 各占一台 H100 ✓
qwen3b-decode-...-xxb58  1/1 Running  rs-h100-pool-3tqwvy   ✓
EPP 注入 endpoint ×2（InferencePool 0 → 2）✓
就绪总耗时 2m47s（两个副本）——NFS 零下载生效：
  日志只有 "Loading safetensors checkpoint shards: 5 个分片"（本地读），
  无任何 HuggingFace 下载进度条；耗时大头是权重读取 + torch.compile 首编
启动配置确认：model=Qwen/Qwen3-8B、reasoning_parser=qwen3、
  enable_prefix_caching=True（方案 B 三处修改全部生效）✓
Prometheus：basic1-epp target up + qwen3b-vllm Pod targets ×2 up；
  vllm:prefix_cache_hits_total 双 Pod 序列可查（值 0——尚无请求，发请求后会涨）
```
（初版 Qwen2.5-3B + hostPath 的历史结果已并入实验二记录，此处保留方案 B 实测）

**观测面板对照**（vllm-podmonitor 数据的看板）：

| 面板 | 消费指标 |
|---|---|
| llm-d vLLM Overview（官方脚本装的 12 个之一） | `vllm:prefix_cache_hits/queries_total`（hit rate）、`kv_cache_usage_perc`（KV cache）、`num_requests_running/waiting`、`generation_tokens_total`（吞吐） |
| 联动看（实验三压测姿势） | 同段流量下同时开 vLLM Overview（推理层）+ llm-d Router（路由层分布）+ NVIDIA DCGM（硬件层 GPU）——三份名册（vllm/EPP/dcgm PodMonitor）的成果对照 |

让曲线动起来：`basic/scripts/` 的 traffic-generator.py（压测型）或 verify_client.py
（轻量）。个别面板空 → 顶部变量下拉点回 All（浏览器旧会话可能记住空选择）。

影响说明（解读路由行为时注意）：
- 入池靠 `llm-d.ai/guide=qwen3b` 标签，与模型名无关；改标签需两侧同步
  （Pod 侧 kustomize labels + 池侧 helm --set，见 2.1「入池标签两侧同步」）
- EPP 标定值 peakPrefillThroughput 按官方参考环境标定，本实验环境不同会失配（可用）
- 以后改配置：编辑 patch-vllm.yaml → 重新 apply（声明式自动滚动），如 replicas 2→3

## 3. 验证（已完成，2026-12-06）

以下实测基于第 2 步的现行配置（Qwen3-8B + NFS 缓存；初版 Qwen2.5-3B 的验证记录
已并入实验二）。两种方式：**Python 客户端（本地运行，推荐）** 或 kubectl 临时 Pod。

方式一：Python 客户端 `basic/scripts/verify_client.py`（本地跑，走 NodePort 30080）：

```bash
pip install requests
python3 basic/scripts/verify_client.py                       # 冒烟 + 并发批量 + 同前缀两轮
python3 basic/scripts/verify_client.py --test smoke          # 只跑单请求
# 可改 --host <任一节点外网IP> --port 30080
# 输出：状态码/延迟分布/用量；同前缀两轮的延迟差是缓存命中旁证，
# 服务端验证（Pod 计数 + Prometheus vllm:prefix_cache_hits_total）见脚本尾部提示
```

方式二：kubectl 临时 Pod（集群内）：

```bash
# Router EPP Service 的 ClusterIP（每次重跑会变，动态取）
export IP=$(kubectl get service ${GUIDE_NAME}-epp -n ${NAMESPACE} -o jsonpath='{.spec.clusterIP}')

# 集群内起临时 Pod 发单个请求
kubectl run curl-test --rm -i --restart=Never --image=curlimages/curl -n ${NAMESPACE} -- \
  curl -s -X POST http://${IP}/v1/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "Qwen/Qwen3-8B", "prompt": "How are you today?", "max_tokens": 30}'

# 连发 8 个请求（一个临时 Pod 内循环），观察分布
kubectl run curl-batch --rm -i --restart=Never --image=curlimages/curl -n ${NAMESPACE} -- sh -c \
  'for i in 1 2 3 4 5 6 7 8; do curl -s -X POST http://${IP}/v1/completions \
   -H "Content-Type: application/json" -d "{\"model\": \"Qwen/Qwen3-8B\", \"prompt\": \"Story $i\", \"max_tokens\": 8}" \
   -o /dev/null -w "%{http_code} "; done; echo'

# 看每个 vLLM Pod 各服务了多少请求
for p in $(kubectl get pods -n llm-d-basic1 -l llm-d.ai/guide=qwen3b -o name); do \
  echo "$p: $(kubectl logs -n llm-d-basic1 $p | grep -c 'POST /v1/completions') requests"; done
# Prometheus 查前缀缓存命中（Grafana 同样可画）
#   vllm:prefix_cache_hits_total / vllm:prefix_cache_queries_total
```

**方案 B 实际结果**（2026-12-06，本地 verify_client.py + 服务端联合验证）：

客户端：
```
smoke    OK 0.36s（Qwen3-8B 正常生成）
batch    8/8 成功，墙钟 0.46s，延迟 p50 0.23s，合计 64 token
affinity 两轮各 8 请求：延迟均 ~0.20s（第 2 轮无肉眼差——40 token 的 prefill
        本就是毫秒级，max_tokens=4 主导延迟；此规模下客户端延迟不是好信号，
        缓存命中要看服务端指标 ↓）
```

服务端：
```
请求分布：vt9dt 20 / xxb58 31（两副本都活跃，EPP 均衡调度 ✓）
vllm:prefix_cache_hits_total：xxb58 464/815（57%）、vt9dt 336/512（66%）
  → 命中率 ~60%：同前缀请求落在已缓存该前缀的 Pod 上，APC 复用生效 ✓
  （两个 Pod 都有高命中：第 1 轮前缀散到两台后被各自缓存，第 2 轮无论
   路由到哪台都命中——与实验二"先建立映射"的结论一致）
监控链路完整验证：指标经 PodMonitor → Prometheus 可查（Grafana 可画同曲线）
```
（初版 9 请求 → 5/4 均衡分布的实测结论不变；方案 B 复测 51 请求 → 20/31 亦均衡）

## 4. 对外暴露（NodePort 30080）（已完成，2026-12-06）

`basic1-epp` Service 是 ClusterIP，仅集群内可达。对外暴露的语义：**暴露的是
Envoy 入口（80/8081），不是 EPP**——9002/9090 决策/指标口不能见外网。
chart 的 Service type 硬编码 ClusterIP（无 values 开关），所以**独立建一个 NodePort
Service**，selector 选中 Router Pod（标签 `llm-d-router-gateway: basic1-epp`）：

```bash
cat <<'EOF' | kubectl apply -f -
apiVersion: v1
kind: Service
metadata:
  name: qwen3b-nodeport
  namespace: llm-d-basic1
  labels:
    llm-d.ai/guide: qwen3b
spec:
  type: NodePort
  selector:
    llm-d-router-gateway: basic1-epp
  ports:
    - name: http
      port: 80
      targetPort: 8081   # 直达 Envoy
      nodePort: 30080
EOF
```

集群外访问（任一节点的外网 IP + 30080）：

```bash
curl -X POST http://<节点外网IP>:30080/v1/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "Qwen/Qwen3-8B", "prompt": "hello", "max_tokens": 16}'
```

实际结果（2026-12-06）：Service `qwen3b-nodeport`（80:30080）——方案 B 重跑时重建，
本地经 `http://162.243.66.67:30080` 冒烟验证通过（0.38s 正常生成）。
节点外网 IP 用 `kubectl get nodes -o wide` 任取一个。

注意：
- NodePort 是**公网暴露**（节点 IP + 30080 任何人可达），无 TLS——适合实验，
  生产用 DOKS LoadBalancer（可加限源注解）或 Gateway 模式
- 每个节点都有 30080，流量到哪个节点都会被转发到 Envoy（Cilium 处理跨节点转发）

## 5. 清理

```bash
helm uninstall ${GUIDE_NAME} -n ${NAMESPACE}
kubectl delete namespace ${NAMESPACE}

# vLLM PodMonitor 在 monitoring ns（不会随实验 ns 删除），需单独清理防孤儿：
kubectl delete podmonitor qwen3b-vllm -n monitoring

# ⚠️ ns 删除可能卡 Terminating（标准 finalizer 不清，内容其实已删空）：
# 摘除 finalizer 强制完成（内容已空时安全）
kubectl get ns ${NAMESPACE} -o json | python3 -c "
import json,sys
ns=json.load(sys.stdin)
ns['spec']['finalizers']=[]
json.dump(ns,sys.stdout)" > /tmp/ns.json
kubectl replace --raw /api/v1/namespaces/${NAMESPACE}/finalize -f /tmp/ns.json
```

## 观察点（结果回填）

- ✅ EPP 在两个 vLLM Pod 间做 endpoint 选择（load-aware 均衡：初版 5/4、方案 B 20/31）
- ✅ Envoy → EPP → InferencePool → vLLM Pod 的完整请求路径（端到端 200 OK）
- ✅ 同前缀请求粘住缓存持有者（实验二：冷启动 4/4 均摊 → 第 2 轮 5/1 粘住；hit rate 0→32%）
- ⬜ EPP 三套插件配置（optimized-baseline / default / payload-agnostic）切换对比——
  后续实验素材，见 others.md 实验三（切换：--set router.epp.pluginsConfigFile=...）
- 相关概念见 concepts.md；集群实际资源的 YAML 快照在 basic/yaml/

## 实验一总结：核心原理

一句话：**llm-d Router（= Envoy + EPP，一个入口 Pod 双容器）+ 一张关联登记表 + 一组 label 约定**，三者咬合，模型服务器按需随时加入。

1. **Router = Envoy + EPP 两件套的统称**（不是单个进程）：
   Envoy 是数据面（"把流量搬过去"）、EPP 是决策面（"决定搬给谁"）。
   实验一的实体是 basic1-epp Deployment——一个 Pod 两个容器：
   Envoy（8081 入口）+ EPP（9002，Pod 内私有）；流量过 Envoy 时本地 ext-proc 问 EPP"发给谁"。
   chart 名 llm-d-router-standalone 装的就是这套；Gateway 模式无非把 Envoy 换成网关实现
2. **InferencePool basic1 与 Router 同一 helm release 创建**：同一 chart 模板里的两样东西，
   装 Router 时顺手把登记表挂出；此刻池是空的、EPP 就绪但没后端。
   **池 ↔ EPP 的绑定**：池的 endpointPickerRef 引用 Service basic1-epp:9002
   （引用 Service 而非 Pod——EPP 扩缩/重建绑定不用改）；EPP 启动后 watch 所有池，
   发现被点名即认领（日志 "Reconciling InferencePool basic1"）——
   绑定 = 显式引用（池侧静态写死）+ 运行时认领（EPP 侧 reconcile）
3. **llm-d.ai/guide 绑定 model server**——双方各持一半约定，绑定是**运行时 label 匹配**，
   不是部署时接线：
   ```
   池侧（helm 写死）：selector: llm-d.ai/guide=qwen3b
   Pod 侧（overlay 打上）：label: llm-d.ai/guide=qwen3b
   ```
   模型服务器不需要知道自己会进哪个池，Pod 一起来 EPP 按 selector 扫描到就收编；
   Pod 增删自动入/出池，空池不报错——两侧解耦
4. **请求路径把三者串起来**：
   ```
   Client → 30080/80 → Envoy →（问）EPP →（按池的候选集选）→ qwen3b-decode Pod:8000
   ```
   其中 8000 是第三个约定（池的 targetPorts = Pod 的 containerPort）

```
┌────── llm-d Router：basic1-epp Pod（helm release basic1）──────┐
│  Envoy:8081（入口） ⇄ ext-proc ⇄ EPP:9002（决策）           │
└────────────────────┬───────────────────────────────────────┘
                     │ watch/认领
              InferencePool basic1（同一 release 创建）
                selector: llm-d.ai/guide=qwen3b
                targetPorts: 8000 → 绑定后续 model server
                     │ label 匹配（运行时）
        ┌────────────┴────────────┐
   qwen3b-decode #1:8000     qwen3b-decode #2:8000   （kustomize overlay 部署，各占 1 台 H100）
```

---

# 实验二：Prefix Cache 亲和实测（已完成，2026-12-06）

> 验证两件事：① EPP 的 prefix 亲和路由是否把同前缀请求粘到同一 Pod；
> ② vLLM 的 prefix caching 是否因此命中（hit rate 上升）。
> 环境：复用实验一时的初版配置（Router + 2×Qwen2.5-3B）；结论与模型无关，现行 Qwen3-8B 同样适用
> （方案 B 复测已印证：hit rate ~60%）。

## 方法

（历史记录：当时用初版配置与当时的 Service IP；复现请用变量取 IP、模型名按现行配置。
现成工具：basic/scripts/verify_client.py 的 --test affinity 即本方法的自动化版。）
发两轮共享长前缀的请求（前缀 ~40 token，8+6 个请求，前缀相同、仅结尾编号不同），
观察每轮请求落在哪个 Pod、以及 vLLM 日志的 `Prefix cache hit rate`：

```bash
kubectl run prefix-test --rm -i --restart=Never --image=curlimages/curl -n ${NAMESPACE} -- sh -c '
P="You are a senior Kubernetes engineer writing a training manual ... （~40 token 长前缀）"
for i in 1 2 3 4 5 6 7 8; do
  curl -s -X POST http://10.100.67.203/v1/completions -H "Content-Type: application/json" \
    -d "{"model": "Qwen/Qwen2.5-3B", "prompt": "$P number $i: distributed scheduling", "max_tokens": 4}" \
    -o /dev/null
done'

# 统计分布与命中率
for p in $(kubectl get pods -n ${NAMESPACE} -l llm-d.ai/guide=qwen3b -o name); do
  echo "$p: $(kubectl logs -n ${NAMESPACE} $p | grep -c 'POST /v1/completions') requests"
  kubectl logs -n ${NAMESPACE} $p --tail=6 | grep -oE "Prefix cache hit rate: [0-9.]+%"
done
```

## 结果：两轮对比，正好演示亲和的建立过程

| 轮次 | 分布 | 说明 |
|---|---|---|
| 第 1 轮（8 个同前缀请求） | khwcd 4 / z5ftv 4 | **冷启动**：EPP 的 approx-prefix-cache-producer 还没有映射，affinity filter 无从过滤，按负载均衡分 |
| 第 2 轮（6 个同前缀请求） | **khwcd 5 / z5ftv 1** | 映射已建立（"这个前缀在 khwcd"），affinity filter 生效——**粘住 khwcd** |

vLLM 侧证据（两 Pod 的 `Prefix cache hit rate` 从 0.0% → ~29% → 32.2%）：
**同一前缀重复到达后，prefill 复用了已缓存的 KV**——路由亲和 + APC 闭环成立。

## 解读

1. **EPP 不保留全量 prompt**：approx-prefix-cache-producer 维护近似的"前缀→Pod"映射，
   数据来源是路过的请求；第一轮请求过去它才"学会"这个前缀在哪——所以第一轮必然均衡
   （这是机制特性，不是故障）
2. **EPP 假设 Pod 开了 prefix caching**：实测确认 vLLM v0.31 默认
   `enable_prefix_caching=True`（启动日志可见）；若没开，affinity 再准也无收益
3. **"近似"的含义**：EPP 不知道 vLLM 内部缓存何时淘汰，只是推断"应该还在"——
   选错（缓存已被淘汰）的代价只是没省 prefill，不出错
4. hit rate 没到 100% 是正常的：指标是滑动窗口平均（含冷启动的 miss），且每次请求
   前缀末尾的 "number N" 部分不同（那部分必然 miss）

## 结论

prefix-cache-aware 路由的两段式价值实测成立：**冷启动轮均摊建立映射 → 后续同前缀请求
集中到缓存持有者 → vLLM 命中已缓存的 KV → prefill 省掉**。这正是普通 LB 做不到的
（普通 LB 每次都会把同前缀请求打散）。

---

# 实验三：可观测性（已建立，2026-12-06）

> 目标：推理链路的指标全部可采集、可看板。三份"名册"（监控配置）与面板均已部署并实测，
> 完整机制、踩坑与复现命令见 **monitoring.md**——本节只做盘点、看板指南与剩余任务。

## 三层观测面（全部已通）

| 层 | 采集对象 | 名册（谁建的） | 面板 |
|---|---|---|---|
| 推理业务 | vLLM：延迟/吞吐/KV cache/队列（引擎内部账本，只有 vLLM 自己知道） | `PodMonitor qwen3b-vllm`（自建，basic/vllm-podmonitor.yaml——官方配方无监控开关，Router 才有） | llm-d vLLM Overview |
| 路由决策 | EPP：每 endpoint 负载、亲和命中、队列；Envoy：连接/时延 | `ServiceMonitor basic1-epp-monitor`（Router chart 自动建，install 时 --set 开启） | llm-d Router |
| GPU 硬件 | DCGM：利用率/显存/温度/功耗（带 per-pod 归属、按节点可选） | `PodMonitor nvidia-dcgm`（自建，monitoring/targets/） | NVIDIA DCGM（12239） |

三层互补而非重复（一例：显存占用有两份数据——vLLM 报的 `kv_cache_usage_perc`
是"我用了多少当 KV cache"，DCGM 的 `FB_USED` 是"这块卡总共被谁占了"，数值不同、
回答的问题不同）。指标端口：EPP 9090 / Envoy 19001 / vLLM :8000/metrics。

## 面板指南

**日常主力四个**（按查询频率排序，Grafana 搜标题即达）：

| 面板 | 视角 | 看什么 | 解读要点 |
|---|---|---|---|
| **llm-d vLLM Overview** | 模型整体 | E2E/TTFT/ITL 分位数、吞吐、hit rate、KV cache、Running/Waiting | hit rate 高=亲和生效；Waiting 上涨=过载前兆（KEDA 扩容依据） |
| **llm-d Router** | 每个副本 | per-endpoint 负载、亲和命中、请求分布 | **副本不均只在它这里看得见**（EPP 指标天然按 endpoint=Pod 打标签）；同前缀流量是否趋于集中=实验二结论在图上 |
| **NVIDIA DCGM** | 每副本的 GPU | util/显存/功耗，per-pod 归属、按节点可筛 | 推理时 util 跑满为正常（这也是它不适合做伸缩指标的原因） |
| **Kubernetes / Views / Global** | 节点 | CPU/内存/网络 | 集群全局健康，区分"推理慢 vs 节点挤" |

**vLLM Overview 的聚合语义与盲区**（实测查询得出）：

- 12 个面板全部由 **vLLM Pod 自报**（`vllm:` 前缀；经 vllm-podmonitor 采集）；
  全部查询 `sum by(le)` 聚合、0 处按 pod 分组——语义是"**把副本当成一个逻辑服务**"。
  延迟分位数的算法正确：直方图桶先相加再算分位数 = 全体请求的真实分位数
  （不是各副本分位数平均的错误算法）
- **聚合掩盖三类信息**（per-server 视角的必要性）：
  ① 副本快慢差异——Router 面板才看得见
  ② **单副本故障被稀释**——副本 A hang 时健康副本让 p50 仍正常（最危险，
     只有 Waiting 上涨间接暴露）
  ③ KV cache 假象——两副本 95%+5% 聚合成"半满 50%"，实际一个快驱逐了
- 手查拆分（Explore，实测可用的指标名）：
  `vllm:kv_cache_usage_perc{namespace="llm-d-basic1"} by (pod)`

**llm-d Router 的三个区块**（数据源 = EPP 自报的 `llm_d_epp_*` 指标）：

| 区块 | 内容 | 解读 |
|---|---|---|
| ① Inference Pool | 平均 KV/队列 + **Queue Size Per Endpoint** | per-server 核心：每个 vLLM Pod 各排多少队（`by (model_server_endpoint, pod)`）——副本均衡与否看这里；实验二"5/1 粘住"在图上=两条曲线分叉 |
| ② Inference Objective | E2E 延迟（p50/90/95）、请求/错误速率、请求画像（token 数/大小） | EPP 侧测的 E2E 与 vLLM 自报的对照——两数对得上=路由层开销可忽略（EPP 读请求体做亲和，顺手统计画像） |
| ③ Flow Control Layer | 饱和度/队列深度/等待/公平性 | **当前 No data 是正常的**——未启用 flow-control 配方（others.md 实验六领域），启用后自然活 |

**排障两板**（出问题时才开）：
- **llm-d Diagnostic Drill-Down**：请求路径逐层下钻（Client→Envoy→EPP→vLLM 哪段慢）
- **llm-d Performance Dashboard**：KV cache 深挖（亲和 vs 负载的收益拆解）

## 让曲线动起来（观测验证工具）

```bash
python3 basic/scripts/traffic-generator.py --rps 5 --max-tokens 256   # 压测型
python3 basic/scripts/verify_client.py                                # 轻量（冒烟+批量+同前缀两轮）
```

**看板姿势**（压测时）：
1. 三层联动开三面板：vLLM Overview（推理）+ Router（路由）+ DCGM（硬件）——
   同段流量三层对照；发同前缀请求看 hit rate 与 Router 分布是否同步变化
2. 时间范围 **Last 15m + 刷新 30s**（默认窗口大，短实验看不清变化）
3. 个别面板空 → 顶部变量下拉点回 All（浏览器旧会话可能记住空选择）
4. 面板空先查对应名册 target up（来源见三层观测面表格）

## 剩余观察任务（后续实验）

- EPP 三套插件配置切换对比（optimized-baseline / default / payload-agnostic；
  切换 `--set router.epp.pluginsConfigFile=...`）——算法行为差异观察，
  见 others.md 实验三
- 监控栈部署、面板体系、DCGM 接入的完整过程：monitoring.md（1~9 节）


---

# 清理记录（2026-12-07，为 Gateway 模式实验让路）

## 删除的资源（Standalone 实验 + 业务暴露）

| 资源 | 状态 |
|---|---|
| helm release `basic1`（Router Deployment basic1-epp、Service、ServiceMonitor、RBAC、ConfigMap、InferencePool basic1） | 已删 |
| Service `qwen3b-nodeport`（NodePort 30080 业务暴露） | 已删 |
| Deployment `qwen3b-decode` + SA `qwen3b-sa`（2×Qwen3-8B vLLM） | 已删 |
| PVC `hf-cache`（模型缓存） | 已删 |
| ServiceMonitor `basic1-epp-monitor`（monitoring ns，随 helm release） | 已删 |

## 保留的资源（模式无关/Gateway 实验直接复用）

| 资源 | 说明 |
|---|---|
| PV `hf-cache-nfs-pv`（30Gi NFS） | **Released**——Retain 策略保留；Gateway 实验重用只需 apply PVC（basic/storage/hf-cache-pvc.yaml），数据还在 |
| Secret `llm-d-hf-token` | vLLM 重建仍需要 |
| PodMonitor `qwen3b-vllm`（monitoring ns） | 抓的是 vLLM Pod，模式无关 |
| PodMonitor `nvidia-dcgm` | GPU 硬件监控，模式无关 |
| 监控栈 9 组件 + 42 个面板 | 平台设施，未受影响 |
| namespace `llm-d-basic1` | 保留（Gateway 实验继续用，或按需删除） |
| GAIE CRD `inferencepools` | Gateway 模式同样需要 |

## PV Released 状态说明

hf-cache-nfs-pv 的 CLAIM 列显示 `llm-d-basic1/hf-cache`——PVC 已删但 PV 保留
（Retain 语义：K8s 无权处置存量存储）。**数据仍在 NFS**（/workspace/data/hf）。
Gateway 实验重用时 apply 同名 PVC 即可重新绑定（容量 30Gi 一致，bound 即可用）。
