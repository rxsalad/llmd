# DOKS 上的 llm-d 实验

在 **DigitalOcean 托管 Kubernetes（DOKS）** 上运行 **[llm-d](https://llm-d.ai)**（K8s 分布式
LLM 推理服务框架）的实操实验笔记与可复现材料，异构 GPU（NVIDIA H100 + AMD MI325X）。

> [English README](README.md) · 本仓库是学习实验库：先实验、全程记录、保证可复现。

## 内容概览

llm-d Router 的两种部署模式，均已完整执行并验证：

| 模式 | 模型 | 核心实验 | 状态 |
|---|---|---|---|
| **Standalone**（basic1.md） | Qwen3-8B，2×H100 | Prefix 亲和实测：冷启动轮 4/4 均摊、热前缀轮 5/1 粘住缓存持有者；vLLM APC 命中率 0%→32% | 完成，已清理 |
| **Gateway**（medium1.md） | Qwen3-8B（2×H100）+ Qwen3-32B（1×MI325X） | 多模型路由：同一 Istio Gateway 入口、两级决策（IPP 选池→EPP 选 Pod）；端到端验证 8/8 通过，压测 412 请求 0 错误 | 完成，**运行中** |

外加完整观测面：Prometheus + Grafana（NFS 持久化）、43 个面板、四路指标
（vLLM / EPP / NVIDIA DCGM / AMD GPU），均带 per-pod 归属。

## 文档地图

| 文件 | 内容 |
|---|---|
| [basic1.md](basic1.md)（[EN](basic1-en.md)） | 环境准备、Standalone 模式 Quickstart、prefix 亲和实验、清理记录 |
| [medium1.md](medium1.md)（[EN](medium1-en.md)） | Gateway 模式八步实操（Istio 安装→Gateway→IPP→异构双池→HTTPRoute→验证），含踩坑 |
| [llmd-arch.md](llmd-arch.md)（[EN](llmd-arch-en.md)） | llm-d 架构：Router、InferencePool、GAIE 标准、ext_proc、网关选型 |
| [concepts.md](concepts.md) | 通用概念：调度插件链、helm/kustomize 机制、平台笔记 |
| [monitoring.md](monitoring.md) | Prometheus + Grafana 部署实操：踩坑、面板注入、GPU 监控 |
| [kube-prometheus-stack.md](kube-prometheus-stack.md) | 监控原理：Operator 模式、Pull 模型、名册机制、TSDB 内部、PromQL、面板 JSON |
| [nfs.md](nfs.md) | K8s 存储概念与 NFS 实验 |
| [others.md](others.md) | 进阶规划：EPP 算法对比、认证/多租户、P/D 分离、KEDA、models catalog |

## 材料（可复现资产）

```
basic/     Standalone 实验：kustomize overlay、存储 PV、脚本、实况 YAML 快照
medium/    Gateway 实验：Istio recipe、异构池 overlay、HTTPRoute、PodMonitor、
           verify-gateway.sh（8 项端到端检查）、traffic-generator.py（压测）
monitoring/  NFS PV、PodMonitor（DCGM/AMD）、面板（JSON + 逐字段注释版 +
             两份 exporter 原始指标采样）
llm-d/     上游 llm-d 仓库检出版（release-1.0）——仅作参考，非本仓库编写
```

`basic/` 与 `medium/` 下的一切皆"apply 即跑"：每份实验文档内联引用对应材料，
含精确命令与一路踩过的坑。

## 已验证的要点

- **每个请求两次 ext_proc 调用**（IPP 选模型池、EPP 选 Pod）——都是旁路问话，
  Envoy 是唯一转发者。接线：IPP 走 EnvoyFilter，EPP 走 GAIE 路由翻译
- **InferencePool 是引用卡片**（selector→模型服务器、endpointPickerRef→EPP），
  本身不含任何算力
- **异构 GPU 开箱即用**：同一 chart，NVIDIA 与 AMD 池只差镜像和设备插件
  （DOKS 1.37+ 需显式开启 AMD 插件）
- **抓取鉴权是 target 的属性，不是 Prometheus 的**：EPP /metrics 要 Bearer token
  （TokenReview+RBAC），其余全部裸抓

## 警告

实验级配置，非生产：LLM Gateway 的 NodePort 为便于测试**未设认证**。文档中的
集群 IP 与端点为写作时的真实值——公开分享前请先打码。

## 许可

[MIT](LICENSE)
