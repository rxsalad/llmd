# llm-d 架构（llmd-arch）

> llm-d 架构全集，按"基础 → 模式与标准 → Gateway 机制落地"排序。
> 实验步骤见 medium1.md，通用概念（部署/调度算法/平台）见 concepts.md。

## 最小架构闭环（两个公式，全文的纲）

```
① Router = Envoy（数据面）+ EPP（决策面）
     Envoy 集成（Standalone：llm-d 打包、同 Pod）或分离（Gateway：网关装的
     独立 Deployment）——数据面始终是 Envoy，变的只是归属；EPP 恒归 llm-d

② InferencePool = 给 Model Server 指派 EPP，并把组合登记为可路由的后端
     ① selector 圈定一组 Model Server（谁是我的人）
     ② endpointPickerRef 指定一个 EPP（谁替我调度）
     ③ 作为 Gateway API 的 backend 暴露（HTTPRoute 的 backendRef 指它）
```

①是干活的两件套（转发 + 决策），②是 Router 与网关之间的**合同**——没有②的③项，
Envoy 根本不知道这批 vLLM Pod 的存在。三条部分 = ①的拆解（第一部分）→
①的 Envoy 归属变化与标准依据（第二部分）→ ②③在 Gateway 上的落地（第三部分）。

**目录**

