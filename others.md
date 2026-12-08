# llm-d 其他实验规划

> 承接 basic1.md（Standalone：Quickstart + prefix 亲和实测）与 **medium1.md（实验一
> Gateway 模式已完成：多模型路由 8/8 通过）**。
> 概念依据见 concepts.md（认证与多租户 → 第 8 章），架构见 llmd-arch.md。

**目录 / 进度**

- [x] 前置：basic1 实验一/二 + medium1 实验一——**两种模式的基础实验全部完成**（见下表）
- [ ] 实验三：EPP 三套路由算法对比
- [ ] 实验五：认证接入（JWT/OIDC）+ 多租户隔离
- [ ] 实验六：池内优先级与公平性
- [ ] 实验七：P/D 分离（大实验）
- [ ] 实验八：KEDA 自动扩缩容
- [ ] 实验九：Models Catalog 聚合服务

（原"实验四：Gateway 模式"已由 medium1.md 完成并移出本规划——多模型路由、
两级决策、选型全过程见 medium1.md + llmd-arch.md 2.4.4。）

**已建成的实验工具箱**（后续实验直接复用）：

| 工具 | 位置 | 用途 |
|---|---|---|
| 端到端验证脚本 | `medium/verify-gateway.sh` | 8 项集群+API 检查，逐项 ✅/❌ |
| 大流量压测 | `medium/traffic-generator.py` | 两模型并发压测 + 逐请求路由校验 |
| vLLM 指标采集 | `medium/targets/vllm-podmonitor-medium1.yaml` | 按 role=decode 自动覆盖新池 |
| EPP 指标 | Router chart monitoring.enabled | Router 面板（261 指标族/池） |
| GPU 监控 | DCGM（H100）+ amd-gpu（MI325X） | monitoring.md 第 8/9 节 |
| 异构部署样板 | `medium/qwen3-8b-h100/` `medium/qwen3-32b-mi325/` | kustomize overlay，加第三池照抄 |

**基础实验完成状态**（2026-12-08）——两种模式各闭环，进阶实验在其地基上展开：

| | Standalone（basic1.md） | Gateway（medium1.md） |
|---|---|---|
| 部署形态 | Envoy+EPP 同 Pod 双容器 | Istio Gateway + 独立 EPP×2 + IPP + 2 池 |
| 模型 | Qwen3-8B（1×H100，2 副本） | Qwen3-8B（H100×2）+ Qwen3-32B（MI325X）异构 |
| 核心实验 | Quickstart 部署 + prefix 亲和实测（两段式：冷启动均摊→热前缀粘住，hit rate 0%→32%） | 多模型路由（两级决策：IPP 选池→EPP 选 Pod，混发 6/6 全对） |
| 验证 | 手工验证 | verify-gateway.sh 实跑 8/8 + 压测 412 请求 0 错 |
| 观测 | EPP ServiceMonitor（带 token 鉴权） | vLLM/EPP/DCGM/AMD 四路指标 + Router 面板 |
| 集群现状 | **已清理**（资源全删，只留 Secret/PodMonitor/CRD，见 basic1 清理记录） | **运行中**（7 Pod，2 池——后续实验的现成基底） |

两条主线各自闭环：Standalone 验证了单模型调度机制（亲和/负载感知 = llm-d 核心价值），
Gateway 验证了多模型路由机制（生产形态）。文档体系对应完整：basic1/medium1（两套实操）/
llmd-arch（架构全集）/ concepts（通用概念）/ monitoring（观测栈）/ others（本规划）。

---

# 实验三：EPP 三套路由算法对比（规划）

同一批请求、同一组 vLLM，仅切换 EPP 插件配置，观察路由行为差异——行为差异纯粹归因算法。
**建议在 medium1 的 8B 池上做**（2 副本，天然对比组）。

- 三套配置对比表见 concepts.md 3.2；切换：`helm upgrade --set router.epp.pluginsConfigFile=<名>.yaml`
  （注意 medium1 教训：upgrade 必须重传全套 --set，含 monitoring 和资源降配）
- 观察指标（工具箱就绪）：同前缀请求分布（traffic-generator 固定 prompt 模式）·
  vLLM prefix cache hit rate（vllm-medium1 采集）· EPP 调度指标（Router 面板）
