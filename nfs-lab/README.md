# NFS 实验集（2026-12-06，隔离环境实测，不影响业务）

> 实验 ns：nfs-lab（已清理）；NFS 测试子目录：/workspace/data/nfslab/（已清理）。
> 每个实验独立可重放：apply 对应编号的 yaml 即可。
> 实测结论汇总见 README 底部；详细机制讲解见 ~/work/llmd/nfs.md。

## 文件清单

| 文件 | 方式 | 内容 |
|---|---|---|
| 01-way-direct-pod.yaml | 方式一：Pod 直挂 | Pod 的 volumes.nfs 直接写 server/path，无 PV/PVC |
| 02-way-bare-static.yaml | 方式二：裸静态 | PV+PVC 都用 storageClassName: "" 空对空绑定 + 消费 Pod |
| 03-way-sc-static.yaml | 方式三：带 SC 静态 | 占位 SC + 静态 PV（生产案例，promstack 同款） |
| 04-dynamic-install.sh | 方式四：动态（安装） | csi-driver-nfs v4.11.0 官方脚本安装 + 确认双组件 |
| 05-dynamic-sc.yaml | 方式四：动态（SC） | 工作版 SC（v4.11.0 参数约束，见 README 坑①②③） |
| 06-dynamic-pvcs.yaml | 方式四：动态（PVC×2） | 同 SC 两个 PVC，各得独立子目录 |
| 07-dynamic-write-pod.yaml | 方式四：动态（消费） | 一个 Pod 同时挂两个动态 PVC 写文件 |
| 08-reclaim-observe.sh | 通用：回收验证 | 删 PVC 观察 Retain 行为（Released + 数据保留） |

## 实测结论（2026-12-06）

| 方式 | 实测结果 | 要点 |
|---|---|---|
| 一 Pod 直挂 | ✅ 写入即时可见 | 无任何管理对象：无绑定/回收/容量概念，Pod YAML 写死 NFS 细节 |
| 二 裸静态 | ✅ Bound+写入 | 空对空绑定；**实证 1 PV 只绑 1 PVC 与容量无关**（第二个 100Mi 的 PVC 因 1Gi PV 已绑走而永久 Pending） |
| 三 带 SC 静态 | ✅（生产在用） | promstack 的 Prometheus/Grafana 即此方式，见 basic/monitor/ |
| 四 动态 | ✅ PVC 秒级 Bound | **实证**：subDir 默认=PV 名（pvc-uid）；controller 自动建子目录+PV；删 PVC → PV Released、子目录数据保留（Retain） |

## 动态方式的实测坑（v4.11.0）

① `parameters.subDirPattern` **不被支持**（报 invalid parameter）——那是更新版本的能力
② `parameters.mountOptions` 也不合法——mountOptions 是 **SC 顶层字段**，不是 parameters
③ 自造模板 `subDir: k8s-dynamic/${pvc}-${namespace}` 会被**字面量**创建
   （NFS 上出现名为 `${pvc}-${namespace}` 的目录，多个 PVC 共用一个目录！）
   ——v4.11.0 的 subDir 不展开模板；要每 PVC 独立目录就**不写 subDir**，
   默认子目录名 = PV 名（pvc-<uid>），天然隔离
④ StorageClass 的 parameters **不可变**（immutable）——改参数必须删 SC 重建；
   而删除 SC 不影响已 Bound 的 PVC/PV（引用是快照）

## 重放顺序

```bash
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
kubectl create ns nfs-lab
# NFS 建测试子目录（借 h100-server）：
kubectl exec -n default h100-server -- sh -c 'mkdir -p /workspace/data/nfslab/direct /workspace/data/nfslab/bare && chmod -R 777 /workspace/data/nfslab'

kubectl apply -f 01-way-direct-pod.yaml           # 方式一
kubectl apply -f 02-way-bare-static.yaml           # 方式二（含消费 Pod）
kubectl apply -f 03-way-sc-static.yaml            # 方式三
bash 04-dynamic-install.sh                        # 方式四：装驱动（一次）
kubectl apply -f 05-dynamic-sc.yaml
kubectl apply -f 06-dynamic-pvcs.yaml
kubectl apply -f 07-dynamic-write-pod.yaml
bash 08-reclaim-observe.sh                        # 回收验证

# 清理：kubectl delete ns nfs-lab；删实验 PV；rm NFS 测试子目录
# 保留资产：csi-driver-nfs（kube-system，装在集群上）+ SC nfs-dynamic（已验证可用）
```