- [第一部分：Router 组件与 InferencePool](#第一部分router-组件与-inferencepool)
  - [2.1 请求路径与角色分工](#21-请求路径与角色分工) · [2.2 InferencePool 登记表](#22-inferencepool--关联登记表) · [2.3 一池=一模型](#23-一个-inferencepool--一个模型的一组实例)
- [第二部分：模式与标准](#第二部分模式与标准)
  - [2.4 Router 两种模式](#24-router-两种模式) · [2.4.0 GAIE 与 llm-d](#240-gaie-与-llm-d-的关系标准与实现)
  - [ext_proc 简介](#ext_proc-external-processing-简介) · [ext_proc 三层辨析](#ext_proc-的三层辨析谁定义了什么) · [ext_proc 本质：解耦](#ext_proc-的本质把复杂逻辑从数据面引擎解耦出来)
  - [2.4.1 控制与转发分离（SDN 类比）](#241-控制与转发分离llm-d--sdn-思想在推理调度上的落地) · [2.4.1b Gateway ≠ Mesh](#241b-关键区分istio-gateway--istio-service-mesh)
  - [2.4.2 EPP 与池的配比](#242-epp-与池的配比每池独立一套11-vs-共享-epp1n) · [2.4.3 EPP 扩缩](#243-epp-部署形态默认单实例) · [2.4.4 Gateway 选型](#244-gateway-实现选型doks-实测--四轮排查定案-2026-12-07-08)
  - [2.4.5 三组件](#245-gateway-模式的架构三组件-ipp--epp--gateway)
- [第三部分：Gateway 请求路径与组件机制](#第三部分gateway-请求路径与组件机制)
  - [请求完整路径](#请求完整路径) · [两次 ext_proc 外部调用对照](#两次-ext_proc-外部调用对照)
  - [两次 ext_proc 调用的建立方式](#两次-ext_proc-调用的建立方式) · [三组件的分工](#三组件的分工)
  - [ext_proc 的"看到" vs "承载"](#关键机制ext_proc-的看到-vs-承载) · [IPP 解决的问题](#ipp-解决的问题)

# 第一部分：Router 组件与 InferencePool

> llm-d 的核心对象：Router 两件套的本质、InferencePool 关联登记表、池与 EPP
> 的绑定解析、一池=一模型。后续所有讨论（模式、网关、调度）都建立在这组概念上。

<a id="s21"></a>
## 2.1 请求路径与角色分工

**llm-d Router = Envoy + EPP 两件套的统称**（不是单个进程）——**两种模式都成立**：

```
llm-d Router = Envoy（数据面，"把流量搬过去"） + EPP（决策面，"决定搬给谁"）
```

差别不在公式，在 **Envoy 的归属**：

| | 数据面（Envoy） | 决策面（EPP） |
|---|---|---|
| Standalone | **llm-d 装的**（chart 打包，同 Pod） | llm-d 装的（同 Pod） |
| Gateway | **网关装的**（Istio 部署，独立 Deployment） | llm-d 装的（独立 Deployment） |

两种模式数据面都是 Envoy——Gateway 模式 llm-d 的 chart（llm-d-router-gateway）
只装 EPP，Envoy 由网关生态提供。所以"装 Router"在 Standalone 装出双容器 Pod，
在 Gateway 只装出 EPP Deployment——公式不变，归属边界移动。

Standalone 的对应实体（实验一）：`basic1-epp` Deployment（一个 Pod 两容器：
envoy-proxy + epp）+ InferencePool/RBAC/ConfigMap 配套。读文档看到 "Router"
在 Standalone 语境映射到这个 Pod，在 Gateway 语境映射到 EPP Deployment。

```
Client → Envoy（数据面，唯一转发者）→ 某个 vLLM Pod:8000
              │ 旁路 ext-proc 问 EPP："发给谁？" → 得到 podIP
```

- **Envoy = 数据面**：请求字节全走它（转发、连接、重试、观测），不知道选哪个 Pod
- **EPP = 控制面/决策面**：Envoy 每请求问一次（ext-proc——同 Pod localhost 微秒级
  （Standalone）或网络 Service 毫秒级（Gateway））；EPP 不碰请求体、不做转发；
  决策 O(1) 查表+打分，流量不过它，所以很轻
- **Endpoint**：一个 endpoint = 一个 vLLM Pod

EPP 对 Pod 状态的感知来自三个渠道（不是记全量请求账本）：
1. Kubernetes watch（Pod 健康/ready/Endpoint 变化——RBAC 存在的原因）
2. vLLM 指标（queue depth、KV cache 占用、前缀缓存命中）
3. 请求特征（当前 prompt 前缀 + 已知"前缀在哪个 Pod"的亲和映射）

EPP 维护"每个 Pod 的实时状态视图 + 前缀→Pod 映射"，不需持久化完整请求。

<a id="s22"></a>
## 2.2 InferencePool —— 关联登记表

GAIE 引入的 CRD。定义"一组提供同一模型的 vLLM Pod 集合"，本质是一份**关联登记表**：
把"哪个决策者 ↔ 哪批 Pod ↔ 什么端口"写在一处（selector、targetPorts、endpointPickerRef）。

- 它只记录关联，**不记录 EPP 工作参数**——插件链在 ConfigMap（EndpointPickerConfig），
  运行细节在 Deployment；分层使得换调度策略不动池对象
- 使用者与时机：Helm 安装时写一次；EPP 启动读它认领管辖区；运行时按 selector 发现成员
  （Pod 增删自动入/出池）；每请求被 EPP 间接消费；EPP 故障时 failureMode 兜底依据也来自它
- Envoy 从头到尾不读 InferencePool；Gateway 模式下 Gateway 实现也读它（作为 backend 挂载）

**池 ↔ EPP 的绑定（endpointPickerRef = 显式引用 + 运行时认领）**。

**endpointPickerRef 从哪来——helm install 渲染，用户不写**（basic1/medium1 实测）：

```
helm install <池名> llm-d-router(-standalone/-gateway) ...
  → chart 模板渲染一批 manifests（EPP Deployment/Service、RBAC、ConfigMap、InferencePool…）
  → 其中 InferencePool 模板：selector 用 --set 的值（谁入池），
    endpointPickerRef 写死指向本 release 的 EPP Service（<池名>-epp:9002，池归谁调度）
  → 提交 etcd → EPP 启动 reconcile 认领它
```

用户只影响两个字段：**池名**（= helm release 名）和 **selector**（`--set
router.modelServers.matchLabels`）；其余（endpointPickerRef、targetPorts 8000、
failureMode）都是 chart 模板的默认决策——池和 EPP 同 chart 安装，模板"知道"
该指向自家 Service。所以该对象的 YAML 要从集群实况取证（`kubectl get inferencepool
-o yaml`），它不是手写文件而是 helm 渲染 + 集群状态的产物（快照存 basic/yaml/、
medium/yaml/）。medium1 两池同理：两个 release 各渲染一个 Pool，各指各的 EPP。

实验一实际 YAML（basic1 的池，快照 basic/yaml/inferencepool_basic1.yaml）：

```yaml
spec:
  endpointPickerRef:
    kind: Service        # 引用的是 Service，不是 Pod/Deployment！
    name: basic1-epp
    port: {number: 9002} # EPP 的 gRPC 决策接口
    failureMode: FailOpen
```

三跳解析（中间隔标准 K8s 服务发现）：

```
InferencePool ─ ① Service basic1-epp:9002 ─ ② selector→EndpointSlice→Pod ─ ③ 9002 端口=epp 容器
```

好处：EPP 扩缩容/重建/IP 变化，绑定不用改——池永远只认 Service 名。
EPP 侧的反向认领：启动后 watch 所有 InferencePool（RBAC 的用途），发现哪个池的
endpointPickerRef 解析回来是自己背后的 Service，就认领"这个池的候选集归我管"——
绑定生效时刻是 EPP 第一次 reconcile 到该池，不是创建时。
三种绑定方式对比：池→EPP 用 Service 引用（解耦扩缩容）；池→vLLM Pod 用 label
匹配（松耦合）；Envoy→EPP 用同 Pod sidecar（本地 loopback）。

**"找 Pod"的两条路径（Envoy 与 EPP 完全不同）**：

- **EPP 通过 InferencePool 找 Pod**——池是它的"管辖范围说明书"：启动认领后拿到
  ① selector（成员匹配规则）② targetPorts（目标端口）；随后 EPP **直接 watch Pod**
  维护实时候选集（日志里的 `Pod added` 事件），不是每请求现查池；每请求在候选集里
  prefix 亲和 + 负载打分，选 1 个返回 `podIP:8000`
- **Envoy 不在这条链上**——它唯一的信息源是 EPP 的 ext-proc 回答，不知道池/selector/
  候选集存在；链条是 `EPP ← 池(selector) → Pod`，Envoy 只是"听答案的"
- 细节：池给 EPP 的是**匹配规则**而非成员清单——删掉池对象，EPP 失去管辖声明
  （多池归属判断失效），单池场景候选集还能撑一阵，但语义上已"无证驾驶"

**三方各自的"接头"（label 匹配 ≠ 对象引用）**：

```
vLLM Pod ──label 匹配──→ InferencePool ──endpointPickerRef──→ EPP（Service）
            ① llm-d.ai/guide=qwen3b           ② basic1-epp:9002
```

| 关系 | 靠什么 | 类型 |
|---|---|---|
| vLLM Pod ↔ InferencePool | `llm-d.ai/guide` 标签匹配 | label 选择器（松耦合） |
| InferencePool ↔ EPP | `endpointPickerRef` | 显式对象引用（强绑定） |
| Envoy ↔ EPP | 同 Pod sidecar（Standalone）/ Service:9002（Gateway） | ext-proc 调用 |

**llm-d.ai/guide 为何叫 "guide"**：来自 "Well-Lit Paths = Guides"——每个经过验证的部署配方
是一个 guide。标签字面语义是"按哪份配方部署"（溯源/provenance），guide 的 kustomize
给所有产物统一打标；因为配方 ≈ 一个模型的部署，被**借用**为入池 key。好处是语义复用；
代价是改标识要两侧同步（Pod 侧 kustomize labels + 池侧 helm values）。机制上就是普通 label。

**基数关系**（引用方向：pool → EPP）：

| 关系 | 允许 | 说明 |
|---|---|---|
| 1 EPP ← N InferencePool | ✅ | 多池指向同一 EPP，按请求所属池分区决策（多模型形态） |
| 1 InferencePool → N EPP | ❌ | endpointPickerRef 只有一个 |
| N 组"池+各自 EPP" | ✅ | 完全隔离，每 EPP 一份资源 |

实践：Standalone 一个 release 一套（自然 1:1）；Gateway 模式常共享 EPP 服务多池
（省资源、全局视野 vs 决策面变重、故障域变大）。

<a id="s23"></a>
## 2.3 一个 InferencePool = 一个模型的一组实例

```
InferencePool（selector: llm-d.ai/guide=...）
    ├── vLLM Pod #1（完整独立实例）
    └── vLLM Pod #2（完整独立实例，互相不知道）
```

三种"多"的概念（易混）：

| 概念 | 切什么 | 谁负责 |
|---|---|---|
| Tensor Parallel（TP） | 一个副本内部的多张 GPU | vLLM |
| 多副本 | 同一模型的多个实例，请求级选择 | EPP |
| 多 InferencePool | 多个不同模型，请求先选模型 | Gateway/HTTPRoute |

多模型的请求路径与第三部分"请求完整路径"是同一条链（EPP 是旁路顾问，
请求字节始终走 Envoy；详细步骤与图见第三部分）——多模型只多了一个分叉维度：

- **分叉①（选池）**：IPP 注入的 model header 匹配 HTTPRoute → 选 N 个池之一
- **分叉②（选 Pod）**：该池的 EPP 在池内副本间选一个（8B 池 ×2 副本、
  32B 池 ×1 副本——副本数由池决定，与路由无关）
- IPP/EPP/InferencePool 都不在数据路径上；主干始终是 Client → Envoy → vLLM Pod

---

# 第二部分：模式与标准

> 两种模式的取舍、GAIE 标准与实现、ext_proc 详解、控制与转发分离、部署形态、
> 网关选型。2.x 编号为 concepts.md 迁入时的原编号（外部引用以此为准）。

<a id="s24"></a>
## 2.4 Router 两种模式

**Standalone Mode（独立模式）**

- Envoy + EPP 同 Deployment，自带 Service 流量入口，不依赖任何 Gateway 实现
- 路径：`Client → <name>-epp Service → Envoy →（旁路问 EPP）→ vLLM`
- 安装：一个 chart（`llm-d-router-standalone`）
- 适合：学习/实验/PoC、无 Gateway 实现、单模型简单拓扑
- 局限：TLS 终止、多模型分发、认证限流等网关级能力要自己拼

**Gateway Mode（网关模式，生产推荐）**

- Gateway 实现（Istio/agentgateway 等）做流量入口，EPP 是其后端扩展
- 路径：`Client → Gateway（TLS/域名/路由）→（旁路问 EPP）→ vLLM`
- 安装：Gateway 实现 + Gateway API CRD + `llm-d-router` chart
- 适合：生产、多模型路由（HTTPRoute 按 `model` 字段分池）、需要标准网关能力

| | Standalone | Gateway |
|---|---|---|
| 流量入口 | Envoy（内置） | Gateway API 网关 |
| 部署复杂度 | 低（一个 chart） | 中（需网关实现） |
| 模型级路由 | 无 | HTTPRoute 按 model 分发 |
| 网关能力（TLS/认证/限流） | 自己拼 | 网关原生提供 |

**共同点**：EPP 核心能力（prefix 亲和、load-aware）两种模式完全一样——区别只在"流量从哪进来"。

**Gateway 模式对网关的核心要求**（2026-12-08 Cilium 实测补充）：
网关代理必须**原生支持 ext_proc gRPC 协议**——即能主动调 EPP 的 Service:9002、
拿到"发给哪个 Pod"的决策、再把请求字节转发到那个 Pod。不是所有网关都支持：

| 网关 | 支持方式 | 状态 |
|---|---|---|
| Istio | `ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true` | ✅ 官方推荐 |
| Cilium | `gatewayAPI.inferenceExtension.enabled=true` | ⚠️ v1.20 支持，但 DOKS 托管版开不了开关 |
| agentgateway | 原生支持 | ✅ 备选 |
| 普通 Service 路由 | 不走 EPP（无智能调度） | = 不用 llm-d |


**为什么既不绕过 EPP、也不能把 EPP 当 backendRef**：
绕过（HTTPRoute→Service 直连 vLLM）能跑但丢掉核心价值——无 prefix 亲和/load-aware
= 普通轮询 LB（实验二实测 hit rate 收益归零）。而当 backendRef 更不可能：EPP 是
决策器不是转发器——不收/不转请求字节，只对代理回答"发给哪个 Pod"，把它当
backendRef 等于"把顾客领到厨房调度员面前让他端菜"。数据面永远是 Gateway 的代理
在走，EPP 只在旁路给建议。

**Standalone vs Gateway 的本质区别**（核心认知）：

| | Standalone | Gateway |
|---|---|---|
| 数据面（转发） | Envoy sidecar（chart 自带） | Gateway 的代理（Istio/agentgateway） |
| EPP 位置 | 同 Pod sidecar，ext_proc 走 localhost:9002 | 独立 Deployment，ext_proc 走网络 Service:9002 |
| 部署命令 | `ROUTER_STANDALONE_CHART`（打包双容器） | `ROUTER_GATEWAY_CHART`（只装 EPP，网关提供数据面） |
| 两者的桥 | 同 Pod 天然绑定 | **InferencePool**（endpointPickerRef 告诉 Gateway EPP 在哪） |
| 对网关的要求 | 不需要网关 | **网关代理必须原生支持 ext_proc 协议**（主动调 EPP 的 gRPC） |

## 2.4.0 GAIE 与 llm-d 的关系：标准与实现

**GAIE 之于 Gateway API = 扩展之于基础**（父子关系，不是独立无关）：
Gateway API 定义了 HTTPRoute 的 backendRef 可以指向 Service（标准路由）；
GAIE **新增了一种后端类型 InferencePool**——让 backendRef 多了一个选项：

```
HTTPRoute.backendRef
  ├── Service          ← Gateway API 标准（轮询转发）
  └── InferencePool    ← GAIE 新增（EPP 智能选择）
        selector / targetPorts / endpointPickerRef / failureMode
```

> **★ 扩展的本质（本节最重要的一句）**：
> 让"后端"从 **"一个 Service（无智能）"** 变成 **"一个池 + EPP（有智能）"**。
>
> **依赖链**（三者缺一不可）：
> 没有 Gateway API 就没有 HTTPRoute——HTTPRoute 是 Gateway API 的 CRD；
> 没有 HTTPRoute 就没有人引用 InferencePool——池需要被 backendRef 指到才有意义。

（GAIE 仓库：kubernetes-sigs/gateway-api-inference-extension——同社区、子项目）

**Gateway API 本身支持多实现并存**（类比 OCI 标准 → Docker/containerd/Podman）：

```
Gateway API 标准
  ├── Cilium 实现    ← DOKS 用这个（gatewayClassName: cilium）
  ├── Istio 实现     ← GAIE 名单第一（gatewayClassName: istio）
  ├── agentgateway   ← Rust 轻量（gatewayClassName: agentgateway）
  └── NGINX / Higress / ACK ...
```

多个实现可同时安装（各自 GatewayClass 并存）；每个 Gateway 用
`gatewayClassName` 指定交给谁管；换实现只改这一行。
DOKS 用 Cilium 实现 Gateway API（自动建 DO LB），覆盖标准路由 ✅；
但推理扩展层（GAIE/InferencePool）Beta + DOKS 开不了开关 ❌。
DOKS 官方支持自定义 GatewayClass——装 agentgateway/Istio 合规且不冲突。

> **★ 方向辨析（本节第二重要的一句）**：
> GAIE 是 **Kubernetes 社区标准**，llm-d 是它的 EPP 实现。
> 方向不是 "GAIE 为 llm-d 服务"，是 **"llm-d 实现了 GAIE 契约"**——
> llm-d 是社区标准的实现者，不是标准的拥有者。

```
标准（kubernetes-sigs 上游）           实现（下游）
─────────────────────              ─────────────────
GAIE 契约：                         llm-d EPP（决策面的主要实现）
  InferencePool CRD                  Istio/Cilium/agentgateway（网关侧实现）
  EPP 协议（ext_proc/gRPC）           vLLM 生产者指标（数据源之一）
  路由语义（prefix/load/SLO）
```

类比（与 2.4.1 SDN 平行）：
- OpenFlow（标准）→ OpenDaylight/ONOS（控制器实现）→ 各种交换机（网关实现）
- GAIE（标准）→ llm-d EPP（EPP 实现）→ Istio/Cilium 等（网关实现）

**换网关不换 EPP 的原因**：EPP 按 GAIE 标准协议工作，任何实现了 GAIE 的网关
都能和它对话。开关（inferenceExtension / ENABLE_GATEWAY_API_INFERENCE_EXTENSION）
做的事：让网关的配置翻译器①认识 InferencePool → ②从中提取 EPP 地址 →
③在 Envoy 配置里注入 ext_proc gRPC 客户端。gRPC 本身不需要开关，开关加的是
**InferencePool 感知**。

这就是 llm-d 被称为"标准+生态"路线的原因——不做私有协议，做社区标准的实现者。

## GAIE 具体做了什么：拆成两层看

"HTTPRoute 按 header 匹配 → 选 InferencePool" 这句话里有两个贡献方：

```
HTTPRoute 按 header 匹配  →  选 InferencePool
└──────┬──────┘  └────────┬────────┘
  Gateway API 标准功能      GAIE 新增的后端类型
  （v1 就有 header 匹配）   （InferencePool 作为 backendRef 选项）
```

**GAIE 的贡献 = 定义了 InferencePool 作为 HTTPRoute 的新的 backend 类型**：
```
没有 GAIE：
  HTTPRoute.backendRef → Service（唯一选项）
  → Envoy 转发到 Service → kube-proxy 轮询 → 不知道选了哪个 Pod

有 GAIE：
  HTTPRoute.backendRef → InferencePool（新增）
  → Envoy 看到 kind=InferencePool
  → 读 spec.endpointPickerRef → 找到 EPP Service:9002
  → ext_proc 调 EPP → EPP 返回 podIP → Envoy 转发到那个 Pod
```

GAIE 还定义了 ext_proc 通信协议（Gateway 怎么问 EPP、EPP 怎么答）——
这两件事合起来，让"Istio 等 Gateway"和"llm-d EPP"能通过标准协议对话。

## 各组件的归属

| 组件 | 属于谁 | 什么层 |
|---|---|---|
| Gateway / HTTPRoute / header 匹配 | Gateway API 标准 | K8s 社区（v1 已有） |
| InferencePool + ext_proc 通信协议 | **GAIE**（Gateway API 推理扩展） | GAIE 标准 |
| IPP（body → header 翻译） | llm-d 生态 | 多模型路由组件（非 GAIE） |
| EPP 的具体实现 | **llm-d** | GAIE 决策侧的实现 |
| 网关的具体实现 | Istio / NGINX / agentgateway 等 | GAIE 转发侧的实现 |

## ext_proc（External Processing）简介

一句话：**Envoy 的"旁路处理器"协议——让外部进程参与每个请求的处理，
但请求字节始终走 Envoy。**

工作原理：

```
Client ──请求──→ Envoy ──headers+body 副本（gRPC）──→ 外部处理器
                Envoy ←────── 处理指令 ────────────── 外部处理器
                │
                └──原始请求（按指令修改后）──→ 后端
```

- 一个 HTTP 请求 = 一次 gRPC stream（per-request）
- Envoy 可配置发什么：仅 headers / headers + body / + trailers
- 处理器返回指令：继续（不改）、修改 headers、指定路由、直接响应
- **body 不流经处理器**——Envoy 发副本、收指令、转发原始请求

标准分层：

| 层 | 谁定义 | 内容 |
|---|---|---|
| ext_proc 协议 | Envoy 项目 | gRPC 接口定义（ext_proc.v3）、消息格式、stream 生命周期 |
| Envoy 配置 | Envoy | 开启 filter、指向哪个 gRPC 服务、发哪些数据 |
| 上层规范 | GAIE / llm-d | 定义特定处理器（EPP / IPP）怎么用这个协议 |

关键特征：旁路（不在数据路径上）；同步阻塞（Envoy 等返回，处理器必须快）；
可扩展（加新处理器 = 部署新 gRPC 服务，Envoy 不改）。

设计类比：和 K8s admission webhook 同一模式——**引擎不改，逻辑外挂，接口标准化**。


## ext_proc 的三层辨析（谁定义了什么）

ext_proc 是 **Envoy 的原生功能**（外部处理器框架），GAIE 和 llm-d 都是"用了它"：

```
第 1 层：ext_proc 协议本身 = Envoy 原生（外部处理器框架），Envoy 早已提供
第 2 层：GAIE 定义 ext_proc 的一种特定用法 = "Gateway 怎么调 EPP 选 Pod"的规范
第 3 层：IPP 的 ext_proc 用法 = llm-d 自己的（非 GAIE），提取 model 字段
```

| | 谁定义 | 谁实现 |
|---|---|---|
| ext_proc 协议本身 | Envoy 项目 | Envoy |
| EPP 的 ext_proc 用法 | **GAIE** 规范 | llm-d EPP |
| IPP 的 ext_proc 用法 | **llm-d**（非 GAIE） | llm-d IPP |
| 网关侧的接线 | llm-d Helm chart（provider.name=istio） | Istio |

**ext_proc 是 Envoy 的"电话线"，GAIE 规定了"EPP 接电话时说什么"，
IPP 是 llm-d 自己用这根电话线干了另一件事**。GAIE 与 IPP 的关系：GAIE 完全不涉及 IPP。

## ext_proc 的本质：把复杂逻辑从数据面引擎解耦出来

比 SDN 控制面/数据面分离更细粒度的解耦——**"快速转发"和"复杂决策"各归各位**：

```
没有 ext_proc（传统）：
  ┌── Envoy ────────────────────────┐
  │ 转发 + 路由 + 业务逻辑（写死在 C++ 里）│  加新功能 = 改 Envoy 源码
  └─────────────────────────────────┘

有 ext_proc（解耦）：
  ┌── Envoy ──┐  ┌─ IPP ─┐  ┌─ EPP ─┐
  │ 只管转发    │←─│ model │  │ Pod 选择│  加新功能 = 新部署一个处理器
  │（C++不变） │←──────────│ 路由打分│  Envoy 不动
  └───────────┘  └───────┘  └───────┘
```

五个价值：

| 价值 | 具体体现 |
|---|---|
| 引擎不变 | Envoy 不需要知道"LLM"是什么——只留一根"调外部处理器"的电话线 |
| 语言自由 | EPP 用 Go、IPP 用 Rust——不需要写 C++ 进 Envoy |
| 独立演进 | EPP 加新调度算法不动 Envoy |
| 性能隔离 | EPP 重计算（prefix cache 分析）不阻塞 Envoy 快速转发 |
| 独立部署 | 各自扩缩容、独立升级、Envoy 不用重启 |

同一个模式在其他系统：K8s admission webhook（API server 不改，校验外挂 webhook）、
Linux eBPF + 用户态程序。**Envoy 保持极致简单的转发核心，所有智能外挂到独立
处理器进程**——llm-d "数据面可替换"的底层保障。

## 2.4.1 控制与转发分离（llm-d = SDN 思想在推理调度上的落地）

| | SDN | llm-d Gateway 模式 |
|---|---|---|
| 控制面（决策） | Controller——计算流表 | **EPP**——决定请求发给哪个 vLLM Pod |
| 数据面（转发） | Switch——搬运数据包 | **Gateway 代理**——搬运请求字节 |
| 南向协议 | OpenFlow | **ext_proc（gRPC）** |
| 交互 | 交换机问控制器"这个流怎么走？" | Envoy 问 EPP"这个请求发给谁？" |
| 控制面优势 | 全局视野——全网拓扑/负载集中决策 | 全局视野——全池 prefix 缓存/KV/队列 |
| 数据面优势 | 高速转发 | Envoy 高性能代理 |

**Standalone = 集成式，Gateway = 分离式**：

```
Standalone（控制转发一体，同 Pod）        Gateway（控制转发分离，独立部署）
┌── Pod ───────────────────┐          ┌─ Gateway 代理 ─┐      ┌─ EPP ─┐
│ Envoy（数据面）⇄ EPP（控制面）│        │    Envoy       │─gRPC→│ 9002  │
└───────────────────────────┘          └────────────────┘      └───────┘
ext_proc 走 localhost（微秒级）           ext_proc 走网络（毫秒级 RTT）
```

集成式优点：零部署开销、loopback 微秒决策；缺点：数据面只有 Envoy，
没有网关生态的 TLS/mesh/灰度能力。
分离式优点：数据面可替换（Istio/agentgateway/Cilium 均可）、控制面独立扩容
（1 EPP 服务 N 个 Gateway/Pod）；缺点：多一套组件、网络 RTT。

分离带来的三个设计收益：
1. 数据面可替换——网关是标准组件（支持 ext_proc 即可），llm-d 不私有数据面
2. 控制面轻量独立扩容——EPP 决策 O(1)，多网关共享一个 EPP
3. 生态兼容——ext_proc 是 Envoy 生态公开协议，任何支持的网关都能接入
   （Istio/agentgateway/Cilium 的支持差异只在开关，不在架构）

**三个网关实现的资源开销对比**（数据面跑在哪、要不要新 Pod）：

```
Cilium Gateway（零新增 Pod）              Istio（新增 2 Pod）         agentgateway（新增 1 Pod）
━━━━━━━━━━━━━━━━━━━━━━━            ━━━━━━━━━━━━━          ━━━━━━━━━━━━━
已有 cilium-agent DaemonSet           istiod Pod（控制面）      agentgateway Pod
  └── 内嵌 Envoy（L7）                 istio-ingressgateway     （控制面+数据面
  └── eBPF（L3/L4，内核态）               Pod（Envoy 数据面）       合一，Rust 单二进制）
新建 Gateway = 复用 agent 里的 Envoy     新建 Gateway = 新 Pod    新建 Gateway = 新 Pod
资源开销 ≈ 0                            资源开销 = 2 Pod          资源开销 = 1 Pod
```

Cilium 的优势是"零新增 Pod"——网关能力藏在已有 CNI agent 里，Gateway 对象只是
"在 agent 里多配几条路由规则"。但轻 ≠ 能做推理调度：DOKS 不给开
`inferenceExtension`，架构优雅救不了托管锁死。

## 2.4.1b 关键区分：Istio Gateway ≠ Istio Service Mesh

选 Istio 做 llm-d Gateway 模式时，**只装入口网关、不引入 Service Mesh**：

```
✅ 装的（Istio 作为 Gateway API 实现）：
  istiod（1 Pod，控制面——处理 Gateway/HTTPRoute 声明）
  istio-ingressgateway（1 Pod，数据面——接流量、调 EPP）
  GatewayClass: istio

❌ 不装的（Istio 作为 Service Mesh）：
  sidecar 注入（vLLM/EPP Pod 保持无 sidecar）
  namespace 标 istio-injection=enabled
  VirtualService / DestinationRule（服务间流量策略）
  mTLS、服务间熔断/重试/流量镜像
```

对业务 Pod 的影响 = **零**（vLLM/EPP 不知道 Istio 存在）。流量路径：
`Client → Gateway Pod → vLLM Pod:8000` 直达（无中间 Envoy）。
这是 Istio 的"纯 Gateway 用法"——和 agentgateway 的部署影响几乎等同
（多一个 istiod 控制面 Pod），不需要接受 mesh 的复杂度。

## 2.4.2 EPP 与池的配比：每池独立一套（1:1）vs 共享 EPP（1:N）

Gateway 模式下 EPP 怎么配——真正的区分轴是 **EPP:InferencePool 的配比**，
独立的单位是"一套 release（EPP + 池 + RBAC）"，不只是 EPP。

**形态 A（主流/官方推荐，medium1 即此）：每池独立一套（1:1）**

```
Gateway
  ├─ HTTPRoute: model=Qwen3-8B  → InferencePool-A → EPP_A → vLLM
  └─ HTTPRoute: model=Qwen3-32B → InferencePool-B → EPP_B → vLLM
                                  （HTTPRoute→Pool 是 backendRef；
                                   Pool→EPP 是 endpointPickerRef；
                                   EPP→vLLM 是决策答案——引用/决策链，非数据路径）
```
- 每 Router Gateway chart release 建一套（EPP + InferencePool + RBAC）
- 完全隔离——故障域独立、独立升级、独立扩容
- 官方 multi-model-routing guide 用此形态
- chart 设计印证：values 每次只支持一个 selector（一 release 一池）

**形态 B（架构允许、文档未推荐）：共享一个 EPP**

```
多个 InferencePool 的 endpointPickerRef 指向同一个 Service:9002
→ 一个 EPP 按请求所属 pool 分区决策
```
- 优点：省资源、跨池全局视野
- 缺点：共享故障域（挂了全模型退化）
- 1:N 基数关系在 spec 里定义，但官方无 guide 演示

**A 是主流的原因**：故障隔离 / 独立升级 / RBAC 最小权限——生产价值 > 资源节省。
规模参考：模型 <10 个用 A 足够；>20 个 B 才有吸引力（但需自行编排）。

## 2.4.3 EPP 部署形态：默认单实例

- **为什么单实例够**：不在数据路径、每决策 O(1)（微秒级）——单 EPP
  理论决策极限 ~1000 QPS，远高于 vLLM 推理饱和点，EPP 先于 vLLM 瓶颈的概率≈0
- **为什么不要裸多副本**：EPP 核心状态（前缀→Pod 映射、在途负载）在进程
  内存——裸多副本各管各的 → 同前缀被不同 EPP 发到不同 Pod → 亲和失效
- **HA 方案**：leader election（chart RBAC 已配）——同一时刻一个 Active
  做决策，Standby 待命，挂了接管——保证状态一致性
- **故障兜底**：EPP 挂 → failureMode=FailOpen → Gateway 绕过 EPP 直接轮询
  vLLM Pod → 请求不中断（丢智能调度，降级运行非停服）

| 部署 | 场景 |
|---|---|
| 单实例（默认 replicas=1） | 实验/中小规模，99% 的情况 |
| + FailOpen | 上面加兜底（我们的配置） |
| 多副本 + leader election | 生产 HA |
| 多副本无 leader | ❌ 永远不要——状态分裂，亲和失效 |

## 2.4.4 Gateway 实现选型（DOKS 实测 + 四轮排查定案，2026-12-07~08）

**结论先行：选定 Istio（纯 Gateway，无 Mesh）**。四轮排查过程如下——

| 选项 | 结论 | 排除原因 |
|---|---|---|
| Cilium Gateway | ❌ 排除 | DOKS 托管组件开不了 `inferenceExtension` 开关（实测 500/0 处 ext_proc） |
| agentgateway | ❌ 排除 | K8s 1.37 CEL 校验成本超限——CRD 装不上（v1.1.0 和 v1.2.1 均失败） |
| Envoy AI Gateway | ❌ 弃选 | GAIE 名单未认证 + CRD 有已知安装问题 + 步骤多 |
| **Istio** | ✅ **选定** | 唯一可行且成熟——社区主推、GAIE Beta（1.29 版）、CRD 成熟 |
| NGINX Fabric | 备选 | 可行（GAIE 认证+有维护者），但 Istio 社区验证更广 |

**Cilium Gateway 的能力验证（2026-12-07 实测）**：

| 测试 | 结果 |
|---|---|
| 建 Gateway + HTTPRoute → 普通 Service | ✅ HTTP 200（LB 创建/路由/转发全通） |
| HTTPRoute → InferencePool（指向 EPP） | ❌ HTTP 500（请求从未到达后端） |
| CiliumEnvoyConfig 里的 ext_proc 引用 | **0 处**——不认识 InferencePool |

**结论不是"Cilium 不支持"，是"DOKS 托管版开不了开关"**：
- Cilium v1.20 确实支持 GIE（Gateway API Inference Extension，Beta），需显式开启
  `gatewayAPI.inferenceExtension.enabled=true`（[官方 GIE 文档](https://docs.cilium.io/en/latest/network/servicemesh/gateway-api/gie/)）
- 但 DOKS 的 `cilium-config` 标着 `managed=true`——没有 doctl 开关、手工改会被冲掉
- 且 DOKS 预装 Gateway API CRD v1.6.1，Cilium GIE 要求 v1.6.3——同样是 DOKS 管的
- **根本原因：不是技术不可行，是 DOKS 托管边界卡住了配置权**

**关键澄清（消除之前的顾虑）**：
- ~~"Istio 要升级 CRD 到 v1.6.3"~~ → **不需要**——那是 Cilium 的要求，不是 Istio 的。
  Istio 1.29 官方文档明确用 Gateway API **v1.6.1** 做兼容性测试——DOKS 预装的正好是 v1.6.1
- ~~"与 Cilium 冲突"~~ → **实测无冲突**（medium1 第 1 步验证：GatewayClass `cilium`
  ACCEPTED 不变、CNI 正常、监控栈 11 Pod 不受影响）——纯 Gateway 用法不动网络层
- ~~"引入 Service Mesh"~~ → **不引入**——只装 istiod（1 Pod；默认 ingressgateway
  用 `enabled=false` 跳过，Envoy 代理 Pod 由 Gateway 声明触发专属创建），
  无 sidecar 注入，vLLM/EPP Pod 零影响

**选定 Istio 的三条理由**：
1. llm-d 社区主推路径（GAIE 名单第一、CI 持续验证、Router chart 有 provider.name=istio）
2. CRD 与 K8s 1.37 兼容成熟（Istio 本身维护 Gateway API CRD 生态，v1.6.1 是官方基准）
3. 后续需要 mesh 能力时可平滑扩展（不用换网关）

## 2.4.5 Gateway 模式的架构三组件（IPP / EPP / Gateway）

Gateway（agentgateway/Istio）= 入口 + 数据面（转发请求字节，不决策）。
IPP 和 EPP 是两个**独立 Deployment**，都被 Gateway 通过 ext_proc 调用：

IPP 管选区域（分池），EPP 管选灶台（池内选 Pod）——两级决策。
IPP 解决的问题：多模型共享 `/v1/chat/completions` 同一路径，path 无法
区分——IPP 从请求体提取 model，HTTPRoute 按 header 分池。
（三组件完整分工表见第三部分；本部分 2.4.0 的"各组件的归属"讲标准归属，两者互补。）


---

# 第三部分：Gateway 请求路径与组件机制

> 实验一（medium1）实测沉淀的机制总装：一个请求在 Gateway 模式下的完整路径、
> 两次 ext_proc 的对照与建立方式、三组件分工。是第一、二部分概念在
> Istio Gateway 上的落地。实操步骤见 medium1.md。

## 请求完整路径

```
Client ──► Istio Gateway Pod（Envoy）── 唯一的转发者（数据面）
              │
              │ ext_proc ①（把 headers + body 副本发给 IPP）
              │（ext_proc 是 Envoy 原生功能；GAIE 定义 EPP 怎么用它选 Pod；IPP 是 llm-d 自己用它提取 model）
              ▼
            IPP ── 读 body：model = "Qwen/Qwen3-8B"
              │     查 ConfigMap 注册表（第 4 步建的）
              │     返回指令："注入 header X-Gateway-Base-Model-Name: Qwen/Qwen3-8B"
              │
              ▼ Envoy 拿到修改后的 headers
            HTTPRoute 按 header 匹配 → 选 InferencePool gw-qwen3-8b
              │（此步也在 Istio Gateway 上执行：istiod 事先把 HTTPRoute 规则翻译成 Envoy 配置推过来，
              │  Envoy 本地匹配 header → 确定 backend 是 InferencePool → 触发 ext_proc ②）
              │
              │ ext_proc ②（把请求 metadata 发给 EPP）
              ▼
            EPP ── prefix 亲和 + 负载打分
              │     返回指令："发给 10.150.1.86:8000"
              │
              ▼ Envoy 把原始请求字节（加了新 header）转发到选定的 vLLM Pod:8000
```

## 两次 ext_proc 外部调用对照

| | ext_proc ① | ext_proc ② |
|---|---|---|
| **Envoy 问谁** | IPP（:9004） | EPP（:9002） |
| **Envoy 发什么** | headers + body 副本 | 请求 metadata |
| **对方做什么** | 读 body 提取 model → 注入 header | prefix 亲和 + 负载打分 |
| **Envoy 拿到什么** | "加 X-Gateway-Model-Name header" | "发给 10.150.1.86:8000" |
| **决策层** | **模型级**（选哪个池） | **Pod 级**（池内哪个实例） |
| **之后发生什么** | Envoy 按 header 匹配 HTTPRoute 选池 | Envoy 把请求字节转发到该 Pod |

**共同点：都是旁路调用**——请求字节不经过 IPP/EPP，它们只被"问话"，
Envoy 始终是唯一的转发者。

**粒度：per-request**——每个请求都走两次 ext_proc（不是 per-connection）：

| | 传统 LB | ext_proc 方式 |
|---|---|---|
| 决策粒度 | per-connection / per-session | **per-request** |
| 同前缀请求 | 打散（每连接随机） | 每个请求精确找到缓存持有者 |
| 每请求开销 | ~0（内核 hash） | ~2ms（两次 gRPC RTT） |
| 代价 | 丢收益（重算 prefill） | 2ms vs 节省数百 ms prefill |

per-request 是必要的：调度依据藏在请求体里（model 字段、prompt 前缀）——每个请求
内容不同，不能按连接统一决策。2ms 调度延迟 vs vLLM 推理数百 ms → 占比 <1%，不是瓶颈。

**声明→翻译→执行的分工**（全部在 Istio Gateway 体系内）：

```
声明：  HTTPRoute 是 K8s 对象（用户 apply，写在 etcd）
翻译：  istiod watch HTTPRoute → 读路由规则 → 翻译成 Envoy 配置 → xDS 推送（控制面）
执行：  Gateway Envoy 收到请求 → 本地匹配 header → 调 EPP 选 Pod → 转发（数据面）
```

GAIE 的贡献：让 istiod 的翻译器**认识 InferencePool 作为 backend 类型**（没有它只认 Service）。

## 两次 ext_proc 调用的建立方式

两条线的"接线"方式不同——① 靠 EnvoyFilter 显式声明，② 靠 GAIE 翻译隐式生成；
但最终都由 istiod 翻译成 Envoy 配置、xDS 推送生效（Envoy 运行时配置不在 K8s 里）：

| | ext_proc ①（Envoy→IPP） | ext_proc ②（Envoy→EPP） |
|---|---|---|
| **谁声明** | IPP 的 helm chart（`--set inferenceGateway.name=<Gateway>`） | HTTPRoute（backendRef 指向 InferencePool） |
| **载体** | **EnvoyFilter**（targetRef=该 Gateway，注入指向 IPP 的 ext_proc 过滤器） | 无独立载体——istiod 翻译 HTTPRoute 时顺带生成 |
| **指向链** | EnvoyFilter → Gateway | HTTPRoute → InferencePool → `endpointPickerRef` → EPP |
| **生效** | istiod watch EnvoyFilter → 翻译 → xDS 推送 | istiod（开 GAIE 开关）翻译路由时沿链把 EPP 接成 ext_proc 目标 |
| **缺失后果** | 名字不匹配 → 过滤器挂不上 → 无路由 header → 404 | 路由不存在（如 Cilium 不认 InferencePool）→ EPP 孤立 → 500 |

```
ext_proc ① 的接线（部署时建立，与请求无关）：
  helm install IPP --set inferenceGateway.name=<Gateway>
    → 渲染 EnvoyFilter（targetRef 指向该 Gateway）
    → istiod 翻译进该 Gateway Envoy 的 HTTP 过滤链 → 对所有经过的请求生效

ext_proc ② 的接线（路由声明触发）：
  HTTPRoute backendRef → InferencePool → endpointPickerRef → EPP
    → istiod 翻译路由时，把 EPP 接成"发往该池的请求"的 ext_proc 目标
    → 只对匹配这条路由的请求生效
```

区别的本质：① 是"全局插入"（Gateway 级，所有请求都先问 IPP），
② 是"按路由挂接"（路由级，只有进这个池的请求才问该池的 EPP）。

## 三组件的分工

| 组件 | 是什么 | 决策层 | 回答的问题 |
|---|---|---|---|
| **Gateway**（Istio Envoy） | 唯一的转发者（数据面） | — | 搬请求字节（不决策） |
| **IPP**（Inference Payload Processor） | 独立 Deployment，被 Envoy 调 | **模型级** | "这个请求属于哪个模型？" → 注入路由 header |
| **EPP**（Endpoint Picker） | 独立 Deployment，被 Envoy 调 | **Pod 级** | "这个池里发给哪个 Pod？" → 返回 podIP:8000 |

## 关键机制：ext_proc 的"看到" vs "承载"

**IPP/EPP 看到 body，但不承载请求**。ext_proc 是 Envoy 的旁路处理协议：

```
Envoy ── headers + body 副本 ──→ IPP（读 model、注入 header）
       ←── 返回修改指令 ──── IPP（不转发请求）

Envoy ── 请求 metadata ──→ EPP（打分、选 Pod）
       ←── 返回 podIP ──── EPP（不转发请求）

Envoy ── 原始请求字节 + 新 header ──→ vLLM Pod:8000  ← 唯一的转发路径
```

- IPP 会看到请求体（不看就读不了 model 字段）——但它是旁路"过目"后返回修改指令
- 请求的终点永远是 vLLM Pod，字节始终由 Envoy 转发
- 类比：IPP/EPP 是"顾问"（看到材料给建议），Envoy 是"快递员"（送原物）

## IPP 解决的问题

多模型共享 `/v1/chat/completions` 同一路径，path 无法区分——
IPP 从请求体提取 model，让 Envoy（只认 header/path）能按内容路由。
本质是 **"body → header" 的翻译器**。


---
