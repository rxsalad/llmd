# llm-d Intermediate Experiment Series (medium)

> English version of medium1.md. Chinese original: medium1.md.
> Continues from basic1.md (all Standalone basics completed) and others.md (advanced experiment planning).
> This file records the hands-on process of the intermediate experiments.
> Architecture principles have been split out into **llmd-arch.md**; see **concepts.md** for conceptual background.

## Table of Contents

- [Cluster State Snapshot (before Experiment 1 deployment)](#cluster-state-snapshot-before-experiment-1-deployment)
- [Experiment 1: Gateway Mode (Multi-Model Routing)](#experiment-1-gateway-mode-multi-model-routing)
  - [Prerequisites](#prerequisites-cross-checked-against-the-basic1md-cleanup-record)
  - [Gateway Selection](#gateway-selection-the-one-sentence-version)
  - [Step 1: Install Istio (install only the istiod controller)](#step-1-install-istio-in-practice-install-only-the-istiod-controller-pure-gateway-no-mesh-dont-touch-doks-crds)
  - [Step 2: Create an Istio Gateway](#step-2-create-an-istio-gateway)
    - [① Using llm-d's recipe](#①-using-llm-ds-recipe-mediumgateway-istio)
    - [② Create](#②-create)
    - [③ Observe](#③-observe)
  - [Step 3: Deploy IPP](#step-3-deploy-ipp-the-core-of-multi-model-routing)
  - [Step 4: Model Mapping ConfigMap (IPP's registry)](#step-4-model-mapping-configmap-the-registry-for-ipp-register-with-ipp-which-models-it-knows-one-per-model)
  - [Step 5: Deploy vLLM Model Servers](#step-5-deploy-vllm-model-servers-the-pods-themselves-still-unowned-at-this-point-joining-a-pool-is-step-6)
  - [Step 6: Create InferencePool (enclose Model Servers + attach EPP)](#step-6-create-inferencepool-enclose-model-servers--attach-epp)
  - [Step 7: HTTPRoute (per-pool routing rules)](#step-7-httproute-the-gateways-per-pool-routing-rules-one-per-pool-header-match--which-pool)
  - [Step 8: Verification](#step-8-verification)
    - [Observability: vLLM Metrics Collection (PodMonitor)](#observability-vllm-metrics-collection-podmonitor)
    - [Load Test: traffic-generator.py](#load-test-traffic-generatorpy)
  - [Cleanup](#cleanup)

**Prerequisite: DOKS 1.37+ requires explicitly enabling the GPU device plugin (pitfall encountered 2026-12-08)**

Starting with DOKS 1.37, the GPU device plugin is **no longer installed by default**.
The MI325X node has the `amd.com/gpu=1` label and taint,
but `allocatable` has no `amd.com/gpu` resource → a Pod requesting a GPU gets Insufficient → Pending.
Fix (one command):

```bash
doctl kubernetes cluster update rs-nyc2-solutions --enable-amd-gpu-device-plugin
# → Automatically deploys the amd-gpu-device-plugin DaemonSet on GPU nodes
# Verify:
kubectl get ds -n kube-system | grep amd-gpu-device-plugin     # Desired=1 Ready=1
kubectl get node rs-mi325x-pool-3tyz3m -o json | python3 -c "
import json,sys; a=json.load(sys.stdin)['status']['allocatable']
print('amd.com/gpu:', a.get('amd.com/gpu', 'NOT AVAILABLE'))"
```

**Progress**

- [x] Experiment 1: Gateway mode (multi-model routing; final selection: Istio pure Gateway without Mesh,
      decision process in llmd-arch.md 2.4.4)
      - [x] Step 1: Install Istio (reinstall: istiod only, no default ingressgateway, coexists with Cilium ✅)
      - [x] Step 2: Create Istio Gateway (medium1-inference-gateway; PROGRAMMED=True; dedicated Envoy Pod
            Running; standalone NodePort Service 30080 externally reachable, HTTP 404 = listening as expected)
      - [x] Step 3: Deploy IPP (payload-processor 1/1 Running; gRPC ext-proc :9004)
      - [x] Step 4: Model mapping ConfigMaps ×2 (IPP reconcile logs confirm both models discovered)
      - [x] Step 5: Deploy two model servers (heterogeneous: 2×Qwen3-8B on H100 + 1×Qwen3-32B on MI325X,
            3/3 Running; AMD device plugin pitfall resolved — see the prerequisite section at the top of this document)
      - [x] Step 6: Create InferencePools ×2 (enclose Model Servers + attach EPP, Router Gateway chart)
            Monitoring for EPP enabled afterwards via helm upgrade + monitoring.enabled, three gotchas: 401 auth /
            secretName collision / 4 cores wouldn't fit — see Step 6; both Router panels up
      - [x] Step 7: HTTPRoutes ×2 (split into pools by X-Gateway-Base-Model-Name header)
      - [x] Step 8: Full verification (verify-gateway.sh actual run, 8/8 passed: both models responding + mixed traffic 6/6 routed correctly)
      - [x] Observability: vllm-medium1 PodMonitor (all 3 targets up, decode role automatically covers new pools)
      - [x] Load test: traffic-generator.py (30s/8 concurrency: 412 requests, 0 errors, 0 routing errors, ≈13.3 req/s)
      - [x] Gateway rename: llm-d-inference-gateway → medium1-inference-gateway (2026-12-08)
            Gotcha: IPP's --set inferenceGateway.name must be changed too — otherwise the Envoy under the new Gateway
            does not call IPP → no routing header → 404; recovered after reinstalling IPP (helm upgrade)

**Cluster State Snapshot (2026-12-07, before Experiment 1 deployment)**

(Diff after Experiment 1 deployment: llm-d-medium1 ns has 7 new Pods / 2 Pools / 2 releases;
the monitoring stack's 43 dashboards include AMD; GPU nodes are now occupied by the two models.)

| Node pool | Size | Count | Status |
|---|---|---|---|
| rs-cpu-pool | s-4vcpu-16gb (4 vCPU/16GB) | 3 | all Ready |
| rs-h100-pool | gpu-h100x1-80gb (single H100) | 3 | all Ready |
| rs-h200-pool | gpu-h200x1-141gb (single H200) | **0** | **empty pool** (nodes reclaimed) |
| rs-mi325x-pool | gpu-mi325x1-256gb (single MI325X) | 1 | Ready (created 2026-12-07; taint `amd.com/gpu`, label gpu-brand=amd/gpu-model=mi325x) |

**Current business/platform resources**

| Category | Status |
|---|---|
| llm-d experiment resources | all deleted (Router/vLLM/NodePort/PVC — see basic1.md cleanup record) |
| Retained | Secret llm-d-hf-token, PodMonitor qwen3b-vllm/nvidia-dcgm, GAIE CRD |
| Monitoring stack | 10 Pods all Running (Prometheus+Grafana+NFS persistence; dashboards now 43, see monitoring.md) |
| default ns | h100-server (dev Pod, mounts NFS workspace) |
| GPU nodes | all idle (vLLM deleted, DCGM util 0%) |

**H200 pool note**: the node pool is retained but with 0 nodes — restore anytime with one `--count 1` command
(`doctl kubernetes cluster node-pool update rs-nyc2-solutions rs-h200-pool --count 1`).

**MI325X node** (2026-12-07):
```bash
doctl kubernetes cluster node-pool create rs-nyc2-solutions \
  --name rs-mi325x-pool --size gpu-mi325x1-256gb --count 1
```
Key properties: taint `amd.com/gpu:NoSchedule` (the AMD-style toleration uses this, parallel to H100's
nvidia.com/gpu); label `gpu-brand=amd` + `gpu-model=mi325x` (for nodeSelector);
`amd.com/gpu=1` device resource ready; DOKS ships amd-device-metrics-exporter (AMD GPU observability bridge).
Purpose: P/D disaggregation candidate (256GB VRAM suits the decode role, others.md Experiment 7).

---

# Experiment 1: Gateway Mode (Multi-Model Routing)

> Official references: docs/infrastructure/gateway/ (gateway access) + guides/multi-model-routing/ (multi-model routing)
> Goal: one Gateway entry point serving **two models, Qwen3-8B + Qwen3-32B (or others)**, automatically
> split into pools by the request's `model` field — two-level decision: Gateway (pick the model pool) → EPP (pick the Pod within the pool).

## Architecture

The architecture has been split out separately: **llmd-arch.md** (full request path, the two ext_proc
calls side by side, the three components' division of labor, ext_proc "sees" vs "carries", the problems IPP solves).

## Prerequisites (cross-checked against basic1.md cleanup record)

| Item | Status | Action |
|---|---|---|
| Gateway API standard CRDs | DOKS pre-installs v1.6.1 | **Istio 1.29's official baseline is exactly v1.6.1 — leave it alone, no upgrade needed** |
| GAIE InferencePool CRD | v1.6.2 installed | No action needed |
| llm-d experiment resources | Deleted (Router/vLLM/NodePort/PVC) | All recreated fresh for this experiment |
| hf-cache PV | Released (NFS weights intact) | apply the PVC to rebind and reuse |
| Secret llm-d-hf-token | Retained | vLLM references it directly when recreated |
| vllm-podmonitor | Retained | selector qwen3b still applies |
| Monitoring stack + dashboards | all Running | Leave untouched |

## Gateway Selection (the one-sentence version)

**Istio pure Gateway (no Mesh)**. The full decision process (four rounds of investigation across
Cilium/agentgateway/EnvoyAI/Istio, CEL investigation, CRD clarification) is in **llmd-arch.md 2.4.4**.

## Step 1: Install Istio (in practice, install only the istiod controller; pure Gateway, no Mesh, don't touch DOKS CRDs)

**"Installing Istio" actually means installing istiod — Istio's controller (control plane)**; this step produces exactly one Pod:

- What it does: watches K8s objects (Gateway/HTTPRoute/InferencePool…) → translates them into Envoy configuration → pushes via xDS
- What it does not do: carry no traffic, install no proxy Pods, inject no sidecars — the data-plane Envoy is
  triggered by the Gateway declaration in Step 2, at which point istiod spins up the dedicated Deployment

In other words, Step 1 installs the "translator"; the "courier" (Envoy) only appears in Step 2.

```bash
# Gateway API CRDs: DOKS pre-installs v1.6.1 = Istio 1.29's official baseline version, no upgrade needed
# GAIE InferencePool CRD: we have v1.6.2 installed, backward compatible with the v1.0.1 Istio uses
# → zero CRD operations

ISTIO_VERSION=1.29.2
curl -L https://istio.io/downloadIstio | ISTIO_VERSION=${ISTIO_VERSION} sh -
export PATH="$PWD/istio-${ISTIO_VERSION}/bin:$PATH"

# Each of the two --set flags handles one thing:
#   ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true
#     → lets istiod recognize InferencePool as a backendRef → enables calling EPP for ext_proc smart scheduling
#     → without it = same as Cilium: HTTPRoute→InferencePool spins idle (500)
#   components.ingressGateways[0].enabled=false
#     → skips the istio-ingressgateway Deployment istioctl installs by default (an idle Pod)
#     → our Gateway declaration will use infrastructure.parametersRef to trigger creating a dedicated proxy instance,
#       the default proxy goes unused → don't install it (saves ~200MB of memory)
istioctl install -y \
  --set values.pilot.env.ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true \
  --set components.ingressGateways[0].enabled=false

# Verify: istiod Running (only 1 Pod, no sidecars installed, nothing joins the mesh)
kubectl get pods -n istio-system

# Confirm no namespace is labeled for injection (belt and braces)
kubectl get ns --no-headers | awk '{print $1}' | xargs -I{} kubectl get ns {} -o jsonpath='{.metadata.labels.istio-injection}' 2>/dev/null | sort -u
```

**Step 1 verification results (2026-12-08 reinstall, verified in practice)**:

```
NAME                      READY   STATUS    RESTARTS   AGE
istiod-77c7f746b9-6z7rf   1/1     Running   0          11s    ← only istiod, no default gateway

GatewayClass:
cilium         io.cilium/gateway-controller   True   9d    ← pre-existing on DOKS, unaffected
istio          istio.io/gateway-controller    True   8s    ← newly installed, llm-d uses this one
istio-remote   istio.io/unmanaged-gateway     True   8s    ← placeholder auto-registered by Istio
```

- **Sidecar injection**: ✅ zero namespaces labeled (vLLM/EPP Pods unaffected)
- **Cilium coexistence**: ✅ GatewayClass `cilium` ACCEPTED unchanged, CNI normal
- **Monitoring stack**: ✅ 11 Pods all Running
- **No default ingressgateway** (skipped with `enabled=false`) — the Gateway declaration will trigger creating the dedicated proxy Pod

## Step 2: Create an Istio Gateway

**Gateway is a generic Gateway API object, not Istio-specific** — it becomes an "Istio Gateway"
because the recipe's istio patch sets `gatewayClassName` to `istio`; switch to a different
gatewayClassName and it becomes a different gateway, with no change to the declaration itself (selection is swappable, see llmd-arch.md 2.4.4).

### ① Using llm-d's recipe (medium/gateway-istio/)

Copied from the official llm-d recipe (`llm-d/guides/recipes/gateway/`, release-1.0):

- `base/`: the Gateway declaration skeleton, implementation-agnostic (port 80, allows routes, parametersRef)
- `istio/`: Istio patch (`gatewayClassName=istio`, enables GAIE ext_proc) + ConfigMap (infrastructure parameters)
- The source directory also has agentgateway/envoy-ai-gateway/kgateway overlays — the same base paired with different patches

Only two changes: Gateway name → `medium1-inference-gateway` (originally `llm-d-inference-gateway`,
hardcoded in base/gateway.yaml, replaced throughout the file); did not copy `telemetry.yaml` (optional debug telemetry).

### ② Create

```bash
export NAMESPACE=llm-d-medium1     # this experiment's namespace (must be exported in every shell)

kubectl kustomize medium/gateway-istio/istio    # optional: preview the rendered result (base + patch merged)
kubectl apply -k medium/gateway-istio/istio -n llm-d-medium1
# → gateway/medium1-inference-gateway + configmap/medium1-inference-gateway created (only these 2 objects)
```

The name `medium1-inference-gateway` is hardcoded in the recipe (not in the command); all resource names derive from it.

The translation chain after apply (done automatically by istiod — precisely the controller installed in Step 1 at work):

```
apply writes to etcd → istiod watches the Gateway →
  ① reads the ConfigMap via parametersRef, creates the dedicated Envoy Deployment + Service
  ② xDS pushes the Envoy configuration to that Pod → listens on :80 → PROGRAMMED=True
```

Envoy never reads K8s objects — it only receives the configuration istiod pushes. Declaration → translation → execution.

### ③ Observe

```bash
kubectl get gateway medium1-inference-gateway -n ${NAMESPACE}   # PROGRAMMED=True means ready
kubectl get all -n ${NAMESPACE}    # dedicated proxy Pod Running + Service (ClusterIP)
```

Verified in practice (2026-12-08): PROGRAMMED=True; address medium1-inference-gateway-istio.llm-d-medium1.svc.cluster.local;
Pod medium1-inference-gateway-istio-54445dd869-pblmm 1/1 Running.

**External exposure** (recipe default is ClusterIP): create a standalone NodePort Service (`medium/gateway-nodeport-svc.yaml`,
uses the label selector istiod stamps to select the Gateway Pod, NodePort 30080):

```bash
kubectl apply -f medium/gateway-nodeport-svc.yaml -n ${NAMESPACE}
curl -s -m 5 http://162.243.66.67:30080/ -o /dev/null -w "%{http_code}\n"   # 404 = listening as expected (no routes = expected)
```

Gotcha: patching the existing Service gets reverted by istiod's reconcile; editing the ConfigMap intrudes on the recipe —
a standalone Service is the cleanest (uninstall deletes only llm-d-gateway-np, zero intrusion into the recipe).

**How the Gateway relates to the Pod, and the proxy deployment model (parametersRef dedicated instance)**: the mechanism notes have been moved into
the material annotations — `medium/gateway-istio/base/gateway.yaml` (deployment model + ownerRef reclamation chain),
`medium/gateway-nodeport-svc.yaml` (why the label selector is reliable). Key point: the linkage relies on
ownerRef + label, not on the name.

## Step 3: Deploy IPP (the core of multi-model routing)

```bash
git clone https://github.com/llm-d/llm-d-inference-payload-processor.git /tmp/ipp
helm install ipp /tmp/ipp/config/charts/payload-processor \
    --set provider.name=istio \
    --set inferenceGateway.name=medium1-inference-gateway \
    -n ${NAMESPACE}
kubectl get pods -n ${NAMESPACE} -l app=payload-processor    # Running
```

**What `--set inferenceGateway.name` does**: it does not configure the Gateway; it makes the chart render an
EnvoyFilter (targetRef pointing at that Gateway, injecting an ext_proc pointing at IPP into its HTTP filter chain).
Only after istiod translates it will Envoy call IPP — if the name doesn't match, the filter never attaches → 404 (pitfall encountered).

**What "istiod translates" concretely means** (reads go through etcd, writes do not go through etcd):

```
Read:   istiod watches K8s objects via the API Server (Gateway/EnvoyFilter/HTTPRoute…, stored in etcd)
Translate: istiod translates the declarations into native Envoy configuration in memory
        (EnvoyFilter "insert an ext_proc" → Envoy's HTTP filter chain configuration)
Push:   xDS gRPC long connection pushes directly into the Envoy Pod's runtime memory
        — nothing is written back to etcd, no K8s object is modified
```

That's why Envoy's runtime configuration does not live in K8s (searching the Deployment YAML for ext_proc configuration
finds nothing for exactly this reason) — the objects you apply are only "declarations of intent"; the configuration in
Envoy's memory is the translation product, and istiod is its sole writer.

## Step 4: Model Mapping ConfigMap (the registry for IPP — register with IPP which models it knows, one per model)

These ConfigMaps are **read only by IPP** (it watches the `inference.llm-d.ai/ipp-managed=true` label
and collects them into an in-memory lookup table); Envoy/istiod/HTTPRoute are unaware of them — they only consume the headers IPP injects.
Only registered models get the routing header injected; unregistered ones → HTTPRoute doesn't match → 404.

Material finalized: `medium/model-mapping-configmaps.yaml` (ConfigMaps for both models + full annotations).

```bash
kubectl apply -f medium/model-mapping-configmaps.yaml -n ${NAMESPACE}

# Verify: IPP discovers the models (reconcile logs)
kubectl get cm -l inference.llm-d.ai/ipp-managed=true -n ${NAMESPACE}
kubectl logs -n ${NAMESPACE} -l app=payload-processor | grep Reconciling | tail
```

**Step 4 verification results (verified in practice 2026-12-08)**:
- Both ConfigMaps created (qwen3-8b-model-mapping, qwen3-32b-model-mapping)
- IPP reconcile logs confirm both models discovered
- Gotcha: `kubectl apply -f` without `-n ${NAMESPACE}` → landed in the default ns, had to delete and recreate

## Step 5: Deploy vLLM Model Servers (the Pods themselves, still "unowned" at this point — joining a pool is Step 6's business)

| Model | Pool label | GPU | Replicas | Image |
|---|---|---|---|---|
| Qwen3-8B | `gw-qwen3-8b` | 1×H100 (TP=1) | 2 | vllm-openai (NVIDIA) |
| Qwen3-32B | `gw-qwen3-32b` | 1×MI325 (TP=1, 256GB is plenty for 32B) | 1 | vllm-openai-rocm (AMD) |

Material finalized: `medium/qwen3-8b-h100/` and `medium/qwen3-32b-mi325/` (one kustomize
overlay each, dry run verified: model names/labels/GPU types/replica counts all correct; 32B's image automatically
switched to vllm-openai-rocm, GPU resource amd.com/gpu).

Prerequisites (one-time):

```bash
# 1) Copy the HF Secret into the new ns
kubectl get secret llm-d-hf-token -n llm-d-basic1 -o yaml | \
  sed 's/namespace: llm-d-basic1/namespace: llm-d-medium1/' | kubectl apply -f -

# 2) Restore the hf-cache PV from Released to Available (clear claimRef)
kubectl patch pv hf-cache-nfs-pv --type=json -p '[{"op":"remove","path":"/spec/claimRef"}]'

# 3) New PVC (reuses the same NFS weights cache)
cat <<'EOF' | kubectl apply -f -
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: hf-cache
  namespace: llm-d-medium1
spec:
  accessModes: [ReadWriteOnce]
  resources: {requests: {storage: 30Gi}}
  storageClassName: prometheus-nfs
EOF
```

Deploy + verify:

```bash
# 4) Dry-run rendering (verify model/GPU/label/replicas for each)
kubectl kustomize medium/qwen3-8b-h100   | grep -E "Qwen|gpu:|replicas"
kubectl kustomize medium/qwen3-32b-mi325 | grep -E "Qwen|gpu:|replicas"

# 5) Deploy
kubectl apply -n ${NAMESPACE} -k medium/qwen3-8b-h100
kubectl apply -n ${NAMESPACE} -k medium/qwen3-32b-mi325

# 6) Wait for readiness (8B in the H100 pool, 32B in the MI325 pool)
kubectl get pods -n ${NAMESPACE} -o wide
```

## Step 6: Create InferencePool (enclose Model Servers + attach EPP)

**InferencePool concept**: it is not "an entity added on top of Router + Model Server", it is a
**lightweight reference card** — containing no compute capacity itself:

```
InferencePool (CRD object)
├── selector: llm-d.ai/guide=gw-qwen3-8b     ← which vLLM Pods count as mine (the Step 5 Model Servers)
└── endpointPickerRef → EPP              ← who schedules for me (the EPP installed by this step's chart)
```

In one sentence: **InferencePool = a selector that encloses Model Servers + a ref pointing at EPP**.
(Note the phrasing: don't write `Pool = Model Server + EPP` — the equals sign implies "composed of the two",
when in fact all three are independent objects; deleting the Pool does not affect vLLM/EPP.)

Capacity lives in the Model Servers, scheduling lives in EPP, and the pool object only **binds the two together
and exposes them for Gateway API consumption** (the HTTPRoute's backendRef points at it). Delete the Pool
object and the vLLM Pods keep running — traffic just stops being routed to them. "Joining the pool" holds when
the labels match: the labels stamped in Step 5 = the Pool's selector.

**Step 5 only created the vLLM Pods ("unowned"); this step is what makes them "join a pool"**: the Router Gateway chart
installs two things — the InferencePool (the card above) + EPP (that pool's scheduler Deployment).
The pool name equals the helm release name (gw-qwen3-8b / gw-qwen3-32b).

```bash
export NAMESPACE=llm-d-medium1
export ROUTER_GATEWAY_CHART=oci://ghcr.io/llm-d/charts/llm-d-router-gateway
export ROUTER_CHART_VERSION=v1.0.0

# ── Pool 1: Qwen3-8B (selects the vLLM Pods on the 2×H100) ──
helm install gw-qwen3-8b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-8b" \
  --set httpRoute.create=false \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}

# ── Pool 2: Qwen3-32B (selects the vLLM Pod on MI325X; only the selector differs) ──
helm install gw-qwen3-32b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-32b" \
  --set httpRoute.create=false \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}
```

Each of the three --set flags handles one thing:
- `provider.name=istio`: renders the Istio-specific piece (DestinationRule, connection parameters between EPP and Envoy)
- `router.modelServers.matchLabels.llm-d\.ai/guide=<pool name>`: **the InferencePool's selector** — who joins the pool (the `\.` escape is because the label key contains a dot)
- `httpRoute.create=false`: don't want the chart's self-created catch-all route (in Step 7 we route manually by model header; the two would conflict)

**The helm upgrade that enabled monitoring after the fact** (done 2026-12-08 — the initial install missed the monitoring toggle, Router dashboard completely empty):

Discovery chain: llm-d Router Dashboard empty → checked Prometheus, no EPP target → the Gateway-flavor chart
defaults to `router.monitoring.prometheus.enabled=false` (the standalone flavor has a monitoring toggle,
the Gateway flavor omits it — nobody scrapes EPP metrics). The fix couldn't use a hand-written PodMonitor: EPP's /metrics
enforces authentication (401, TokenReview + RBAC verification); only the chart's auth mechanism gets through.

```bash
# ── Pool 1: Qwen3-8B ──
helm upgrade gw-qwen3-8b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-8b" \
  --set httpRoute.create=false \
  --set router.monitoring.prometheus.enabled=true \
  --set router.monitoring.prometheus.auth.secretName=gw-qwen3-8b-metrics-reader \
  --set router.epp.resources.requests.cpu=2 \
  --set router.epp.resources.requests.memory=2Gi \
  --set router.epp.resources.limits.memory=4Gi \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}

# ── Pool 2: Qwen3-32B (selector/secretName switched to 32b, everything else identical) ──
helm upgrade gw-qwen3-32b ${ROUTER_GATEWAY_CHART} \
  -f llm-d/guides/recipes/router/base.values.yaml \
  -f llm-d/guides/optimized-baseline/router/optimized-baseline.values.yaml \
  --set provider.name=istio \
  --set "router.modelServers.matchLabels.llm-d\.ai/guide=gw-qwen3-32b" \
  --set httpRoute.create=false \
  --set router.monitoring.prometheus.enabled=true \
  --set router.monitoring.prometheus.auth.secretName=gw-qwen3-32b-metrics-reader \
  --set router.epp.resources.requests.cpu=2 \
  --set router.epp.resources.requests.memory=2Gi \
  --set router.epp.resources.limits.memory=4Gi \
  -n ${NAMESPACE} --version ${ROUTER_CHART_VERSION}
```

Each of the three new --set flags handles one thing:
- `router.monitoring.prometheus.enabled=true`: the chart automatically creates a three-piece set — ServiceMonitor
  (port http-metrics/9090, with Bearer auth) + SA token Secret + cluster-level RBAC
  (EPP's auth relies on this set; a hand-written PodMonitor can't get past the 401)
- `router.monitoring.prometheus.auth.secretName=<pool name>-metrics-reader`: the token Secret
  name. **Two releases in the same ns, must be specified explicitly** — without it, both use the chart's hardcoded default name
  `inference-gateway-sa-metrics-reader-secret`, and the second release's attempt to create a Secret with the same name
  is rejected by Helm's ownership check (pitfall verified in practice: error `meta.helm.sh/release-name must equal
  "gw-qwen3-32b": current value is "gw-qwen3-8b"` → upgrade fails).
  The rule only requires unique names (renaming just one pool would also work); **specifying for both pools** was a choice
  of symmetric naming `<pool name>-metrics-reader` — ownership is obvious at a glance, and a third pool copies the pattern. By contrast: basic1's single release
  worked fine without this line — the default name doesn't collide, and the whole chain (create Secret → ServiceMonitor references it →
  Prometheus scrapes with the token) is fully automatic and invisible
- `router.epp.resources.requests.cpu=2 / memory=2Gi`: **must be lowered** — optimized-baseline
  gives EPP 4 cores, which the CPU pool can no longer fit → the new EPP Pod goes Pending (gotcha: the upgrade's rolling
  deletion removed the old Pod and it couldn't be scheduled back); EPP is just a scheduler, 2 cores is plenty

Gotcha note: when upgrading, the `\.` in the label key must be quoted as a whole (`"router...llm-d\.ai/guide=..."`
) — written bare, bash eats the backslash and the key parses as `llm-d` → InferencePool validation fails.

**Upgrade verification**: after upgrading, wait for the operator to reconcile (~1 minute); the Prometheus targets show
`gw-qwen3-8b-epp`/`gw-qwen3-32b-epp` both up (note the job name is the Service name, not the
serviceMonitor path); each EPP emits ~260 metric families, and the Router dashboard has data.

Artifact check (the two extra token Secrets in the ns, each owned by its own release, ServiceMonitor references by name):

```
$ kubectl -n llm-d-medium1 get secret
gw-qwen3-32b-metrics-reader   kubernetes.io/service-account-token   3   26m
gw-qwen3-8b-metrics-reader    kubernetes.io/service-account-token   3   26m
```

(The experimental Secret `epp-metrics-token` hand-created during troubleshooting has been deleted — an orphan
resource not managed by the chart, which helm uninstall does not reclaim and which must be cleaned up manually.)

**Install verification**:

```bash
kubectl get inferencepool -n ${NAMESPACE}
# gw-qwen3-8b / gw-qwen3-32b, endpointPickerRef pointing at their respective EPP
helm ls -n ${NAMESPACE}    # two releases: llm-d-router-gateway-v1.0.0
```

## Step 7: HTTPRoute (the Gateway's per-pool routing rules, one per pool: header match → which pool)

Configure routing rules for the **Gateway (Envoy)** — istiod translates them into the Envoy routing table; the pools themselves are unaware.
One per pool, in one-to-one correspondence with Step 6's pools:

| HTTPRoute | Matching header (injected by IPP) | backendRef (Step 6's pool) |
|---|---|---|
| qwen3-8b-route | `X-Gateway-Base-Model-Name: Qwen/Qwen3-8B` | InferencePool gw-qwen3-8b |
| qwen3-32b-route | `X-Gateway-Base-Model-Name: Qwen/Qwen3-32B` | InferencePool gw-qwen3-32b |

**How the HTTPRoute wires EPP into the Gateway** — it is the "trigger"; the actual wiring is done by istiod
during translation by following a three-level reference chain:

```
HTTPRoute (this step)
  └── backendRef: InferencePool gw-qwen3-8b (Step 6)
        └── endpointPickerRef → EPP
              ↑ when istiod translates the HTTPRoute, it follows this chain to wire EPP in as that route's ext_proc ② target
```

- There is no EPP inside the HTTPRoute — "who schedules this pool" lives in the Pool object's `endpointPickerRef`
- The wiring relies on Step 1's `ENABLE_GATEWAY_API_INFERENCE_EXTENSION` (the GAIE mechanism): istiod
  understands "backendRef is an InferencePool", and while translating the route it also inserts the ext_proc pointing at EPP
- Without this HTTPRoute, EPP stays isolated (the root cause of Cilium's idle 500: it doesn't understand InferencePool
  → can't translate a route → EPP never gets wired in); ext_proc ① (IPP) is unaffected — that wire was
  built by Step 3's EnvoyFilter and has nothing to do with the HTTPRoute

Material finalized: `medium/httproutes.yaml` (complete YAML for both routes, with annotations on the key lines:
parentRef attaches to the Gateway, headers are injected by IPP, `group: inference.networking.k8s.io`
is the GAIE extension required to use InferencePool as a backend). The two differ only in the header value and pool name.

```bash
kubectl apply -f medium/httproutes.yaml -n ${NAMESPACE}
kubectl get httproute -n ${NAMESPACE}     # both Accepted=True
```

## Step 8: Verification

Verification has been finalized as a script: **`medium/verify-gateway.sh`** (run directly on the NUC) —
A cluster state (Gateway PROGRAMMED / 7 Pods Running / 2 Pools / 2 Routes Accepted)
+ B external API (/v1/models 404 expected, both models respond individually, mixed traffic of 6 requests all routed correctly), item by item with ✅/❌.

```bash
bash medium/verify-gateway.sh            # everything (cluster + external API)
bash medium/verify-gateway.sh --ext-only # external API only (skips kubectl)
```

Extra items not covered by the script:

```bash
export GATEWAY_URL="http://162.243.66.67:30080"
export NAMESPACE=llm-d-medium1

# OpenAI SDK compatibility (Qwen3 with thinking mode off, otherwise max_tokens gets eaten by thinking and content is None)
python3 -c "
from openai import OpenAI
client = OpenAI(base_url='${GATEWAY_URL}/v1', api_key='none')
resp = client.chat.completions.create(
    model='Qwen/Qwen3-8B', messages=[{'role':'user','content':'Hello'}], max_tokens=50,
    extra_body={'chat_template_kwargs': {'enable_thinking': False}})
print('model:', resp.model, '| content:', resp.choices[0].message.content[:30])"

# EPP load distribution (are the 8B two replicas balanced)
for p in $(kubectl get pods -n ${NAMESPACE} -l llm-d.ai/guide=gw-qwen3-8b -o name); do
  echo "$p: $(kubectl logs -n ${NAMESPACE} $p | grep -c 'POST /v1/chat/completions') requests"
done

# Troubleshooting entry points:
#   IPP logs (header injection): kubectl logs -n ${NAMESPACE} -l app=payload-processor --tail=20
#   EPP logs (pool membership): kubectl logs -n ${NAMESPACE} deploy/<pool>-epp --tail=20
#   HTTPRoute status: kubectl describe httproute <name> -n ${NAMESPACE}
#   Gateway status: kubectl describe gateway medium1-inference-gateway -n ${NAMESPACE}
```

### Results (2026-12-08, verify-gateway.sh actual run)

```
8 passed / 0 failed 🎉
Gateway PROGRAMMED; 7/7 Pods Running; 2 Pools; 2 Routes Accepted
Qwen3-8B → Tongyi Qianwen (H100 pool); Qwen3-32B → Tongyi Qianwen (MI325X pool)
Mixed traffic 6 requests: 6/6 all correct; GET /v1/models: 404 (expected)
(Earlier manual testing also found: EPP distribution 8B two replicas 4/2 balanced; 32B single replica 5 requests)
```

### Observability: vLLM Metrics Collection (PodMonitor)

The old `qwen3b-vllm` PodMonitor only covers basic1 — medium1's 3 vLLM Pods need a
new collection rule (material: `medium/targets/vllm-podmonitor-medium1.yaml`):

```bash
kubectl apply -f medium/targets/vllm-podmonitor-medium1.yaml
```

- The selector uses `llm-d.ai/role: decode` (not a pool-by-name selection) — add a third pool later and
  the new vLLM Pods are collected automatically, no changes needed
- Port `modelserver`/`/metrics`, 15s interval; label `release: promstack` aligned with the operator
- Verified (queried via the Prometheus API): all 3 targets up (8B×2 + 32B×1),
  `vllm:num_requests_running` already ingested; DCGM (H100 GPU) 3 targets' existing coverage unchanged
- On the Grafana llm-d vLLM dashboard, switch the filter to `llm-d-medium1` to see both pools' metrics

### Load Test: traffic-generator.py

Continuously drive heavy traffic to both models (material: `medium/traffic-generator.py`, run directly on the NUC):

```bash
python3 medium/traffic-generator.py                  # 8 concurrency split evenly between the two models, 60s
python3 medium/traffic-generator.py -c 16 -d 300     # load for 5 minutes
python3 medium/traffic-generator.py -m 8b            # hit 8B only (8b/32b/both)
```

- Each thread loops sending requests; random prompts, Qwen3 with thinking mode off, max_tokens=60
- **Per-request routing check** (response model field vs request) — wrong_route counted separately,
  the load test doubles as a Gateway correctness check
- Prints ok/err, P50, live throughput every 5s; Ctrl+C to stop → summary of P50/P95, tokens, req/s

**30s actual run** (8 concurrency): 412 requests, 0 errors, 0 routing errors, ≈13.3 req/s;
8B two replicas P50≈496ms, 32B single replica P50≈1162ms — the single replica saturates first, perfect for observing
the two pools' QPS/TTFT/KV cache differences and EPP balancing effect on the Grafana dashboards.

## Cleanup

```bash
# Delete in reverse dependency order (routes → pools+EPP/IPP → models → gateway itself → external exposure → storage)
kubectl delete -n ${NAMESPACE} httproute/qwen3-8b-route httproute/qwen3-32b-route
helm uninstall -n ${NAMESPACE} ipp gw-qwen3-8b gw-qwen3-32b   # IPP + 2×(EPP+InferencePool) + EnvoyFilter
kubectl delete -n ${NAMESPACE} deploy/gw-qwen3-8b-decode deploy/gw-qwen3-32b-decode
kubectl delete -n ${NAMESPACE} configmap -l inference.llm-d.ai/ipp-managed=true
kubectl delete -k medium/gateway-istio/istio -n ${NAMESPACE}  # Gateway + ConfigMap (istiod auto-reclaims the Envoy Deployment/Service)
kubectl delete -n ${NAMESPACE} svc llm-d-gateway-np pvc hf-cache
kubectl delete podmonitor vllm-medium1 -n monitoring   # the collection rule specific to medium1
# Istio is kept for subsequent experiments (or istioctl uninstall --purge -y && kubectl delete ns istio-system)
```
