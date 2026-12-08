#!/usr/bin/env bash
# 回收行为验证：删 PVC → Retain 下 PV 变 Released、NFS 子目录数据保留
set -e
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
kubectl delete pod dyn-user -n nfs-lab --wait=false 2>/dev/null || true
kubectl delete pvc dyn-a dyn-b -n nfs-lab
sleep 5
echo "== PV 应为 Released（Retain 不回收）=="
kubectl get pv | grep -E "NAME|pvc-"
echo "== NFS 侧子目录数据应原样保留 =="
kubectl exec -n default h100-server -- sh -c 'ls /workspace/data/ | grep pvc-'
# 如要彻底清理：kubectl delete pv <pvc-uid...> + rm -rf NFS 上的对应子目录
