# K8s 存储与 NFS 实战笔记

> 材料来自 llm-d 实验环境（nyc2 集群 + NFS 服务器 10.100.0.12）。
> 四种 NFS 用法均已在隔离环境（nfs-lab ns）**实测验证**，可重放：
> 实验脚本 `nfs-lab/`（01~08 编号文件 + README）；生产 manifests 在
> `monitoring/`、`basic/storage/`。

**目录**

- [1. K8s 使用 NFS 的四种方式（实测）](#1-k8s-使用-nfs-的四种方式实测)
- [2. 场景决策](#2-场景决策)
- [3. 核心概念](#3-核心概念)
- [4. 本集群现状](#4-本集群现状2026-12-06)
- [5. 实战附录](#5-实战附录)

---

## 1. K8s 使用 NFS 的四种方式（实测）

先纠正一个易错点：**任何方式都没有"动态创建 PVC"**——PVC 永远由用户/operator
手写；四种方式的差别全在"有没有 PV/PVC、PV 谁建、细节封装到哪一层"。

```
管理程度递增 ──────────────────────────────────────────────▶

方式一          方式二          方式三            方式四
Pod 直挂        裸静态          带 SC 的静态        动态（CSI）
volumes.nfs     PV+PVC          PV+PVC+SC          SC+驱动
直接写死        空对空绑定      户口+策略          PVC 来了自动造

无 PV/PVC ──────────────▶ 有 PV/PVC（人建） ──▶ PV 由驱动造
```

静态（一~三）与动态（四）的分界线只有一条：**PVC 到达时是否有人造出新卷+新 PV**。

### 方式一：Pod 直挂（无 PV/PVC）

> **一句话**：把 NFS 地址像写死 IP 一样直接写进 Pod 的 YAML——最快最土，
> 完全绕开 K8s 存储体系；换个存储要改每个 Pod，Pod 删了配置跟着走。

```yaml
volumes:
- name: d
  nfs: {server: 10.100.0.12, path: /export/xxx}   # 细节直接写进 Pod YAML
```

**原理**——没有任何管理对象（无 PV/PVC/SC）：

1. **挂载**：kubelet 读到 volumes.nfs 后，自己在宿主机执行真正的 NFS 挂载：
   `mount -t nfs4 <server>:<path> /var/lib/kubelet/pods/<pod-uid>/volumes/kubernetes.io~nfs/<卷名>`。
   这是 **in-tree 代码路径**——挂载代码编译在 kubelet 二进制内（k8s 源码树自带），
   节点无需装任何东西。对照 out-of-tree/CSI：代码在外挂容器里、kubelet 只发 gRPC
   请插件代劳，换来独立发版和快照/扩容——方式四才需要装驱动，
   方式一~三 吃的是 NFS 保留 in-tree 的红利
2. **传配置**：kubelet 经 CRI 把挂载点清单传给 containerd（只传配置，不执行挂载）；
   runc 创建容器时在新 mount namespace 里对宿主机挂载点做 bind mount——容器内的
   /data 就是宿主机那个 NFS 挂载点（NFS 只挂一次，容器"二次引用"）
3. **数据旁路**：挂载关系建立后，读写走内核 NFS 客户端 ↔ 服务器，
   kubelet/containerd/runc 都不在数据路径上（证据：容器内 `mount` 显示的
   clientaddr 是节点 IP 而非容器 IP）

三方分工：造卷方=无（路径现成）；绑定方=无；挂卷方=kubelet 独自（in-tree）。

**path 指到哪挂哪（根/子目录/单文件都合法，K8s 零校验）**：

```yaml
nfs:
  server: 10.100.0.12
  path: /export            # 挂根：容器看到整个 export（do-nfs-pv→h100-server 即此）
  # path: /export/xxx      # 挂子目录：容器只见这块（prometheus/grafana 的做法）
  # path: /export/f/a.db   # 挂单文件：合法但少见
```
path 不存在则挂载时才报错（所以所有实验都先 mkdir）；超出服务器 export 授权范围
会被 NFS 层拒绝（/etc/exports 管的就是这层）。**隔离全靠 NFS 服务器权限**——挂根的
Pod 理论上能读写整个工作区；这也是方式一不被鼓励的原因之一：没有最小权限抓手。
四种方式的"圈地"能力递进：一=写死且无圈地；二/三=管理员用 PV 圈好再发；
四=驱动每 PVC 自动圈独立子目录。

**测试**（脚本 `nfs-lab/01-way-direct-pod.yaml`）：

```bash
kubectl apply -f nfs-lab/01-way-direct-pod.yaml
kubectl wait --for=condition=Ready pod/direct-nfs -n nfs-lab --timeout=90s
```

**观测**：

```bash
kubectl get pod direct-nfs -n nfs-lab            # Ready 即挂载成功（失败会卡 ContainerCreating）
kubectl exec -n nfs-lab direct-nfs -- cat /data/hello.txt               # Pod 视角读回
kubectl exec -n default h100-server -- cat /workspace/data/.../hello.txt # NFS 侧确认
kubectl describe pod direct-nfs -n nfs-lab | grep -A3 "Mounts"          # 挂载事件/错误在这
```
观测点：Pod Ready + 两侧文件一致 = 通。排障入口是 Pod events（典型错：
`mount.nfs: access denied`（export 没授权网段）、`no route to host`（VPC 不通））。

### 方式二：裸静态（storageClassName 空对空）

> **一句话**：PV/PVC 各写一份 YAML，两边都不挂"户口"（SC 为空）——进入 K8s 存储
> 体系的最低门槛；代价是匹配规则松（所有无户口的 PV/PVC 互配），卷一多就乱点鸳鸯。

```yaml
PV:  storageClassName: ""    # 显式空串 = 裸绑定约定
PVC: storageClassName: ""
```

**原理**——PV/PVC 把"存储"和"使用者"拆成两个对象：

1. **造卷**：PV 由**人**手写——把 server/path 封装成集群级对象
2. **绑定**：PVC 建立后，**PersistentVolume Controller**（kube-controller-manager
   内部的原生 controller，非外部组件——静态供给"零依赖"的又一原因）按字面条件做
   **纯匹配**（SC 空对空、模式子集、容量足够）——匹配成功即 Bound，匹配不到就
   Pending，**全程不创建任何东西**（绑定执行者详见 3.1：Immediate=PV controller，
   WaitForFirstConsumer=scheduler 插件）
3. **挂载**：与方式一的链路完全相同（kubelet in-tree 挂载 → runc bind mount）。
   差别只是 NFS 地址的来源：方式一写在 Pod YAML 里，方式二封装在 PV 里——
   Pod 不再接触存储细节

三方分工：造卷方=人；绑定方=PV controller（空对空匹配）；挂卷方=kubelet（in-tree）。

**测试**（脚本 `nfs-lab/02-way-bare-static.yaml`，含两个对照 PVC）：

```bash
kubectl apply -f nfs-lab/02-way-bare-static.yaml
kubectl get pv lab-bare-pv -o jsonpath='bound to: {.spec.claimRef.name}{"\n"}'
kubectl get pvc -n nfs-lab
```

**观测**：

```bash
kubectl get pv,pvc -n nfs-lab
# lab-bare-pvc   Bound  lab-bare-pv   1Gi  RWX    ← 绑定成立（PVC 500Mi < PV 1Gi）
# lab-bare-pvc-2 Pending                            ← 永久 Pending！
kubectl describe pvc lab-bare-pvc-2 -n nfs-lab | tail -5
#   no persistent volume available ... —— PV 已整体让渡
```
观测点：本实验核心结论——**第二个 PVC 只要 100Mi 也不行**，实证
1PV↔1PVC 与容量无关；PVC 的 Pending 原因永远从 `describe pvc` 的 Events 读。

### 方式三：带 SC 的静态（占位 SC + 户口）

> **一句话**：还是人手写 PV，但给这类卷立了"户口"（专属 SC 名）+ 挂了政策
> （绑定时机/挂载参数）——生产环境的静态标准姿势；operator 们的强制要求。

```yaml
SC: provisioner: kubernetes.io/no-provisioner   # "不造卷"的官方化声明
PV: storageClassName: prometheus-nfs             # 户口：只服务指名 PVC
```

**原理**——执行层与方式二完全相同（PV 人手写、kubelet in-tree 挂载；
**PVC 来了也只做匹配，绝不新建 PV**——分界线见开场）。SC 的作用全在绑定策略层：

1. **不造卷**：`provisioner: kubernetes.io/no-provisioner` 是官方化的
   "不造卷"声明——这个 SC 不会创建任何东西
2. **匹配键**：专属 SC 名把匹配空间切开，只有指名的 PVC 能绑——防止误绑
3. **策略挂载点**：volumeBindingMode（WaitForFirstConsumer 让绑定参考 Pod 的
   调度约束）、mountOptions（集中管理挂载参数）；另有过 operator 校验的
   通行证作用（Prometheus Operator 等要求 SC 真实存在，宁可报错不猜）

三方分工：造卷方=人；绑定方=PV controller（带户口匹配 + 策略）；挂卷方=kubelet（in-tree）。
**与方式二的差别不在执行层，在绑定层**（何时该用见 3.3 触发条件表）。

生产在用（promstack 的 Prometheus/Grafana）。**测试与观测**：

```bash
# PVC 申请后看绑定链路三步：
kubectl get pvc -n monitoring          # ① Bound 了吗（Pending 则 describe 看 Events）
kubectl get pv <名字>                  # ② claimRef 互指 = Bound 实锤
kubectl exec -n <有 NFS 的 Pod> -- ls <export 子目录>   # ③ 数据真的落 NFS

# WaitForFirstConsumer 的政策性等待（区别于真没匹配）：
kubectl describe pvc <名字> -n monitoring | grep -A3 Events
#   WaitForFirstConsumer = 正常（等 Pod）；FailedBinding = 真没匹配上
```
观测点：SC 静态的三个作用都能被观测验证——匹配分区（别的 PVC 绑不走）、
operator 校验（SC 不存在时 operator 报错）、绑定策略（PVC Pending 等首个 Pod）。

### 方式四：动态供给（csi-driver-nfs）

> **一句话**：装一个驱动当"工厂"，管理员只定义一次 SC，之后用户建 PVC 就自动
> 造子目录+建 PV+绑定——永不缺货；NFS 细节对用户完全隐藏，一块卷的成本降到"一个 PVC"。

**原理**——四种方式里唯一走 **CSI** 的，驱动的两个组件接管造卷和挂卷：

1. **造卷**：csi-nfs-controller（deployment）watch 到引用本 SC 的 PVC →
   在 NFS share 下建子目录 → 创建对应 PV → 与 PVC 绑定。
   注意 PV 的字段是 `.spec.csi` 而非 `.spec.nfs`
2. **挂载**：Pod 调度后，kubelet **不再自己执行 mount**，而是按 CSI 协议发
   gRPC 给本节点的 csi-nfs-node（DaemonSet），由插件代为挂载；之后仍经
   containerd 传清单、runc bind mount——**这两步与静态方式完全相同，
   CSI 只替换了"谁执行挂载"，不改变容器获得挂载点的方式**
3. **回收**：也归驱动管——PVC 删除时按 SC 的 reclaimPolicy 处理
   （Delete=删子目录 / Retain=保留——实测 PV 转 Released、数据原样）

**一个 PVC 一个子目录（动态供给的基本盘）**：

```
PVC dyn-a (1Gi, RWO) → 子目录 pvc-7c2b0883-...（PV 同名）
PVC dyn-b (2Gi, RWX) → 子目录 pvc-a4d4ee65-...（PV 同名）
```
子目录 = PVC 的私有领地（隔离/配额/回收/快照都以它为单位）；多租户共用一个
export 时服务器侧不用逐租户配置。命名规则实现各异（驱动默认 pvc-uid、轻量
provisioner 固定模式、新版驱动自定义模板），但"每 PVC 独立目录"的语义不变——
删 PVC 时驱动才知道删哪个。对照静态："一个 PV 一个目录"管理员手动保证 →
"一个 PVC 一个目录"驱动自动保证——粒度一致，保证人从人变成驱动。

判据：`kubectl get pv` 看 `.spec.csi` 有值=走驱动；`.spec.nfs`=in-tree。
三方分工：造卷方=驱动 controller；绑定方=驱动；挂卷方=驱动 node 侧（kubelet 转 gRPC）。

**v4.11.0 实测坑（收敛成工作版配置，详见 nfs-lab/README）**：

① `parameters.subDirPattern` 不被支持（invalid parameter）——更新版本才有的能力
② `parameters.mountOptions` 不合法——mountOptions 是 **SC 顶层字段**
③ 自造模板 `subDir: xxx/${pvc}-${namespace}` 被**字面量**创建（NFS 上出现名为
   `${pvc}-${namespace}` 的目录，多 PVC 共用一个目录！）——要独立目录就**不写
   subDir**，默认 pvc-uid 即可
④ SC 的 parameters **不可变**——改参数须删 SC 重建（删除不影响已 Bound 的
   PVC/PV，引用是快照）

**测试**（脚本 `nfs-lab/04~08`）：

```bash
bash nfs-lab/04-dynamic-install.sh      # 装 driver（controller + node DS 就绪）
kubectl apply -f nfs-lab/05-dynamic-sc.yaml
kubectl apply -f nfs-lab/06-dynamic-pvcs.yaml
sleep 15 && kubectl get pvc -n nfs-lab   # 两个 PVC 应已 Bound
kubectl apply -f nfs-lab/07-dynamic-write-pod.yaml   # 消费写入
bash nfs-lab/08-reclaim-observe.sh      # 删 PVC 看回收行为
```

**观测**（动态供给的四层证据链）：

```bash
# ① PVC 侧：Pending → Bound（几秒到十几秒），事件流见 ProvisioningSucceeded
kubectl get pvc -n nfs-lab -w
kubectl describe pvc dyn-a -n nfs-lab | grep -E "Provisioning|Volume"

# ② PV 侧：自动生成的 PV（名字=pvc-<uid>），.spec.csi 字段
kubectl get pv | grep pvc-
kubectl get pv pvc-xxx -o jsonpath='{.spec.csi}'   # csi 而非 nfs——走驱动挂载
kubectl -n kube-system logs deploy/csi-nfs-controller -c csi-provisioner --tail=5

# ③ NFS 侧：子目录真的出现了（内容证据；坑③的字面量目录就是在这层先发现的）
kubectl exec -n default h100-server -- ls /workspace/data/ | grep pvc-

# ④ 回收观测：删 PVC 后 Retain → PV Released、子目录数据原样保留
kubectl get pv | grep pvc-
```
观测点：失败时看三处——PVC Events（ProvisioningFailed 具体报错，如坑①③）、
controller 日志（grpc error）、NFS 侧目录（建没建/建成什么名）。

### 变体：静态 PV 走 CSI 挂载（第五形态，2026-12-08 实测补充）

> 前四方式的矩阵把两个维度捆死了：**造卷方式**（人写 PV vs 驱动造）和
> **挂载执行者**（kubelet in-tree vs CSI 插件）——方式一~三 前者+kubelet，
> 方式四 后者+插件。但两维**正交**：**静态 PV 也可以走 CSI 挂载**——PV 手写、
> `spec.csi` 指定驱动、绑定照旧空对空，只是挂载这一步交给 csi-nfs-node。

```yaml
PV:
  storageClassName: ""          # 空对空静态绑定（方式二）
  csi:                          # 挂载执行者 = CSI 驱动（方式四的挂载半边）
    driver: nfs.csi.k8s.io
    volumeHandle: <全集群唯一>
    volumeAttributes:
      server: <ip>
      share: /export           # 直指 export 根或现成目录——不经驱动造子目录
  mountOptions: [nfsvers=4.1, hard, nconnect=8]   # per-PV 自定义（SC 是集中式）
```

**何时用**（不满足方式四、又不想用 in-tree 的场景）：
① 挂**export 根/现成目录**（动态供给会造新子目录，不是你要的那块）；
② 该集群的节点没装 nfs-common 且集群已有 CSI 驱动（如 SFO2 的 MI325 GPU
节点不预装——DOKS 普通 Ubuntu 节点通常预装，别平移判断，先 `which mount.nfs`）；
③ 需要 per-PV 的 mountOptions（SC 的 mountOptions 是该 SC 全体共享）。

**实测案例**（跨集群引入远端 NFS）：NYC2 集群静态 PV `nfs-store-sfo2`
（`spec.csi` → sfo2 区自建 NFS server）——PV 手写/空对空绑定、csi-nfs-node
挂载，mountOptions（nconnect=8 等）实测生效（容器内 `mount` 输出确认）；
nfs-common 全程不需要。全记录：`../../sn-training/environment/environment3.md`
§"NYC2 跨区访问"（含跨区延迟/吞吐实测）。

### 四方式对比总表

| | ① 直挂 | ② 裸静态 | ③ 带 SC 静态 | ④ 动态 |
|---|---|---|---|---|
| 管理对象 | 无 | PV+PVC | PV+PVC+SC | SC（PV 自动） |
| NFS 细节写在哪 | Pod YAML | PV | PV | SC（一处） |
| 每块卷的成本 | 一行 volumes | 手写 2 个 YAML | 手写 3 个 | 建完 PVC 就完 |
| 防"乱配" | — | ❌ 空对空乱配 | ✅ 户口 | ✅ 一对一新生 |
| 回收管理 | 无 | Retain 手动 | Retain 手动 | Delete/Retain 可选 |
| 挂载执行者 | kubelet（in-tree） | kubelet（in-tree） | kubelet（in-tree） | CSI node 插件 |
| 适用 | 调试/一次性 | 单一固定卷 | 少量固定卷+operator | 批量/多租户/频繁 |

> 注：挂载执行者一列对①~③ 并非排他——静态 PV 写 `spec.csi` 即切到 CSI 插件
> 挂载（"第五形态"变体，见上节）；④ 也不排斥"人写 PV"，只是通常不这么做。
> 判据永远是字段本身：`.spec.nfs`=in-tree，`.spec.csi`=驱动（与开场判据一致）。

## 2. 场景决策

**四问漏斗**：

```
① PV 谁建？      → 静态（卷少固定）/ 动态（卷多频繁；先用静态撑，撑不住装驱动）
② 要共享吗？     → 共享 → NFS(RWX)；不共享 → 块存储/本地
③ 性能要求？     → tmpfs / 本地盘 / 网络盘
④ 动态时选哪档？ → 轻量 provisioner / csi-driver-nfs（要快照则后者）
```

**八种场景对照**：

| 场景 | 用什么 | 要点 |
|---|---|---|
| ① 一两块固定持久卷 | 方式二/三（静态） | 零依赖；代价是手写+绑定规则坑 |
| ② 批量新卷、无需快照 | 轻量 nfs-subdir provisioner | 自动建子目录+PV；挂载仍归 kubelet |
| ③ 批量新卷 + 快照/扩容 | csi-driver-nfs（方式四） | VolumeSnapshot、archiveOnDelete |
| ④ Pod 内高速缓存 | emptyDir（Memory=tmpfs） | TP/shm 必须；Pod 删即没 |
| ⑤ 节点级持久缓存 | hostPath | 同节点 Pod 重建不重下；每节点各一份 |
| ⑥ 多副本共享数据（模型权重） | NFS RWX | 下载一次共享；读多写少才合适 |
| ⑦ 独立单副本（数据库） | do-block-storage（原生） | 每 PVC 一块云盘；RWO 不能共享 |
| ⑧ 冷数据/归档 | Spaces + csi-s3 | 便宜量大；非文件系统语义 |

## 3. 核心概念

### 3.1 分层与绑定规则

分层（核心思想：**Pod 不该知道存储细节**）：

```
Pod（volumeMounts）→ PVC（索取单，ns 级）→ PV（实现，封装 NFS 地址，集群级）
→ SC（配方/策略）→ kubelet（真正 mount）→ provisioner/CSI（动态时造 PV）
```

**绑定条件字面匹配**：SC 名相等（可空对空；显式 `""` 与不写等价）；accessModes
**子集关系**（PV[RWX] 满足不了 PVC[RWO]，两者都要列出——实测踩坑）；容量足够；
volumeMode 缺省 Filesystem。
两条绑定性质（实测印证）：**1 PV 同时只绑 1 PVC、与容量无关**；**1 PVC 可被多 Pod
共用**（RWX）。

**PV 可同时声明多种 accessModes**——列表语义是"这块卷支持哪些模式"（多选）：

```yaml
accessModes: [ReadWriteOnce, ReadWriteMany]   # NFS 两种都支持，如实声明
```
声明的是**能力**；绑定按 PVC 的请求**激活其中一种用法**：
PV[RWO,RWX] ← PVC 请求 RWO → 绑定后按单节点读写约束管（已挂 A 就不许上 B）；
            ← PVC 请求 RWX → 多节点随便挂。
实践推论：PV 侧把支持的都列上（NFS 可 RWO+RWX+ROX 全列——能力全声明）；
PVC 侧按**最大需求**提模式（将来要扩多副本就提 RWX），绑定后模式由请求定死、
不可运行时切换。本集群实例：prometheus-nfs-pv[RWO,RWX] 被 RWO 的 TSDB PVC 绑；
hf-cache-nfs-pv[RWO,RWX] 将来多副本共享时改 PVC 模式即可，PV 不用动。

**绑定执行者（两种模式不同人）**：

- PersistentVolume Controller 是 **kube-controller-manager 内部**的原生 controller
  （非独立进程/外部组件——静态供给"零依赖"的根源），还管回收状态机
  （Bound→Released）和 pvc-protection（PVC 被 Pod 用着时不许删）
- 绑定按 volumeBindingMode 分两条路：

| 模式 | 执行者 | 原因 |
|---|---|---|
| Immediate | PV controller | 建 PVC 即绑，不看 Pod |
| WaitForFirstConsumer | **kube-scheduler 的 VolumeBinding 插件** | 绑定要参考 Pod 的调度决策（Pod 去哪、哪个 zone 有卷）——只有 scheduler 知道 |

殊途同归（都写 claimRef），但排障入口不同：Immediate 看 controller-manager 日志；
WaitForFirstConsumer 看 kube-scheduler 日志（搜 "volume binding"）——
0.6 的 prometheus-nfs 当时"PVC Pending 等 Pod"等的就是它。

**mount**：绑定只是记账；挂载三步链（kubelet 挂宿主机 → CRI 传清单 → runc
bind mount）与数据旁路详见方式一原理段——四种方式共享同一条链，差别只在第 ① 步
由谁执行。emptyDir 走捷径：节点本地目录，Pod 删即消失。

**回收（谁造的谁收）**：Retain=PV/数据保留（K8s 无权处置存量存储）；
Delete=卷连 PV 一起销毁（工厂造的默认）。实测：动态 PVC 删除后 PV → Released
（claimRef 还指着已删的 PVC）、NFS 子目录数据原样保留。

### 3.2 造卷与挂卷的分工

| | 谁造卷 | 谁挂卷 |
|---|---|---|
| 方式一~三（静态） | 没人造（手写 PV） | kubelet 独自（in-tree） |
| **静态 PV + CSI（第五形态）** | **人写 PV（spec.csi）** | **驱动 node 侧（kubelet 转 gRPC）** |
| 轻量 provisioner | 专门 deployment | **仍 kubelet**（in-tree） |
| CSI 驱动（方式四） | 驱动 controller 侧 | 驱动 node 侧（DaemonSet，kubelet 转 gRPC） |

provisioner ≠ driver：CSI driver 是两个组件（controller 造 + DaemonSet 挂）。
CSI 的由来：K8s 把存储代码从树内迁到外挂插件，换独立发版和快照/扩容特性；
NFS 简单场景 in-tree 保留至今。

### 3.3 StorageClass 在静态下的用法（何时用方式三）

不是必须（空对空可绑），但四个触发条件该用：

| 触发条件 | 为什么 |
|---|---|
| operator 部署（promstack 等） | 强制要求 SC 真实存在，宁可报错不猜 |
| 多种静态卷并存 | 裸绑定乱配；专属名防误绑 |
| 卷有节点位置性 + Pod 有调度约束 | WaitForFirstConsumer 防 Pod/卷错配死锁 |
| 多 PV 共享同一 NFS | mountOptions 集中写 SC |

一句话：**动态时 SC 是配方；静态时是"标签 + 策略挂载点"**。
PV 的 storageClassName = 户口标签：不写=裸卷谁都能抢；写了=只服务指名 PVC。

**一个 SC 名下多块 PV 的匹配**（实测 prometheus 50Gi / grafana 10Gi）：
三道过滤（只看 Available / accessModes ⊇ / 容量 ≥）+ **best-fit**（多块都过则取
最小够用者）。实践守则：容量贴近请求建，拉开容量差保证任何时序不错配。

## 4. 本集群现状（2026-12-06）

```
NFS 服务器：10.100.0.12:/35310957/d0effffa-...（VPC 内，非 droplet，500G，NFS v4.1）
  export 根 = h100-server 的 /workspace/data（实验工作区）
  已用子目录：prometheus/（TSDB 50Gi）、grafana/（面板 10Gi）、hf/（模型缓存 30Gi）
驱动：csi-do（块存储，DOKS 自带）+ **csi-driver-nfs v4.11.0（本次实验安装）**
     csi-nfs-controller + csi-nfs-node DaemonSet（6 节点）
动态 SC：nfs-dynamic（实测可用，保留为集群资产）
已建 PV：do-nfs-pv（裸静态）/ prometheus-nfs-pv、grafana-nfs-pv、hf-cache-nfs-pv
        （同一占位 SC prometheus-nfs 名下，容量 50/10/30 best-fit 区分）
两集群不对等：sfo2 有 nfs-common-installer/csi-s3/rdma，nyc2 原没有
             （nfs 驱动现已由本实验补上）
```

## 5. 实战附录

### 5.1 promstack NFS 持久化（方式三生产案例）

链路：`operator 建 PVC(50Gi RWO) → SC prometheus-nfs(占位) → 静态 PV
[子目录, RWO+RWX, Retain, nconnect=8/hard] → Bound → kubelet mount`。
Grafana 同款（10Gi，`grafana.persistence.*` + initChownData=false）。
前置：NFS 上 `mkdir && chmod 777`（非 root 容器 + root_squash）。

踩坑五则：① 密码纯数字 → `--set-string`；② operator 要求 SC 存在 → 占位 SC；
③ **accessModes 字面匹配** → PV 须列 RWO,RWX；④ volumeClaimTemplate 的
className 与 size 都要给；⑤ Grafana 的 init-chown-data 以 root chown 在
root_squash 下报错 → `initChownData.enabled=false`。

### 5.2 模型权重共享（方式三变体 + RWX）

hf-cache-nfs-pv 直接指向 NFS 上**现成的 HF 缓存**（`/workspace/data/hf`）——
两个 vLLM 副本**零下载**加载 Qwen3-8B（实测 2m47s 双副本就绪）。
"多副本共享读多写少"场景的最优解（详见 basic1.md 第 2 步）。

### 5.2.1 NFS 权限模型与 root_squash（0.6 踩坑⑤的完整拆解）

**root_squash**：NFS 服务器默认把客户端的 **root（uid 0）降格成 nobody**——NFS
跨机器，服务器不信任"自称 root"。权限判定在**服务器端**、用 squash 后的身份：

```
容器内进程：root(uid 0) → NFS 协议携带 uid → 服务器看到：nobody
  ↓ Grafana 的 init 容器执行 chown 472:472 /var/lib/grafana（想改属主）
chown 的规则：只有文件属主或服务器眼中的特权用户才能改属主
  ↓ 服务器视角：nobody 想改属主 → Operation not permitted
```

关键：**root 特权只在自己的机器上有效，出了门就是 nobody**——chown 这类特权
操作必然被拒（这就是 NFS 上持久化应用常见的 init 失败根源）。

解法（0.6 采用）＝**一放弃一补位**，两半缺一不可：

- 放弃：`initChownData.enabled=false`——init 容器不执行，不再撞 root_squash
- 补位：NFS 目录预置 0777——chown 想达到的效果（uid 472 可写数据目录）天然成立

本质：**权限准备从 Pod 启动时挪到了管理员预置时**。chart 的 init 容器是为通用
场景设计的（块存储上 root chown 能成、472 独占目录=最小权限）；NFS 下它水土
不服，我们的 0777 是宽松妥协（任何人可写，放弃了属主隔离）。对比更讲究的
替代（安全敏感时用）：NFS export 对特定客户端配 `no_root_squash`（信任其 root），
或服务器端预 chown 472——让 init 容器逻辑照常成立。
三个身份的关系：容器 root（容器世界有效）→ NFS 上被 squash 成 nobody（实际
干活的身份）；普通 uid（如 472）不被 squash、原样传递。

### 5.3 NFS 基础层（K8s 之下）

**服务器侧**：`nfs-kernel-server`；`/etc/exports` 配 export（`rw,sync,
no_subtree_check`）；`exportfs -ra` 生效、`exportfs -v` 查看；`ss -tn 'sport = :2049'`
看连接。目录属主 `nobody:nogroup` + 777——root_squash 把 client 的 root 转成
nobody（与 5.1 踩坑⑤同一件事）。

**客户端侧**：`showmount -e <server>` 第一步排障；手工 `mount` 验证——
**手工能挂 K8s 才能挂**（kubelet 的 mount 与手工是同一条命令）。

排障顺序：K8s 层（PV/PVC/Pod）→ 节点层（登节点手工试）→ 服务器层
（exportfs -v / ss 看连接）。

### 5.4 轻量 provisioner vs csi-driver-nfs（动态的两档）

| | 轻量 provisioner | csi-driver-nfs |
|---|---|---|
| 动态子目录 | ✅ 固定模式 | ✅（默认 pvc-uid） |
| 快照/扩容 | ❌ | ✅ |
| 垃圾策略 | Delete 即真删 | Retain/Delete 可选 |
| 安装体积 | 一个 deployment | controller + DaemonSet |

要快照/扩容 → CSI 正规版；只要自动子目录 → 轻量版。
（注意：本实验的 v4.11.0 不支持自定义 subDir 模板——见方式四坑①③）
