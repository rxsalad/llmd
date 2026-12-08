# llm-d Standalone Experiment Series

> English version of basic1.md. Chinese original: basic1.md.
> Focused on Standalone mode, starting from the simplest Optimized Baseline and progressively running a series of llm-d experiments.
> Target cluster: rs-nyc2-solutions (DOKS, 3×CPU + 3×H100 + 1×H200).
> The experiment process is recorded in this file; related concepts are documented in concepts.md, nfs.md, monitoring.md.

**Table of Contents**

- [Part 1: Environment Setup](#part-1-environment-setup) ([0.1 Cluster](#01-cluster-done) · [0.2 Clone the Repository](#02-clone-the-llm-d-repository-done) · [0.3 Environment Variables](#03-set-guide-environment-variables-done) · [0.4 Install CRDs](#04-install-crds-done) · [0.5 Namespace + Secret](#05-create-namespace-and-hf-token-secret-done) · [0.6 Monitoring Stack](#06-install-prometheus--grafana-monitoring-stack-promstack-done-2026-12-06) (→ monitoring.md))
- [Experiment 1: Quickstart (Optimized Baseline)](#experiment-1-llm-d-quickstart-optimized-baseline)
  - [1. Deploy the Router](#1-deploy-llm-d-router-standalone-mode-done)
  - [2. Deploy the Model Servers](#2-deploy-model-servers-plan-b-qwen3-8b--nfs-shared-cache) (2.1 Definition · 2.2 Commands · 2.3 Checkpoints)
  - [3. Verification](#3-verification-done-2026-12-06) · [4. External Exposure via NodePort](#4-external-exposure-nodeport-30080-done-2026-12-06) · [5. Cleanup](#5-cleanup)
  - [Observation Points](#observation-points-results-filled-in) · [Experiment 1 Summary: Core Principles](#experiment-1-summary-core-principles)
- [Experiment 2: Prefix Cache Affinity, Verified in Practice](#experiment-2-prefix-cache-affinity-verified-in-practice-done-2026-12-06)
  - [Method](#method) · [Results: Two-Round Comparison](#results-two-round-comparison-neatly-demonstrating-how-affinity-is-established) · [Interpretation](#interpretation) · [Conclusion](#conclusion)
- [Experiment 3: Observability (established)](#experiment-3-observability-established-2026-12-06)
  - [Three Observability Layers](#three-observability-layers-all-working) · [Dashboard Guide](#dashboard-guide-which-ones-to-focus-on-and-how) · [Getting the Curves Moving](#getting-the-curves-moving-observation-verification-tools) · [Remaining Observation Tasks](#remaining-observation-tasks-follow-up-experiments)

**Progress Overview**

- [x] Part 1: Environment setup (0.1 cluster through 0.6 monitoring stack, all complete)
- [x] Experiment 1 · 1. Deploy the Router
- [x] Experiment 1 · 2. Deploy the model servers (Qwen3-8B + NFS cache, dual replicas zero-download in 2m47s)
- [x] Experiment 1 · 3. Verification (full chain working, balanced distribution 20/31, hit rate ~60%)
- [x] Experiment 1 · 4. External exposure (NodePort 30080) + 5. Cleanup process verification (including the trick for a namespace stuck on finalizers)
- [x] Experiment 2: Prefix cache affinity, verified in practice (cold-start even spread → hot requests stick, hit rate 0→32%)
- [x] Experiment 3: Observability (all three observability layers working: vLLM/EPP/GPU scrape configs and dashboards ready)
- [x] Standalone cleanup (2026-12-07): Router/vLLM/NodePort/cache PVC deleted, monitoring stack retained
      — Gateway mode experiments (others.md Experiment 4) ready; see "Cleanup Record" at the end of this file
- [ ] Follow-up experiments (others.md): comparison of the three plugin configurations, Gateway mode, auth/multi-tenancy, P/D disaggregation, KEDA…

---

# Part 1: Environment Setup

> All complete (2026-12-06). 0.1–0.3 are prerequisites for any experiment; 0.4/0.5 are the foundation for llm-d experiments;
> 0.6 is the monitoring stack (platform-level; installing it before the Router lets the monitoring switch take effect in one step).

## 0.1 Cluster (done)

Creation (one-time; the reproduction cluster already exists, only the kubeconfig download + two export lines below are needed):

```bash
doctl kubernetes cluster create rs-nyc2-solutions \
  --region nyc2 \
  --version 1.37.2-do.0 \
  --node-pool "name=rs-cpu-pool;size=s-4vcpu-16gb-320gb-intel;count=1" \
  --node-pool "name=rs-h100-pool;size=gpu-h100x1-80gb;count=1" \
  --tag "rs-test"

# Write kubeconfig to a separate file (keeps multiple clusters from polluting each other)
doctl kubernetes cluster kubeconfig show rs-nyc2-solutions > ~/.kube/rs-nyc2-solutions.yaml

# ⚠️ Every Bash call / new shell must re-export KUBECONFIG!
# The default context points to the sfo2 cluster; forgetting to set this installs resources into the wrong cluster (pitfall encountered)
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
```

Node pool adjustments (historical commands added as needed; to resize later, just copy and change count):

```bash
doctl kubernetes cluster node-pool update rs-nyc2-solutions rs-h100-pool --count 3   # H100 1→3
doctl kubernetes cluster node-pool update rs-nyc2-solutions rs-cpu-pool --count 3    # CPU 1→3 (for the monitoring stack)
doctl kubernetes cluster node-pool create rs-nyc2-solutions \
  --name rs-h200-pool --size gpu-h200x1-141gb --count 1                             # Create a new H200 pool
```

Final cluster topology (2026-12-06):

| Node pool | Size | Count | Purpose |
|---|---|---|---|
| rs-cpu-pool | s-4vcpu-16gb (4 vCPU/16 GB) | 3 | Router (Envoy+EPP), monitoring stack |
| rs-h100-pool | gpu-h100x1-80gb (single H100) | 3 | vLLM model servers |
| rs-h200-pool | gpu-h200x1-141gb (single H200) | 1 | Reserved (for experiments) |

Note: GPU nodes carry the `nvidia.com/gpu:NoSchedule` taint — CPU workloads (Router/monitoring) cannot land there (a good thing),
and GPU workloads (model servers) must carry a toleration (present in the Experiment 1 patch).

## 0.2 Clone the llm-d repository (done)

```bash
# Why clone: the "recipes" for the experiments (env.sh version variables, router values,
# the modelserver kustomize directory, wait-for-pods-ready.sh) live only in the repo's guides/ directory,
# not in any chart/image. Charts install the "software"; the repo guides carry the "deployment knowledge".
# --depth 1 shallow clone saves time and disk; -b release-1.0 pins the stable branch,
# ensuring guides, chart version (v1.0.0), and docs are all consistent.
cd ~/work/llmd
git clone --depth 1 -b release-1.0 https://github.com/llm-d/llm-d.git
cd llm-d
```

## 0.3 Set guide environment variables (done)

```bash
# source env.sh — does three things:
# 1) Centrally defines all component versions (CRDs, charts, images), ensuring mutual compatibility;
#    must be re-sourced in every shell. *_VERSION are the knobs; to change a version, touch only these
# 2) GUIDE_NAME/NAMESPACE: the name and territory of this deployment — derives resource names (basic1-epp),
#    isolates experiments, and makes wholesale deletion easy
# 3) Guard: checks up front that the kustomize directories exist, avoiding a failure halfway through apply
export REPO_ROOT=$(realpath $(git rev-parse --show-toplevel))
source ${REPO_ROOT}/guides/env.sh
export GUIDE_NAME="basic1"
export NAMESPACE=llm-d-basic1

export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml
```

Key `env.sh` variables (confirmed; a copy with Chinese comments is in basic/env.sh):
- `GAIE_URL=releases/download/v1.6.2` (Gateway API Inference Extension version)
- `ROUTER_STANDALONE_CHART=oci://ghcr.io/llm-d/charts/llm-d-router-standalone`
- `ROUTER_CHART_VERSION=v1.0.0`

## 0.4 Install CRDs (done)

GAIE's CRDs, providing resource types such as InferencePool / InferenceModel:

```bash
kubectl apply -f https://github.com/kubernetes-sigs/gateway-api-inference-extension/releases/download/v1.6.2/v1-manifests.yaml
# → customresourcedefinition.apiextensions.k8s.io/inferencepools.inference.networking.k8s.io created

# Verify
kubectl get crd | grep inference.networking.k8s.io
# Actual result: inferencepools.inference.networking.k8s.io  v1  v1.6.2
```

Version question: GAIE v1.6.2 differs from the cluster's preinstalled Gateway standard CRD v1.6.1 (DOKS) — **not a problem**.
They are different API groups (inference.networking.k8s.io vs gateway.networking.k8s.io) and do not interfere with each other;
the GAIE fresh install overwrites nothing, and we never touched the standard CRDs; in Standalone mode the standard CRDs are not involved either.
Only in the future, when moving to Gateway mode and needing to apply the standard CRDs, should you first check the existing version (see the
CRD version check Topic in concepts.md). Also: v1-manifests.yaml contains only the InferencePool CRD
(at the v1 GA stage, InferenceModel is not yet in the v1 manifests).

## 0.5 Create namespace and HF token Secret (done)

```bash
kubectl create namespace llm-d-basic1

# The token lives in ~/work/llmd/.env (format: HF_TOKEN=hf_xxx); not written into the doc
set -a; source ~/work/llmd/.env; set +a
kubectl create secret generic llm-d-hf-token \
  --from-literal=HF_TOKEN=${HF_TOKEN} -n ${NAMESPACE}

# Verify: llm-d-hf-token Opaque 1 ...
kubectl get secret llm-d-hf-token -n ${NAMESPACE}
```

## 0.6 Install Prometheus + Grafana monitoring stack (promstack) (done, 2026-12-06)

Already deployed (full install commands, five pitfalls encountered, and the dashboard system have all been **moved to monitoring.md**).
Quick notes:

- Stack: kube-prometheus-stack installed in a separate `monitoring` ns; Prometheus 50Gi + Grafana 10Gi
  both NFS-persistent (storageClassName=prometheus-nfs, see nfs.md)
- Access: Grafana `http://<node IP>:30300` (admin + ~/.ssh/password);
  Prometheus UI via port-forward 9090 (Service Discovery to see targets)
- Dashboards: 40+ dashboards (28 preinstalled by promstack + 12 official llm-d + 2 hand-built:
  Views/Global + NVIDIA DCGM) — the official llm-d dashboards work right after installing with the official script (they carry
  runtime datasource variables, no adaptation needed); only dashboards exported as single files from grafana.com need adaptation first
  (one command: monitoring/dashboards/load-dashboards.sh), see monitoring.md sections 6/7
- Metric ingestion: EPP (ServiceMonitor, enabled via --set at Router install); the vLLM PodMonitor
  is in basic/vllm-podmonitor.yaml (experiment material); the DCGM GPU PodMonitor is in
  monitoring/targets/ (platform-level) — both are likewise installed into the monitoring ns
- **Why install before the Router**: the ServiceMonitor CRD + Operator must exist first so the Router install can bring up
  the monitoring switch in one step (for the ordering gotcha, see monitoring.md section 1)

---

# Experiment 1: llm-d Quickstart (Optimized Baseline)

> Official docs: https://llm-d.ai/docs/getting-started/quickstart (release-1.0 branch)
> Scenario: the simplest Standalone mode — Router (Envoy + EPP) + 2 replicas of vLLM
> Model: initially Qwen2.5-3B → Plan B upgraded to Qwen3-8B + NFS shared cache (see step 2)
> Depends on: Part 1 environment setup

## 1. Deploy llm-d Router (Standalone mode) (done)

**What exactly gets installed**:

- chart: `llm-d-router-standalone` v1.0.0 (OCI pull) — templates for Envoy+EPP, SA/RBAC, Service, ConfigMap, InferencePool
- Configuration: base.values.yaml (common base) + optimized-baseline.values.yaml (recipe overlay); annotated copies are in `basic/`
- The EPP scheduling plugin chain actually in effect (optimized-baseline's **hard-affinity prefix-aware routing**, overriding the chart's default soft-affinity scoring plugins; for a comparison see the plugin chain Topic in concepts.md):

  ```
  approx-prefix-cache-producer   # Maintains the "prefix → Pod" mapping
  inflight-load-producer         # Collects in-flight load per Pod
  → prefix-cache-affinity-filter # First hard-filters candidate Pods by prefix affinity
  → token-load-scorer            # Then scores by token load to pick the best
  ```

- InferencePool `basic1`: selector `llm-d.ai/guide=qwen3b` (the step-2 vLLM Pods carry this label and join the pool automatically; this experiment used --set to change the official default of optimized-baseline to qwen3b, with the Pod side overridden in sync), endpointPickerRef → EPP
- peakPrefillThroughput=15928 is calibrated to the official reference environment; this experiment's model/TP differ from the calibration environment, so it's **mismatched** (usable; be mindful when interpreting routing behavior)

Resources created:

| Resource | Role |
|---|---|
| Deployment (Envoy + EPP) | Envoy data-plane forwarding; EPP decision plane picks the Pod |
| Service basic1-epp | Traffic entry point (the step-3 curl verification hits exactly this) |
| InferencePool basic1 | Defines the vLLM backend pool: selector + endpointPickerRef |
| ServiceAccount + RBAC | EPP's permissions to watch Pods / InferencePool |
| ConfigMap | Envoy configuration + EPP scheduling plugin configuration |

Timing point: right after install, the InferencePool is **empty** (the selector matches no Pods), and EPP is in a "ready but no backends" state,
until the step-2 vLLM Pods get labeled and join the pool automatically — the two sides are decoupled via labels. The Router is a lightweight CPU workload and uses no GPU.

```bash
# One-step install (all --set flags in one go, no after-the-fact upgrade needed):
#   qwen3b       — InferencePool selector (official default is optimized-baseline; this experiment uses its own identifier)
#   Shrunk resources — official defaults are EPP/Envoy 4CPU/8Gi each, which won't fit on a 4-vCPU CPU node (a Pod must fit entirely on a single node)
#   monitoring   — opens the EPP metrics port (once the 0.6 stack is ready this can be added in one step, and the ServiceMonitor is created on the spot;
#                   enabling this before the stack is up errors with no matches for kind "ServiceMonitor", see monitoring.md)
#   Note: in --set, keys containing dots (llm-d.ai) must be escaped with \. and the whole thing wrapped in single quotes
helm install ${GUIDE_NAME} ${ROUTER_STANDALONE_CHART} \
  -f guides/recipes/router/base.values.yaml \
  -f guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set 'router.modelServers.matchLabels.llm-d\.ai/guide=qwen3b' \
  --set router.epp.resources.requests.cpu=500m \
  --set router.epp.resources.requests.memory=1Gi \
  --set router.proxy.resources.requests.cpu=500m \
  --set router.proxy.resources.requests.memory=1Gi \
  --set router.monitoring.prometheus.enabled=true \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}

# Verify
helm list -n ${NAMESPACE}
kubectl get deploy,svc,inferencepool -n ${NAMESPACE}
kubectl get inferencepool ${GUIDE_NAME} -n ${NAMESPACE} -o jsonpath='{.spec.selector}'
# After enabling monitoring, verify scraping: Prometheus UI → Service Discovery, the basic1-epp 9090 target is up
```

**Pitfall encountered**: on the first install with the official values, the EPP Pod stayed Pending — the production-spec defaults
(EPP 4CPU/8Gi + Envoy 4CPU/8Gi = 8CPU/16Gi total per Pod) don't fit on a 4-vCPU CPU node
(a Pod must land entirely on a single node; adding nodes doesn't help), and the H100 nodes have a GPU taint, so it can't go there either.
Fix: shrink the requests via --set (as above).

**Actual results** (2026-12-06, rerun after the monitoring stack was ready — this time with the monitoring switch on):

```
deployment.apps/basic1-epp   1/1 Running (Pod 2/2, Envoy+EPP)
service/basic1-epp          ClusterIP 10.100.67.43  9002,9090,80/TCP
service/basic1-epp-model-servers  ClusterIP  None  8000/TCP (headless)
inferencepool/basic1        selector: llm-d.ai/guide=qwen3b, endpointPickerRef → basic1-epp
servicemonitor/basic1-epp-monitor  ← new this time (product of the monitoring switch):
  scrapes basic1-epp:9090/metrics (10s, Bearer token auth; the chart also creates
  cluster-scoped RBAC + a metrics-reader Secret); Prometheus target **up** ✓
```

**Result explanation**: `2/2` = **Envoy and EPP run as two containers in the same Pod** (sidecar mode):

```
basic1-epp-5dd4cc588b-clsx7
  envoy-proxy  docker.io/envoyproxy/envoy:distroless-v1.33.2
              8081 (traffic entry, Service 80 → 8081), 19001 (metrics)
  epp          ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0
              9002 (gRPC decision interface, not exposed via the Service), 9003 (health check), 9090 (metrics)
```

- Why the same Pod: for every request Envoy must ask EPP "who to send to" (ext-proc); over the localhost loopback this is microseconds;
  splitting them into two Pods adds a network RTT; and their lifecycles are tied together (roll and evict together)
- `basic1-epp-model-servers` (headless 8000): the internal Service used for model-server discovery
- The Service exposes only Envoy externally (80); 9002/9090 are in-Pod/internal-use ports

## 2. Deploy the Model Servers (Plan B: Qwen3-8B + NFS shared cache)

> On 2026-12-06 the initial version used Qwen2.5-3B + hostPath cache (see the experiment records in sections 2.3/3);
> later upgraded to Plan B: **NFS-shared HF cache, model Qwen3-8B** — the weights already exist on NFS
> (/workspace/data/hf, downloaded by h100-server), so both replicas load with **zero download**.
> This is also the RWX scenario required by the official model-cache component. Cost of switching models: re-adding
> --reasoning-parser=qwen3 (Qwen3 has a thinking mode).

Deployment target: **2 Qwen/Qwen3-8B vLLM replicas, each with 1 H100 (TP=1), port 8000**,
model weights via the NFS shared cache (hf-cache PVC); Pods carry the `llm-d.ai/guide=qwen3b` label
and automatically join InferencePool basic1.

Implementation: a kustomize overlay (`basic/modelserver-qwen3-8b/`, two files) —
referencing the base + components directly (not the official overlay), with names prefixed with this experiment's qwen3b-.

### 2.1 Deployment Definition

**Configuration overview**:

| Item | Value |
|---|---|
| Model | Qwen/Qwen3-8B (already in the NFS cache, zero download; ~16G in bf16, comfortable on a single H100) |
| Replicas / TP / GPU | 2 / TP=1 / 1 H100 per replica |
| Port | 8000 (matches the InferencePool targetPorts) |
| Resource requests | 8CPU / 48Gi, shm 8Gi |
| GPU memory cap | --gpu-memory-utilization=0.9 (90%) |
| vLLM flags | --enable-auto-tool-choice --tool-call-parser=hermes --reasoning-parser=qwen3 --shutdown-timeout=45 |
| Credentials | HF_TOKEN taken from the llm-d-hf-token Secret |
| Probes | /health, /v1/models (startup probe relaxed to 60 minutes to wait for model loading) |
| Scheduling | nodeSelector picks H100 + toleration for nvidia.com/gpu (DOKS taint; not in the official recipe) |
| Model cache | **NFS shared PVC hf-cache** (30Gi, mounted at /workspace/data/hf) — zero download for extra replicas/new nodes |
| Pool-joining label | llm-d.ai/guide=qwen3b (kept in sync on both sides with the InferencePool selector) |

**File 1 `kustomization.yaml`** (does not reference the official overlay — references its lower layers directly and applies its own prefix):

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  # Base: empty model server (Deployment skeleton + probes + common SA)
  - ../../llm-d/guides/recipes/modelserver/base/single-host/default
components:
  - ../../llm-d/guides/recipes/modelserver/components/images/gpu-vllm/release   # placeholder image → vllm-openai
  - ../../llm-d/guides/recipes/modelserver/components/graceful-shutdown          # graceful SIGTERM exit
namePrefix: qwen3b-   # rendered resource names: qwen3b-decode, qwen3b-sa
labels:
  - pairs:
      llm-d.ai/guide: qwen3b       # overrides the official optimized-baseline — this experiment's own pool-joining identifier
      llm-d.ai/model: Qwen3-8B     # this experiment's model identifier (already in the NFS cache)
      llm-d.ai/accelerator-variant: gpu      # the hardware labels from the original official overlay, declared ourselves
      llm-d.ai/accelerator-vendor: nvidia
    includeSelectors: true
    includeTemplates: true
patches:
  - path: patch-vllm.yaml
```

**Why not reference the official overlay**: the official overlay applies an
`optimized-baseline-nvidia-gpu-vllm-` namePrefix to resources, and kustomize's layering rule is
**overlay only; you cannot strip a lower layer's prefix** — referencing it would make the names not match the experiment's identifier. Our patch is complete
(model/TP/GPU/resources/probes/volumes all included), the official patch isn't needed, so we reference the base + components directly and
apply our own `qwen3b-` prefix. Rendered output: Deployment `qwen3b-decode`, SA `qwen3b-sa`.

**Pool-joining label kept in sync on both sides**: the InferencePool's selector was set to qwen3b during the step-1 helm install via
`--set 'router.modelServers.matchLabels.llm-d\.ai/guide=qwen3b'`;
the Pod side is overridden by this file's labels block. Both sides agree (label/port/namespace aligned in three places) —
this is what the association contract looks like in practice: the Pod side (kustomize labels) and the pool side (helm values) each change their own half.

Notes on the resources paths: the **starting point of relative paths is the directory containing this file (kustomization.yaml)**,
i.e. `~/work/llmd/basic/modelserver-qwen3-8b/`; each `../` climbs one level:

```
~/work/llmd/basic/modelserver-qwen3-8b/    ← directory containing this file (starting point)
../    → ~/work/llmd/basic/               ← up 1 level
../../ → ~/work/llmd/                      ← up 2 levels (our overlay and the repo are sibling directories)
../../llm-d/guides/recipes/modelserver/base/single-host/default
       └── i.e. the base directory inside the repo (same for the two components entries) — file 1 above references exactly these three
```

When kustomize finds that a resources/components entry points to a **directory**, it reads that directory's kustomization.yaml
and **recursively** renders the whole reference chain (base + components), using the result as this layer's input, then overlays this layer's labels/patches.
Corollary: moving this overlay directory breaks the relative paths and rendering fails immediately — location is part of the contract.

**File 2 `patch-vllm.yaml`** (strategic merge patch; all differences from the official version):

- Model args → `Qwen/Qwen3-8B`, `--tensor-parallel-size=1`,
  `--gpu-memory-utilization=0.9` (90% GPU memory cap; vLLM's default is also 0.9, written explicitly for clarity)
- Keep `--reasoning-parser=qwen3` (Qwen3 has a thinking mode that needs parsing;
  it was removed with the initial Qwen2.5 — re-added upon switching back to Qwen3)
- `nvidia.com/gpu: 1` (in both requests and limits); memory 96Gi→48Gi / 128Gi→64Gi; shm 8Gi
- **toleration + nodeSelector (DOKS-specific, absent from the official recipe)**: H100 nodes carry the
  `nvidia.com/gpu:NoSchedule` taint; without a toleration the Pod cannot be scheduled there (modeled on how the
  h100-server Pod in the default namespace does it: `operator: Exists`);
  nodeSelector `gpu-brand: nvidia` + `gpu-model: h100` actively picks H100 nodes
  (moving to H200 changes one value: gpu-model: h200; the toleration stays — same nvidia.com/gpu taint)
- **Model cache (the core of Plan B)**: the NFS PVC `hf-cache` (30Gi) mounted at `/workspace/data/hf`,
  `HF_HOME=/workspace/data/hf` — **points to the ready-made HF cache on NFS** (Qwen3-8B was
  downloaded by h100-server), so both replicas load with zero download. Compared to hostPath: one copy per node → one copy per cluster;
  re-download for new replicas/new nodes → zero download. This is exactly the RWX scenario the official model-cache component requires
  (the official component uses a dynamic RWX PVC; we implement it with a static NFS PV — see basic/storage/ for PV/PVC)
- Permissions note: the NFS cache directory was created by h100-server (root→nobody); the vLLM container runs as root, which
  under root_squash is also nobody → same owning identity, so writes work; HF's .locks mechanism handles concurrent download locking
- Kept: hermes tool calling, HF_TOKEN env, probes, volumes, replicas 2
- Note: the args array is **replaced wholesale** in an SMP, not merged — the official args must be copied in full and then edited;
  omit any one of them (e.g. --shutdown-timeout=45) and that flag silently disappears

### 2.2 Deployment Commands

```bash
export KUBECONFIG=~/.kube/rs-nyc2-solutions.yaml   # Every shell needs this!

# ── Prerequisite: the NFS PV + PVC for the model cache (static provisioning, basic/storage/;
#    the model server is not operator-deployed, nobody creates the PVC for you — both must be applied by hand) ──
kubectl apply -f ~/work/llmd/basic/storage/hf-cache-pv.yaml
kubectl apply -f ~/work/llmd/basic/storage/hf-cache-pvc.yaml
kubectl get pvc hf-cache -n llm-d-basic1          # Bound (30Gi bound to hf-cache-nfs-pv)

# Render self-check — the "print preview" before apply: purely local computation, no cluster contact, creates nothing
# What kubectl kustomize <directory> does: reads that directory's kustomization.yaml → recursively pulls in the reference chain
# (official overlay → components → base) → merges bottom-up → prints the final manifests (SA + Deployment)
# to stdout. Render errors (broken paths, bad YAML indentation, wrong patch match keys) surface on the spot
# rather than blowing up halfway through apply.
# grep pulls only the key assertions out of the output:
#   Qwen/Qwen3-8B (model right), --tensor-parallel-size=1 (TP right),
#   nvidia.com/gpu: 1 (GPU count right), replicas: 2 (replicas right), claimName: hf-cache (NFS cache right)
# All match → the patch isn't broken, apply with confidence; anything missing → stop and fix, the cluster hasn't been touched by one byte
kubectl kustomize ~/work/llmd/basic/modelserver-qwen3-8b | \
  grep -E "Qwen|tensor-parallel|gpu:|replicas:|claimName"

# Deploy: -k = render first (exactly the same computation as kubectl kustomize), then submit the result to the cluster API
#   1) Reads the directory's kustomization.yaml, recursively pulls in official overlay → components → base, merging layer by layer into the final manifests
#   2) Sends the rendered result to the API server to create resources (creates if absent; re-apply after editing the patch triggers a rolling update)
#   What you saw in the render self-check = what is actually submitted here
kubectl apply -n llm-d-basic1 -k ~/work/llmd/basic/modelserver-qwen3-8b

# Wait for Pods ready (NFS cache ready-made, no download; the main time cost is weight loading)
bash ${REPO_ROOT}/guides/scripts/wait-for-pods-ready.sh \
  -l llm-d.ai/guide=qwen3b -n ${NAMESPACE}

# Or watch manually
kubectl get pods -n llm-d-basic1 -w
kubectl logs -n llm-d-basic1 -l llm-d.ai/guide=qwen3b -f

# ── Wire vLLM metrics into Prometheus (the 0.6 stack is ready) ──
# Why: vLLM Pods constantly emit metrics at :8000/metrics (hit rate/KV cache/Running counts),
# but Prometheus only scrapes targets that have a "scrape config" — the Router gets one automatically via a chart switch,
# vLLM does not (the official recipe has no monitoring switch), so the scrape config must be written by hand = basic/vllm-podmonitor.yaml.
# Without it → Grafana's llm-d vLLM Overview dashboard shows No data, and the
# hit rate curves and KEDA autoscaling basis in Experiments 2/3 are all invisible
kubectl apply -f ~/work/llmd/basic/vllm-podmonitor.yaml
# Verify: Prometheus UI → Service Discovery shows qwen3b Pod targets up;
# Grafana's llm-d vLLM Overview dashboard gets data (for the dashboard-to-metric mapping see 2.3)
```

### 2.3 Post-Readiness Checkpoints (Plan B verified, 2026-12-06)

```bash
# Both vLLM Pods Ready, each on its own H100
kubectl get pods -n llm-d-basic1 -o wide

# Has EPP claimed the backends: inflight-load-producer injecting endpoints = joined the pool
kubectl logs -n llm-d-basic1 deploy/basic1-epp -c epp | grep -c "Injected dynamic attribute into endpoint"

# Wire vLLM metrics into Prometheus (PodMonitor; the file is experiment material living in basic/,
# but applied into the monitoring ns — a PodMonitor must be in the same ns as Prometheus for the Operator to pick it up)
kubectl apply -f ~/work/llmd/basic/vllm-podmonitor.yaml
# Verify: kubectl get podmonitor qwen3b-vllm -n monitoring;
# Prometheus query vllm:prefix_cache_hits_total — one series per Pod, two Pods
```

Actual results (2026-12-06, Plan B: Qwen3-8B + NFS cache):

```
qwen3b-decode-...-vt9dt  1/1 Running  rs-h100-pool-3tqwvx   ← each on its own H100 ✓
qwen3b-decode-...-xxb58  1/1 Running  rs-h100-pool-3tqwvy   ✓
EPP injected endpoints ×2 (InferencePool 0 → 2) ✓
Total time to ready 2m47s (two replicas) — NFS zero-download in effect:
  logs show only "Loading safetensors checkpoint shards: 5 shards" (local reads),
  no HuggingFace download progress bars; the bulk of the time is weight reading + first torch.compile
Startup config confirmed: model=Qwen/Qwen3-8B, reasoning_parser=qwen3,
  enable_prefix_caching=True (all three Plan B changes in effect) ✓
Prometheus: basic1-epp target up + qwen3b-vllm Pod targets ×2 up;
  vllm:prefix_cache_hits_total queryable for both Pods (value 0 — no requests yet; it will rise once requests are sent)
```
(The historical results of the initial Qwen2.5-3B + hostPath version have been merged into the Experiment 2 records; the Plan B measurements are kept here)

**Dashboard mapping** (where the vllm-podmonitor data is viewed):

| Dashboard | Metrics consumed |
|---|---|
| llm-d vLLM Overview (one of the 12 installed by the official script) | `vllm:prefix_cache_hits/queries_total` (hit rate), `kv_cache_usage_perc` (KV cache), `num_requests_running/waiting`, `generation_tokens_total` (throughput) |
| Viewed together (the Experiment 3 load-test posture) | During the same traffic window, open vLLM Overview (inference layer) + llm-d Router (routing-layer distribution) + NVIDIA DCGM (hardware-layer GPU) — a cross-check of the three scrape configs' fruits (vllm/EPP/dcgm PodMonitors) |

To get the curves moving: traffic-generator.py in `basic/scripts/` (load-test style) or verify_client.py
(lightweight). Individual empty dashboards → click the variable dropdown at the top back to All (a stale browser session may remember an empty selection).

Impact notes (be mindful when interpreting routing behavior):
- Pool joining relies on the `llm-d.ai/guide=qwen3b` label, independent of the model name; changing the label requires syncing both sides
  (Pod-side kustomize labels + pool-side helm --set, see 2.1 "Pool-joining label kept in sync on both sides")
- EPP's calibrated peakPrefillThroughput is calibrated to the official reference environment; this experiment's environment differs, so it's mismatched (usable)
- Future config changes: edit patch-vllm.yaml → re-apply (declarative automatic rollout), e.g. replicas 2→3

## 3. Verification (done, 2026-12-06)

The measurements below are based on the current configuration from step 2 (Qwen3-8B + NFS cache; the verification record
for the initial Qwen2.5-3B has been merged into Experiment 2). Two approaches: **Python client (run locally, recommended)** or a kubectl throwaway Pod.

Approach 1: the Python client `basic/scripts/verify_client.py` (run locally, via NodePort 30080):

```bash
pip install requests
python3 basic/scripts/verify_client.py                       # smoke + concurrent batch + two rounds with a shared prefix
python3 basic/scripts/verify_client.py --test smoke          # single request only
# You can change --host <any node external IP> --port 30080
# Output: status codes/latency distribution/usage; the latency gap between the two shared-prefix rounds is circumstantial
# evidence of cache hits; for server-side verification (Pod counts + Prometheus vllm:prefix_cache_hits_total) see the hint at the end of the script
```

Approach 2: a kubectl throwaway Pod (in-cluster):

```bash
# The Router EPP Service's ClusterIP (changes on every rerun; fetch dynamically)
export IP=$(kubectl get service ${GUIDE_NAME}-epp -n ${NAMESPACE} -o jsonpath='{.spec.clusterIP}')

# Spin up a throwaway Pod in-cluster to send a single request
kubectl run curl-test --rm -i --restart=Never --image=curlimages/curl -n ${NAMESPACE} -- \
  curl -s -X POST http://${IP}/v1/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "Qwen/Qwen3-8B", "prompt": "How are you today?", "max_tokens": 30}'

# Send 8 requests in a row (loop inside one throwaway Pod), observe the distribution
kubectl run curl-batch --rm -i --restart=Never --image=curlimages/curl -n ${NAMESPACE} -- sh -c \
  'for i in 1 2 3 4 5 6 7 8; do curl -s -X POST http://${IP}/v1/completions \
   -H "Content-Type: application/json" -d "{\"model\": \"Qwen/Qwen3-8B\", \"prompt\": \"Story $i\", \"max_tokens\": 8}" \
   -o /dev/null -w "%{http_code} "; done; echo'

# See how many requests each vLLM Pod served
for p in $(kubectl get pods -n llm-d-basic1 -l llm-d.ai/guide=qwen3b -o name); do \
  echo "$p: $(kubectl logs -n llm-d-basic1 $p | grep -c 'POST /v1/completions') requests"; done
# Query prefix cache hits in Prometheus (Grafana can plot the same)
#   vllm:prefix_cache_hits_total / vllm:prefix_cache_queries_total
```

**Plan B actual results** (2026-12-06, local verify_client.py + joint server-side verification):

Client:
```
smoke    OK 0.36s (Qwen3-8B generating normally)
batch    8/8 succeeded, wall clock 0.46s, p50 latency 0.23s, 64 tokens total
affinity 8 requests per round over two rounds: latency ~0.20s both (no visible round-2 difference — a 40-token prefill
        is milliseconds anyway, and max_tokens=4 dominates latency; at this scale client-side latency isn't a good signal,
        cache hits must be judged by server-side metrics ↓)
```

Server side:
```
Request distribution: vt9dt 20 / xxb58 31 (both replicas active, EPP balancing ✓)
vllm:prefix_cache_hits_total: xxb58 464/815 (57%), vt9dt 336/512 (66%)
  → hit rate ~60%: same-prefix requests land on the Pod that already cached that prefix; APC reuse in effect ✓
  (both Pods hit at high rates: round-1 prefixes scattered across both and were each cached; round 2 hits
   no matter which Pod it routes to — consistent with Experiment 2's "mapping established first" conclusion)
Monitoring chain fully verified: metrics queryable via PodMonitor → Prometheus (Grafana can plot the same curves)
```
(The measured conclusion from the initial 9 requests → 5/4 balanced distribution is unchanged; the Plan B retest of 51 requests → 20/31 was also balanced)

## 4. External Exposure (NodePort 30080) (done, 2026-12-06)

The `basic1-epp` Service is ClusterIP, reachable only inside the cluster. The semantics of external exposure: **what's exposed is the
Envoy entry (80/8081), not EPP** — the 9002/9090 decision/metrics ports must not face the internet.
The chart's Service type is hard-coded ClusterIP (no values switch), so **create a separate NodePort Service**,
whose selector targets the Router Pod (label `llm-d-router-gateway: basic1-epp`):

```bash
cat <<'EOF' | kubectl apply -f -
apiVersion: v1
kind: Service
metadata:
  name: qwen3b-nodeport
  namespace: llm-d-basic1
  labels:
    llm-d.ai/guide: qwen3b
spec:
  type: NodePort
  selector:
    llm-d-router-gateway: basic1-epp
  ports:
    - name: http
      port: 80
      targetPort: 8081   # straight to Envoy
      nodePort: 30080
EOF
```

Access from outside the cluster (any node's external IP + 30080):

```bash
curl -X POST http://<node external IP>:30080/v1/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "Qwen/Qwen3-8B", "prompt": "hello", "max_tokens": 16}'
```

Actual results (2026-12-06): Service `qwen3b-nodeport` (80:30080) — recreated during the Plan B rerun;
locally smoke-verified via `http://162.243.66.67:30080` (0.38s, normal generation).
For a node's external IP, take any from `kubectl get nodes -o wide`.

Notes:
- NodePort is **publicly exposed** (node IP + 30080, reachable by anyone), no TLS — fine for experiments;
  for production use DOKS LoadBalancer (with source-restriction annotations) or Gateway mode
- Every node has 30080; traffic arriving at any node gets forwarded to Envoy (Cilium handles cross-node forwarding)

## 5. Cleanup

```bash
helm uninstall ${GUIDE_NAME} -n ${NAMESPACE}
kubectl delete namespace ${NAMESPACE}

# The vLLM PodMonitor lives in the monitoring ns (it does not get deleted with the experiment ns); clean it up separately to avoid orphans:
kubectl delete podmonitor qwen3b-vllm -n monitoring

# ⚠️ ns deletion can get stuck Terminating (standard finalizers don't clear, though the contents are actually empty):
# Remove the finalizers to force completion (safe once the contents are empty)
kubectl get ns ${NAMESPACE} -o json | python3 -c "
import json,sys
ns=json.load(sys.stdin)
ns['spec']['finalizers']=[]
json.dump(ns,sys.stdout)" > /tmp/ns.json
kubectl replace --raw /api/v1/namespaces/${NAMESPACE}/finalize -f /tmp/ns.json
```

## Observation Points (results filled in)

- ✅ EPP does endpoint selection between the two vLLM Pods (load-aware balancing: initial version 5/4, Plan B 20/31)
- ✅ Full request path Envoy → EPP → InferencePool → vLLM Pod (end-to-end 200 OK)
- ✅ Same-prefix requests stick to the cache holder (Experiment 2: cold start 4/4 even spread → round 2 5/1 stuck; hit rate 0→32%)
- ⬜ Comparison of EPP's three plugin configurations (optimized-baseline / default / payload-agnostic) —
  material for follow-up experiments, see others.md Experiment 3 (switch via --set router.epp.pluginsConfigFile=...)
- Related concepts in concepts.md; YAML snapshots of the cluster's actual resources in basic/yaml/

## Experiment 1 Summary: Core Principles

In one sentence: **llm-d Router (= Envoy + EPP, two containers in one entry Pod) + one association registry + a set of label conventions**, the three meshing together, with model servers joining on demand at any time.

1. **Router = the umbrella term for the Envoy + EPP pair** (not a single process):
   Envoy is the data plane ("move the traffic there"), EPP the decision plane ("decide who it moves to").
   The Experiment 1 entity is the basic1-epp Deployment — one Pod, two containers:
   Envoy (8081 entry) + EPP (9002, private to the Pod); as traffic passes through Envoy, a local ext-proc asks EPP "who to send to".
   The chart named llm-d-router-standalone installs exactly this set; Gateway mode merely swaps Envoy for a gateway implementation
2. **InferencePool basic1 is created in the same helm release as the Router**: two things out of the same chart's templates;
   installing the Router puts the registry up as a by-product; at that moment the pool is empty and EPP is ready but has no backends.
   **Pool ↔ EPP binding**: the pool's endpointPickerRef references Service basic1-epp:9002
   (referencing the Service, not the Pod — the binding survives EPP scaling/rebuilds untouched); after EPP starts it watches all pools,
   and upon finding itself named it claims the pool (log: "Reconciling InferencePool basic1") —
   binding = explicit reference (statically written on the pool side) + runtime claiming (reconcile on the EPP side)
3. **llm-d.ai/guide binds the model server** — both sides each hold half of the convention, and the binding is a **runtime label match**,
   not deploy-time wiring:
   ```
   Pool side (written by helm): selector: llm-d.ai/guide=qwen3b
   Pod side (applied by the overlay): label: llm-d.ai/guide=qwen3b
   ```
   The model server doesn't need to know which pool it will join; as soon as the Pod comes up, EPP scans by selector and enlists it;
   Pods are added/removed from the pool automatically, and an empty pool raises no error — both sides decoupled
4. **The request path strings the three together**:
   ```
   Client → 30080/80 → Envoy → (asks) EPP → (picks from the pool's candidate set) → qwen3b-decode Pod:8000
   ```
   where 8000 is the third convention (the pool's targetPorts = the Pod's containerPort)

```
┌────── llm-d Router: basic1-epp Pod (helm release basic1) ──────┐
│  Envoy:8081 (entry) ⇄ ext-proc ⇄ EPP:9002 (decision)           │
└────────────────────┬───────────────────────────────────────┘
                     │ watch/claim
              InferencePool basic1 (created by the same release)
                selector: llm-d.ai/guide=qwen3b
                targetPorts: 8000 → binds the model servers below
                     │ label match (runtime)
        ┌────────────┴────────────┐
   qwen3b-decode #1:8000     qwen3b-decode #2:8000   (deployed by kustomize overlay, each on 1 H100)
```

---

# Experiment 2: Prefix Cache Affinity, Verified in Practice (done, 2026-12-06)

> Verify two things: ① whether EPP's prefix-affinity routing sticks same-prefix requests to the same Pod;
> ② whether vLLM's prefix caching therefore hits (hit rate rises).
> Environment: reuses the Experiment 1 initial configuration (Router + 2×Qwen2.5-3B); the conclusion is model-independent and applies equally to the current Qwen3-8B
> (the Plan B retest confirmed this: hit rate ~60%).

## Method

(Historical record: this used the then-current configuration and the Service IP of the time; for reproduction, fetch the IP via variables and use the current model name.
Ready-made tool: `--test affinity` in basic/scripts/verify_client.py is the automated version of this method.)
Send two rounds of requests sharing a long prefix (prefix ~40 tokens, 8+6 requests, same prefix, only the trailing number differs),
and observe which Pod each round's requests land on, plus the vLLM log's `Prefix cache hit rate`:

```bash
kubectl run prefix-test --rm -i --restart=Never --image=curlimages/curl -n ${NAMESPACE} -- sh -c '
P="You are a senior Kubernetes engineer writing a training manual ... (~40-token long prefix)"
for i in 1 2 3 4 5 6 7 8; do
  curl -s -X POST http://10.100.67.203/v1/completions -H "Content-Type: application/json" \
    -d "{"model": "Qwen/Qwen2.5-3B", "prompt": "$P number $i: distributed scheduling", "max_tokens": 4}" \
    -o /dev/null
done'

# Tally distribution and hit rates
for p in $(kubectl get pods -n ${NAMESPACE} -l llm-d.ai/guide=qwen3b -o name); do
  echo "$p: $(kubectl logs -n ${NAMESPACE} $p | grep -c 'POST /v1/completions') requests"
  kubectl logs -n ${NAMESPACE} $p --tail=6 | grep -oE "Prefix cache hit rate: [0-9.]+%"
done
```

## Results: Two-Round Comparison, Neatly Demonstrating How Affinity Is Established

| Round | Distribution | Explanation |
|---|---|---|
| Round 1 (8 same-prefix requests) | khwcd 4 / z5ftv 4 | **Cold start**: EPP's approx-prefix-cache-producer has no mapping yet, so the affinity filter has nothing to filter on, and it load-balances |
| Round 2 (6 same-prefix requests) | **khwcd 5 / z5ftv 1** | Mapping established ("this prefix is on khwcd"), the affinity filter kicks in — **stuck to khwcd** |

vLLM-side evidence (both Pods' `Prefix cache hit rate` went from 0.0% → ~29% → 32.2%):
**after the same prefix arrives repeatedly, prefill reuses the cached KV** — routing affinity + the APC loop holds.

## Interpretation

1. **EPP does not retain the full prompt**: approx-prefix-cache-producer maintains an approximate "prefix → Pod" mapping,
   fed by the requests passing through; only after the first round of requests does it "learn" where the prefix lives — so the first round is inevitably balanced
   (a mechanism characteristic, not a fault)
2. **EPP assumes Pods have prefix caching enabled**: verified in practice — vLLM v0.31 defaults to
   `enable_prefix_caching=True` (visible in startup logs); without it, even perfect affinity yields no gain
3. **What "approximate" means**: EPP doesn't know when vLLM evicts internal cache entries; it merely infers "it should still be there" —
   the cost of a wrong pick (cache already evicted) is only a wasted prefill, not an error
4. A hit rate below 100% is normal: the metric is a sliding-window average (including cold-start misses), and each request's
   prefix ends with a differing "number N" part (that part necessarily misses)

## Conclusion

The two-stage value of prefix-cache-aware routing is verified in practice: **the cold-start round spreads evenly and builds the mapping → subsequent same-prefix requests
concentrate on the cache holder → vLLM hits the cached KV → prefill is saved**. This is exactly what an ordinary LB cannot do
(an ordinary LB scatters same-prefix requests every time).

---

# Experiment 3: Observability (established, 2026-12-06)

> Goal: all metrics of the inference chain collectable and dashboard-viewable. The three "scrape configs" (monitoring configurations) and dashboards are all deployed and verified in practice;
> for the full mechanics, pitfalls, and reproduction commands see **monitoring.md** — this section only takes inventory, gives a dashboard guide, and lists remaining tasks.

## Three Observability Layers (all working)

| Layer | What's collected | Scrape config (who created it) | Dashboard |
|---|---|---|---|
| Inference business | vLLM: latency/throughput/KV cache/queues (the engine's internal ledger; only vLLM itself knows) | `PodMonitor qwen3b-vllm` (self-created, basic/vllm-podmonitor.yaml — the official recipe has no monitoring switch; only the Router does) | llm-d vLLM Overview |
| Routing decisions | EPP: per-endpoint load, affinity hits, queues; Envoy: connections/latency | `ServiceMonitor basic1-epp-monitor` (auto-created by the Router chart, enabled via --set at install) | llm-d Router |
| GPU hardware | DCGM: utilization/memory/temperature/power (with per-pod attribution, filterable by node) | `PodMonitor nvidia-dcgm` (self-created, monitoring/targets/) | NVIDIA DCGM (12239) |

The three layers complement rather than duplicate each other (one example: memory usage has two data points — vLLM's `kv_cache_usage_perc`
says "how much I'm using for KV cache", while DCGM's `FB_USED` says "who is occupying this card in total"; different numbers,
different questions answered). Metric ports: EPP 9090 / Envoy 19001 / vLLM :8000/metrics.

## Dashboard Guide

**The four daily workhorses** (ordered by query frequency; search the title in Grafana to get there):

| Dashboard | Perspective | What to look at | Interpretation points |
|---|---|---|---|
| **llm-d vLLM Overview** | The model as a whole | E2E/TTFT/ITL percentiles, throughput, hit rate, KV cache, Running/Waiting | high hit rate = affinity working; rising Waiting = overload precursor (the basis for KEDA scale-up) |
| **llm-d Router** | Each replica | per-endpoint load, affinity hits, request distribution | **replica imbalance is visible only here** (EPP metrics are naturally labeled per endpoint=Pod); whether same-prefix traffic converges = Experiment 2's conclusion, on a chart |
| **NVIDIA DCGM** | Each replica's GPU | util/memory/power, per-pod attribution, filterable by node | util maxing out during inference is normal (which is why it's unsuitable as an autoscaling metric) |
| **Kubernetes / Views / Global** | Nodes | CPU/memory/network | overall cluster health; distinguishes "slow inference vs crowded node" |

**vLLM Overview's aggregation semantics and blind spots** (established by querying in practice):

- All 12 panels are **self-reported by the vLLM Pods** (`vllm:` prefix; collected via vllm-podmonitor);
  all queries aggregate with `sum by (le)` and none group by pod — the semantics are "**treat the replicas as one logical service**".
  The latency percentile algorithm is correct: histogram buckets are summed first, then the percentile computed = the true percentile across all requests
  (not the wrong algorithm of averaging per-replica percentiles)
- **Aggregation hides three kinds of information** (why a per-server view is necessary):
  ① speed differences between replicas — visible only on the Router dashboard
  ② **a single-replica failure gets diluted** — when replica A hangs, healthy replicas keep p50 looking normal (the most dangerous;
     only indirectly exposed by rising Waiting)
  ③ KV cache illusion — two replicas at 95%+5% aggregate to "half-full 50%" when one is actually near eviction
- Manual split query (Explore, metric names verified in practice):
  `vllm:kv_cache_usage_perc{namespace="llm-d-basic1"} by (pod)`

**The three sections of llm-d Router** (datasource = EPP's self-reported `llm_d_epp_*` metrics):

| Section | Content | Interpretation |
|---|---|---|
| ① Inference Pool | average KV/queue + **Queue Size Per Endpoint** | the per-server core: how deep each vLLM Pod's queue is (`by (model_server_endpoint, pod)`) — look here for replica balance; Experiment 2's "5/1 stuck" on the chart = two curves diverging |
| ② Inference Objective | E2E latency (p50/90/95), request/error rates, request profile (token counts/sizes) | EPP-side E2E vs vLLM self-reported — when the two agree = routing-layer overhead is negligible (EPP reads request bodies for affinity and profiles them for free) |
| ③ Flow Control Layer | saturation/queue depth/waiting/fairness | **currently showing No data is normal** — the flow-control recipe isn't enabled (others.md Experiment 6 territory); it will come alive once enabled |

**Two troubleshooting dashboards** (open only when something's wrong):
- **llm-d Diagnostic Drill-Down**: drill down layer by layer along the request path (which segment is slow: Client→Envoy→EPP→vLLM)
- **llm-d Performance Dashboard**: deep dive into KV cache (decomposing affinity vs load-based gains)

## Getting the Curves Moving (observation/verification tools)

```bash
python3 basic/scripts/traffic-generator.py --rps 5 --max-tokens 256   # load-test style
python3 basic/scripts/verify_client.py                                # lightweight (smoke + batch + two shared-prefix rounds)
```

**Dashboard posture** (during load tests):
1. View three dashboards in tandem across the three layers: vLLM Overview (inference) + Router (routing) + DCGM (hardware) —
   the same traffic window cross-checked across three layers; send same-prefix requests and watch whether hit rate and Router distribution change in sync
2. Time range **Last 15m + refresh 30s** (the default window is too large to see changes in short experiments)
3. Individual empty dashboards → click the variable dropdown at the top back to All (a stale browser session may remember an empty selection)
4. For an empty dashboard, first check the corresponding scrape config's target is up (sources in the three-layer table above)

## Remaining Observation Tasks (follow-up experiments)

- Comparison of EPP's three plugin configurations (optimized-baseline / default / payload-agnostic;
  switch via `--set router.epp.pluginsConfigFile=...`) — observing behavioral differences between algorithms,
  see others.md Experiment 3
- The full process for monitoring stack deployment, the dashboard system, and DCGM ingestion: monitoring.md (sections 1–9)


---

# Cleanup Record (2026-12-07, making way for Gateway mode experiments)

## Resources Deleted (Standalone experiments + business exposure)

| Resource | Status |
|---|---|
| helm release `basic1` (Router Deployment basic1-epp, Service, ServiceMonitor, RBAC, ConfigMap, InferencePool basic1) | Deleted |
| Service `qwen3b-nodeport` (NodePort 30080 business exposure) | Deleted |
| Deployment `qwen3b-decode` + SA `qwen3b-sa` (2×Qwen3-8B vLLM) | Deleted |
| PVC `hf-cache` (model cache) | Deleted |
| ServiceMonitor `basic1-epp-monitor` (monitoring ns, removed with the helm release) | Deleted |

## Resources Retained (mode-independent / directly reusable for Gateway experiments)

| Resource | Notes |
|---|---|
| PV `hf-cache-nfs-pv` (30Gi NFS) | **Released** — kept by the Retain policy; to reuse for the Gateway experiment just apply the PVC (basic/storage/hf-cache-pvc.yaml), the data is still there |
| Secret `llm-d-hf-token` | Still needed when vLLM is rebuilt |
| PodMonitor `qwen3b-vllm` (monitoring ns) | Scrapes vLLM Pods; mode-independent |
| PodMonitor `nvidia-dcgm` | GPU hardware monitoring; mode-independent |
| Monitoring stack, 9 components + 42 dashboards | Platform infrastructure, unaffected |
| namespace `llm-d-basic1` | Retained (continue using it for Gateway experiments, or delete as needed) |
| GAIE CRD `inferencepools` | Equally needed by Gateway mode |

## PV Released Status Explained

hf-cache-nfs-pv's CLAIM column shows `llm-d-basic1/hf-cache` — the PVC is deleted but the PV is retained
(Retain semantics: K8s has no authority to dispose of existing storage). **The data is still on NFS** (/workspace/data/hf).
To reuse it in the Gateway experiments, apply a PVC with the same name and it rebinds (capacity 30Gi matches; once bound it's usable).
