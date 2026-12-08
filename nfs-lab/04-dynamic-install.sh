#!/usr/bin/env bash
# 方式四前置：安装 csi-driver-nfs v4.11.0（官方脚本，一次装齐双组件）
set -e
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
curl -skSL https://raw.githubusercontent.com/kubernetes-csi/csi-driver-nfs/v4.11.0/deploy/install-driver.sh | bash -s v4.11.0 --
kubectl -n kube-system get pod -l app=csi-nfs-controller   # 造卷的 controller
kubectl -n kube-system get ds csi-nfs-node                  # 挂卷的 DaemonSet
