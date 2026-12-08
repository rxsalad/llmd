# Prometheus + Grafana 监控栈（promstack）实战笔记

> 从 basic1.md 的 0.6 节抽出独立成篇（2026-12-06 部署，全部实测可复现）。
> 配套材料：`monitoring/`（storage/ 存储PV/SC · targets/ 平台级抓取（DCGM）· dashboards/ 适配安装工具）；实验一的观测接入在 `basic/vllm-podmonitor.yaml`（随实验生灭）。
> 状态：已部署（2026-12-06）——Prometheus + Grafana 均 NFS 持久化；43 个面板；
> 三层观测面全通：集群资源（Views/Global）· 推理业务（llm-d Router/vLLM）· GPU 硬件（DCGM 按节点可选 + AMD MI325X）。
> 第 6/7/8 节均已做"删→按文档重装"复现验证（2026-12-07）。

**目录**

- [1. 为什么放这里（Router 之前）+ 部署建议](#1-为什么放这里router-之前--部署建议)
- [2. 安装命令（可复现）](#2-安装命令可复现)
- [3. 踩坑记录（五个）](#3-踩坑记录本次部署实际遇到的五个)
- [4. 实际结果](#4-实际结果2026-12-06)
- [5. 为什么装完 Grafana 就有集群信息](#5-为什么装完-grafana-就有集群信息chart-预置了整条数据链路)
- [6. 加载 llm-d 官方 Grafana dashboards](#6-加载-llm-d-官方-grafana-dashboards已完成2026-12-06)
- [7. 手工注入社区 dashboard —— 15757](#7-手工注入社区-dashboard-15757已验证2026-12-06)
- [8. NVIDIA GPU 监控（DCGM）](#8-nvidia-gpu-监控dcgm2026-12-06-已接入)
- [9. AMD GPU 监控（MI325X，2026-12-08 已接入）](#9-amd-gpu-监控mi325x2026-12-08-已接入)
- [10. 面板总览（来源清单）](#10-面板总览来源清单2026-12-06-实测)

---

## 1. 为什么放这里（Router 之前）+ 部署建议

监控栈是平台级环境准备——先装栈（带 ServiceMonitor CRD + Operator），后续 Router 的
helm install 可一步带上 monitoring 开关，ServiceMonitor 当场创建生效，避免事后 upgrade
和 CRD 缺失的顺序坑。放在独立 monitoring ns，实验清理（整删 ns）不会带走它。

| 项 | 建议 | 原因 |
|---|---|---|
| 命名空间 | 独立 `monitoring` ns | 平台级设施，不与实验 ns 共存亡 |
| 节点 | CPU 节点自然落位 | 监控组件各 ~几百 Mi，无需 GPU |
| 存储 | **NFS（集群已有）**：Prometheus 50Gi + Grafana 10Gi 两块静态 PV | 复用 NFS 服务器 10.100.0.12，与实验数据同域；详见 nfs.md |
| Grafana 访问 | NodePort 30300（或 port-forward） | 实验不挂公网 LB |
| Alertmanager | 关闭 | 实验不需要告警链路 |
| **ServiceMonitor 选择器** | `serviceMonitorSelectorNilUsesHelmValues=false` | **最重要**：默认只认带 release label 的 ServiceMonitor；llm-d 建的不带——不关就抓不到 |
| vLLM 指标 | PodMonitor 抓模型服务器 Pod | 无专属 Service，PodMonitor 更直接 |

## 2. 安装命令（可复现）

```bash
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml   # 每个 shell 都要！

# ── 前置：静态 NFS PV ×2 + 占位 StorageClass（manifests 见 monitoring/，
#    PVC 由 operator 自动建；一个 SC 名下多块 PV 的匹配 = 三道过滤 + best-fit：
#    ① 只看 Available ② accessModes ⊇ 请求 ③ 容量 ≥ 请求 ④ 多块都过 → 取最小够用者。
#    50Gi vs 10Gi 靠容量差区分，任何时序不会错配）──
kubectl apply -f ~/work/llmd/monitoring/storage/prometheus-nfs-sc.yaml
kubectl apply -f ~/work/llmd/monitoring/storage/prometheus-nfs-pv.yaml
kubectl apply -f ~/work/llmd/monitoring/storage/grafana-nfs-pv.yaml
kubectl get pv | grep nfs   # 两块 NFS PV Available；accessModes 必须含 RWO（踩坑③）

# ── 安装 kube-prometheus-stack ──
# Prometheus 存储的三条路：A 不写 storageSpec=emptyDir（重启丢历史）；
# B 只给 size=PVC 归 default SC（块存储）；C 显式指 SC=本命令走 C（落 NFS）。
# PVC 一旦存在必归属某个 SC（指定的或 default），没有"无 SC"状态；
# "给 SC 不给 size"也不行（踩坑④）。
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update

helm install promstack prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace \
  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \
  --set prometheus.prometheusSpec.podMonitorSelectorNilUsesHelmValues=false \
  --set prometheus.prometheusSpec.retention=3d \
  --set prometheus.prometheusSpec.storageSpec.volumeClaimTemplate.spec.storageClassName=prometheus-nfs \
  --set prometheus.prometheusSpec.storageSpec.volumeClaimTemplate.spec.resources.requests.storage=50Gi \
  --set alertmanager.enabled=false \
  --set grafana.service.type=NodePort \
  --set grafana.service.nodePort=30300 \
  --set-string grafana.adminPassword="$(cat ~/.ssh/password)" \
  --set grafana.persistence.enabled=true \
  --set grafana.persistence.storageClassName=prometheus-nfs \
  --set grafana.persistence.size=10Gi \
  --set grafana.initChownData.enabled=false
  # 密码来自 ~/.ssh/password，--set-string 防 int64（踩坑①）
  # initChownData 必须 false（踩坑⑤）：init 容器 root chown 在 NFS root_squash 下报错

# ── 验证 ──
kubectl get pods -n monitoring          # prometheus/grafana/operator 全 Running
kubectl get pvc -n monitoring           # 两个 PVC 均 Bound（NFS PV）
kubectl exec -n default h100-server -- ls /workspace/data/prometheus   # NFS 侧出现数据目录

# ── 访问 ──
# Grafana:  http://<任一节点外网IP>:30300  admin + ~/.ssh/password 的内容
# Prometheus UI: kubectl port-forward svc/promstack-kube-prometheus-prometheus \
#          9090:9090 -n monitoring → localhost:9090（Service Discovery 页看 targets）

# ── 与 llm-d 的衔接 ──
# 重跑实验一时，Router 的 helm install 一步带上：
#   --set router.monitoring.prometheus.enabled=true
# Service Discovery 页看到 EPP 9090 target up = 抓取链路通
```

## 3. 踩坑记录（本次部署实际遇到的五个）

| # | 现象 | 根因 | 解法 |
|---|---|---|---|
| ① | `--set` 报 `got int64` | helm 把纯数字密码当 int64 传给模板 | 用 `--set-string` |
| ② | operator 报 `storage class "prometheus-nfs" does not exist` | operator 校验 volumeClaimTemplate 的 SC 必须真实存在 | 建 no-provisioner 占位 SC；operator 退避长，可 restart 它触发 |
| ③ | PVC Pending：`didn't find available persistent volumes to bind` | **accessModes 字面匹配**——PV 只有 RWX，满足不了 PVC 的 RWO | PV 声明 RWO,RWX |
| ④ | `volumeClaimTemplates[0].spec.resources[storage]: Required` | volumeClaimTemplate 只给 SC 不给 size 不行 | className 与 size 都给 |
| ⑤ | Grafana Pod 卡 `Init:Error`（开持久化后） | init 容器以 root chown 卷目录，NFS root_squash 下被拒（`Operation not permitted`） | `--set grafana.initChownData.enabled=false`——目录已 0777，uid 472 无须 chown 即可写 |

⑤ 的排障顺序：`kubectl logs <grafana-pod> -n monitoring -c init-chown-data` 看到
chown 报错 → 修复后 rollout status 等滚动 → 验证 Pod 3/3 + NFS 侧出现 grafana.db + 登录 200。

⑤ 的解法命令拆解（`--set grafana.initChownData.enabled=false`）：

- **语法**：helm 的 values 路径赋值——`grafana`（kube-prometheus-stack 内嵌的
  子 chart）→ `initChownData`（该 chart 的"启动前 chown"功能块）→ `enabled`（开关）
- **作用链**：grafana 模板里有 `{{- if .Values.initChownData.enabled }}` 条件段——
  false 时**整段 init 容器不渲染**，Pod 只剩 grafana 主容器，启动时不再执行 chown
- **三个实操要点**：① `--set` 的值**只活在当次 install/upgrade**——下次 upgrade 不带
  它就回到默认（init 容器又回来），所以 upgrade 必须全套 --set 重传（-f 文件式则
  天然持久）；② 它是"关掉不要的功能"，不自动启用替代——0777 的补位是我们自己
  在 NFS 侧预置的；③ 找这类开关的通用方法：
  `helm show values <chart> | grep -B3 -A6 initChownData`（values 注释 → 顺藤摸模板）

## 4. 实际结果（2026-12-06）

```
prometheus-promstack-kube-prometheus-prometheus-0  2/2 Running
promstack-grafana        NodePort 80:30300（admin + ~/.ssh/password 内容登录）
promstack-kube-prometheus-operator / kube-state-metrics / node-exporter×N  Running
PVC ×2 Bound：prometheus-...-db-...-0 → prometheus-nfs-pv（50Gi，TSDB）
              promstack-grafana → grafana-nfs-pv（10Gi，grafana.db/面板）
NFS 侧：/workspace/data/prometheus/ 与 /workspace/data/grafana/ 均有数据
  （Prometheus + Grafana 全持久化 ✓）
```

## 5. 为什么装完 Grafana 就有集群信息（chart 预置了整条数据链路）

1. **采集器随 chart 装**：kube-state-metrics（K8s 对象指标）+ node-exporter
   DaemonSet（每节点 CPU/内存/磁盘/网络）+ apiserver/kubelet/cadvisor（K8s 原生暴露）
2. **抓取自动化**：chart 自建 12 个 ServiceMonitor——但**读 ServiceMonitor 的不是
   Prometheus，是 Prometheus Operator（翻译官）**，三角色接力：

   ```
   ServiceMonitor ×12（声明式"说明书"）
     ↓ ① Operator watch（还 watch kind: Prometheus 对象，其 selector 决定收哪些：
        serviceMonitorSelectorNilUsesHelmValues=false 即 nil=全收——安装命令里的开关改的就是这）
     ↓ ② 翻译成 Prometheus 原生格式，写进 Secret 里的 prometheus.yaml
     ↓ ③ Prometheus 挂载该 Secret 为配置文件（Operator 更新 → 热加载，无人重启）
   Prometheus 开始抓取——它到今天也不知道 ServiceMonitor 的存在
   ```

   翻译产物实机取证（Secret `prometheus-promstack-kube-prometheus-prometheus`）：

   ```yaml
   - job_name: serviceMonitor/llm-d-basic1/basic1-epp-monitor/0   # llm-d 的也在
     kubernetes_sd_configs: [{role: endpoints, namespaces: {names: [llm-d-basic1]}}]
     scrape_interval: 10s            # ServiceMonitor 的 interval 原样落进
     authorization: {type: Bearer, credentials: eyJ...}   # 连 auth 都翻译好
   ```

   共 34 个 job；命名规律 `serviceMonitor/<ns>/<名>/<序号>`（排障认路标用）。
   chart 自建 12 个的清单（`kubectl get ServiceMonitor -A`）：grafana / apiserver /
   coredns / kube-controller-manager / kube-etcd / kube-proxy / kube-scheduler /
   kubelet（含 cadvisor）/ operator / prometheus / kube-state-metrics /
   node-exporter——正是这批说明书让"装完即有集群信息"；llm-d 的 EPP/vLLM 已加入
3. **展示自动化**：Prometheus 自动注册为默认 datasource；K8s 面板以 ConfigMap 注入
   （dashboard-sidecar watch 带标签的 ConfigMap 自动加载）——自带面板重启不丢的
   原理也在这（载体是 ConfigMap 不依赖 PV；PV 里存的是手动建的面板/用户）

## 6. 加载 llm-d 官方 Grafana dashboards（已完成，2026-12-06）

llm-d 自带 12 个官方 dashboard（仓库 guides/recipes/observability/grafana/dashboards/），
机制即第 5 节说的 ConfigMap 注入（打 grafana_dashboard 标签，sidecar 30 秒自动发现），
不动 PV、天然持久。

**llm-d 官方面板：官方脚本装完即好，无需适配**（实测纠正，2026-12-07）：

```bash
bash ~/work/llmd/llm-d/guides/recipes/observability/load-llm-d-dashboards.sh monitoring
# 参数 = 目标 ns（脚本默认 llm-d-monitoring；必须传 monitoring 才被 sidecar 发现）
```

原因：官方面板的数据源引用 `${DS_PROMETHEUS}` 配套了一个 **type: datasource 的
运行时模板变量**——加载时自动解析到 prometheus（Grafana 日志实证
`var-DS_PROMETHEUS=prometheus`）。这是 **ConfigMap 兼容的标准写法**，不是坑。

**复现验证（2026-12-07）**：删除 12 个 llm-d 面板的 ConfigMap → 按本节命令
重装 → 12 个全部恢复、router 的 DS 运行时变量在位（API 实证）——官方脚本
一条命令，可复现。（同批删除的 DCGM/Views 面板分别在 7/8 节按各自命令复现。）

**注入机制的完整链路**（四步，以下全部为 2026-12-06 实机取证）：

```
① 脚本侧：load-llm-d-dashboards.sh 把每个 dashboard JSON 做成 ConfigMap
   （kubectl create configmap <名字> --from-file=<名字>.json=<文件>），
   打标签 grafana_dashboard=1，apply 进 monitoring ns
        ↓
② sidecar 侧（Grafana Pod 共 3 个容器：grafana + grafana-sc-dashboard
   + grafana-sc-datasources，后两个是 kiwigrid/k8s-sidecar）：
   grafana-sc-dashboard 的环境变量决定行为——LABEL=grafana_dashboard
   （watch 带此标签的 ConfigMap）、FOLDER=/tmp/dashboards（写文件的目标）、
   NAMESPACE=ALL（跨 ns 发现）
        ↓
③ 发现变更 → 把 ConfigMap 里的 JSON 写成共享卷上的文件（Pod 内 emptyDir
   /tmp/dashboards，grafana 容器与 sidecar 同挂载）——sidecar 日志实拍：
   "Writing /tmp/dashboards/llm-d-vllm-overview.json (ascii)"
        ↓
④ 通知 Grafana：sidecar 调 Grafana 的 reload API——日志实拍：
   POST /api/admin/provisioning/dashboards/reload → 200 "Dashboards config reloaded"
   Grafana 的 file provider（provisioning 机制）扫描 /tmp/dashboards 注册面板
```

- **为什么"删 ConfigMap 即删面板"**：sidecar watch 到 CM 被删 → 删对应文件 → reload → 面板消失。增删改全自动，无需碰 Grafana
- **为什么不动 PV**：面板内容活在 ConfigMap（etcd）+ 临时文件（emptyDir，Pod 级），
  Grafana 的 NFS PV 只存"手动在 UI 建的面板/用户"（SQLite）——两套面板两条持久化路径
- **通用机制**：这套 kiwigrid/k8s-sidecar 模式不止 Grafana 用（datasource 注入
  是同 Pod 另一个 sidecar 同样原理，所以 Prometheus 数据源也是自动注册的）；
  任何"配置放 ConfigMap → sidecar 落文件 → 应用 reload"的场景都适用
- 排障入口：`kubectl logs <grafana-pod> -n monitoring -c grafana-sc-dashboard`
  看 "Writing ..." / "reloaded" 即可确认链路走到哪一步

本实验相关（其余为 batch/sglang/TPU/P-D 等场景预留）：
- **llm-d Router**：EPP 路由指标（endpoint 负载/亲和命中/队列）
- **llm-d vLLM Overview**：Prefix cache hit rate、KV cache、Running/Waiting reqs
- **Performance Dashboard / KV cache**：性能与缓存深挖
- **Diagnostic Drill-Down**：排障下钻
- 另有 DOKS 专属：docs/infrastructure/providers/digitalocean/monitoring/
  inference-gateway-dashboard.json（DigitalOcean 场景官方版）

**dashboard 的持久化平面**（ConfigMap 注入即持久，与 Grafana PV 无关）：

| 平面 | 载体 | 存什么 | 抗什么 |
|---|---|---|---|
| 面板（即代码） | ConfigMap → etcd | 12 个官方 dashboard | Pod 重启/重建/Grafana 重装 |
| 面板（手动）+ 用户 | Grafana PV（NFS）→ SQLite | UI 建的面板、账号 | 同上；且 Grafana 重装后也在 |

边界：etcd 是**集群内**持久——抗 Pod/重装，不抗集群销毁（对照 NFS PV 在集群外，
集群炸了数据还在）。完整链条三层，最底层反而最不重要：

```
git 仓库（源头，最强——跨集群；12 个 JSON 本来就躺在 llm-d 仓库里）
  ↓ 官方脚本（一条命令随时重建 = 恢复路径）
ConfigMap / etcd（集群内持久）
  ↓ sidecar 自动发现
/tmp/dashboards（Pod 内 emptyDir——Pod 重建即没，但上游随时重新写满）
```

这就是"面板即代码"比"面板存数据库"高明的地方：持久化不靠 Grafana 自己，
靠 git + 可重放的 apply。

## 7. 手工注入社区 dashboard —— 15757（已验证，2026-12-06）

**Kubernetes / Views / Global（grafana.com ID 15757）**：30 个面板的集群资源
总览——node 资源/网络/内存全覆盖。选型：schemaVersion 39（新版结构）、
基于标准 `node_*` 指标（与 node-exporter 数据完全匹配）。

**方法一：UI Import**（浏览器操作，面板存 Grafana 的 NFS PV）

```
Grafana → Dashboards → New → Import → 填 15757 → Load → 选数据源 Prometheus → Import
```
注意：数据源下拉必须手动选（默认为空，不选则面板 No data）。

**方法二：命令（成品材料 + 一条 kubectl，面板存 etcd/ConfigMap）**

材料已固化：`monitoring/dashboards/k8s-views-global.json`
（首次获取：`curl -sL https://grafana.com/api/dashboards/15757/revisions/latest/download`，
检查 schemaVersion ≥ 22 后去掉 `__inputs`，存入该目录）。

**删 `__inputs`**（UI Import 专用、ConfigMap 路线不需要、留着也无害——删掉只为干净）：
它是 grafana.com 的"待填项登记表"（`{name: DS_PROMETHEUS, type: datasource}`），
Import 弹窗靠它问你"数据源选哪个"。ConfigMap 路线没人弹窗，它永不被解析；
15757 的面板引用的是运行时变量 `${datasource}`，不在 `__inputs` 里——
删掉后渲染不变。以后新面板同理：只删 `__inputs`，其余原样保留。
（边界：无害的是"删表"；会坏面板的是**引用了无解析来源的占位符**——
15757 的 `${datasource}` 有配套变量→自动解析；DCGM 的 `${DS_PROMETHEUS}`
无配套→悬空，见第 8 节。）

```bash
kubectl create configmap k8s-views-global \
  --from-file=k8s-views-global.json=monitoring/dashboards/k8s-views-global.json \
  -n monitoring --dry-run=client -o yaml | \
  kubectl label --local -f - grafana_dashboard=1 --dry-run=client -o yaml | \
  kubectl apply -f -
# ~30 秒可见；卸载 = kubectl delete cm k8s-views-global -n monitoring
```

**两种方法的对比**（效果零差别，差在"面板归谁管"）：

| | UI Import | 命令（ConfigMap） |
|---|---|---|
| 存到哪 | Grafana SQLite → **NFS PV** | ConfigMap → **etcd** |
| 管理方式 | UI 里增删改 | kubectl 批量/GitOps（`-l grafana_dashboard=1`） |
| 小坑 | 数据源要手动选 | 标签漏打 = sidecar 不认 |

实测（2026-12-07 复现）：方法二删 ConfigMap → 重装 → 30 秒内 API 确认可见。
实验环境走方法二（与 llm-d/DCGM 同一管理体系）；方法一适合快速试用。

## 8. NVIDIA GPU 监控（DCGM，2026-12-06 已接入）

### 8.1 三个概念（host 到 Prometheus 的翻译链）

```
NVIDIA 驱动栈（host 层）
  └── DCGM：host 级 GPU 管理框架——直接通过驱动监控 GPU
        └── DCGM exporter：容器化"翻译官"——把 host 层数据转成 /metrics
              └── Prometheus（抓取后进时序库）→ Grafana 面板
```

- **DCGM**（Data Center GPU Manager）：NVIDIA 官方的 **host 级** GPU 管理
  框架，跑在驱动栈里——利用率、显存、温度、功耗、SM 时钟、XID 硬件错误。
  **与 K8s 无关**：没有 Pod 也照样提供全部信息
  （对比 **nvidia-smi**：两者读同一驱动栈、数据同源；区别在定位——nvidia-smi
  是"看一眼"的一次性 CLI 工具，面向人；DCGM 是"一直盯着"的常驻管理框架，
  带持续采集/诊断策略，面向软件。监控链路必须建在 DCGM 上——SSH 敲
  nvidia-smi 排障与 Grafana 看 DCGM 面板，是同一块 GPU 的两种投影）
- **DCGM exporter**：把 DCGM 数据转成 Prometheus 指标的桥（`podIP:8772/metrics`）。
  DOKS 已预装：kube-system 的 `do-node-agent-nvidia-dcgm-exporter` DaemonSet，
  每台 GPU 节点一个
- **per-pod 归属**：host 层 DCGM 看到**哪些进程（PID）在用 GPU**；exporter 经
  `/proc/<pid>/cgroup`（路径含 Pod UID）把 PID 翻成 Pod 标签——指标自带
  `pod=`/`namespace=`，能直接回答"qwen3b-decode 两个副本各占多少显存"。
  GPU 空闲 = 没进程用它 = 无归属标签（指标只剩抓取 target 的标签）

### 8.2 排查结论：数据在吐，只差名册和面板

```
① exporter：✓ DOKS 自带且在吐数据（curl podIP:8772/metrics 实测有指标）
② 抓取：   ✗ 缺——Prometheus 只抓"有名册"的目标（名册 = PodMonitor/
   ServiceMonitor，经 Operator 翻译成抓取配置，见第 5 节）；DOKS 装了
   exporter 没写名册 → Prometheus 从不抓 → 查 DCGM_FI_DEV_GPU_UTIL 为空
③ 面板：   待装——NVIDIA 官方 ID 12239（装法见 8.3）
```

### 8.3 安装面板（两种方法）

**方法一：UI Import**（原版 12239 直接可用，零适配——`__inputs` 正是为此
设计；面板存 Grafana 的 NFS PV）：

```
Grafana → Dashboards → New → Import → 填 12239 → Load
→ 数据源选 Prometheus（唯一注意的一步，不选则 No data）
```

**方法二：命令（ConfigMap 注入，实验环境标准路线）——原版不能直接用**：
grafana.com 导出风格（`__inputs` + 占位符无配套运行时变量），ConfigMap
路线无人弹窗解析 → 数据源悬空（报 DS_PROMETHEUS not found）、变量下拉空。
所以用**成品材料**（原版 + 四项修复已固化：数据源硬写、gpu 变量新语法、
节点变量、默认值）：

```bash
bash monitoring/dashboards/load-dashboards.sh monitoring/dashboards monitoring
# 材料即 monitoring/dashboards/nvidia-dcgm-dashboard.json（幂等，重复跑安全）
# 卸载 = kubectl delete cm nvidia-dcgm-dashboard -n monitoring
```

方法二的注意事项（实测坑，UI Import 下①③不存在）：
- 修复一律用 patch-datasource.py 递归全量（panels/targets/templating 三层，
  手改漏变量层则下拉空）——成品材料已含
- 改完服务端热更，浏览器要 Ctrl+F5（Mac: Cmd+Shift+R）
- 装完后若见"6 条同名 GPU 0"线——那是 honorLabels 引起的序列分裂（见下
  8.4 决策 2 与 8.5 坑④），时间窗缩小即消失

**验证**：面板变量下拉有 3 台 H100 节点名、单节点查询返回数据
（2026-12-07 复现实测）；Prometheus 查 `DCGM_FI_DEV_GPU_UTIL` 每 GPU 一条序列
（无负载时 util 0% 正常）。

### 8.4 抓取名册（两个关键决策）

```yaml
# monitoring/targets/dcgm-podmonitor.yaml
kind: PodMonitor
metadata: {name: nvidia-dcgm, namespace: monitoring}   # 与 Prometheus 同 ns
spec:
  namespaceSelector: {matchNames: [kube-system]}       # exporter 在 kube-system
  selector: {matchLabels: {app: do-node-agent-nvidia-dcgm-exporter}}  # DOKS pod 标签（实测）
  podMetricsEndpoints:
    - port: metrics            # 端口名（8772）
      path: /metrics
      interval: 15s
      honorLabels: true
```

**决策 1——为什么是 PodMonitor 不是 ServiceMonitor**：两者职责相同
（最终都是抓 Pod 的 /metrics），区别在寻址——ServiceMonitor 经 Service 中转
（需集群里有对应 Service），PodMonitor 用 label selector 直指 Pod。DOKS 只装了
DaemonSet、**没建 Service**（实查 kube-system 无 dcgm Service）——PodMonitor
一步到位。

**决策 2——为什么 `honorLabels: true`**：抓取时 Prometheus 给指标附加 target
标签（pod=exporter 自己）；DCGM 自带的同名标签指 **GPU 使用者**——撞名后默认
target 胜出，归属被改名 `exported_pod`（废了）。`honorLabels: true` 让被抓取方
胜出，归属保留。（代价见坑④：序列分裂。）排障顺序（三层分开）：
curl podIP 确认数据源 → targets up → 查询有序列。

### 8.5 实测坑四则（面板从坏到好的完整修复）

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| ① | **数据源悬空**（DS_PROMETHEUS not found，真根因） | grafana.com 的 JSON 面向 UI Import：`__inputs` + 占位符**无配套运行时变量**，ConfigMap 不解析（概念见第 7 节） | 删 `__inputs`、datasource 硬写 uid（用 patch-datasource.py 递归） |
| ② | **归属标签变 exported_pod** | target 标签与 DCGM 撞名（8.4 决策 2） | `honorLabels: true` |
| ③ | **节点/GPU 下拉异常** | gpu 变量老语法 `label_values(gpu)`；且**变量定义的 datasource 也引用占位符**（漏改则下拉空） | 变量查询改绑指标；修复一律脚本递归全量（panels/targets/templating 三层），**别手改** |
| ④ | **6 条同名"GPU 0"线** | **序列分裂**：序列身份 = 标签集——改 honorLabels = 标签变 = 全新序列，旧序列在时间窗内并存；图例只写 `{{gpu}}` 无法区分 | 时间窗缩到改动后；图例带节点名。推论：生产改抓取标签要低峰做并预期分裂 |

改完服务端热更，**浏览器要 Ctrl+F5 强刷**（Mac: Cmd+Shift+R）——缓存的旧面板不会自己动。

### 8.6 改进：按节点选择

instance 变量从 podIP 改为**节点名**：PodMonitor 的 target 是 exporter Pod 的
IP:端口——instance 天然是 podIP、Pod 重建会变。DCGM 自带 `Hostname` 标签
（= 节点名），变量查询改 `label_values(DCGM_FI_DEV_GPU_UTIL, Hostname)`、
8 个查询 matcher 同步 `Hostname=~`、图例 `{{Hostname}} · GPU{{gpu}}`——
下拉即"节点"，选单台看单台。GPU 编号下拉只有 0（单卡节点；多卡机上才有意义）。

## 9. AMD GPU 监控（MI325X，2026-12-08 已接入）

与第 8 节 DCGM 完全平行的三步——exporter 是 DOKS 预装的
`do-node-agent-amd-device-metrics-exporter`（kube-system DaemonSet，MI325X 节点
一个 Pod 3 容器），只缺名册和面板。

### 9.1 与 DCGM 的两点不同（实测）

| | DCGM（NVIDIA） | AMD exporter |
|---|---|---|
| 端口 | 8772 有名（`metrics`）→ PodMonitor 用 `port: metrics` 按名匹配 | 8772 **没命名** → 用 `targetPort: 8772` 按号直指 |
| per-pod 归属 | exporter 经 cgroup 翻译（第 8.1 节） | **指标自带** `pod=`/`namespace=`/`hostname=` 标签（96 个指标族全带） |

指标族（96 个）：利用率 `amd_gpu_gfx_activity`/`umc_activity`、显存
`used/total_vram`、功耗 `package_power`、温度 `junction/memory_temperature`、
时钟 `amd_gpu_clock`（system/memory/soc/fabric 分型）、ECC `ecc_correct/uncorrect_*`
（20 个硬件块）、violations（降频/热驻留）、XGMI 链路、PCIe。

### 9.2 名册 + 面板（一条命令 ×2）

```bash
# 名册（monitoring/targets/amd-podmonitor.yaml）
kubectl apply -f monitoring/targets/amd-podmonitor.yaml
# 面板（自建 JSON：8 面板，ConfigMap 注入——datasource 硬写 uid=prometheus，无 __inputs 坑）
kubectl create configmap amd-gpu-dashboard \
  --from-file=amd-gpu-dashboard.json=monitoring/dashboards/amd-gpu-dashboard.json \
  -n monitoring --dry-run=client -o yaml | \
  kubectl label --local -f - grafana_dashboard=1 --dry-run=client -o yaml | \
  kubectl apply -f -
# 卸载 = kubectl delete podmonitor/amd-gpu -n monitoring + delete cm amd-gpu-dashboard
```

面板（`amd-gpu-mi325x`，节点下拉，8 panel）：GPU 利用率 / 显存已用 vs 总量 /
功耗 / 结点+显存温度 / system 时钟 / ECC 不可纠正错误(1h 增量) / **按 Pod 的显存占用** /
UMC 带宽活动。

`honorLabels: true` 同 DCGM 决策 2——指标自带的 `pod`/`namespace`/`hostname`
撞名 target 标签，honor 让归属保留（这里归属是 exporter 原生的，比 DCGM 的
cgroup 翻译更直接）。

### 9.3 验证（2026-12-08 实测）

```
target: monitoring/amd-gpu up
amd_gpu_gfx_activity：1 条序列，hostname=rs-mi325x-pool-3tyz3m，
  pod=gw-qwen3-32b-decode-...（per-pod 归属 ✓），值 100%（正在跑 32B 推理）
Grafana API：面板 amd-gpu-mi325x 已加载（sidecar 日志 Writing ✓），8 panel + node 变量
```

面板变量下拉有 MI325X 节点名；32B Pod 显存占用可直接在"按 Pod"面板看到。

## 10. 面板总览（来源清单，2026-12-06 实测）

| 来源 | 数量 | 前缀 | 内容 |
|---|---|---|---|
| promstack chart 预置 | 28 | `promstack-kube-prometheus-*` | K8s 官方面板：集群总览、节点/Pod 资源、**PV Usage**（可看我们的 NFS PV）、控制面（apiserver/etcd 等）、组件自身 |
| llm-d 官方加载 | 12 | `llm-d-*` | Router/vLLM Overview/Performance/Diagnostic 四个本实验用；其余 8 个（batch/sglang/TPU/P-D）为后续实验预留，**暂无数据**（无对应指标源） |
| 手工注入 | 3 | `k8s-views-global`、`nvidia-dcgm-dashboard`、`amd-gpu-dashboard` | 集群资源总览（15757，第 7 节）；NVIDIA GPU（12239 适配，第 8 节）；AMD GPU（自建，第 9 节） |

机制共同点：都是 monitoring ns 里带 `grafana_dashboard` 标签的 ConfigMap，sidecar
自动发现加载（`kubectl get cm -n monitoring -l grafana_dashboard=1` 可数）——重启不丢、
删 ConfigMap 即删面板；与 Grafana NFS PV 的分工：PV 存手动建的面板/用户（SQLite），
ConfigMap 存"面板即代码"。

llm-d 官方文档：docs/operations/observability/（栈部署 + 指标清单 + Grafana dashboards）。
