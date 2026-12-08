# llm-d 中级实验系列（medium）

> 承接 basic1.md（Standalone 基础全部完成）与 others.md（进阶实验规划）。
> 本文件记录中级实验的实操过程。
> 架构原理已拆出到 **gateway-arch.md**，概念背景见 **concepts.md**。

## 目录

- [集群状态快照（实验一部署前）](#集群状态快照2026-12-07实验一部署前)
- [实验一：Gateway 模式（多模型路由）](#实验一gateway-模式多模型路由)
  - [前置条件](#前置条件对照-basic1md-清理记录)
  - [Gateway 选型](#gateway-选型一句话版)
  - [第 1 步：安装 Istio（只装 istiod 控制器）](#第-1-步安装-istio实际只装-istiod-控制器纯-gateway-无-mesh不动-doks-crd)
  - [第 2 步：创建一个 Istio Gateway](#第-2-步创建一个-istio-gateway)
    - [① 用 llm-d 的配方](#①-用-llm-d-的配方mediumgateway-istio)
    - [② 创建](#②-创建)
    - [③ 观测](#③-观测)
  - [第 3 步：部署 IPP](#第-3-步部署-ipp多模型路由的核心)
  - [第 4 步：模型映射 ConfigMap（IPP 的注册表）](#第-4-步模型映射-configmap给-ipp-的注册表向-ipp-登记认识哪些模型每模型一个)
  - [第 5 步：部署 vLLM 模型服务器](#第-5-步部署-vllm-模型服务器pod-本体此刻还无主入池是第-6-步的事)
  - [第 6 步：创建 InferencePool（圈 Model Server + 配 EPP）](#第-6-步创建-inferencepool圈-model-server--配-epp)
  - [第 7 步：HTTPRoute（分池规则）](#第-7-步httproutegateway-的分池规则每池一条header-匹配--进哪个池)
  - [第 8 步：验证](#第-8-步验证)
    - [观测：vLLM 指标采集（PodMonitor）](#观测vllm-指标采集podmonitor)
    - [压测：traffic-generator.py](#压测traffic-generatorpy)
  - [清理](#清理)

**前置：DOKS 1.37+ GPU 设备插件需显式开启（2026-12-08 踩坑）**

从 DOKS 1.37 起，GPU 设备插件**不再默认安装**。
MI325X 节点虽然有 `amd.com/gpu=1` 标签和 taint，
但 `allocatable` 里没有 `amd.com/gpu` 资源 → Pod 请求 GPU 会 Insufficient → Pending。
解决（一条命令）：

```bash
doctl kubernetes cluster update rs-nyc2-solutions --enable-amd-gpu-device-plugin
# → 自动在 GPU 节点部署 amd-gpu-device-plugin DaemonSet
# 验证：
kubectl get ds -n kube-system | grep amd-gpu-device-plugin     # Desired=1 Ready=1
kubectl get node rs-mi325x-pool-3tyz3m -o json | python3 -c "
import json,sys; a=json.load(sys.stdin)['status']['allocatable']
print('amd.com/gpu:', a.get('amd.com/gpu', 'NOT AVAILABLE'))"
```

**进度**

- [x] 实验一：Gateway 模式（多模型路由；选型定案：Istio 纯 Gateway 无 Mesh，
      决策过程见 concepts.md 2.4.4）
      - [x] 第 1 步：安装 Istio（重装：只装 istiod，无默认 ingressgateway，Cilium 共存 ✅）
      - [x] 第 2 步：创建 Istio Gateway（medium1-inference-gateway；PROGRAMMED=True；专属 Envoy Pod
            Running；独立 NodePort Service 30080 外部可达 HTTP 404=监听正常）
      - [x] 第 3 步：部署 IPP（payload-processor 1/1 Running；gRPC ext-proc :9004）
      - [x] 第 4 步：模型映射 ConfigMap ×2（IPP reconcile 日志确认发现两个模型）
      - [x] 第 5 步：部署两个模型服务器（异构：2×Qwen3-8B on H100 + 1×Qwen3-32B on MI325X，
            3/3 Running；AMD 设备插件踩坑已解决——见文档开头前置段）
      - [x] 第 6 步：创建 InferencePool ×2（圈 Model Server + 配 EPP，Router Gateway chart）
            事后补开 EPP 监控（helm upgrade + monitoring.enabled，三个踩坑：401 鉴权/
            secretName 撞名/4 核放不下——见第 6 步）；Router 面板双 up
      - [x] 第 7 步：HTTPRoute ×2（按 X-Gateway-Base-Model-Name header 分池）
      - [x] 第 8 步：完整验证（verify-gateway.sh 实跑 8/8 通过：双模型响应+混发 6/6 路由对）
      - [x] 观测：vllm-medium1 PodMonitor（3 target 全 up，decode role 自动覆盖新池）
      - [x] 压测：traffic-generator.py（30s/8 并发：412 请求 0 错 0 路由错，≈13.3 req/s）
      - [x] Gateway 重命名：llm-d-inference-gateway → medium1-inference-gateway（2026-12-08）
            踩坑：IPP 的 --set inferenceGateway.name 也要跟着改——不改则新 Gateway 下
            Envoy 不调 IPP → 无路由 header → 404；重装 IPP（helm upgrade）后恢复

**集群状态快照（2026-12-07，实验一部署前）**

（实验一部署后差异：llm-d-medium1 ns 新增 7 Pod / 2 Pool / 2 release；
监控栈 43 面板含 AMD；GPU 节点已被两个模型占用。）

| 节点池 | 规格 | 数量 | 状态 |
|---|---|---|---|
| rs-cpu-pool | s-4vcpu-16gb（4核/16G） | 3 | 全 Ready |
| rs-h100-pool | gpu-h100x1-80gb（单卡 H100） | 3 | 全 Ready |
| rs-h200-pool | gpu-h200x1-141gb（单卡 H200） | **0** | **空池**（节点已回收） |
| rs-mi325x-pool | gpu-mi325x1-256gb（单卡 MI325X） | 1 | Ready（2026-12-07 新建；taint `amd.com/gpu`，label gpu-brand=amd/gpu-model=mi325x） |

**业务/平台资源现状**

| 类别 | 状态 |
|---|---|
| llm-d 实验资源 | 全部已删（Router/vLLM/NodePort/PVC——见 basic1.md 清理记录） |
| 保留 | Secret llm-d-hf-token、PodMonitor qwen3b-vllm/nvidia-dcgm、GAIE CRD |
| 监控栈 | 10 Pod 全 Running（Prometheus+Grafana+NFS 持久化；面板数现为 43，见 monitoring.md） |
| default ns | h100-server（开发 Pod，挂 NFS 工作区） |
| GPU 节点 | 全空闲（vLLM 已删，DCGM util 0%） |

**H200 池说明**：节点池保留但节点数 0——需要时 `--count 1` 一条命令恢复
（`doctl kubernetes cluster node-pool update rs-nyc2-solutions rs-h200-pool --count 1`）。

**MI325X 节点**（2026-12-07）：
```bash
doctl kubernetes cluster node-pool create rs-nyc2-solutions \
  --name rs-mi325x-pool --size gpu-mi325x1-256gb --count 1
```
关键属性：taint `amd.com/gpu:NoSchedule`（AMD 版 toleration 写这个，与 H100 的
nvidia.com/gpu 平行）；label `gpu-brand=amd` + `gpu-model=mi325x`（nodeSelector 用）；
`amd.com/gpu=1` 设备资源已就绪；DOKS 自带 amd-device-metrics-exporter（AMD GPU 观测桥）。
用途：P/D 分离候选（256GB 显存适合 decode 角色，others.md 实验七）。

---

# 实验一：Gateway 模式（多模型路由）

> 官方参考：docs/infrastructure/gateway/（网关接入）+ guides/multi-model-routing/（多模型路由）
> 目标：一个 Gateway 入口服务 **Qwen3-8B + Qwen3-32B（或其它）两个模型**，按请求
> `model` 字段自动分池——两级决策：Gateway（选模型池）→ EPP（池内选 Pod）。

## 架构

架构已单独拆出：**gateway-arch.md**（请求完整路径、两次 ext_proc 对照、
三组件分工、ext_proc 的"看到" vs "承载"、IPP 解决的问题）。

## 前置条件（对照 basic1.md 清理记录）

| 项 | 状态 | 操作 |
|---|---|---|
| Gateway API 标准 CRD | DOKS 预装 v1.6.1 | **Istio 1.29 官方基准就是 v1.6.1——不动，不需要升级** |
| GAIE InferencePool CRD | 已装 v1.6.2 | 无需操作 |
| llm-d 实验资源 | 已删（Router/vLLM/NodePort/PVC） | 本实验全新建 |
| hf-cache PV | Released（NFS 权重在） | apply PVC 重新绑定即复用 |
| Secret llm-d-hf-token | 保留 | vLLM 重建直接引用 |
| vllm-podmonitor | 保留 | selector qwen3b 仍适用 |
| 监控栈+面板 | 全 Running | 不动 |

## Gateway 选型（一句话版）

**Istio 纯 Gateway（无 Mesh）**。完整决策过程（Cilium/agentgateway/EnvoyAI/Istio 四轮
排查、CEL 排查、CRD 澄清）见 **concepts.md 2.4.4**。

## 第 1 步：安装 Istio（实际只装 istiod 控制器；纯 Gateway 无 Mesh，不动 DOKS CRD）

**"安装 Istio" 实际上是安装 istiod——Istio 的 controller（控制面）**，本步全部产出就这一个 Pod：

- 它做的：watch K8s 对象（Gateway/HTTPRoute/InferencePool…）→ 翻译成 Envoy 配置 → xDS 推送
- 它不做的：不接流量、不装代理 Pod、不注入 sidecar——数据面 Envoy 由第 2 步的
  Gateway 声明触发，istiod 才拉起专属 Deployment

也就是说第 1 步装的是"翻译官"，"快递员"（Envoy）在第 2 步才出现。

```bash
# Gateway API CRD：DOKS 预装 v1.6.1 = Istio 1.29 官方基准版本，不需要升级
# GAIE InferencePool CRD：我们已装 v1.6.2，向后兼容 Istio 用的 v1.0.1
# → 零 CRD 操作

ISTIO_VERSION=1.29.2
curl -L https://istio.io/downloadIstio | ISTIO_VERSION=${ISTIO_VERSION} sh -
export PATH="$PWD/istio-${ISTIO_VERSION}/bin:$PATH"

# 两个 --set 各管一件事：
#   ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true
#     → 让 istiod 认识 InferencePool 作为 backendRef → 能调 EPP 做 ext_proc 智能调度
#     → 不开 = 和 Cilium 一样：HTTPRoute→InferencePool 空转（500）
#   components.ingressGateways[0].enabled=false
#     → 跳过 istioctl 默认装的 istio-ingressgateway Deployment（空转 Pod）
#     → 我们的 Gateway 声明会用 infrastructure.parametersRef 触发创建专属代理实例，
#       默认代理无人用 → 不装（省 ~200MB 内存）
istioctl install -y \
  --set values.pilot.env.ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true \
  --set components.ingressGateways[0].enabled=false

# 验证：istiod Running（只有 1 个 Pod，不装 sidecar、不进 mesh）
kubectl get pods -n istio-system

# 确认没有 namespace 被 label 为注入（保险）
kubectl get ns --no-headers | awk '{print $1}' | xargs -I{} kubectl get ns {} -o jsonpath='{.metadata.labels.istio-injection}' 2>/dev/null | sort -u
```

**第 1 步验证结果（2026-12-08 重装实测）**：

```
NAME                      READY   STATUS    RESTARTS   AGE
istiod-77c7f746b9-6z7rf   1/1     Running   0          11s    ← 只有 istiod，无默认 gateway

GatewayClass:
cilium         io.cilium/gateway-controller   True   9d    ← DOKS 原有，不受影响
istio          istio.io/gateway-controller    True   8s    ← 新装，llm-d 用这个
istio-remote   istio.io/unmanaged-gateway     True   8s    ← Istio 自动注册的占位
```

- **Sidecar 注入**：✅ 零 namespace 被标记（vLLM/EPP Pod 不受影响）
- **Cilium 共存**：✅ GatewayClass `cilium` ACCEPTED 不变、CNI 正常
- **监控栈**：✅ 11 Pod 全 Running
- **没有默认 ingressgateway**（用 `enabled=false` 跳过）——Gateway 声明将触发创建专属代理 Pod

## 第 2 步：创建一个 Istio Gateway

**Gateway 是 Gateway API 的通用对象，不是 Istio 专属**——它成为 "Istio Gateway"，
是因为 recipe 的 istio patch 把 `gatewayClassName` 设为 `istio`；换成别的
gatewayClassName 就是别的网关，声明本身不用改（选型可轮换，见 concepts.md 2.4.4）。

### ① 用 llm-d 的配方（medium/gateway-istio/）

拷贝自 llm-d 官方 recipe（`llm-d/guides/recipes/gateway/`，release-1.0）：

- `base/`：Gateway 声明骨架，与实现无关（端口 80、允许路由、parametersRef）
- `istio/`：Istio patch（`gatewayClassName=istio`、开 GAIE ext_proc）+ ConfigMap（基础设施参数）
- 源目录还有 agentgateway/envoy-ai-gateway/kgateway 等 overlay——同一份 base 配不同 patch

改动仅两处：Gateway 名 → `medium1-inference-gateway`（原名 `llm-d-inference-gateway`
写死在 base/gateway.yaml，全文件替换）；不拷 `telemetry.yaml`（可选调试遥测）。

### ② 创建

```bash
export NAMESPACE=llm-d-medium1     # 本实验的命名空间（每 shell 都要 export）

kubectl kustomize medium/gateway-istio/istio    # 可选：预览渲染结果（base + patch 合并）
kubectl apply -k medium/gateway-istio/istio -n llm-d-medium1
# → gateway/medium1-inference-gateway + configmap/medium1-inference-gateway created（只有这 2 个对象）
```

名字 `medium1-inference-gateway` 写死在 recipe 里（不在命令里），所有资源名从它派生。

apply 后的翻译链（istiod 自动完成，正是第 1 步装的 controller 在干活）：

```
apply 写入 etcd → istiod watch 到 Gateway →
  ① 按 parametersRef 读 ConfigMap，创建专属 Envoy Deployment + Service
  ② xDS 把 Envoy 配置推给该 Pod → 监听 :80 → PROGRAMMED=True
```

Envoy 从头到尾不读 K8s 对象——只收 istiod 推的配置。声明→翻译→执行。

### ③ 观测

```bash
kubectl get gateway medium1-inference-gateway -n ${NAMESPACE}   # PROGRAMMED=True 即就绪
kubectl get all -n ${NAMESPACE}    # 专属代理 Pod Running + Service（ClusterIP）
```

实测（2026-12-08）：PROGRAMMED=True；地址 medium1-inference-gateway-istio.llm-d-medium1.svc.cluster.local；
Pod medium1-inference-gateway-istio-54445dd869-pblmm 1/1 Running。

**外部暴露**（recipe 默认 ClusterIP）：建独立 NodePort Service（`medium/gateway-nodeport-svc.yaml`，
用 istiod 打的 label selector 选中 Gateway Pod，NodePort 30080）：

```bash
kubectl apply -f medium/gateway-nodeport-svc.yaml -n ${NAMESPACE}
curl -s -m 5 http://162.243.66.67:30080/ -o /dev/null -w "%{http_code}\n"   # 404=监听正常（无路由=预期）
```

踩坑：patch 已有 Service 会被 istiod reconcile 冲回；改 ConfigMap 侵入 recipe——
独立 Service 最干净（卸载只删 llm-d-gateway-np，recipe 零侵入）。

**Gateway 与 Pod 的关联、代理部署模型（parametersRef 专属实例）**：机制说明已移入
材料注释——`medium/gateway-istio/base/gateway.yaml`（部署模型 + ownerRef 回收链）、
`medium/gateway-nodeport-svc.yaml`（label selector 为什么可靠）。要点：关联靠
ownerRef + label，不靠名字。

## 第 3 步：部署 IPP（多模型路由的核心）

```bash
git clone https://github.com/llm-d/llm-d-inference-payload-processor.git /tmp/ipp
helm install ipp /tmp/ipp/config/charts/payload-processor \
    --set provider.name=istio \
    --set inferenceGateway.name=medium1-inference-gateway \
    -n ${NAMESPACE}
kubectl get pods -n ${NAMESPACE} -l app=payload-processor    # Running
```

**`--set inferenceGateway.name` 的作用**：不是配置 Gateway，而是让 chart 渲染一个
EnvoyFilter（targetRef 指向该 Gateway，往其 HTTP 过滤链注入指向 IPP 的 ext_proc），
istiod 翻译后 Envoy 才会调 IPP——名字不匹配则过滤器挂不上 → 404（踩过）。

**"istiod 翻译" 具体指什么**（读经过 etcd，写不经过 etcd）：

```
读：  istiod 通过 API Server watch K8s 对象（Gateway/EnvoyFilter/HTTPRoute…，存在 etcd）
翻：  istiod 内存里把声明翻译成 Envoy 原生配置
      （EnvoyFilter"插一个 ext_proc"→ Envoy 的 HTTP filter chain 配置）
推：  xDS gRPC 长连接直接推给 Envoy Pod 的运行时内存
      ——不写回 etcd、不改任何 K8s 对象
```

所以 Envoy 的运行时配置不在 K8s 里（Deployment YAML 里搜不到 ext_proc 配置就是
这个原因）——你 apply 的对象只是"意图声明"，Envoy 内存里的配置才是翻译产物，
istiod 是唯一写入者。

## 第 4 步：模型映射 ConfigMap（给 IPP 的注册表——向 IPP 登记认识哪些模型，每模型一个）

这些 ConfigMap **只有 IPP 读**（watch `inference.llm-d.ai/ipp-managed=true` 标签，
收进内存查找表）；Envoy/istiod/HTTPRoute 不感知——它们只消费 IPP 注入的 header。
登记的模型才会被注入路由 header；没登记的 → HTTPRoute 匹配不上 → 404。

材料已固化：`medium/model-mapping-configmaps.yaml`（两个模型的 ConfigMap + 完整注释）。

```bash
kubectl apply -f medium/model-mapping-configmaps.yaml -n ${NAMESPACE}

# 验证：IPP 发现模型（reconcile 日志）
kubectl get cm -l inference.llm-d.ai/ipp-managed=true -n ${NAMESPACE}
kubectl logs -n ${NAMESPACE} -l app=payload-processor | grep Reconciling | tail
```

**第 4 步验证结果（2026-12-08 实测）**：
- 两个 ConfigMap 创建（qwen3-8b-model-mapping、qwen3-32b-model-mapping）
- IPP reconcile 日志确认两个模型都被发现
- 踩坑：`kubectl apply -f` 忘了 `-n ${NAMESPACE}` → 落到 default ns，需删掉重建

## 第 5 步：部署 vLLM 模型服务器（Pod 本体，此刻还"无主"——入池是第 6 步的事）

| 模型 | 入池标签 | GPU | 副本 | 镜像 |
|---|---|---|---|---|
| Qwen3-8B | `gw-qwen3-8b` | 1×H100（TP=1） | 2 | vllm-openai（NVIDIA） |
| Qwen3-32B | `gw-qwen3-32b` | 1×MI325（TP=1，256GB 足够 32B） | 1 | vllm-openai-rocm（AMD） |

材料已固化：`medium/qwen3-8b-h100/` 和 `medium/qwen3-32b-mi325/`（各一个 kustomize
overlay，干跑已验证：模型名/标签/GPU 类型/副本数全对，32B 的镜像自动换成
vllm-openai-rocm、GPU 资源 amd.com/gpu）。

前置（一次性）：

```bash
# 1) HF Secret 复制到新 ns
kubectl get secret llm-d-hf-token -n llm-d-basic1 -o yaml | \
  sed 's/namespace: llm-d-basic1/namespace: llm-d-medium1/' | kubectl apply -f -

# 2) hf-cache PV 从 Released 恢复为 Available（清 claimRef）
kubectl patch pv hf-cache-nfs-pv --type=json -p '[{"op":"remove","path":"/spec/claimRef"}]'

# 3) 新 PVC（复用同一 NFS 权重缓存）
cat <<'EOF' | kubectl apply -f -
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: hf-cache
  namespace: llm-d-medium1
spec:
  accessModes: [ReadWriteOnce]
  resources: {requests: {storage: 30Gi}}
  storageClassName: prometheus-nfs
EOF
```

部署 + 验证：

```bash
# 4) 干跑渲染（各验证模型/GPU/标签/副本）
kubectl kustomize medium/qwen3-8b-h100   | grep -E "Qwen|gpu:|replicas"
kubectl kustomize medium/qwen3-32b-mi325 | grep -E "Qwen|gpu:|replicas"

# 5) 部署
kubectl apply -n ${NAMESPACE} -k medium/qwen3-8b-h100
kubectl apply -n ${NAMESPACE} -k medium/qwen3-32b-mi325

# 6) 等就绪（8B 在 H100 池、32B 在 MI325 池）
kubectl get pods -n ${NAMESPACE} -o wide
```

## 第 6 步：创建 InferencePool（圈 Model Server + 配 EPP）

**InferencePool 概念**：不是"Router + Model Server 加出来的实体"，而是一张
**轻量引用卡片**——本身不含任何算力：

```
InferencePool（CRD 对象）
├── selector: llm-d.ai/guide=gw-qwen3-8b     ← 圈定哪些 vLLM Pod 算我的人（第 5 步的 Model Server）
└── endpointControllerRef → EPP              ← 谁替我调度（本步 chart 装的 EPP）
```

一句话：**InferencePool = selector 圈定 Model Server + ref 指向 EPP**。
（注意写法：不写 `Pool = Model Server + EPP`——等号暗示"由两者组成"，
实际三者都是独立对象，删 Pool 不影响 vLLM/EPP。）

容量在 Model Server，调度在 EPP，池对象只负责**把两者绑在一起并暴露给 Gateway API
消费**（HTTPRoute 的 backendRef 指它）。删掉 Pool 对象 vLLM Pod 照样跑——只是没人
路由过来了。"入池"成立的条件是 label 对上：第 5 步打的标签 = Pool 的 selector。

**第 5 步只造了 vLLM Pod（"无主"），本步才让它们"入池"**：Router Gateway chart 装
两样东西——InferencePool（上述卡片）+ EPP（该池的调度器 Deployment）。
池名即 helm release 名（gw-qwen3-8b / gw-qwen3-32b）。

```bash
export NAMESPACE=llm-d-medium1
export ROUTER_GATEWAY_CHART=oci://ghcr.io/llm-d/charts/llm-d-router-gateway
export ROUTER_CHART_VERSION=v1.0.0

# ── Pool 1：Qwen3-8B（选中 2×H100 上的 vLLM Pod）──
helm install gw-qwen3-8b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-8b" \
  --set httpRoute.create=false \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}

# ── Pool 2：Qwen3-32B（选中 MI325X 上的 vLLM Pod；只有 selector 不同）──
helm install gw-qwen3-32b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-32b" \
  --set httpRoute.create=false \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}
```

三个 --set 各管一件事：
- `provider.name=istio`：渲染 Istio 专属部件（DestinationRule，EPP 与 Envoy 的连接参数）
- `router.modelServers.matchLabels.llm-d\.ai/guide=<池名>`：**InferencePool 的 selector**——谁入池（转义 `\.` 是因为 label key 带点）
- `httpRoute.create=false`：不要 chart 自建的 catch-all 路由（第 7 步我们按 model header 手工分发，两者会冲突）

**事后补开监控的 helm upgrade**（2026-12-08 实操——初装漏了监控开关，Router 面板全空）：

发现链：llm-d Router Dashboard 空 → 查 Prometheus 无 EPP target → Gateway 版 chart
默认 `router.monitoring.prometheus.enabled=false`（standalone 版有 monitoring 开关，
Gateway 版漏配——EPP 指标没人抓）。补开不能用手工 PodMonitor：EPP 的 /metrics
强制鉴权（401，TokenReview + RBAC 校验），只有 chart 的 auth 机制能过。

```bash
# ── Pool 1：Qwen3-8B ──
helm upgrade gw-qwen3-8b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-8b" \
  --set httpRoute.create=false \
  --set router.monitoring.prometheus.enabled=true \
  --set router.monitoring.prometheus.auth.secretName=gw-qwen3-8b-metrics-reader \
  --set router.epp.resources.requests.cpu=2 \
  --set router.epp.resources.requests.memory=2Gi \
  --set router.epp.resources.limits.memory=4Gi \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}

# ── Pool 2：Qwen3-32B（selector/secretName 换 32b，其余完全相同）──
helm upgrade gw-qwen3-32b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-32b" \
  --set httpRoute.create=false \
  --set router.monitoring.prometheus.enabled=true \
  --set router.monitoring.prometheus.auth.secretName=gw-qwen3-32b-metrics-reader \
  --set router.epp.resources.requests.cpu=2 \
  --set router.epp.resources.requests.memory=2Gi \
  --set router.epp.resources.limits.memory=4Gi \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}
```

三个新 --set 各管一件事：
- `router.monitoring.prometheus.enabled=true`：chart 自动建三件套——ServiceMonitor
  （端口 http-metrics/9090，带 Bearer 鉴权）+ SA token Secret + 集群级 RBAC
  （EPP 鉴权靠这套，手工 PodMonitor 过不了 401）
- `router.monitoring.prometheus.auth.secretName=<池名>-metrics-reader`：token Secret
  名字。**同 ns 2 个 release，必须显式指定**——不写则两个都用 chart 写死的默认名
  `inference-gateway-sa-metrics-reader-secret`，第二个 release 创建同名 Secret 时
  被 Helm 归属校验拒绝（踩坑实测：报 `meta.helm.sh/release-name must equal
  "gw-qwen3-32b": current value is "gw-qwen3-8b"` → upgrade 失败）。
  规则上只需名字不重复（只给一池改名也行）；**两池各指定**是选择对称命名
  `<池名>-metrics-reader`，一眼看出归属、第三池照抄。对比：basic1 单 release
  没写这行也正常——默认名不撞，整条链（创建 Secret → ServiceMonitor 引用 →
  Prometheus 带 token 抓取）全自动无感
- `router.epp.resources.requests.cpu=2 / memory=2Gi`：**必降**——optimized-baseline
  给 EPP 配 4 核，CPU 池已放不下 → 新 EPP Pod Pending（踩坑：upgrade 滚动删旧 Pod
  后调度不回去）；EPP 只是调度器，2 核足够

踩坑注记：upgrade 时 label key 的 `\.` 要整体加引号（`"router...llm-d\.ai/guide=..."`
）——裸写会被 bash 吃掉反斜杠，key 解析成 `llm-d` → InferencePool 校验失败。

**upgrade 验证**：升级后等 operator reconcile（~1 分钟），Prometheus targets 出现
`gw-qwen3-8b-epp`/`gw-qwen3-32b-epp` 双 up（注意 job 名是 Service 名，不是
serviceMonitor 路径）；每个 EPP 吐 ~260 指标族，Router 面板有数据。

产物核对（ns 里多出的两个 token Secret，各归各的 release，ServiceMonitor 按名引用）：

```
$ kubectl -n llm-d-medium1 get secret
gw-qwen3-32b-metrics-reader   kubernetes.io/service-account-token   3   26m
gw-qwen3-8b-metrics-reader    kubernetes.io/service-account-token   3   26m
```

（排查期手工建的试验 Secret `epp-metrics-token` 已删——不走 chart 的孤儿资源，
helm uninstall 不会回收，需手动清理。）

**install 验证**：

```bash
kubectl get inferencepool -n ${NAMESPACE}
# gw-qwen3-8b / gw-qwen3-32b，endpointControllerRef 指向各自的 EPP
helm ls -n ${NAMESPACE}    # 两个 release：llm-d-router-gateway-v1.0.0
```

## 第 7 步：HTTPRoute（Gateway 的分池规则，每池一条：header 匹配 → 进哪个池）

给 **Gateway（Envoy）** 配路由规则——istiod 翻译进 Envoy 路由表；池本身不感知。
每池一条，与第 6 步的池一一对应：

| HTTPRoute | 匹配 header（IPP 注入的） | backendRef（第 6 步的池） |
|---|---|---|
| qwen3-8b-route | `X-Gateway-Base-Model-Name: Qwen/Qwen3-8B` | InferencePool gw-qwen3-8b |
| qwen3-32b-route | `X-Gateway-Base-Model-Name: Qwen/Qwen3-32B` | InferencePool gw-qwen3-32b |

**HTTPRoute 如何把 EPP 接进 Gateway**——它是"触发器"，真正的接线是 istiod
翻译时沿三级引用链完成的：

```
HTTPRoute（本步）
  └── backendRef: InferencePool gw-qwen3-8b（第 6 步）
        └── endpointControllerRef → EPP
              ↑ istiod 翻译 HTTPRoute 时，沿这条链把 EPP 接成该路由的 ext_proc ② 目标
```

- HTTPRoute 里没有 EPP——"谁调度这个池"存在 Pool 对象的 `endpointControllerRef` 里
- 接线靠第 1 步开的 `ENABLE_GATEWAY_API_INFERENCE_EXTENSION`（GAIE 机制）：istiod
  认识"backendRef 是 InferencePool"，翻译路由时顺带插入指向 EPP 的 ext_proc
- 没有这条 HTTPRoute，EPP 就是孤立的（Cilium 空转 500 的根因：不认识 InferencePool
  → 翻译不出路由 → EPP 从未被接上）；ext_proc ①（IPP）不受影响——那条线是
  第 3 步 EnvoyFilter 建的，与 HTTPRoute 无关

材料已固化：`medium/httproutes.yaml`（两条路由完整 YAML，含关键行注释：
parentRef 挂 Gateway、header 由 IPP 注入、`group: inference.networking.k8s.io`
是 GAIE 扩展才能用 InferencePool 做 backend）。两条仅 header 值和池名不同。

```bash
kubectl apply -f medium/httproutes.yaml -n ${NAMESPACE}
kubectl get httproute -n ${NAMESPACE}     # 两条 Accepted=True
```

## 第 8 步：验证

验证已固化为脚本：**`medium/verify-gateway.sh`**（在 NUC 上直接运行）——
A 集群状态（Gateway PROGRAMMED / 7 Pod Running / 2 Pool / 2 Route Accepted）
+ B 外部 API（/v1/models 404 预期、双模型各自响应、混发 6 请求路由全对），逐项 ✅/❌。

```bash
bash medium/verify-gateway.sh            # 全部（集群 + 外部 API）
bash medium/verify-gateway.sh --ext-only # 只测外部 API（跳过 kubectl）
```

脚本没覆盖的补充项：

```bash
export GATEWAY_URL="http://162.243.66.67:30080"
export NAMESPACE=llm-d-medium1

# OpenAI SDK 兼容性（Qwen3 关思考模式，否则 max_tokens 被思考吃掉、content 为 None）
python3 -c "
from openai import OpenAI
client = OpenAI(base_url='${GATEWAY_URL}/v1', api_key='none')
resp = client.chat.completions.create(
    model='Qwen/Qwen3-8B', messages=[{'role':'user','content':'Hello'}], max_tokens=50,
    extra_body={'chat_template_kwargs': {'enable_thinking': False}})
print('model:', resp.model, '| content:', resp.choices[0].message.content[:30])"

# EPP 负载分布（8B 两副本是否均衡）
for p in $(kubectl get pods -n ${NAMESPACE} -l llm-d.ai/guide=gw-qwen3-8b -o name); do
  echo "$p: $(kubectl logs -n ${NAMESPACE} $p | grep -c 'POST /v1/chat/completions') requests"
done

# 排障入口：
#   IPP 日志（header 注入）：kubectl logs -n ${NAMESPACE} -l app=payload-processor --tail=20
#   EPP 日志（pool 归属）：kubectl logs -n ${NAMESPACE} deploy/<pool>-epp --tail=20
#   HTTPRoute 状态：kubectl describe httproute <name> -n ${NAMESPACE}
#   Gateway 状态：kubectl describe gateway medium1-inference-gateway -n ${NAMESPACE}
```

### 实测结果（2026-12-08，verify-gateway.sh 实跑）

```
8 通过 / 0 失败 🎉
Gateway PROGRAMMED；7/7 Pod Running；2 Pool；2 Route Accepted
Qwen3-8B → 通义千问（H100 池）；Qwen3-32B → 通义千问（MI325X 池）
混发 6 请求：6/6 全对；GET /v1/models：404（预期）
（此前手工测试另测得：EPP 分布 8B 两副本 4/2 均衡；32B 单副本 5 请求）
```

### 观测：vLLM 指标采集（PodMonitor）

旧的 `qwen3b-vllm` PodMonitor 只覆盖 basic1——medium1 的 3 个 vLLM Pod 需要
新的采集规则（材料：`medium/targets/vllm-podmonitor-medium1.yaml`）：

```bash
kubectl apply -f medium/targets/vllm-podmonitor-medium1.yaml
```

- selector 用 `llm-d.ai/role: decode`（不按池名单选）——以后加第三个池，
  新 vLLM Pod 自动被采集，不用改
- 端口 `modelserver`/`/metrics`，15s 间隔；label `release: promstack` 与 operator 对齐
- 验证（Prometheus API 实查）：3 个 target 全 up（8B×2 + 32B×1），
  `vllm:num_requests_running` 已入库；DCGM（H100 GPU）3 个 target 原有覆盖不变
- Grafana llm-d vLLM 面板把过滤切到 `llm-d-medium1` 即可看到两池指标

### 压测：traffic-generator.py

持续给两个模型打大流量（材料：`medium/traffic-generator.py`，NUC 直接运行）：

```bash
python3 medium/traffic-generator.py                  # 8 并发两模型均分，60s
python3 medium/traffic-generator.py -c 16 -d 300     # 压 5 分钟
python3 medium/traffic-generator.py -m 8b            # 只打 8B（8b/32b/both）
```

- 每线程死循环发请求；随机 prompt、Qwen3 关思考模式、max_tokens=60
- **逐请求校验路由**（响应 model 字段 vs 请求）——wrong_route 单独计数，
  压测同时验证 Gateway 正确性
- 每 5s 打印 ok/err、P50、实时吞吐；Ctrl+C 停 → 汇总 P50/P95、tokens、req/s

**30s 实跑**（8 并发）：412 请求，0 错误、0 路由错，≈13.3 req/s；
8B 双副本 P50≈496ms，32B 单副本 P50≈1162ms——单副本先饱和，正好在 Grafana
面板上观察两池 QPS/TTFT/KV cache 差异与 EPP 均衡效果。

## 清理

```bash
# 按依赖倒序删（路由 → 池+EPP/IPP → 模型 → 网关本体 → 外部暴露 → 存储）
kubectl delete -n ${NAMESPACE} httproute/qwen3-8b-route httproute/qwen3-32b-route
helm uninstall -n ${NAMESPACE} ipp gw-qwen3-8b gw-qwen3-32b   # IPP + 2×(EPP+InferencePool) + EnvoyFilter
kubectl delete -n ${NAMESPACE} deploy/gw-qwen3-8b-decode deploy/gw-qwen3-32b-decode
kubectl delete -n ${NAMESPACE} configmap -l inference.llm-d.ai/ipp-managed=true
kubectl delete -k medium/gateway-istio/istio -n ${NAMESPACE}  # Gateway + ConfigMap（istiod 自动回收 Envoy Deployment/Service）
kubectl delete -n ${NAMESPACE} svc llm-d-gateway-np pvc hf-cache
kubectl delete podmonitor vllm-medium1 -n monitoring   # medium1 专属的采集规则
# Istio 保留给后续实验（或 istioctl uninstall --purge -y && kubectl delete ns istio-system）
```
