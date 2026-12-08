# llm-d 概念笔记

> llm-d 学习项目的概念库：动机、部署机制、调度算法、平台周边、实测结论。
> 架构内容已整体迁至 **llmd-arch.md**（组件/池/模式/GAIE/ext_proc/选型）；
> 实操步骤见 basic1.md（Standalone）与 medium1.md（Gateway）；监控见 monitoring.md。

**目录**

1. [为什么需要 llm-d（动机）](#s1)
2. [架构总览](#s2) —— 架构内容已整体迁至 **llmd-arch.md**（组件/池/模式/GAIE/ext_proc/选型）
   - 2.1 两种模式概览 · 2.2 Standalone 组件清单 · 2.3 Gateway 组件清单 · 2.4 控制与转发分离（本质）
3. [调度：EPP 插件链](#s3)（3.1 缺省 vs 配方 · [3.2 三套路由算法对比](#s32)）
4. [部署机制：helm/kustomize 分工、overlay 详解、滚雪球体系](#s4)
   - [4.1 helm 与 kustomize 分工](#s41) · [4.2 kustomize 核心机制](#s42) · [4.3 滚雪球体系](#s43)
5. [平台与周边：CRD 管理、ROCm、可观测性](#s5)
6. [Prefix Cache 亲和——实测结论](#s6)
7. [待补充：P/D 分离](#s7)
8. [用户认证与多租户（后续实验补充）](#s8)

---

<a id="s1"></a>
## 1. 为什么需要 llm-d —— 和"多个 Deployment + 普通 LB"的区别

自己建多个 vLLM Deployment 前面挂普通 LB 也能跑，但那得到的是**四层负载均衡**：
不知道请求语义、不知道 GPU 里已缓存什么。llm-d 把 LLM 推理特有的知识塞进调度决策：

1. **Prefix-cache-aware 路由（核心差异化）**
   LLM 请求高度重复（system prompt、few-shot、多轮对话前缀相同）。相同前缀路由到
   **同一个 vLLM Pod** 就能复用已算好的 KV Cache，prefill 几乎免费。普通 LB 按请求数
   轮询会把同前缀请求打散，每个 Pod 都重算 prefill——浪费算力、TTFT 变差。
2. **按推理指标调度，不按连接数**
   LLM 的负载单位是 **token 和 KV cache 内存**（长 prompt 比短请求贵 100 倍）。EPP 用
   queue depth、KV cache 占用、running requests 决策，不把请求塞给"请求数最少但显存快满"的 Pod。
3. **P/D 分离等拓扑编排**
   prefill 算力密集、decode 带宽密集。自己搭 = 两套 Deployment + KV 跨 Pod 传输
   （RDMA/UCX）+ 失败回退；llm-d 做成 CRD/Controller，一条命令完成。
4. **标准化 + 生态**
   InferencePool 是 Gateway API 标准扩展：多模型路由、基于推理队列的扩缩容
   （KEDA 扩 GPU）、现成的 Prometheus/Grafana 指标。
5. **请求粒度控制**
   per-request SLO（TTFT vs 吞吐）、抢占、多租户优先级/公平性——普通 LB 在连接粒度工作。

一句话：**没有 llm-d 每个请求按"第一次见"处理；有 llm-d，调度器知道每个 Pod 的 GPU 里
缓存了什么、正在忙什么，按 token 语义调度**（TTFT 2×、吞吐 3× 的来源）。

---

<a id="s2"></a>
## 2. 架构总览

架构本体（组件机制、InferencePool 登记表、GAIE/ext_proc、SDN 类比、网关选型、
两次调用建立方式）已整体迁至 **llmd-arch.md**——本章只留模式概览与两份组件清单，
给第 2.4 节"控制与转发分离"的对照作素材。

### 2.1 Router 两种模式

**两种模式概览**：Standalone = Envoy+EPP 同 Pod（loopback 微秒决策，适合实验）；
Gateway = 网关代理做入口、EPP 独立（生产推荐，多模型路由）。
**共同点**：EPP 核心能力（prefix 亲和、load-aware）完全一样——区别只在"流量从哪进来"。
完整对比与架构细节见 llmd-arch.md 第二部分。

<a id="s25"></a>
### 2.2 Standalone 模式组件清单（chart: llm-d-router-standalone v1.0.0）

1. **Router Pod（Envoy + EPP 同 Pod 双容器，sidecar 模式）**：
   - envoy-proxy：数据面，8081 接流量（Service 80→8081）、19001 指标
   - epp：决策面，9002 gRPC（不对 Service 暴露）、9090 指标
   - 为什么同 Pod：ext-proc 走 localhost（微秒级）；生命周期绑定（EPP 挂由 failureMode 兜底）
2. **`<name>-epp` Service**：流量入口（80；9002/9090 仅 EPP 自用）
3. **ConfigMap / EndpointPickerConfig**：EPP 调度插件配置（内含三套可选：default /
   optimized-baseline / payload-agnostic，pluginsConfigFile 选择）
4. **ServiceAccount + RBAC**：EPP watch InferencePool/Pod；leader-election RBAC（多副本）
5. **InferencePool**：selector 纳入 vLLM Pod，endpointPickerRef → EPP

可选（默认关）：HPA（路由层副本）、ServiceMonitor、Latency Predictor、InferenceObjective、
Envoy fallback Service。

<a id="s26"></a>
### 2.3 Gateway 模式组件清单（2026-12-08 medium1 实测，chart: llm-d-router-gateway v1.0.0）

Gateway 模式组件多且分属三方（Gateway 侧 / IPP / 池+EPP），以 medium1 两池部署为实例：

**Gateway 侧（Istio）**——入口与翻译链：
1. **istiod**（istio-system，全局 1 个）：controller——watch 声明 → 翻译 Envoy 配置 → xDS 推送
2. **Gateway 对象 + ConfigMap**（parametersRef）：声明"80 端口入口"，istiod 据此创建——
3. **专属 Envoy Deployment + Service**（istiod 派生，ownerRef 指向 Gateway，删 Gateway 级联回收）
4. **NodePort Service**（可选，自建）：外部暴露 30080（istiod 打的 label selector 选 Envoy Pod）

**IPP 侧**——模型级路由（chart: payload-processor）：
5. **IPP Deployment + Service**（:9004 gRPC）：读 body 提取 model、注入路由 header
6. **EnvoyFilter**：往 Gateway Envoy 的 HTTP 过滤链注入指向 IPP 的 ext_proc ①
   （`--set inferenceGateway.name` 渲染的 targetRef）
7. **模型映射 ConfigMap ×N**（每模型一个，label `ipp-managed=true`）：IPP 的注册表

**池+EPP 侧**（每模型一套，chart ×N，release 名 = 池名）：
8. **InferencePool**：selector 圈 vLLM Pod、endpointPickerRef → EPP
9. **EPP Deployment + Service**（9002 gRPC / 9090 指标 / 8081）：池内 Pod 级调度
10. **EPP ConfigMap**（插件链）+ **ServiceAccount + RBAC**（watch Pod/池）
11. **监控三件套**（`monitoring.prometheus.enabled=true`）：ServiceMonitor（9090，
    Bearer 鉴权）+ SA token Secret（多 release 同 ns 必须各起 `secretName`）+ 集群 RBAC

**路由层**：HTTPRoute ×N（每池一条，header 匹配 → backendRef InferencePool；
backendRef 能写 InferencePool 是 GAIE 扩展）。**模型层**：vLLM Deployment（kustomize，
`llm-d.ai/guide=<池名>` 标签 = 入池 key）。

<a id="s27"></a>
### 2.4 与 Standalone 对照的本质差异：控制与转发彻底分离

对应 llmd-arch.md 2.4.1 的 SDN 类比：**Standalone 集成式 → Gateway 分离式**。

- Standalone：EPP（控制面）和 Envoy（数据面）锁死在同一个 Pod 里——ext_proc 走
  localhost，耦合换来微秒级决策；数据面被私有化（就是 Router Pod 的一个容器）
- Gateway：控制面全体出 Pod——EPP×N、IPP 都是独立 Deployment，数据面由标准网关
  （Istio Envoy）接管，ext_proc 走网络。2.3 组件清单的三个表面差异都是分离的推论：
  ① Envoy 从"Router Pod 的一个容器"变独立 Deployment（数据面可替换）；
  ② 多出 IPP 及其 EnvoyFilter（分离后才有模型级路由的位置）；
  ③ EPP 从同 Pod 变独立 ×N（控制面独立扩容、1 EPP 服务 N 池/N 网关）

分离的代价是网络 RTT 和多组件部署，收益是数据面可替换、控制面独立扩缩、
组件两两解耦——删任何一方，其余照跑。

---

<a id="s3"></a>
## 3. 调度：EPP 插件链

### 3.1 chart 缺省 vs optimized-baseline 配方

缺省（default-plugins.yaml）支持 prefix-aware，但是**软亲和**打分式：

```
- queue-scorer                  # 排队数打分
- kv-cache-utilization-scorer    # KV cache 占用打分
- prefix-cache-scorer            # 前缀缓存命中打分（打分项之一）
- metrics-data-source            # 从各 Pod /metrics 拉指标
- core-metrics-extractor         # 提取核心指标
```

optimized-baseline 配方换成**硬亲和**过滤式：

```
生产者：approx-prefix-cache-producer（前缀→Pod 映射）、inflight-load-producer（在途负载）
决策链：prefix-cache-affinity-filter（硬过滤）→ token-load-scorer（负载打分）
```

| | 缺省（scorer） | optimized-baseline（filter） |
|---|---|---|
| 机制 | 前缀命中是打分项之一，加权求和 | 先硬过滤"前缀亲和"候选，再打分 |
| 亲和强度 | 软偏好，负载不均时可牺牲 | 强亲和，命中缓存的 Pod 活着就优先复用 |
| 状态来源 | 依赖各 Pod metrics | producer 自己维护映射 |

标定值 peakPrefillThroughput=15928 针对官方参考环境（Qwen3-32B/H100/TP=2）；换环境用
guides/recipes/router/calibration 重测。体现分层：**chart 给能用的默认，配方给调优过的方案**。

三套配置的切换：`--set router.epp.pluginsConfigFile=...`（others.md 实验三的对比素材）。

### 3.2 三套插件配置 = 三套可插拔的路由算法

本质：EPP 预置三套路由算法，values 一键切换：

| | ① optimized-baseline | ② default | ③ payload-agnostic |
|---|---|---|---|
| 前缀处理 | **硬过滤**（两级漏斗） | **软加分**（权重 3 求和） | 无（不读请求体） |
| 负载依据 | 在途请求（producer 采集） | Pod metrics（拉取） | 在途请求数 |
| 额外能力 | 标定参数调优 | 权重可调 | 会话粘性 |
| 需要解析请求体 | ✅ | ✅ | ❌ |
| 依赖标定/调优 | 是（peakPrefillThroughput） | 否 | 否 |
| 适用 | 高重复前缀流量 | 通用稳妥 | 格式未知/降级兜底 |

- ③ 的定位：请求格式未知/不支持解析时（非标准 API、加密体），没有 prompt 就没有前缀亲和，
  退化成"最闲 + 会话粘性"的盲打配置
- 这三套只是**预置组合**，不是全部可能性。EPP 插件架构是**乐高式**：插件
  （producers/scorers/filters/parsers）是原子件，schedulingProfiles 组装成决策链
  ——改用哪些件、怎么串、权重多少，都是 ConfigMap 里几行 YAML 的事
- EPP 的决策 = 解析器（读不读请求体）+ 生产者（状态收集）+ 调度链（过滤/打分）；
  三套配置 = 这条流水线的三种预设组合。做成可换是因为流量画像不同最优算法不同——
  选择权在 values，不焊死在进程里
- others.md 实验三的观察价值：同一批请求、同一个 vLLM，只有算法不同 → 行为差异纯粹归因于算法

---

<a id="s4"></a>
## 4. 部署机制

<a id="s41"></a>
### 4.1 helm 与 kustomize 的分工

helm 管"安装 chart 及生命周期"（release、回滚；Router 用）；
kustomize 管"渲染一组静态 manifests"（纯函数无状态；模型服务器用——模型差异适合叠 patch）。

**helm release 的归属机制**（2026-12-08 medium1 实测）：同一 release 创建的每个资源
都带归属注解（`meta.helm.sh/release-name` 等 4 条）——它是 uninstall 的回收范围、
upgrade 的 diff 基准、撞名时 Helm 判"这是谁的"的依据。推论：**chart 默认名写死的
资源，同 ns 多 release 必撞**（Gateway chart 的 metrics token Secret 默认名固定，
两池需各指定 `secretName`；单池如 basic1 无感——默认名不撞整条链全自动）。
同理手工建的"孤儿资源"（不带归属注解）uninstall 不回收，需手动清。

<a id="s42"></a>
### 4.2 kustomize 核心机制

**kustomization.yaml 是 kustomize 私有格式，不是 K8s YAML**：

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1   # kustomize.config 组，非集群 API 组
kind: Kustomization                            # 集群里没有这种资源类型
```

| | kustomization.yaml | K8s YAML |
|---|---|---|
| 谁消费 | kustomize 客户端（本地构建） | API server（存入 etcd） |
| `apply -f` 它 | ❌ no matches for kind | ✅ |
| 集群里 get | ❌ | ✅ |
| 作用 | 怎么组装 YAML（工艺单） | 期望的集群状态（成品） |

与 Dockerfile/Makefile 同类，永远不进 etcd；`apply -k` 先跑构建再把产物提交。
kustomize 没有**变量/占位符、不做文本替换**——它是"资源 + 声明式变换"的渲染管线。

**分层引用**：resources/components 指向其他 kustomization 目录，自底向上逐层渲染。
每层只写与下一层的差异（overlay = 不改上游、只写差异；上游升级重渲染即继承修复）。

**三类变换**：

1. **namePrefix**：资源名加前缀且**自动修正引用**（selector 等）；层级规则**只叠加不能剥离**
   ——这是本实验不引用官方 overlay 的原因（否则继承其前缀，名字对不上实验标识）
2. **labels**：后写覆盖先写（同 key 上层赢），includeSelectors/includeTemplates 控制作用范围
3. **patches（SMP）**：按匹配键（kind+name，用渲染到该层时的名字）合并；
   **args/command 数组整体替换不合并**——只想改一项也必须完整抄写全部，
   漏抄即静默消失；不写的字段不受影响

**相对路径 `../../`**：纯文件系统路径（每 `../` 上一级），起点是 kustomization.yaml 所在
目录。读法：先数 `../` 个数定位爬到哪，再看往下的部分。用相对路径是惯例（clone 即渲染）；
代价是拷贝层目录会破坏距离——位置是约定的一部分。

**渲染验证**：`kubectl kustomize <dir>` 免费干跑 → grep 关键断言（模型/TP/GPU/副本/标签）
→ 才 `apply -k`。渲染自检看到的 = 实际提交的。

<a id="s43"></a>
### 4.3 llm-d 的"滚雪球"体系

```
recipes/modelserver/base/single-host/default   ← 底座：空模型服务器（只定形状：8000 端口、
      ↓                                          探针、SA；镜像占位、args/env 全空）
  + components（可插拔）：gpu-vllm / amd-vllm / sglang / graceful-shutdown ...
      ↓
  + guide overlay：填模型、TP、GPU、资源、标签（namePrefix 自动修引用）
      ↓
  + 实验自己的 overlay：只写差异
      ↓ kubectl kustomize → 最终 YAML → apply
```

llm-d 的部署是**三维矩阵**（加速器 × 引擎 × 配方）：手写完整 YAML 是乘法份文件；
底座+组件+overlay 每层一份，组合渲染时现算——维护量从乘法变加法
（env.sh 守卫检查 modelserver/<加速器>/<引擎>/ 目录，给矩阵把关）。
底座按拓扑分（single-host/default、single-host/pd-disaggregatedset、multi-host）、
组件按引擎分、guide 按配方分。
对照材料：basic/base-single-host/（底座注释版） vs basic/modelserver-qwen3-8b/（我们的 overlay）。

---

<a id="s5"></a>
## 5. 平台与周边

### 5.1 CRD 与 CR

CRD 定义新的 K8s 资源类型；CR 是该类型的实例。CRD 通常由安装软件创建（如 GAIE
v1-manifests.yaml 装 InferencePool CRD），CR 由用户/Helm/Kustomize/Controller 创建维护
（如 Router chart 创建的 InferencePool basic1）。Controller watch CR，将期望状态转为实际资源。

**CRD 是集群全局的——安装前检查已有版本**：llm-d 指南不检查，只靠 apply 幂等性
（spec 不同 → **静默更新**，影响集群上所有使用该 CRD 的组件）。实例：nyc2 上 DOKS 预装
Gateway 标准 CRD v1.6.1，env.sh 锁定 v1.6.2——Gateway 模式直接 apply 会静默升级。
检查命令：`kubectl get crd ... -o jsonpath='{...bundle-version}'`。
**版本检查是管理员的活，不是脚本的活**。

### 5.2 ROCm Runtime 镜像（AMD P/D 分离用）

https://github.com/llm-d/llm-d/blob/main/docker/Dockerfile.rocm

以 ROCm vLLM 镜像为基础，Multi-stage Build 编译集成 ROCm 版 UCX、UCCL、RIXL，
提供 RIXL wheel 和 KV-transfer benchmark——能跑 vLLM、且具备 AMD GPU P/D 分离
KV Cache Transfer 能力的 runtime 镜像。（sfo2 MI325X 集群 P/D 实验用。）

### 5.3 AMD ROCm 版部署笔记

与 GPU 版同构（滚雪球体系的印证）：以 single-host/default 为基础，引入 amd-vllm 组件
（ROCm/vLLM 镜像 ghcr.io/llm-d/llm-d-rocm），patch 填 Qwen3-32B/TP=2/2×AMD GPU，
nodeSelector + GPU toleration 调度到 AMD 节点——只有镜像组件层和标签不同。

### 5.4 可观测性

已完整实践并独立成篇：**monitoring.md**（栈部署/名册机制/面板体系/NVIDIA+AMD GPU
监控，十节全实测）。概念要点：

- ServiceMonitor/PodMonitor = 声明式"名册"，Prometheus Operator 翻译成抓取配置
  （Prometheus 自身不认识 CRD）；面板即代码走 ConfigMap + sidecar 注入
- **抓取端鉴权是 target 的属性，不是 Prometheus 的**。方向分清：Prometheus 是
  "出示证件"的客户端，要求认证的永远是 target（服务端）：
  - vLLM / DCGM / AMD exporter 的 /metrics **无鉴权** → PodMonitor 裸抓即可
    （basic1 和 medium1 的 vLLM PodMonitor 都是这样）
  - **EPP 的 /metrics 强制鉴权**（401 拒匿名）：EPP 收到请求 → 取 Bearer token →
    TokenReview 验证 token 真伪 → RBAC 校验该 SA 有没有权限（SubjectAccessReview，
    对应 chart 建的 `*-epp-non-sa` Role：get/watch inferenceobjectives）→ 都过才吐指标。
    为什么比 vLLM 严：EPP 是调度决策组件，指标暴露的是调度内部状态
  - 过关只有两条路：**① 正路** = 开 chart 的 `monitoring.prometheus.enabled=true`，
    自动建三件套——ServiceMonitor（endpoints 里带 authorization 引用）+ SA token
    Secret（Prometheus 抓取时当 Bearer 头）+ 集群 RBAC（放行 TokenReview/授权）。
    手工建名册会 401（medium1 实测：PodMonitor 挂上 target 但抓取 401，因为 token
    要过 EPP 的 RBAC 校验，chart 之外很难复刻）。**② 关锁** =
    `auth.enabled=false` → EPP 加参数 `--metrics-endpoint-auth=false`，/metrics 裸奔
    （chart 注释写明这是为"不带 token 的采集方式"准备的，实验集群够用）。
    选①的理由：配置只多两个 --set，且更接近生产姿势
- **per-pod 归属的两种来源**：NVIDIA DCGM 靠 exporter 经 cgroup 把 GPU 进程翻译成
  Pod 标签（honorLabels 保归属）；AMD exporter 原生自带 pod/namespace/hostname
  标签（96 指标族全带，比 DCGM 直接）
- 官方文档：docs/operations/observability/

---

<a id="s6"></a>
## 6. Prefix Cache 亲和 —— 实测结论（实验二，2026-12-06）

EPP 的 prefix 亲和机制（实测验证）：

- **EPP 不保留全量 prompt/hash**：approx-prefix-cache-producer 维护**近似**的"前缀→Pod"
  映射，数据来源是路过的请求（"我把这个前缀发给了 Pod X"→ 推断"X 缓存了它"）；
  有界、会衰减淘汰。为什么近似：EPP 不知道 vLLM 内部缓存何时淘汰——选错的代价只是
  没省 prefill，不出错
- **两段式行为（实测）**：冷启动轮（映射为空）affinity 无从过滤 → 按负载均衡分；
  请求过去后映射建立 → 后续同前缀请求粘住缓存持有者。实测：第 1 轮 4/4 均摊、
  第 2 轮 5/1 粘住，vLLM hit rate 0% → 32%
- **前提假设**：Pod 的 vLLM 开了 prefix caching（v0.31 默认 enable_prefix_caching=True）；
  EPP 不运行时检查，这是配方层约定。没开 APC 则 affinity 无收益
- **打分流程**：新请求 → prefix-cache-affinity-filter 查映射（前缀 hash 匹配）过滤候选
  → token-load-scorer 在候选内按负载选

### approx-prefix-cache-producer 的大致算法

不是"prompt 的 hash 树"，而是**"前缀块的 hash 树"（radix/前缀 trie），按 vLLM 缓存粒度切块**：

```
写入（请求转发后）：
  tokenize prompt → 按 vLLM block 大小（通常 16 token）切块 → 逐块算 hash
  → 沿树挂路径：root ── hash(块1) ── hash(块2) ── ...
                    每条前缀路径记录：落在哪个 Pod、命中计数、时间戳
查询（affinity filter）：
  新请求同样 tokenize/切块/算 hash → 沿树找**最长公共前缀**
  → 前缀落在 Pod X → 候选=[X]；树里没有 → 退化为负载均衡
```

四个关键设计：

1. **粒度对齐 vLLM**：APC 本来就按 block 存 KV，用同样块粒度建树，匹配到的才是真能复用的
2. **树的意义 = 共享前缀合并**：前 100 token 相同的请求共享同一路径，分叉处才分开——
   前缀结构的自然表达（radix 压缩）
3. **近似性两点**：只记"发到过哪"，不知道 vLLM 何时**淘汰**（靠计数/时间衰减降权老记录）；
   映射有界——所以是 approx 而非精确镜像 vLLM cache 状态
4. **对齐实验二**：第 1 轮均摊 = 树里无该前缀记录；第 2 轮粘住 = 路径已记录在 Pod 名下

一句话：**按 vLLM 块粒度的前缀 hash 路径树，记录"哪条前缀发到过哪个 Pod"（带衰减的
近似推断），查询时最长公共前缀匹配**。
（机制框架与官方设计一致；数据结构变体/衰减参数等实现细节未逐行核对源码。）

对比普通 LB：轮询会把同前缀请求打散，每个 Pod 都重算 prefill；EPP 亲和让 prefill 只算一次。

<a id="s7"></a>
## 7. 待补充

**P/D 分离（Prefill/Decode Disaggregation）**：后续实验（MI325X + RIXL）。

---

<a id="s8"></a>
## 8. 用户认证与多租户（后续实验补充）

> 认证/多租户是后续高级实验主题（计划见 others.md）——本章先立概念框架，
> 实验后将在此补充实测结论。

**认证不是 llm-d 的活，属于入口层（Gateway 生态）**：

```
Client（带凭证）→ Gateway：① TLS 终止 ② 认证（JWT/OIDC/API key，istio
AuthorizationPolicy / agentgateway 护栏 / 外挂 OAuth2 Proxy）③ 租户信息变成 header
→ HTTPRoute 按 header/path 分流（选 InferencePool）→ EPP 旁路按租户选 Pod
→ Envoy 把"已被信任"的请求字节直连 vLLM
```

llm-d 的定位是"已认证流量的推理调度"。Standalone 模式要认证得自己挂 Envoy ext_authz
或前置鉴权服务；Gateway 模式天然由网关生态解决。

**多租户三级隔离手段**：

1. **入口级——路由即租户**（Gateway 模式主形态）：HTTPRoute 按 X-Tenant header
   分流到各租户专属 InferencePool（模型/GPU/配额物理隔离）；可共享一个 EPP（1:N）
2. **池内级——优先级/公平性**（共享同池的租户间）：llm-d 特有配方
   （guides/turn-priority-fairness、flow-control）——InferenceObjective 定义
   per-request SLO（TTFT vs 吞吐）；token-aware 公平队列（按每租户消耗的 token 数
   配平，而非请求数）；per-tenant 限并发/队列
3. **平台级**：每租户 namespace + ResourceQuota + 按租户推理队列独立扩缩容
   （workload-autoscaling）

对比普通 LB：连"租户"概念都没有，更别说 token 级公平。