- 预期：验证"硬过滤（①optimized-baseline）vs 软加分（②default）vs 盲打（③payload-agnostic）"
  的亲和强度梯度
- 方法论：每套配置跑"冷启动 + 热前缀"两轮（复用 basic1 实验二方法），控制变量

# 实验五：认证 + 多租户（规划）

- 网关层认证：Istio 已是选型（medium1 定案）——JWT/OIDC 用 istio AuthorizationPolicy
  / ext_authz 或外挂 OAuth2 Proxy；Gateway 层加 HTTPS listener（certificateRefs）
- 多租户形态 A：HTTPRoute 按 X-Tenant header → 各租户专属 InferencePool（硬隔离）
- 观察：租户间流量/资源互不影响的验证
- 概念框架：concepts.md 第 8 章（实验后补实测结论）

# 实验六：池内优先级与公平性（规划）

- llm-d 特有能力：InferenceObjective（per-request SLO）、token 公平队列、per-tenant 流控
- guides：turn-priority-fairness、flow-control
- 观察：长请求租户与短请求租户共享池时的公平性（普通 LB 场景下长请求霸占 GPU）
- 前置关联：与实验五的多租户共享拓扑（先租户隔离，再池内公平）

# 实验七：P/D 分离（规划，大实验）

- 集群选型：**sfo2 rs-sfo2-solutions（2×MI325X）**——P/D 需要两块 GPU 分角色；
  nyc2 的单卡 MI325X（medium1 已跑 32B decode）可作 decode 角色候选，
  但单节点内分 prefill/decode 收益有限（跨节点 KV 传输才是重点）
- 镜像：llm-d ROCm Runtime（UCX/UCCL/RIXL，concepts.md 5.2）
- prefill/decode 分角色部署（single-host/pd-disaggregatedset 底座），KV Cache 跨 Pod/节点传输
- 观察：TTFT/吞吐 vs medium1 统一部署的对比；RIXL KV-transfer 行为
- 概念预告：concepts.md 第 7 章（待补充）

# 实验八：KEDA 自动扩缩容（规划）

- 两层：Router 自身 HPA（chart 内置）；vLLM 层是重点——官方 workload-autoscaling 配方
- **为什么不用传统伸缩**：GPU 利用率推理时几乎恒定 100%（medium1 压测实测印证），
  不可靠；CPU/内存是滞后指标。要用**领先指标**：queue depth、在途请求数、
  KV cache 压力——延迟劣化前扩容
- 实现：KEDA Prometheus scaler 查询 EPP/vLLM 指标 → 扩 vLLM 副本
- 变体（guides/workload-autoscaling/）：keda-epp（队列）、keda-epp-saturation（饱和度）、
  keda-epp-token-aware（token 感知）、slo-aware（SLO 驱动）
- 前置（已就绪）：Prometheus 栈（monitoring.md）+ vllm/EPP 观测面（medium1）+
  压测工具（traffic-generator 模拟负载波动）
- 注意 DOKS GPU 节点池上限——H100 池 3 台，池满后扩的是 Pending Pod，
  需配合 cluster-autoscaler/DOKS 池扩容（H200 池 0 节点可一条命令恢复当溢出容量）

# 实验九：Models Catalog 聚合服务（规划）

**问题**（medium1 实测确认）：多模型 Gateway 模式下，GET /v1/models 没有 body →
IPP 不注入 header → HTTPRoute 不匹配 → 404。HTTPRoute backendRef 只能指向一个池，
不支持跨池响应聚合。

**方案**：轻量聚合服务（Python Flask ~50 行）：
- 接收 GET /v1/models → fan-out 各 InferencePool 的 /v1/models → 合并返回
- 部署为 Deployment + Service，HTTPRoute 把 /v1/models 指向它（path 匹配，
  放在 model-header 匹配之前）
- 进阶：watch InferencePool CRD 动态发现池列表（不用环境变量）
- 生产化：缓存 / 按租户过滤（衔接实验五）/ 认证

**适合场景**：模型 >10 个、客户端不能改（OpenAI SDK 兼容需要单入口）。
