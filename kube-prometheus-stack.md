# kube-prometheus-stack：概念与原理

> 监控栈的**原理篇**——部署、踩坑、面板实操见 monitoring.md（十节全实测）。
> 本文回答"为什么这样设计"：Operator 模式、Pull 模型、名册机制、TSDB 存储、
> PromQL、面板体系——采集→存储→查询→展示的完整原理链。

## 目录

- [1. 一句话定位](#1-一句话定位)
- [2. 栈的组件与分工](#2-栈的组件与分工)
- [3. 本集群实例（2026-12-08 实查）](#3-本集群实例2026-12-08-实查)
- [4. 核心原理一：Operator 模式](#4-核心原理一operator-模式声明翻译热加载)
- [5. 核心原理二：Pull 模型](#5-核心原理二pull-模型prometheus-主动抓)
  - [5.1 抓取的具体执行：并行定时器，不是遍历](#51-抓取的具体执行并行定时器不是遍历)
- [6. 核心原理三：名册机制](#6-核心原理三名册机制servicemonitorpodmonitor)
  - [6.1 两种名册的区别](#61-两种名册的区别只在寻址方式) · [6.2 多 Pod 数据组织](#62-一个名册匹配多个-pod-时数据怎么组织)
  - [6.3 抓取端鉴权](#63-抓取端鉴权是-target-的属性) · [6.4 honorLabels](#64-honorlabels撞名时谁赢)
- [7. Selector 语义：谁能被收录](#7-selector-语义谁能被收录)
- [8. 指标链路的三层加工](#8-指标链路的三层加工)
- [9. 写入之后：TSDB 的存储机制](#9-写入之后tsdb-的存储机制)
- [10. 存储与持久化的分层](#10-存储与持久化的分层)
- [11. PromQL：时序查询语言](#11-promql时序查询语言)
  - [11.1 类型](#111-四种数据类型函数签名的前提) · [11.2 选择器](#112-选择器怎么选中序列) · [11.3 指标类型决定怎么查](#113-指标类型决定怎么查最重要的实战知识)
  - [11.4 聚合分组](#114-聚合与分组跨序列加工) · [11.5 向量匹配](#115-向量匹配与操作符) · [11.6 Instant vs Range](#116-instant-vs-range-查询api-层)
  - [11.7 与 SQL 对照](#117-与-sql-的对照收尾) · [11.8 Grafana 的承载关系](#118-grafana-与-promql的承载关系谁执行谁)
- [12. 面板体系：配置即代码](#12-面板体系配置即代码)
  - [12.1 消费链路](#121-消费链路从-json-到画线) · [12.2 变量机制](#122-变量机制templatinglist)
  - [12.3 JSON 与渲染](#123-json-与渲染配置是数据代码预置) · [12.4 占位符（__inputs）](#124-ds_prometheus数据源占位符__inputs-机制)
- [13. 与 llm-d 实验的衔接](#13-与-llm-d-实验的衔接)

---

## 1. 一句话定位

kube-prometheus-stack = **把"一整套监控基础设施"做成一个 helm chart**：
采集（Prometheus）、展示（Grafana）、元数据（kube-state-metrics）、
节点指标（node-exporter）、告警（Alertmanager，本集群关闭），加上把它们
**粘起来的大脑（Prometheus Operator）**。

设计核心：**你写声明（CRD），Operator 翻译成原生配置，组件热加载**——
监控拓扑本身也被"Kubernetes 化"了。

## 2. 栈的组件与分工

```
┌─ 声明层：用户 apply ────────────────────────────────────────┐
│  Prometheus CR（要几个副本/存多大）   ServiceMonitor/PodMonitor（抓谁） │
└───────────────┬────────────────────────────┬───────────────┘
                │ watch                     │ watch
                ▼                           ▼
        ┌──── Operator（控制面，无状态）────────┐
        │  翻译：CRD → Prometheus 原生抓取配置   │
        │  写进 Secret → Prometheus 热加载       │
        │  另管：按 Prometheus CR 建/管 STS      │
        └───────────────┬──────────────────────┘
                        │ 配置（Secret 挂载）
                        ▼
        ┌──── Prometheus（数据面，StatefulSet）─────┐
        │  抓取（Pull）→ 时序存储（PVC）→ 查询（PromQL）│
        └───┬───────────────────────────┬─────┘
            │ Pull 抓取                │
            │ （名册指定的 target）     ├──── PromQL 查询 ────► Grafana（展示面板）
            ▼                          └──── 告警规则触发 ───► Alertmanager（告警路由，
  ┌─ 采集器群（target，吐 /metrics）─┐                          实验中关闭）
  │ node-exporter ×7（DaemonSet）     │
  │ kube-state-metrics（对象→指标）   │
  │ kubelet/cadvisor（K8s 自带）      │
  │ DCGM/AMD exporter、vLLM、EPP…    │
  └──────────────────────────────────┘
```

| 组件 | 什么层 | 类比 |
|---|---|---|
| Operator | 控制面 | istiod（watch → 翻译 → 推配置） |
| Prometheus | 数据面（抓+存+查） | Envoy（真正干活） |
| ServiceMonitor/PodMonitor CRD | 声明层 | HTTPRoute/Gateway 声明 |

关键认知：**Prometheus 自己不认识任何 CRD**——ServiceMonitor 对它是"天书"，
全靠 Operator 翻译（与 Envoy 不读 HTTPRoute、靠 istiod 翻译完全同构，
见 llmd-arch.md "声明→翻译→执行"）。

## 3. 本集群实例（2026-12-08 实查）

promstack（kube-prometheus-stack **94.5.0**，Prometheus v0.95.2），monitoring ns，
11 Pod 全 Running——概念与实体对照：

| 概念组件 | 本集群实体 | 形态 | 为什么是这个形态 |
|---|---|---|---|
| 大脑（Operator） | promstack-kube-prometheus-operator | Deployment ×1 | 无状态控制器——只 watch/翻译，不存数据 |
| 时序库 | prometheus-...-prometheus-**0** | **StatefulSet** ×1 | 有状态：固定网络标识 + 专用 PVC（`db-...-0` → NFS 50Gi）；重启保序号、续数据 |
| 展示 | promstack-grafana | Deployment ×1 + PVC（NFS 10Gi） | 无状态计算 + 有状态 SQLite（手动面板/用户） |
| 对象→指标翻译 | promstack-kube-state-metrics | Deployment ×1 | 无状态——每轮列表 etcd 吐快照 |
| 节点指标 | promstack-prometheus-node-exporter | **DaemonSet** ×7 | 每节点一个——节点指标必须在本节点采集（含 GPU 节点） |
| 告警 | **无 Pod** | — | 实验不需要告警链路，`alertmanager.enabled=false`（部署动机见 monitoring.md §1） |

**StatefulSet vs Deployment 的分界**就是"重启后要不要认回旧数据"——
Prometheus 要（`prometheus-0` 永远是它），Operator/ksm/exporter 不要。

**名册与 target 实况**——先分清两个词（§6 的缩影）：

```
名册（ServiceMonitor/PodMonitor）= 声明："抓带这些标签的对象"（一份静态说明书）
target = 运行时抓取单元：名册经 Operator 翻译后，每个被选中的抓取端点
        （一个 Pod 的一个端口 = 一个 target；target 挂了 Prometheus 报 up=0）

关系：1 个名册 → 翻译后展开成 N 个 target（成员随 label 匹配动态增减，
     Pod 重建 → 老 target 消失、新 target 出现——名册不变，target 流水般换）
```

本集群实况：**45 个 active target**，来自三个来源的名册：

| 来源 | 名册（谁建的） | 展开成 target |
|---|---|---|
| ① chart 自建 | 12 个 ServiceMonitor（装 promstack 时自动 apply）——kubelet(含 cadvisor)、apiserver、coredns、etcd、scheduler、kube-proxy、kube-state-metrics、node-exporter、operator、prometheus 自身、grafana | kubelet **21**（不是 7！每节点的 kubelet 暴露**多个采集端点**：metrics/cadvisor/pods 等，各是一个 target）· node-exporter 7（=每节点 1 个）· 其余组件各 1-2 |
| ② 平台级 | 手工加的 3 个 PodMonitor（monitoring ns）：nvidia-dcgm、amd-gpu、vllm-medium1 | 3（H100 节点各 1）+ 1（MI325X）+ 3（全部 vLLM decode Pod） |
| ③ 实验级 | llm-d Router chart 自动建（llm-d-medium1 ns）：gw-qwen3-8b/32b-epp 的 ServiceMonitor（带 token 鉴权） | 1 + 1（每池一个 EPP） |

认路标要分两个名字：**job 标签**（指标上的，查询/面板过滤用）——①类是 chart
预设的短名（kubelet、coredns…），②③是我们起的名（vllm-medium1、gw-qwen3-8b-epp）；
**target 组标识**（Prometheus UI 的 targets 页用）——`serviceMonitor/<ns>/<名>/<序号>`
这样的路径（Operator 翻译的痕迹）。前者贴在每条指标上，后者只在 UI 排障时看到。

**这张实况表是三个原理的活印证**：
- 名册全被收录（三个来源、横跨 monitoring/llm-d-medium1/kube-system 三个 ns）——
  因为 `serviceMonitorSelector` nil 全收 + namespaceSelector nil 跨 ns（§7）
- "1 名册 → N target"的展开关系——12+3+2 = 17 个名册对象，展开成 45 个 target
- EPP 两个 target 靠 Bearer token 过鉴权（§6.3），其余全部裸抓

## 4. 核心原理一：Operator 模式（声明→翻译→热加载）

四步链条（monitoring.md 第 5 节实机取证）：

```
① 用户 apply ServiceMonitor/PodMonitor（"我要抓带这些标签的服务"）
    → 写入 etcd（K8s 对象）
② Operator watch 到 → 读 spec → 翻译成 Prometheus 原生抓取配置
    （kubernetes_sd + relabel 规则）
③ 写进 Secret 里的 prometheus.yaml（Prometheus CR 的配置载体）
④ Prometheus 挂载该 Secret → Operator 更新 Secret → Prometheus 热加载
    （无人重启，抓取目标秒级生效）
```

三个设计要点：

- **为什么经 Secret**：配置是"集群状态"（要可审计、要跟 Prometheus CR 生命周期绑定），
  Secret 是 K8s 里"挂在 Pod 上的小文件"的标准做法
- **为什么是热加载**：监控不能因改配置重启（重启丢抓取缓冲、断告警）——
  与 istiod→Envoy 的 xDS 推送同一动机：**控制面变更不打断数据面**
- **Operator 的另一职责**：管理 Prometheus/Grafana 的 StatefulSet/Deployment 本身
  （`kind: Prometheus` CR 描述"要几个副本、存多大、用哪个 SC"——Operator 据此建 Pod）

## 5. 核心原理二：Pull 模型（Prometheus 主动抓）

Prometheus 是 **Pull（拉）模型**：指标是 target 上的 HTTP 端点（`/metrics`），
Prometheus 周期性主动来抓。与 Push 模型（应用推指标到收集器）的对比：

| | Pull（Prometheus） | Push（如 StatsD） |
|---|---|---|
| 谁发起 | 采集器 | 应用 |
| target 挂了 | 立刻可见（up=0） | 需超时推断 |
| 新 target | 服务发现自动收录 | 要改配置 |
| 抓取节奏 | 采集器统一控制 | 应用各自为政 |
| 鉴权方向 | 采集器出示证件（Bearer） | 收集端验应用 |

Pull 是**名册机制的前提**：正因为 Prometheus 主动抓，才需要"抓谁"的清单；
名册（ServiceMonitor）就是声明这份清单的 K8s 化方式。

**Pushgateway 补充**：短任务（跑完就退出的 Job）没机会被抓——推给 Pushgateway
暂存，Prometheus 来拉。方向没变（Prometheus 仍是拉的一方），只是中转了一站。

### 5.1 抓取的具体执行：并行定时器，不是遍历

执行者是 Prometheus Pod（§3 的 `prometheus-...-prometheus-0`，prometheus 容器）——
**不是一个大循环挨个跑，而是每个 target 一个独立节拍器，全体并行**：

```
scrape manager（配置加载时按 job 分组）
  ├── target 1（kubelet/节点1）── 每 15s 独立触发 GET /metrics
  ├── target 2（node-exporter）── 每 15s 独立触发（与邻居无关）
  ├── …45 个 target = 45 条独立抓取流水线…
  └── target 45（EPP）────────── 每 15s 带 Bearer token 触发
```

四个细节：

1. **独立并行**——45 个节拍器互不等待；若是串行遍历，最后一个 target 要等
   前 44 个的时间总和。所以"同时抓 45 个"的负载天然是平摊的
2. **节拍从名册来**——每个 target 的 `interval`（我们的名册统一 15s）由
   Operator 翻译进配置；改频率 = 改名册，不是改 Prometheus
3. **每拍是完整会话**——GET → 解析文本指标 → 附加 target 标签（§8 第一层加工）
   → 写本地 TSDB。抓失败的 target 记 `up=0`，旧序列按 staleness 机制标记过期
   （曲线不会"假装还在"）
4. **间隔即分辨率**——15s 抓一次 = 图上最细时间粒度 15s；rate() 类查询
   至少要跨两个采样点（这就是为什么短时间窗的 rate 常是空的）

## 6. 核心原理三：名册机制（ServiceMonitor/PodMonitor）

### 6.1 两种名册的区别只在"寻址方式"

```
ServiceMonitor：selector 选 Service → 经 Service 的 selector 找 Endpoints → 抓 Pod
PodMonitor：    selector 直接选 Pod（label 匹配）→ 抓 Pod
```

| | ServiceMonitor | PodMonitor |
|---|---|---|
| 寻址对象 | Service（经它中转） | Pod 直指 |
| 适用 | 有 Service 的组件 | 无 Service 的组件（DaemonSet exporter、headless 工作负载） |
| Pod 重建 | Service 不动，target 自愈 | target 标签是 Pod 名，序列随 Pod 漂移 |

选择原则：**有 Service 用 ServiceMonitor**（多一层间接，换来寻址稳定）；
没有 Service（实验的 DCGM/AMD exporter、vLLM decode Pod）才用 PodMonitor。

**本集群的两个实例**（各选代表，均实测在抓）：

```yaml
# ServiceMonitor 实例 —— EPP（llm-d Router chart 建，llm-d-medium1 ns）
# 为什么 ServiceMonitor：EPP 有 Service（gw-qwen3-8b-epp，三端口含 http-metrics）
kind: ServiceMonitor
spec:
  namespaceSelector: {matchNames: [llm-d-medium1]}
  selector: {matchLabels: {app.kubernetes.io/name: gw-qwen3-8b-epp}}  # 选 Service
  endpoints:
    - port: http-metrics        # Service 的端口名（9090）——经 Service 中转
      authorization: {credentials: {name: gw-qwen3-8b-metrics-reader}}  # EPP 要 token
# 寻址链：ServiceMonitor →(selector) Service →(spec.selector) EPP Pod → 9090

---
# PodMonitor 实例 —— vLLM decode Pod（手工建，monitoring ns）
# 为什么 PodMonitor：3 个 vLLM Pod 没有自己的 Service（只有 InferencePool 引用）
kind: PodMonitor
spec:
  namespaceSelector: {matchNames: [llm-d-medium1]}
  selector: {matchLabels: {llm-d.ai/role: decode}}   # 直选 Pod 的 label
  podMetricsEndpoints:
    - port: modelserver          # Pod 容器的端口名（8000）——不经任何 Service
# 寻址链：PodMonitor →(selector) Pod → 8000
```

对照要点：ServiceMonitor 的 selector 选的是 **Service 的标签**、port 指
**Service 的端口名**；PodMonitor 的 selector 选的是 **Pod 的标签**、port 指
**Pod 容器的端口名**——同一个词（selector/port），两个不同的寻址起点。
（material：medium/targets/vllm-podmonitor-medium1.yaml；AMD exporter 的
端口无名，还多一个变体——用 `targetPort: 8772` 按号直指，monitoring.md §12。）

### 6.2 一个名册匹配多个 Pod 时，数据怎么组织

名册只管选人，**数据侧靠标签自然分账**——以上面 PodMonitor 为例（3 个 vLLM Pod）：

```
PodMonitor（selector: llm-d.ai/role=decode）
  → 展开成 3 个 target，各自抓取自动附 target 标签：
      target 1 ← pod=gw-qwen3-8b-decode-…-6vnbg, instance=10.150.x.a:8000
      target 2 ← pod=…-kxmr6
      target 3 ← pod=gw-qwen3-32b-decode-…-jhf48
```

- **同名指标 = N 条并行序列**：`vllm:num_requests_running` 是 3 条线——序列身份 =
  指标名 + 标签集（§8），pod 标签不同即不同序列。`up` 也每 target 一条（各自存活独立可见）
- **聚合权在查询者**（PromQL 不预聚合）：单 Pod `{pod=~"…"}`；池总量
  `sum(...) by (pool)`；看均衡 Grafana `by (pod)` 分组并排画
- **成员流水进出**：HPA 扩副本 → 新 Pod Ready → 新 target/新序列自动出现；
  Pod 重建 → 新 pod 名 = **新序列**（老序列停更、staleness 后消失）——这就是
  5.1 表里"序列随 Pod 漂移"的准确含义

**target 有 ID 吗**——没有 ID 字段，但有等价物：**target 的最终标签集**
（relabel 后）就是身份，Prometheus 对它算哈希去重（两个 target 标签集完全相同
= 同一个；重复名册抓同一 Pod 不会双份入库）。三个 Pod 是 3 个 target，
正因为 pod 标签互不相同。对照：

| 对象 | 身份 |
|---|---|
| K8s Pod | metadata.uid（显式 UUID） |
| Prometheus target | 最终标签集的哈希（隐式，无字段） |
| TSDB 序列 | 指标名 + 标签集 |

共同点：**身份是标签/属性的函数，不是单独发的号码**。推论：Pod 重建 →
标签集变 → target 身份换人——"序列漂移"的根源就在这。

### 6.3 抓取端鉴权是 target 的属性

方向分清：**Prometheus 是"出示证件"的客户端，要求认证的永远是 target**。

- 无鉴权 target（vLLM/DCGM/AMD exporter）：裸抓即可
- 鉴权 target（EPP /metrics，TokenReview+RBAC）：名册的 `authorization` 段引用
  token Secret——Secret 是 Helm 创建（归属 release），Prometheus 使用（抓取时
  当 Bearer 头），名字是两边共享的引用键

### 6.4 honorLabels：撞名时谁赢

抓取时 Prometheus 给每条指标附加 **target 标签**（target 的 pod/namespace 等）；
若指标**自带**同名标签（如 DCGM 的 per-pod 归属 `pod=`），就撞名：

- 默认：target 胜出，指标自带的被改名 `exported_pod`（归属废了）
- `honorLabels: true`：被抓取方胜出，归属保留——代价是**序列身份变化**
  （标签集变了 = 全新序列），改动窗口内新旧并存（序列分裂，monitoring.md 8.5 坑④）

## 7. Selector 语义：谁能被收录

Prometheus CR 上有四个 selector 决定 Operator 收录哪些名册（monitoring.md 安装
参数的原理）：

- `serviceMonitorSelector` / `podMonitorSelector`：收哪些名册对象——
  **nil = 全收**（`...NilUsesHelmValues=false` 就是把"只认带 release 标签的"
  改回 nil 全收——llm-d 建的名册不带该标签，不开就抓不到）
- `serviceMonitorNamespaceSelector`：收哪些 ns 的名册——nil = 跨 ns 全收
  （我们的名册分散在 monitoring / llm-d-medium1 / kube-system，靠的就是 nil）

设计动机是**多租户隔离**（大集群里每团队管自己的名册）；实验集群反向操作：
全开 nil，让名册"即写即生效"。

## 8. 指标链路的三层加工

```
原始指标（exporter 吐的）
  → ① scrape 配置加工：附加 target 标签 / honorLabels / metric_relabel（↓详解）
  → ② PromQL 消费：rate()/increase()/by()——查询时聚合，不物化
  → ③ 面板呈现：Grafana 变量（templating）+ 表达式联动
```

**① 的完整加工链**（样本从 target 响应到落库的四步）：

```
target 返回原始文本：amd_gpu_gfx_activity{gpu_id="0",hostname="…"} 97
  ↓ 1. 解析：文本行 →（指标名, 标签集, 值）——此刻只有 exporter 写的原始标签
  ↓ 2. relabel_configs：按名册配置改写/丢弃标签（抓取前最后一手）
  ↓ 3. ★ 附加 target 标签——exporter 管不到的三个维度由 Prometheus 补：
       instance = "10.150.x.x:8772"      （从哪个 target 抓的——podIP:端口）
       job      = "monitoring/amd-gpu"   （来自哪份名册——认路标，§3）
       namespace/pod/container 等         （kubernetes_sd 服务发现的元数据）
  ↓ 4. honorLabels 裁决（§6.4）：不新增，只裁"撞名时谁写的 key 留下"
       默认 target 赢（exporter 的 pod→exported_pod）；true 时 exporter 赢
  ↓
WAL → Head → TSDB：最终序列的标签集 = 原始标签 + target 标签，经裁决合并
```

没有第 3 步那三个 key，指标就"不知道自己从哪来"——按名册/target 切分排障
（"amd-gpu 名册全挂"一眼可见）靠的就是 job 标签；honorLabels 的冲突问题，
根源也正是这两个来源（exporter 原生 vs Prometheus 补加）往同一标签集写同名 key。
**target 标签的原料 = kubernetes 服务发现的元数据**（vLLM Pod 实查标签集，
两路来源一望即知）：

```jsonc
{ "model_name": "Qwen/Qwen3-8B", "engine": "0",     ← ① vLLM 自己写的（exporter 原生）
  "pod": "gw-qwen3-8b-decode-…", "namespace": "llm-d-medium1",
  "container": "modelserver", "endpoint": "modelserver",
  "instance": "10.150.1.86:8000",                    ← ② Prometheus 附的
  "job": "monitoring/vllm-medium1" }                  ← ②（名册出处）
```

②那一路的幕后：Operator 翻译名册 → 抓取配置带 `kubernetes_sd_configs`
（role: pod）→ Prometheus 向 API Server 列出匹配 selector 的 Pod，每个 Pod
附一组**发现元标签**，relabel 后落成最终 target 标签：

```
__meta_kubernetes_pod_name               → pod
__meta_kubernetes_namespace              → namespace
__meta_kubernetes_pod_container_name     → container
__meta_kubernetes_pod_container_port_name → endpoint
__address__（podIP:端口）                → instance
名册 ns/名                               → job
```

推论：PodMonitor 的"Pod 重建序列漂移"（§6.1 表）根源在此——pod/instance
直接来自 Pod 元数据，Pod 一换两路标签全变，target 身份（§6.2 的标签集哈希）
随之换人。（验证：AMD 序列的 hostname/pod/gpu_id 是 exporter 写的、
instance/job 是补的；一手来源：monitoring/dashboards/*-metrics-sample.txt
——两份原始采样，加工前的样子。）

②③ 两层一句话带过：**②** PromQL 的聚合/函数只发生在查询时，不物化
（存储侧见 §9"查询路径与写入对称"）；**③** 变量/表达式联动见 §12。

另两个"指标从哪来"的补充来源（不在 ① 的流水线上，也是本集群 target 的成员）：

- **kube-state-metrics**：K8s 对象状态（副本数/重启数/Phase）是 etcd 里的
  结构化数据，不是任何进程的运行指标——它做"对象 → 指标"的翻译器，
  让"Deploy 期望副本 vs 实际"可查询
- **cadvisor/kubelet**：容器资源指标（CPU/内存 per-container）由 kubelet 内嵌
  的 cadvisor 暴露——K8s 自带，无 DaemonSet

## 9. 写入之后：TSDB 的存储机制

抓到的样本（指标名 + 标签集 + 时间戳 + float 值）进入 Prometheus 内置的
**TSDB（时序数据库）**——写入路径分三级：

```
① WAL（Write-Ahead Log，预写日志）
   每个样本先顺序追加写 WAL——崩溃后重放恢复，丢的是"最后一拍"不是几小时
② Head（内存头块）
   最近 ~2h 的数据在内存里，按序列分 chunk（约 120 样本/chunk 压缩存放）
   ——查询最热的数据全部命中内存，快
③ 落盘成 Block（每 2h 一个目录）
   Head 满 2h → 冻结成不可变的 block 写入 PVC——之后只读不写
   block 里两样东西：样本数据（chunk 文件）+ 倒排索引（标签 → 序列号清单）
```

三个设计要点：

- **序列为中心的数据模型**：一个"指标名+标签集"组合 = 一条序列，样本沿时间
  追加。倒排索引回答"哪些序列带 pod=xxx"——Grafana 变量按 pod 切片快，
  就是索引在 O(1) 定位序列集合
- **不可变 block + compaction**：旧 block 周期性合并压缩（2h → 1d → 更大），
  合并时顺手去重/重排索引——写一次读多次，与 etcd/对象存储同一"不可变"哲学。
  **retention 删除是整 block 级**（我们的 3d = 删掉所有覆盖窗口全过的 block）
  ——所以删除时间有"块粒度"的毛边，不精确到时刻
- **查询路径与写入对称**：查询先查 Head（热）再查 block（冷），按索引定位序列
  → 反序列化 chunk → PromQL 在这些样本上现算（§8 ②"不物化"的原因：
  聚合结果不存储，每次查询重算——空间换 CPU，时序场景下重复查询靠 Grafana
  的 30s 刷新窗口兜底）

**指标名是扁平的，没有层级空间**：不像 SQL（先 use database 再查表），
TSDB 里所有序列摊在一个平面上，`amd_gpu_gfx_activity` 就是完整名字，
直接查、一步到位。那些前缀（amd_gpu_* / DCGM_FI_* / vllm:* / kube_*）不是
查询时需要的结构，而是**软命名空间**——人找指标时的导航线索，名字照样全写。
不知道全名时用 `/api/v1/label/__name__/values` 或 Grafana 的 Metrics browser 搜。
一个精确化：指标名在引擎内部也是个标签（`__name__`）——`amd_gpu_gfx_activity`
等价于 `{__name__="amd_gpu_gfx_activity"}`，"按名定位"和"按标签过滤"
是同一件事（§6.2"身份是标签的函数"的极端体现）。

**本集群实例**（NFS 实查，`/workspace/data/prometheus/prometheus-db/`）：

```
prometheus-db/
├── 01M97DZ3EM0FJPF8YNXH4GXE07/ … ×14   ← block 目录（01…=ULID，时间递增）
│     ├── chunks/000001      34MB  样本本体（二进制压缩 chunk 顺序排列）
│     ├── index               14MB  倒排索引（标签→序列号清单）
│     ├── meta.json           块的身份证（窗口/序列数/compaction level）
│     └── tombstones          删除墓碑（删除先记标记，不动数据）
├── chunks_head/   71M   ← Head 期 chunk（未冻结进 block 的数据）
├── wal/          281M   ← 预写日志（编号段文件 + checkpoint）
└── lock / queries.active
```

最新 block 的 meta.json（数据规模一目了然）：

```json
minTime→maxTime：正好 2 小时窗口
numSamples: 28,129,513    ← 2800 万样本/2h
numSeries:  103,939       ← 10 万条活跃序列（45 个 target 展开的全部指标面）
numChunks:  229,273
compaction.level: 1       ← 未合并的 2h 原始块（level 2 = 已并成 1d）
```

印证：14 个 block ≈ 2 天多留存（对上 3d retention）；WAL（281M）比单个 block 还大
——最近 2h 未冻结的数据全在日志里；`chunks/000001` 是二进制——TSDB 只给
Prometheus 自己消费，人看数据走 PromQL/Grafana。

**NFS 是折中**：TSDB 假设本地盘（fsync 语义），NFS 上性能与可靠性都打折——
实验可接受，生产用本地 SSD 或直接上 Thanos/Mimir。

## 10. 存储与持久化的分层

三层平面，抗的风险不同（monitoring.md 的部署实践 = 第一层的 NFS 选择）：

| 平面 | 载体 | 存什么 | 抗什么 |
|---|---|---|---|
| 时序数据 | Prometheus PVC（我们的 NFS） | 3 天指标（retention=3d） | Pod 重建 |
| 面板（配置即代码） | ConfigMap → etcd | 官方/自建 dashboard JSON | Pod 重建 + Grafana 重装 |
| 面板（手动）+ 用户 | Grafana PVC（SQLite） | UI 建的面板/账号 | 同上 |

时序数据的内部机制（WAL/Head/Block、NFS 折中、Thanos 的位置）见 §9——
本节只回答"哪几样东西分别存在哪、抗什么风险"。

## 11. PromQL：时序查询语言

前面各节讲了数据怎么进 TSDB——本节讲**怎么问出来**。PromQL 是专为时序数据
设计的小型 DSL（约 40 个函数、十几个操作符），模型与 SQL 完全不同：
SQL 的世界是"表 + 行"，PromQL 的世界是"**序列流**"——每条查询 =
**先选中一批序列，再沿时间轴对它们做变换**。

### 11.1 四种数据类型（函数签名的前提）

| 类型 | 是什么 | 例 |
|---|---|---|
| **Instant vector** | 每序列**一个最新值** | `vllm:num_requests_running` |
| **Range vector** | 每序列**一段时间的多个值** | `vllm:num_requests_running[5m]` |
| Scalar | 单个数字 | `100` |
| String | 字符串 | 少用 |

新手 90% 的报错来自这里：**很多函数只吃 Range**（`rate()` 算斜率需要多个点）
——喂 Instant vector 就报错。`increase(...[1h])` 的方括号就是把 instant 变 range。

### 11.2 选择器：怎么选中序列

```
metric_name{label=value, label2=~"regex", label3!="x"}
```

四种匹配器：`=` `!=` `=~` `!~`。本集群面板全用 `=~`——为了接住 Grafana
变量的 All（`.*`）。缺失的维度 = 全选。

### 11.3 指标类型决定怎么查（最重要的实战知识）

Prometheus **不存储类型，类型是约定**——选错函数结果就荒谬：

| 类型 | 特征 | 本集群实例 | 该用 | 反面教材 |
|---|---|---|---|---|
| **Counter** | 只增不减（重启归零） | `llm-d_router_request_total`、`amd_gpu_ecc_uncorrect_total` | `rate()`（每秒增速）、`increase()`（窗口增量） | 直接画 → 锯齿爬升线 |
| **Gauge** | 可升可降的当前值 | 温度、显存、`vllm:num_requests_running`、`amd_gpu_gfx_activity` | 直接画、`avg_over_time()` | 拿 rate() 算——无意义 |
| **Histogram** | 桶累积（`_bucket` 后缀） | vLLM 延迟分布 | `histogram_quantile()` 算 P50/P95 | |

面板活例：DCGM panel 6 的 `increase(amd_gpu_ecc_uncorrect_total[1h])`
（counter→增量）、panel 1 的 `amd_gpu_gfx_activity`（gauge→直接画）。

### 11.4 聚合与分组（跨序列加工）

```
sum(vllm:num_requests_running) by (pool)         ← 池内副本的请求总数
avg(DCGM_FI_DEV_GPU_TEMP) by (Hostname)           ← 每节点平均温度
max by (hostname, gpu_id) (amd_gpu_clock{...})    ← AMD panel 5 的时钟域取最大
```

`by (...)` = SQL 的 GROUP BY；`without (...)` 反向（保留其余标签）。
聚合发生在查询时、不物化（§9"查询路径与写入对称"）——每次刷新重算。

### 11.5 向量匹配与操作符

- **向量间运算按标签集自动对齐**：`used_vram / total_vram * 100`——两边序列
  标签完全相同才配对，配不上即丢弃（Grafana Expression"显存使用率"的底层）
- 比较即过滤：`... > 80`（`bool` 后缀则返回 0/1 不丢弃）
- 这就是 §6.2"数据靠标签自然分账"在**查询侧**的对应：分账靠标签，
  合并也靠标签

### 11.6 Instant vs Range 查询（API 层）

| API | 问的问题 | 谁在用 |
|---|---|---|
| `/api/v1/query`（instant） | "现在多少" | stat/gauge 面板、告警规则 |
| `/api/v1/query_range` | "这段时间怎么变" | 折线面板（§12.1 的四步链路） |

**同一个 expr，两种问法**——step（采样步长）只在 range 里出现。

### 11.7 与 SQL 的对照收尾

| | SQL | PromQL |
|---|---|---|
| 数据单元 | 行 | 序列（标签集） |
| 选数据 | WHERE | `{}` 标签匹配器 |
| 分组 | GROUP BY | `by (...)` |
| 时间处理 | 隐式（窗口函数繁琐） | **显式且中心**（`[5m]`、rate/over_time） |
| JOIN | 显式 JOIN | 隐式按标签集对齐（vector matching） |
| 聚合结果 | 可物化（视图） | 不物化，每次重算 |

### 11.8 Grafana 与 PromQL 的承载关系（谁执行谁）

面板 JSON **不执行 PromQL，只是承载它**：expr 字段是一段 PromQL 字符串，
Grafana 原样（只做变量插值）发给 Prometheus，由 Prometheus 解析执行：

```
面板 JSON（剧本）
  "targets": [{"expr": "max by (hostname) (amd_gpu_clock{hostname=~\"$node\",...})"}]
     ① Grafana 只做变量插值：$node → ".*"（字符串替换，不理解 PromQL）
     ② 附上时间参数（start/end/step）——表达式本身不含时间窗，
        "过去 3 小时"是 Grafana 侧的输入（§11.6 instant/range 之分在这层）
        ↓
HTTP POST /api/v1/query_range（query=插值后的 expr）
        ↓
Prometheus（解释器）：解析 → 索引选序列 → 沿时间轴算函数/聚合 → 返回矩阵
```

三条边界：

- **两门语言各归各**：JSON 是声明/配置（数据，§12.3"配置是数据"）；PromQL
  是查询 DSL（发给数据库的问句）。Grafana 对 PromQL 的"理解"仅限 UI 的
  语法高亮/补全——执行一概外包
- **JSON 不做 PromQL 加工**：expr 字符串随便改（换问句），但没有"把两个
  expr 拼起来"的字段——target 间运算用 Expression（Grafana 运行时另建的
  查询树节点），不是 JSON 拼字符串
- **验证活例**：写个故意错的 expr（`"expr": "sum("`）放进 JSON——面板显示
  查询错误（Prometheus 的解析报错传回），但 Grafana 不崩、其它 panel
  照常渲染——错误发生在解释器侧，剧本只是带了一句坏台词

一句话：**JSON 是 PromQL 的容器和触发器**——决定"什么时候问（refresh）、
问谁（datasource）、问什么（expr）、怎么展示答案（legend/unit）"；
"怎么答"完全是 Prometheus 的事（§12.1 四步链路与本节的分界线）。

## 12. 面板体系：配置即代码

Grafana 面板的两种生命周期（monitoring.md 第 6 节的机制解剖，此处只留原理）：

- **provisioning**：Grafana 启动时扫描配置目录加载——**声明式**；
  chart 的 ConfigMap + sidecar 模式就是把它变成动态的：
  sidecar watch 带标签的 ConfigMap → 落文件 → 调 reload API
- **runtime**：UI 手建 → SQLite（PV）——**命令式**，随人走

"面板即代码"的高明处：持久化不靠 Grafana 自己——
**git（源头）→ ConfigMap/etcd（集群内）→ emptyDir（Pod 内临时）**，
上游随时可重放下游。datasource 的自动注册是同 Pod 另一个 sidecar 同原理。

**dashboard JSON 的三层套娃**（后面各节按此展开）：

```
dashboard —— 一页布局 + templating.list 变量（怎么参数化）
  └── panels[] —— 每元素一张图形卡片（type 选种类、gridPos 定位置，删一项=删一卡）
        └── targets[] —— 每元素一条查询线（expr 是唯一真正碰到 Prometheus 的地方）
```

本集群的两个实例材料：`monitoring/dashboards/amd-gpu-dashboard-annotated.md`
（手写、schemaVersion 39 原生格式）与 `nvidia-dcgm-dashboard-annotated.md`
（社区 12239 改造、老格式自动迁移）——逐字段注释版，下文所有概念都有对应行。

### 12.1 消费链路：从 JSON 到画线

以 NVIDIA DCGM 面板为例（选它正因**有 3 台 H100**——多节点能把"一次查询
返回多条序列"看得最清楚）——加载到画线四步：

```
Grafana 面板（8 个 panel）
  每个 target: datasource(uid="prometheus") + 一条 PromQL（含 $instance/$gpu 两变量）
     ↓ 变量插值：$instance → ".*"（选了 All）
Grafana → HTTP 调 Prometheus（POST /api/v1/query_range）
     ↓
Prometheus 解析 PromQL → 查 TSDB（§9 的索引/chunk）→ 现算
     ↓ 一次查询命中 3 条序列（3 台 H100 各一条——见下方展开）
Grafana 按序列画线（图例 = legendFormat 模板）——画完即丢，不存任何数据
```

**多节点的展开**（这一步是 AMD 单节点面板看不到的）：panel 的 expr 是
`DCGM_FI_DEV_GPU_TEMP{Hostname=~"$instance", gpu=~"$gpu}"`，$instance 选 All
时替换为 `.*` → 正则匹配 3 个 Hostname → 倒排索引返回**3 条序列**：

```
序列 1: {Hostname="rs-h100-pool-365bjs",  gpu="0", …}  43°C  ┐
序列 2: {Hostname="rs-h100-pool-3tqwvx",  gpu="0", …}  30°C  ├ 一次查询，三条线
序列 3: {Hostname="rs-h100-pool-3tqwvy",  gpu="0", …}  38°C  ┘
        （一手来源：monitoring/dashboards/nvidia-dcgm-metrics-sample.txt
          ——3 节点原始采样，可对照每条序列的标签）
```

选单节点（下拉切到 3tqwvx）→ 正则只匹配 1 个 → 1 条线。**线的条数由
"expr 匹配到几条序列"决定，不由 target 数量决定**——这就是 target 机制
第一边界（见下）在多节点下的实感。

**target 三件套**（"GPU Temperature"panel 实际内容）：

```json
{"datasource": {"type": "prometheus", "uid": "prometheus"},     ← 找谁要数据
 "targets": [{"expr": "DCGM_FI_DEV_GPU_TEMP{Hostname=~\"$instance\", gpu=~\"$gpu\"}", ← 要什么
              "legendFormat": "{{Hostname}} · GPU{{gpu}}"}],      ← 线怎么标名
 "fieldConfig": {"defaults": {"unit": "short"}}}               ← 单位/阈值
```

target 机制的三个边界（多节点实例下重述）：

- **线数 = Σ(每 target 匹配的序列数)**——上面的例子：1 个 target × 3 条序列
  = 3 条线；AMD 面板同理但只有 1 条
- **target 间可运算**——Grafana Expression 能把 A/B 的结果相减相除
  （如"显存使用率"= used ÷ total），不用改 Prometheus；
  DCGM 面板的两个 gauge 用的是同类手法：avg(…) 折成单值、sum(…) 加成总数
- **refId（A/B/C…）** 是 UI 标签页名，也是表达式运算的代号

**一次刷新周期**（`refresh: false`——DCGM 面板**不自动刷新**，手动/改窗才
重查；AMD 面板是 30s。无论哪种，刷新走的是**浏览器端**，不是 Grafana Pod
的——Pod 是纯应答者，没人问就不动）：触发时对**每个 target** 各发一次
query_range（step=按窗长自动算）。两个"表"别混：名册 interval 15s 是
**数据生产节拍**（Prometheus 抓 target——3 台 DCGM exporter 各自的定时器），
refresh 是**消费节拍**（浏览器问）——数据新鲜度上限由前者定。

### 12.2 变量机制：templating.list

**list 是变量数组，每个元素 = 面板上的一个下拉框**，顺序即从左到右排列；
变量可级联（后一个的 query 引用前一个，如 llm-d 官方面板的 namespace→pod
逐级过滤）。变量是"每池/每 Pod 一个面板"问题的标准解：一个面板 + 一个下拉。

变量查询（`label_values(指标名, 标签名)`）的机制三个要点：

- **触发是事件驱动，不是周期轮询**：变量定义里的 `refresh` 三档——0=从不、
  1=面板加载时、2=时间窗变化时。面板的 30s 自动刷新**不重跑**变量查询，
  选项在窗变化前是缓存的
- **执行走索引，不扫数据**：Grafana 把它翻译成 label values API
  （`/api/v1/label/hostname/values?match[]={__name__="amd_gpu_gfx_activity"}`）
  ——倒排索引按 `__name__` 定位序列集合 → 在标签集里抽 hostname 去重返回。
  全程只摸索引，不读任何样本 chunk——2800 万样本在库里仍是毫秒级
  （成本是"序列数"的级，与样本总量无关）
- **query 必须绑指标名**：绑了才知道去哪个序列集合抽（全局扫标签的老写法
  新版已废）；探针指标的选法原则"必然存在"——amd_gpu_gfx_activity 空闲时
  也有序列（值=0），hostname 永远抽得到。

**标签的物理存在**（hostname 从哪来）：exporter 生成指标文本时写入每行
（96 指标族全带）→ Prometheus 抓取解析 → 存进**序列的标签集**（样本值本身
不带，共享序列级标签）。注意 target 标签与 exporter 标签之别：`instance` 是
Prometheus 抓取时自动附加的（值=podIP:端口，每条指标都有）；hostname 是
exporter 自带的（值=节点名，稳定）——DCGM 面板按后者选节点正是为了避开
IP 漂移（monitoring.md §8.6）。

选项加载后，选中值替换进 panel 的 expr（`$node` → 实际值）再发数据查询。

### 12.3 JSON 与渲染：配置是数据，代码预置

面板 JSON **始终是数据，不会变成代码**。浏览器里运行的 JS（React 应用 +
面板插件 + uPlot 绘图库）在部署 Grafana 时就编译好了；JSON 只在运行时被
`JSON.parse` 成一个对象，喂给预置组件渲染：

```
Grafana 前端 bundle（预置 JS，早已在浏览器里）
  ← JSON 只是输入：按 "type" 挑组件 → 字段喂给组件 → uPlot 画线
  ← expr/legendFormat 都是字符串（模板替换），没有任何一行被执行
```

两个推论：① JSON 里塞 JS 不会执行（不是 XSS 通道——老版 Text 面板允许嵌 JS，
后来正因安全被砍）；② schemaVersion 存在的原因——数据不会自我演化，
升级靠 Grafana 写迁移代码帮它搬家（NVIDIA 面板的 schemaVersion 22 正是被
自动迁移的活例）。
（放映机/胶片类比：JS 是放映机，JSON 是胶片——胶片决定放什么，但永远不变成放映机。）

### 12.4 `${DS_PROMETHEUS}`：数据源占位符（__inputs 机制）

grafana.com 分享面板的标准套路——**定义、引用、实例化填值**三段：

```
① 定义：JSON 顶部 "__inputs": [{"name": "DS_PROMETHEUS", "type": "datasource"}]
   （声明"本面板需要一个数据源"——同 Helm 的 values 声明/函数签名）
② 引用：正文所有 panel 写 "datasource": "${DS_PROMETHEUS}"
   （同 {{ .Values.xxx }}——面板与环境解耦，谁的环境谁来填）
③ 填值：UI Import 时 Grafana 弹窗问"选哪个数据源"→ 选定后
   全部引用点替换成实际 uid——**烤入，不是每次求值**
   （同 helm install -f values.yaml）
```

**为什么成为坑**：填值的前提是"有人弹窗"。ConfigMap/provisioning 路线
sidecar 直接加载、无人回答弹窗 → `${DS_PROMETHEUS}` 永不解析 →
`Datasource named '${DS_PROMETHEUS}' was not found`、全面板无数据
（monitoring.md 8.5 坑① 的根因）。修法二选一：走实例化（UI Import），或
消灭占位符——硬写实际 uid（我们的 patch-datasource.py 递归替换为
`prometheus`，把面板留在"面板即代码"的 etcd 世界里）。

与模板变量（`$node`）的辨析：占位符**一次性、静态**（导入时烤入，
管"连哪个库"）；模板变量**每查询、动态**（Grafana 运行时求值，
管"查什么数据"）——长得像，生命周期完全不同。

这是项目里第三次遇到同一模式：**Helm（values 填模板）· kustomize
（overlay 填 base）· Grafana（Import 填 __inputs）**——声明式体系处理
"跨环境复用"的通用解。

（NVIDIA 面板还带 `__requires`——依赖清单："需要 gauge/graph 插件、
Grafana ≥6.7、Prometheus 数据源"。与 __inputs 是一对搭档：前者声明
"我要什么环境"，后者声明"你要填什么参数"。provisioning 路线两者都忽略，
所以适配时 __inputs 必须删（悬空报错）、__requires 可以留（无人消费）。）


## 13. 与 llm-d 实验的衔接

| 实验 | 用到的原理 | 实测记录 |
|---|---|---|
| basic1 | ServiceMonitor + token 鉴权（EPP） | monitoring.md 第 5 节取证 |
| medium1 | PodMonitor 直指（vLLM）、selector nil 全收、chart 名册三件套 | medium1 第 6/8 步 |
| AMD/DCGM | honorLabels、targetPort 无名时按号直指、per-pod 归属 | monitoring.md 第 8/9 节 |
| 后续 KEDA | KEDA 查询 Prometheus（监控面变控制面输入） | others.md 实验八 |

一个闭环观察：监控面在本项目里不只是"看"——**KEDA 实验后它将成为扩缩容决策的
输入**（领先指标驱动），观测面从"事后查"升级为"事前控"。
