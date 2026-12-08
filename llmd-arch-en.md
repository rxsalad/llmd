# llm-d Architecture (llmd-arch)

> English version of llmd-arch.md. Chinese original: llmd-arch.md.
> The llm-d architecture compendium, ordered as "foundations → modes & standards → Gateway mechanics in practice".
> For hands-on lab steps see medium1.md; for general concepts (deployment / scheduling algorithms / platform) see concepts.md.

## The Minimal Architecture Loop (two formulas, the outline of this document)

```
① Router = Envoy (data plane) + EPP (decision plane)
     Envoy is integrated (Standalone: packaged by llm-d, same Pod) or separated (Gateway: an independent
     Deployment installed by the gateway) — the data plane is always Envoy; only its ownership changes; EPP always belongs to llm-d

② InferencePool = assigns an EPP to a set of Model Servers, and registers the combination as a routable backend
     ① selector scopes a set of Model Servers (who belongs to me)
     ② endpointPickerRef designates one EPP (who schedules on my behalf)
     ③ exposed as a Gateway API backend (HTTPRoute's backendRef points to it)
```

① is the working pair (forwarding + decisions); ② is the **contract** between Router and gateway — without
item ③ of ②, Envoy does not even know these vLLM Pods exist. The three parts = the breakdown of ① (Part 1) →
Envoy's ownership change in ① and its standards basis (Part 2) → how ② and ③ land on the Gateway (Part 3).

**Table of contents**

- [Part 1: Router components & InferencePool](#part-1-router-components--inferencepool)
  - [2.1 Request path and role split](#21-request-path-and-role-split) · [2.2 The InferencePool registry](#22-the-inferencepool--association-registry) · [2.3 One pool = one model](#23-one-inferencepool--one-models-set-of-instances)
- [Part 2: Modes & standards](#part-2-modes--standards)
  - [2.4 Router's two modes](#24-routers-two-modes) · [2.4.0 GAIE and llm-d](#240-gaie-and-llm-d-standard-vs-implementation)
  - [ext_proc primer](#ext_proc-external-processing-primer) · [ext_proc three-layer analysis](#ext_procs-three-layer-analysis-who-defines-what) · [ext_proc essence: decoupling](#ext_procs-essence-decoupling-complex-logic-out-of-the-data-plane-engine)
  - [2.4.1 Control/forwarding separation (SDN analogy)](#241-control-and-forwarding-separation-llm-d--sdn-thinking-applied-to-inference-scheduling) · [2.4.1b Gateway ≠ Mesh](#241b-key-distinction-istio-gateway--istio-service-mesh)
  - [2.4.2 EPP-to-pool ratio](#242-epp-to-pool-ratio-one-dedicated-set-per-pool-11-vs-shared-epp-1n) · [2.4.3 EPP scaling](#243-epp-deployment-form-default-single-instance) · [2.4.4 Gateway selection](#244-gateway-implementation-selection-doks-hands-on-testing--four-round-elimination-final-decision-2026-12-07-08)
  - [2.4.5 Three components](#245-the-three-architecture-components-of-gateway-mode-ipp--epp--gateway)
- [Part 3: Gateway request path & component mechanics](#part-3-gateway-request-path--component-mechanics)
  - [Full request path](#full-request-path) · [Comparison of the two ext_proc external calls](#comparison-of-the-two-ext_proc-external-calls)
  - [How the two ext_proc calls get wired](#how-the-two-ext_proc-calls-get-wired) · [Division of labor among the three components](#division-of-labor-among-the-three-components)
  - [ext_proc's "seeing" vs "carrying"](#key-mechanism-ext_procs-seeing-vs-carrying) · [The problem IPP solves](#the-problem-ipp-solves)

# Part 1: Router components & InferencePool

> llm-d's core objects: the essence of the Router pair, the InferencePool association registry,
> the pool↔EPP binding resolution, one pool = one model. All later discussion (modes, gateways,
> scheduling) builds on this set of concepts.

<a id="s21"></a>
## 2.1 Request path and role split

**llm-d Router = the collective name for the Envoy + EPP pair** (not a single process) — **this holds in both modes**:

```
llm-d Router = Envoy (data plane, "move the traffic there") + EPP (decision plane, "decide who to move it to")
```

The difference is not in the formula, but in **Envoy's ownership**:

| | Data plane (Envoy) | Decision plane (EPP) |
|---|---|---|
| Standalone | **installed by llm-d** (packaged by the chart, same Pod) | installed by llm-d (same Pod) |
| Gateway | **installed by the gateway** (Istio deployment, independent Deployment) | installed by llm-d (independent Deployment) |

In both modes the data plane is Envoy — in Gateway mode llm-d's chart (llm-d-router-gateway)
installs only the EPP; Envoy is provided by the gateway ecosystem. So "installing the Router" in
Standalone produces a two-container Pod, while in Gateway it produces only an EPP Deployment —
the formula is unchanged, the ownership boundary moves.

The Standalone counterpart entity (lab one): the `basic1-epp` Deployment (one Pod, two
containers: envoy-proxy + epp) + the InferencePool/RBAC/ConfigMap accompaniments. When reading
the docs, "Router" maps to this Pod in the Standalone context, and to the EPP Deployment in the
Gateway context.

```
Client → Envoy (data plane, the only forwarder) → some vLLM Pod:8000
              │ sidecar ext-proc asks EPP: "send to whom?" → gets podIP
```

- **Envoy = data plane**: all request bytes pass through it (forwarding, connections, retries,
  observability); it does not know which Pod is chosen
- **EPP = control/decision plane**: Envoy asks it once per request (ext-proc — same-Pod localhost
  at microsecond scale (Standalone) or a network Service at millisecond scale (Gateway)); the EPP
  never touches the request body and does no forwarding; its decision is an O(1) lookup + scoring,
  traffic does not pass through it, so it is very light
- **Endpoint**: one endpoint = one vLLM Pod

The EPP learns about Pod state through three channels (it does not keep a full request ledger):
1. Kubernetes watch (Pod health/ready/Endpoint changes — the reason RBAC exists)
2. vLLM metrics (queue depth, KV cache usage, prefix cache hits)
3. Request characteristics (current prompt prefix + the known "which Pod holds which prefix" affinity map)

The EPP maintains "a real-time state view of each Pod + a prefix→Pod map"; it does not need to
persist complete requests.

<a id="s22"></a>
## 2.2 The InferencePool —— association registry

A CRD introduced by GAIE. It defines "a set of vLLM Pods serving the same model"; in essence it
is an **association registry**: it records "which decision maker ↔ which batch of Pods ↔ which
port" in one place (selector, targetPorts, endpointPickerRef).

- It records only associations, **not EPP working parameters** — the plugin chain lives in the
  ConfigMap (EndpointPickerConfig), runtime details in the Deployment; this layering means
  changing the scheduling policy does not touch the pool object
- Who uses it and when: written once at Helm install time; the EPP reads it at startup to claim
  its jurisdiction; at runtime, members are discovered via selector (Pods join/leave the pool
  automatically as they are added/removed); consumed indirectly by the EPP per request; the
  failureMode fallback basis when the EPP fails also comes from it
- Envoy never reads the InferencePool from beginning to end; in Gateway mode the Gateway
  implementation does read it (mounted as a backend)

**Pool ↔ EPP binding (endpointPickerRef = explicit reference + runtime claim)**.

**Where endpointPickerRef comes from — rendered by helm install, not written by the user**
(verified in basic1/medium1):

```
helm install <pool name> llm-d-router(-standalone/-gateway) ...
  → the chart templates render a batch of manifests (EPP Deployment/Service, RBAC, ConfigMap, InferencePool…)
  → among them the InferencePool template: selector uses the --set values (who joins the pool),
    endpointPickerRef is hardwired to point at this release's EPP Service (<pool name>-epp:9002, who schedules the pool)
  → committed to etcd → the EPP claims it at startup via reconcile
```

The user influences only two fields: **the pool name** (= the helm release name) and the
**selector** (`--set router.modelServers.matchLabels`); everything else (endpointPickerRef,
targetPorts 8000, failureMode) is a default decision of the chart templates — pool and EPP are
installed by the same chart, so the template "knows" to point at its own Service. Therefore this
object's YAML must be evidenced from the cluster's live state (`kubectl get inferencepool
-o yaml`); it is not a hand-written file but a product of helm rendering + cluster state
(snapshots stored in basic/yaml/, medium/yaml/). The same applies to medium1's two pools: two
releases each render one Pool, each pointing at its own EPP.

The actual YAML from lab one (basic1's pool, snapshot basic/yaml/inferencepool_basic1.yaml):

```yaml
spec:
  endpointPickerRef:
    kind: Service        # what is referenced is a Service, not a Pod/Deployment!
    name: basic1-epp
    port: {number: 9002} # the EPP's gRPC decision interface
    failureMode: FailOpen
```

Three-hop resolution (standard K8s service discovery in between):

```
InferencePool ─ ① Service basic1-epp:9002 ─ ② selector→EndpointSlice→Pod ─ ③ port 9002 = epp container
```

Benefit: EPP scaling/rebuild/IP changes never require editing the binding — the pool only ever
knows the Service name. The EPP's reverse claim: after startup it watches all InferencePools
(the purpose of the RBAC); whenever it finds a pool whose endpointPickerRef resolves back to the
Service behind itself, it claims "this pool's candidate set is mine to manage" — the moment the
binding takes effect is when the EPP first reconciles that pool, not at creation time.
Comparison of the three binding styles: pool→EPP uses a Service reference (decouples scaling);
pool→vLLM Pod uses label matching (loose coupling); Envoy→EPP uses a same-Pod sidecar (local
loopback).

**The two "find a Pod" paths (Envoy and EPP are completely different)**:

- **The EPP finds Pods via the InferencePool** — the pool is its "jurisdiction description":
  after claiming it at startup it gets ① the selector (member matching rule) ② targetPorts
  (target ports); the EPP then **watches Pods directly** to maintain a live candidate set (the
  `Pod added` events in the logs), it does not re-query the pool per request; per request it
  does prefix affinity + load scoring within the candidate set and returns one `podIP:8000`
- **Envoy is not on this chain** — its only information source is the EPP's ext-proc answer;
  it does not know the pool/selector/candidate set exists; the chain is
  `EPP ← pool(selector) → Pod`, and Envoy merely "listens for the answer"
- Detail: what the pool gives the EPP is a **matching rule**, not a member list — delete the
  pool object and the EPP loses its jurisdiction declaration (multi-pool attribution checks
  fail); in a single-pool scenario the candidate set can survive for a while, but semantically
  it is already "driving without a license"

**Each party's "contact point" (label matching ≠ object reference)**:

```
vLLM Pod ──label match──→ InferencePool ──endpointPickerRef──→ EPP (Service)
            ① llm-d.ai/guide=qwen3b           ② basic1-epp:9002
```

| Relationship | Via what | Type |
|---|---|---|
| vLLM Pod ↔ InferencePool | `llm-d.ai/guide` label match | label selector (loose coupling) |
| InferencePool ↔ EPP | `endpointPickerRef` | explicit object reference (strong binding) |
| Envoy ↔ EPP | same-Pod sidecar (Standalone) / Service:9002 (Gateway) | ext-proc call |

**Why llm-d.ai/guide is called "guide"**: from "Well-Lit Paths = Guides" — every validated
deployment recipe is a guide. The label's literal meaning is "deployed per which recipe"
(traceability/provenance); the guide's kustomize labels all artifacts uniformly; because a
recipe ≈ one model's deployment, it is **borrowed** as the pool-membership key. The benefit is
semantic reuse; the cost is that changing the identifier requires syncing both sides (Pod-side
kustomize labels + pool-side helm values). Mechanically it is just an ordinary label.

**Cardinality relationships** (reference direction: pool → EPP):

| Relationship | Allowed | Notes |
|---|---|---|
| 1 EPP ← N InferencePool | ✅ | multiple pools point to the same EPP; decisions are partitioned by the request's pool (multi-model shape) |
| 1 InferencePool → N EPP | ❌ | endpointPickerRef is single |
| N sets of "pool + its own EPP" | ✅ | fully isolated, one set of resources per EPP |

Practice: Standalone is one set per release (naturally 1:1); Gateway mode often shares an EPP
across pools (saves resources, global view vs. heavier decision plane, larger failure domain).

<a id="s23"></a>
## 2.3 One InferencePool = one model's set of instances

```
InferencePool (selector: llm-d.ai/guide=...)
    ├── vLLM Pod #1 (a complete independent instance)
    └── vLLM Pod #2 (a complete independent instance, unaware of each other)
```

Three "multiple" concepts (easily confused):

| Concept | What it splits | Who is responsible |
|---|---|---|
| Tensor Parallel (TP) | multiple GPUs inside one replica | vLLM |
| Multiple replicas | multiple instances of the same model, request-level selection | EPP |
| Multiple InferencePools | multiple different models; the request first picks a model | Gateway/HTTPRoute |

The multi-model request path is the same chain as Part 3's "full request path" (the EPP is a
sidecar advisor; request bytes always go through Envoy; for detailed steps and the diagram see
Part 3) — multi-model only adds one more branching dimension:

- **Fork ① (pick the pool)**: the model header injected by IPP matches the HTTPRoute → picks
  one of N pools
- **Fork ② (pick the Pod)**: that pool's EPP picks one among the pool's replicas
  (8B pool ×2 replicas, 32B pool ×1 replica — the replica count is decided by the pool,
  independent of routing)
- IPP/EPP/InferencePool are all off the data path; the trunk is always Client → Envoy → vLLM Pod

---

# Part 2: Modes & standards

> The trade-offs between the two modes, the GAIE standard vs. implementation, ext_proc in
> depth, control/forwarding separation, deployment forms, gateway selection. The 2.x numbering
> is the original numbering from when this was migrated out of concepts.md (external
> references follow it).

<a id="s24"></a>
## 2.4 Router's two modes

**Standalone Mode (independent mode)**

- Envoy + EPP in the same Deployment, with its own Service as the traffic entry; no dependency
  on any Gateway implementation
- Path: `Client → <name>-epp Service → Envoy → (sidecar asks EPP) → vLLM`
- Install: one chart (`llm-d-router-standalone`)
- Fits: learning/experiments/PoC, no Gateway implementation, simple single-model topology
- Limits: gateway-grade capabilities like TLS termination, multi-model distribution,
  auth/rate-limiting must be assembled by yourself

**Gateway Mode (gateway mode, recommended for production)**

- A Gateway implementation (Istio/agentgateway etc.) is the traffic entry; the EPP is its
  backend extension
- Path: `Client → Gateway (TLS/domain/routing) → (sidecar asks EPP) → vLLM`
- Install: Gateway implementation + Gateway API CRD + the `llm-d-router` chart
- Fits: production, multi-model routing (HTTPRoute splits pools by the `model` field), when
  standard gateway capabilities are needed

| | Standalone | Gateway |
|---|---|---|
| Traffic entry | Envoy (built-in) | Gateway API gateway |
| Deployment complexity | low (one chart) | medium (needs a gateway implementation) |
| Model-level routing | none | HTTPRoute distributes by model |
| Gateway capabilities (TLS/auth/rate-limiting) | assemble yourself | provided natively by the gateway |

**Common ground**: the EPP's core capabilities (prefix affinity, load-aware) are exactly the
same in both modes — the only difference is "where traffic enters from".

**Gateway mode's core requirement on the gateway** (added 2026-12-08 from Cilium hands-on
testing): the gateway proxy must **natively support the ext_proc gRPC protocol** — i.e., be able
to actively call the EPP's Service:9002, receive the "which Pod to send to" decision, and then
forward the request bytes to that Pod. Not all gateways support this:

| Gateway | How it's supported | Status |
|---|---|---|
| Istio | `ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true` | ✅ officially recommended |
| Cilium | `gatewayAPI.inferenceExtension.enabled=true` | ⚠️ supported since v1.20, but the DOKS managed version cannot enable the switch |
| agentgateway | native support | ✅ alternative |
| Plain Service routing | no EPP involved (no smart scheduling) | = not using llm-d |


**Why you neither bypass the EPP nor make the EPP a backendRef**: bypassing
(HTTPRoute→Service straight to vLLM) works but forfeits the core value — no prefix
affinity/load-aware = plain round-robin LB (lab two measured the hit-rate gain dropping to
zero). Making it a backendRef is even less possible: the EPP is a decision maker, not a
forwarder — it neither receives nor forwards request bytes, it only answers the proxy "which
Pod to send to"; making it a backendRef equals "leading the customer to the kitchen dispatcher
and asking him to serve the dishes". The data plane is always the gateway's proxy; the EPP only
advises on the side.

**The essential Standalone vs Gateway difference** (core insight):

| | Standalone | Gateway |
|---|---|---|
| Data plane (forwarding) | Envoy sidecar (bundled by the chart) | the gateway's proxy (Istio/agentgateway) |
| EPP location | same-Pod sidecar; ext_proc over localhost:9002 | independent Deployment; ext_proc over network Service:9002 |
| Install command | `ROUTER_STANDALONE_CHART` (packages both containers) | `ROUTER_GATEWAY_CHART` (installs only the EPP; the gateway provides the data plane) |
| The bridge between the two | natural same-Pod binding | **InferencePool** (endpointPickerRef tells the Gateway where the EPP is) |
| Requirement on the gateway | no gateway needed | **the gateway proxy must natively support the ext_proc protocol** (actively call the EPP's gRPC) |

## 2.4.0 GAIE and llm-d: standard vs. implementation

**GAIE's relation to Gateway API = an extension's relation to the base** (parent-child, not
independent and unrelated): Gateway API defines that HTTPRoute's backendRef can point to a
Service (standard routing); GAIE **adds a new backend type, InferencePool** — giving backendRef
one more option:

```
HTTPRoute.backendRef
  ├── Service          ← Gateway API standard (round-robin forwarding)
  └── InferencePool    ← added by GAIE (EPP smart selection)
        selector / targetPorts / endpointPickerRef / failureMode
```

> **★ The essence of the extension (this section's most important sentence)**:
> It turns the "backend" from **"a Service (no intelligence)"** into **"a pool + EPP (with intelligence)"**.
>
> **Dependency chain** (all three are indispensable):
> Without Gateway API there is no HTTPRoute — HTTPRoute is a Gateway API CRD;
> without HTTPRoute nothing references the InferencePool — a pool only has meaning once a
> backendRef points to it.

(GAIE repository: kubernetes-sigs/gateway-api-inference-extension — same community, a
subproject.)

**Gateway API itself supports multiple coexisting implementations** (analogous to the OCI
standard → Docker/containerd/Podman):

```
Gateway API standard
  ├── Cilium implementation   ← DOKS uses this one (gatewayClassName: cilium)
  ├── Istio implementation    ← first on GAIE's list (gatewayClassName: istio)
  ├── agentgateway            ← lightweight Rust (gatewayClassName: agentgateway)
  └── NGINX / Higress / ACK ...
```

Multiple implementations can be installed at once (their GatewayClasses coexist); each Gateway
uses `gatewayClassName` to specify who manages it; switching implementations means changing
only that one line. DOKS uses the Cilium implementation of Gateway API (automatically creates a
DO LB), covering standard routing ✅; but the inference extension layer (GAIE/InferencePool) is
Beta + DOKS cannot enable the switch ❌. DOKS officially supports custom GatewayClasses —
installing agentgateway/Istio is compliant and conflict-free.

> **★ Direction analysis (this section's second most important sentence)**:
> GAIE is a **Kubernetes community standard**; llm-d is its EPP implementation.
> The direction is not "GAIE serves llm-d", but **"llm-d implements the GAIE contract"** —
> llm-d is an implementer of the community standard, not its owner.

```
Standard (kubernetes-sigs upstream)          Implementation (downstream)
─────────────────────                        ─────────────────
GAIE contract:                               llm-d EPP (the main implementation of the decision plane)
  InferencePool CRD                            Istio/Cilium/agentgateway (gateway-side implementations)
  EPP protocol (ext_proc/gRPC)                 vLLM producer metrics (one of the data sources)
  routing semantics (prefix/load/SLO)
```

Analogy (parallel to the SDN one in 2.4.1):
- OpenFlow (standard) → OpenDaylight/ONOS (controller implementations) → various switches
  (gateway implementations)
- GAIE (standard) → llm-d EPP (the EPP implementation) → Istio/Cilium etc. (gateway
  implementations)

**Why you can swap gateways without swapping the EPP**: the EPP works per the GAIE standard
protocol, so any gateway that implements GAIE can talk to it. What the switches
(inferenceExtension / ENABLE_GATEWAY_API_INFERENCE_EXTENSION) do: make the gateway's config
translator ① recognize InferencePool → ② extract the EPP address from it → ③ inject an
ext_proc gRPC client into the Envoy config. gRPC itself needs no switch; what the switch adds
is **InferencePool awareness**.

This is why llm-d is called the "standards + ecosystem" route — no proprietary protocol; it
is an implementer of community standards.

## What GAIE concretely did: look at it in two layers

The sentence "HTTPRoute matches by header → picks an InferencePool" contains two contributors:

```
HTTPRoute matches by header   →   picks InferencePool
└──────┬──────┘  └────────┬────────┘
  Gateway API standard feature    the new backend type added by GAIE
  (header matching existed in v1)  (InferencePool as a backendRef option)
```

**GAIE's contribution = defining InferencePool as a new backend type for HTTPRoute**:
```
Without GAIE:
  HTTPRoute.backendRef → Service (the only option)
  → Envoy forwards to the Service → kube-proxy round-robins → no idea which Pod was picked

With GAIE:
  HTTPRoute.backendRef → InferencePool (newly added)
  → Envoy sees kind=InferencePool
  → reads spec.endpointPickerRef → finds the EPP Service:9002
  → ext_proc calls the EPP → EPP returns a podIP → Envoy forwards to that Pod
```

GAIE also defines the ext_proc communication protocol (how the Gateway asks the EPP and how the
EPP answers) — these two things together let "gateways like Istio" and "llm-d EPP" talk over a
standard protocol.

## Ownership of each component

| Component | Belongs to | Which layer |
|---|---|---|
| Gateway / HTTPRoute / header matching | Gateway API standard | K8s community (already in v1) |
| InferencePool + ext_proc communication protocol | **GAIE** (Gateway API Inference Extension) | GAIE standard |
| IPP (body → header translation) | llm-d ecosystem | multi-model routing component (not GAIE) |
| The EPP's concrete implementation | **llm-d** | the GAIE decision-side implementation |
| The gateway's concrete implementation | Istio / NGINX / agentgateway etc. | the GAIE forwarding-side implementation |

## ext_proc (External Processing) primer

In one sentence: **Envoy's "sidecar processor" protocol — lets an external process take part in
every request's handling, while the request bytes always go through Envoy.**

How it works:

```
Client ──request──→ Envoy ──headers+body copy (gRPC)──→ external processor
                Envoy ←────── processing instructions ────────────── external processor
                │
                └──original request (modified per instructions)──→ backend
```

- One HTTP request = one gRPC stream (per-request)
- Envoy can be configured to send what: headers only / headers + body / + trailers
- The processor returns instructions: continue (no change), modify headers, pick a route,
  respond directly
- **The body does not flow through the processor** — Envoy sends a copy, receives
  instructions, forwards the original request

Standard layering:

| Layer | Who defines | Content |
|---|---|---|
| ext_proc protocol | Envoy project | gRPC interface definitions (ext_proc.v3), message formats, stream lifecycle |
| Envoy configuration | Envoy | enabling the filter, which gRPC service to target, what data to send |
| Upper-layer specification | GAIE / llm-d | defines how specific processors (EPP / IPP) use this protocol |

Key traits: sidecar (off the data path); synchronous-blocking (Envoy waits for the reply, the
processor must be fast); extensible (adding a new processor = deploying a new gRPC service,
Envoy unchanged).

Design analogy: the same pattern as the K8s admission webhook — **the engine stays unchanged,
logic is attached externally, the interface is standardized**.


## ext_proc's three-layer analysis (who defines what)

ext_proc is **a native Envoy capability** (the external processor framework); both GAIE and
llm-d "make use of it":

```
Layer 1: the ext_proc protocol itself = native to Envoy (external processor framework), long provided by Envoy
Layer 2: GAIE defines one specific use of ext_proc = the spec for "how the Gateway calls the EPP to pick a Pod"
Layer 3: IPP's ext_proc usage = llm-d's own (not GAIE), extracting the model field
```

| | Who defines | Who implements |
|---|---|---|
| ext_proc protocol itself | Envoy project | Envoy |
| EPP's ext_proc usage | **GAIE** spec | llm-d EPP |
| IPP's ext_proc usage | **llm-d** (not GAIE) | llm-d IPP |
| Gateway-side wiring | llm-d Helm chart (provider.name=istio) | Istio |

**ext_proc is Envoy's "telephone line"; GAIE stipulates "what the EPP says when it answers the
phone"; IPP is llm-d using that same telephone line to do another thing on its own**. The
GAIE↔IPP relationship: GAIE does not involve IPP at all.

## ext_proc's essence: decoupling complex logic out of the data-plane engine

A finer-grained decoupling than SDN's control/data plane separation — **"fast forwarding" and
"complex decisions" each stay in their place**:

```
Without ext_proc (traditional):
  ┌── Envoy ────────────────────────┐
  │ forwarding + routing + business logic (hardcoded in C++)│  adding a feature = modifying Envoy source
  └─────────────────────────────────┘

With ext_proc (decoupled):
  ┌── Envoy ──┐  ┌─ IPP ─┐  ┌─ EPP ─┐
  │ forwarding only│←─│ model │  │ Pod selection│  adding a feature = deploy a new processor
  │ (C++ unchanged)│←──────────│ route scoring│  Envoy untouched
  └───────────┘  └───────┘  └───────┘
```

Five values:

| Value | Concrete manifestation |
|---|---|
| Engine unchanged | Envoy need not know what "LLM" is — it only keeps one "call an external processor" telephone line |
| Language freedom | EPP in Go, IPP in Rust — no need to write C++ inside Envoy |
| Independent evolution | the EPP adds new scheduling algorithms without touching Envoy |
| Performance isolation | the EPP's heavy computation (prefix cache analysis) does not block Envoy's fast forwarding |
| Independent deployment | each scales and upgrades independently; Envoy needs no restart |

The same pattern in other systems: the K8s admission webhook (API server unchanged, validation
attached as webhooks), Linux eBPF + userspace programs. **Envoy keeps an extremely simple
forwarding core; all intelligence hangs off independent processor processes** — the
foundational guarantee behind llm-d's "replaceable data plane".

## 2.4.1 Control and forwarding separation (llm-d = SDN thinking applied to inference scheduling)

| | SDN | llm-d Gateway mode |
|---|---|---|
| Control plane (decision) | Controller — computes flow tables | **EPP** — decides which vLLM Pod a request goes to |
| Data plane (forwarding) | Switch — moves packets | **Gateway proxy** — moves request bytes |
| Southbound protocol | OpenFlow | **ext_proc (gRPC)** |
| Interaction | switch asks the controller "how should this flow go?" | Envoy asks the EPP "who should this request go to?" |
| Control-plane advantage | global view — network-wide topology/load, centralized decisions | global view — whole-pool prefix cache/KV/queues |
| Data-plane advantage | high-speed forwarding | Envoy's high-performance proxy |

**Standalone = integrated, Gateway = separated**:

```
Standalone (control+forwarding together, same Pod)     Gateway (control/forwarding separated, independent deployments)
┌── Pod ───────────────────┐          ┌─ Gateway proxy ─┐      ┌─ EPP ─┐
│ Envoy (data plane) ⇄ EPP (control plane)│        │    Envoy       │─gRPC→│ 9002  │
└───────────────────────────┘          └────────────────┘      └───────┘
ext_proc over localhost (microseconds)            ext_proc over the network (millisecond RTT)
```

Integrated: pros are zero deployment overhead and loopback microsecond decisions; cons are that
the data plane is only Envoy, without the gateway ecosystem's TLS/mesh/canary capabilities.
Separated: pros are a replaceable data plane (Istio/agentgateway/Cilium all work) and
independently scalable control plane (1 EPP serves N Gateways/Pods); cons are one extra
component set and network RTT.

Three design gains from separation:
1. Replaceable data plane — the gateway is a standard component (ext_proc support suffices);
   llm-d does not own a proprietary data plane
2. Lightweight, independently scalable control plane — EPP decisions are O(1); multiple
   gateways share one EPP
3. Ecosystem compatibility — ext_proc is a public protocol of the Envoy ecosystem; any
   supporting gateway can plug in (the differences among Istio/agentgateway/Cilium are only in
   the switch, not in the architecture)

**Resource-overhead comparison of the three gateway implementations** (where the data plane
runs, whether new Pods are needed):

```
Cilium Gateway (zero new Pods)          Istio (adds 2 Pods)       agentgateway (adds 1 Pod)
━━━━━━━━━━━━━━━━━━━━━━━            ━━━━━━━━━━━━━          ━━━━━━━━━━━━━
existing cilium-agent DaemonSet       istiod Pod (control plane)   agentgateway Pod
  └── embedded Envoy (L7)              istio-ingressgateway         (control+data plane
  └── eBPF (L3/L4, in-kernel)            Pod (Envoy data plane)      combined, single Rust binary)
new Gateway = reuses the agent's Envoy  new Gateway = new Pod       new Gateway = new Pod
resource overhead ≈ 0                  resource overhead = 2 Pods  resource overhead = 1 Pod
```

Cilium's edge is "zero new Pods" — the gateway capability hides inside the existing CNI agent;
a Gateway object merely means "a few extra routing rules in the agent". But light ≠ able to do
inference scheduling: DOKS won't enable `inferenceExtension`; architectural elegance cannot
rescue a managed lock-in.

## 2.4.1b Key distinction: Istio Gateway ≠ Istio Service Mesh

When choosing Istio for llm-d's Gateway mode, **install only the ingress gateway; do not
introduce a Service Mesh**:

```
✅ What is installed (Istio as a Gateway API implementation):
  istiod (1 Pod, control plane — processes Gateway/HTTPRoute declarations)
  istio-ingressgateway (1 Pod, data plane — receives traffic, calls the EPP)
  GatewayClass: istio

❌ What is NOT installed (Istio as a Service Mesh):
  sidecar injection (vLLM/EPP Pods stay sidecar-free)
  namespaces labeled istio-injection=enabled
  VirtualService / DestinationRule (inter-service traffic policy)
  mTLS, inter-service circuit breaking/retries/traffic mirroring
```

Impact on the business Pods = **zero** (vLLM/EPP are unaware Istio exists). Traffic path:
`Client → Gateway Pod → vLLM Pod:8000` direct (no intermediate Envoy).
This is Istio's "pure Gateway usage" — nearly identical in deployment impact to agentgateway's
(one extra istiod control-plane Pod), with no need to accept mesh complexity.

## 2.4.2 EPP-to-pool ratio: one dedicated set per pool (1:1) vs. shared EPP (1:N)

How to provision EPPs in Gateway mode — the real dividing axis is the **EPP:InferencePool
ratio**; the independent unit is "one release (EPP + pool + RBAC)", not just the EPP.

**Form A (mainstream/officially recommended; medium1 uses this): one dedicated set per pool (1:1)**

```
Gateway
  ├─ HTTPRoute: model=Qwen3-8B  → InferencePool-A → EPP_A → vLLM
  └─ HTTPRoute: model=Qwen3-32B → InferencePool-B → EPP_B → vLLM
                                  (HTTPRoute→Pool is backendRef;
                                   Pool→EPP is endpointPickerRef;
                                   EPP→vLLM is the decision's answer — a reference/decision chain, not the data path)
```
- One set per Router Gateway chart release (EPP + InferencePool + RBAC)
- Fully isolated — independent failure domains, independent upgrades, independent scaling
- The official multi-model-routing guide uses this form
- The chart design confirms it: values support only one selector per release (one pool per
  release)

**Form B (allowed by the architecture, not recommended by docs): share one EPP**

```
Multiple InferencePools' endpointPickerRef points at the same Service:9002
→ one EPP makes decisions partitioned by the request's pool
```
- Pros: saves resources, cross-pool global view
- Cons: shared failure domain (if it dies, every model degrades)
- The 1:N cardinality is defined in the spec, but no official guide demonstrates it

**Why A is mainstream**: fault isolation / independent upgrades / least-privilege RBAC —
production value > resource savings. Scale reference: under 10 models, A is enough; above 20,
B becomes attractive (but you must orchestrate it yourself).

## 2.4.3 EPP deployment form: single instance by default

- **Why one instance suffices**: it is off the data path, each decision is O(1)
  (microsecond-scale) — a single EPP's theoretical decision ceiling is ~1000 QPS, far above
  vLLM's inference saturation point; the probability the EPP bottlenecks before vLLM ≈ 0
- **Why not naive multiple replicas**: the EPP's core state (prefix→Pod map, in-flight load)
  lives in process memory — naive replicas each manage their own view → the same prefix gets
  sent to different Pods by different EPPs → affinity breaks
- **The HA solution**: leader election (already configured in the chart's RBAC) — one Active
  making decisions at any moment, Standby on standby, taking over if it dies — guarantees
  state consistency
- **Failure fallback**: EPP dies → failureMode=FailOpen → the Gateway bypasses the EPP and
  round-robins the vLLM Pods directly → requests keep flowing (smart scheduling lost; degraded
  operation, not an outage)

| Deployment | Scenario |
|---|---|
| Single instance (default replicas=1) | experiments/small-medium scale; 99% of cases |
| + FailOpen | the above plus fallback (our configuration) |
| Multiple replicas + leader election | production HA |
| Multiple replicas without a leader | ❌ never — split-brain state, broken affinity |

## 2.4.4 Gateway implementation selection (DOKS hands-on testing + four-round elimination, final decision 2026-12-07~08)

**Conclusion first: Istio selected (pure Gateway, no Mesh)**. The four elimination rounds:

| Option | Verdict | Reason for exclusion |
|---|---|---|
| Cilium Gateway | ❌ excluded | the DOKS managed component cannot enable the `inferenceExtension` switch (measured: 500 / 0 ext_proc references) |
| agentgateway | ❌ excluded | K8s 1.37 CEL validation cost exceeded — CRD won't install (both v1.1.0 and v1.2.1 failed) |
| Envoy AI Gateway | ❌ passed over | not certified on the GAIE list + CRD has known install issues + many steps |
| **Istio** | ✅ **selected** | the only viable and mature option — community-flagship, GAIE Beta (1.29), mature CRDs |
| NGINX Fabric | alternative | viable (GAIE-certified + maintained), but Istio has broader community validation |

**Capability verification of Cilium Gateway (2026-12-07 hands-on)**:

| Test | Result |
|---|---|
| Create Gateway + HTTPRoute → plain Service | ✅ HTTP 200 (LB creation/routing/forwarding all work) |
| HTTPRoute → InferencePool (pointing at EPP) | ❌ HTTP 500 (the request never reached the backend) |
| ext_proc references in the CiliumEnvoyConfig | **0 occurrences** — does not recognize InferencePool |

**The conclusion is not "Cilium doesn't support it", but "the DOKS managed version can't flip
the switch"**:
- Cilium v1.20 does support GIE (Gateway API Inference Extension, Beta), requiring explicitly
  enabling `gatewayAPI.inferenceExtension.enabled=true` ([official GIE docs](https://docs.cilium.io/en/latest/network/servicemesh/gateway-api/gie/))
- But DOKS's `cilium-config` is flagged `managed=true` — no doctl switch, and manual edits get
  overwritten
- Also, DOKS preinstalls Gateway API CRD v1.6.1 while Cilium GIE requires v1.6.3 — likewise
  DOKS-managed
- **Root cause: not technical infeasibility, but the DOKS managed boundary blocking
  configuration rights**

**Key clarifications (clearing up earlier concerns)**:
- ~~"Istio needs the CRD upgraded to v1.6.3"~~ → **not needed** — that is Cilium's requirement,
  not Istio's. Istio 1.29's official docs explicitly test compatibility with Gateway API
  **v1.6.1** — exactly what DOKS preinstalls
- ~~"Conflicts with Cilium"~~ → **no conflict observed** (verified in medium1 step 1: GatewayClass
  `cilium` stays ACCEPTED, the CNI works, the 11-Pod monitoring stack unaffected) — the pure
  Gateway usage doesn't touch the network layer
- ~~"Brings in a Service Mesh"~~ → **it doesn't** — only istiod is installed (1 Pod; the default
  ingressgateway is skipped with `enabled=false`; the Envoy proxy Pod is created on demand by
  the Gateway declaration), no sidecar injection, zero impact on vLLM/EPP Pods

**Three reasons for choosing Istio**:
1. llm-d's community-flagship path (first on the GAIE list, continuously validated in CI, the
   Router chart has provider.name=istio)
2. Mature CRD compatibility with K8s 1.37 (Istio itself maintains the Gateway API CRD
   ecosystem; v1.6.1 is the official baseline)
3. Can smoothly extend to mesh capabilities later (no gateway swap needed)

## 2.4.5 The three architecture components of Gateway mode (IPP / EPP / Gateway)

The Gateway (agentgateway/Istio) = entry point + data plane (forwards request bytes, makes no
decisions). IPP and EPP are two **independent Deployments**, both invoked by the Gateway via
ext_proc:

IPP picks the zone (which pool), EPP picks the stove (which Pod within the pool) — two levels
of decision. The problem IPP solves: multiple models share the same path
`/v1/chat/completions`, which the path cannot distinguish — IPP extracts the model from the
request body, and the HTTPRoute splits pools by header.
(The complete three-component division table is in Part 3; the "ownership of each component"
in 2.4.0 of this part covers standards ownership — the two complement each other.)


---

# Part 3: Gateway request path & component mechanics

> The mechanism assembly distilled from lab one (medium1): the full path of a request in
> Gateway mode, the comparison of the two ext_proc calls and how they get wired, and the
> three-component division of labor. It is Parts 1 and 2's concepts landing on the Istio
> Gateway. For hands-on steps see medium1.md.

## Full request path

```
Client ──► Istio Gateway Pod (Envoy) ── the only forwarder (data plane)
              │
              │ ext_proc ① (sends a copy of headers + body to IPP)
              │ (ext_proc is a native Envoy capability; GAIE defines how the EPP uses it to pick a Pod; IPP is llm-d using it to extract the model)
              ▼
            IPP ── reads body: model = "Qwen/Qwen3-8B"
              │     looks up the ConfigMap registry (built in step 4)
              │     returns instruction: "inject header X-Gateway-Base-Model-Name: Qwen/Qwen3-8B"
              │
              ▼ Envoy gets the modified headers
            HTTPRoute matches by header → picks InferencePool gw-qwen3-8b
              │ (this step also executes on the Istio Gateway: istiod has already translated the HTTPRoute rules
              │  into Envoy config and pushed them over; Envoy locally matches the header → determines the backend
              │  is an InferencePool → triggers ext_proc ②)
              │
              │ ext_proc ② (sends the request metadata to EPP)
              ▼
            EPP ── prefix affinity + load scoring
              │     returns instruction: "send to 10.150.1.86:8000"
              │
              ▼ Envoy forwards the original request bytes (plus the new header) to the chosen vLLM Pod:8000
```

## Comparison of the two ext_proc external calls

| | ext_proc ① | ext_proc ② |
|---|---|---|
| **Who Envoy asks** | IPP (:9004) | EPP (:9002) |
| **What Envoy sends** | headers + body copy | request metadata |
| **What the other side does** | reads body, extracts model → injects header | prefix affinity + load scoring |
| **What Envoy gets back** | "add X-Gateway-Model-Name header" | "send to 10.150.1.86:8000" |
| **Decision level** | **model level** (which pool) | **Pod level** (which instance within the pool) |
| **What happens next** | Envoy matches HTTPRoute by header to pick the pool | Envoy forwards the request bytes to that Pod |

**Common ground: both are sidecar calls** — request bytes do not pass through IPP/EPP; they
only get "consulted"; Envoy is always the only forwarder.

**Granularity: per-request** — every request goes through both ext_proc calls (not
per-connection):

| | Traditional LB | ext_proc approach |
|---|---|---|
| Decision granularity | per-connection / per-session | **per-request** |
| Same-prefix requests | scattered (random per connection) | every request precisely finds the cache holder |
| Per-request overhead | ~0 (kernel hash) | ~2ms (two gRPC RTTs) |
| Cost | forfeits the gain (recomputes prefill) | 2ms vs. saving hundreds of ms of prefill |

per-request is necessary: the scheduling inputs hide inside the request body (model field,
prompt prefix) — every request has different content, so decisions cannot be unified per
connection. 2ms of scheduling latency vs. vLLM's hundreds of ms of inference → under 1%, not a
bottleneck.

**Declaration → translation → execution** (all within the Istio Gateway system):

```
Declaration:  HTTPRoute is a K8s object (user applies it, stored in etcd)
Translation:  istiod watches HTTPRoute → reads the routing rules → translates them into Envoy config → xDS push (control plane)
Execution:    the Gateway Envoy receives the request → locally matches the header → calls the EPP to pick a Pod → forwards (data plane)
```

GAIE's contribution: it lets istiod's translator **recognize InferencePool as a backend type**
(without it, only Service is recognized).

## How the two ext_proc calls get wired

The two lines are "wired" differently — ① via an explicit EnvoyFilter declaration, ② generated
implicitly by GAIE translation; but both end up translated by istiod into Envoy config and
pushed via xDS to take effect (Envoy's runtime config is not in K8s):

| | ext_proc ① (Envoy→IPP) | ext_proc ② (Envoy→EPP) |
|---|---|---|
| **Who declares it** | IPP's helm chart (`--set inferenceGateway.name=<Gateway>`) | HTTPRoute (backendRef pointing at InferencePool) |
| **Vehicle** | **EnvoyFilter** (targetRef=that Gateway; injects an ext_proc filter pointing at IPP) | no independent vehicle — generated in passing while istiod translates the HTTPRoute |
| **Reference chain** | EnvoyFilter → Gateway | HTTPRoute → InferencePool → `endpointPickerRef` → EPP |
| **Taking effect** | istiod watches the EnvoyFilter → translates → xDS push | istiod (with the GAIE switch on) wires the EPP in as the ext_proc target while translating the route |
| **If missing** | name mismatch → filter can't attach → no routing header → 404 | route doesn't exist (e.g. Cilium not recognizing InferencePool) → EPP orphaned → 500 |

```
Wiring of ext_proc ① (established at deploy time, independent of requests):
  helm install IPP --set inferenceGateway.name=<Gateway>
    → renders an EnvoyFilter (targetRef pointing at that Gateway)
    → istiod translates it into that Gateway Envoy's HTTP filter chain → effective for all requests passing through

Wiring of ext_proc ② (triggered by the route declaration):
  HTTPRoute backendRef → InferencePool → endpointPickerRef → EPP
    → while translating the route, istiod wires the EPP in as the ext_proc target for
      "requests sent to this pool"
    → effective only for requests matching this route
```

The essence of the difference: ① is a "global insertion" (Gateway level; every request asks IPP
first), ② is "per-route attachment" (route level; only requests entering this pool ask that
pool's EPP).

## Division of labor among the three components

| Component | What it is | Decision level | The question it answers |
|---|---|---|---|
| **Gateway** (Istio Envoy) | the only forwarder (data plane) | — | moves request bytes (makes no decisions) |
| **IPP** (Inference Payload Processor) | independent Deployment, called by Envoy | **model level** | "which model does this request belong to?" → injects the routing header |
| **EPP** (Endpoint Picker) | independent Deployment, called by Envoy | **Pod level** | "which Pod in this pool should it go to?" → returns podIP:8000 |

## Key mechanism: ext_proc's "seeing" vs "carrying"

**IPP/EPP see the body but do not carry the request**. ext_proc is Envoy's sidecar processing
protocol:

```
Envoy ── headers + body copy ──→ IPP (reads model, injects header)
       ←── return modification instruction ──── IPP (does not forward the request)

Envoy ── request metadata ──→ EPP (scores, picks a Pod)
       ←── returns podIP ──── EPP (does not forward the request)

Envoy ── original request bytes + new header ──→ vLLM Pod:8000  ← the only forwarding path
```

- IPP does see the request body (it cannot read the model field otherwise) — but it "glances"
  from the sidecar and returns modification instructions
- The request's destination is always the vLLM Pod; the bytes are always forwarded by Envoy
- Analogy: IPP/EPP are "advisors" (they see the material and give advice); Envoy is the
  "courier" (delivers the original item)

## The problem IPP solves

Multiple models share the same path `/v1/chat/completions`, which the path cannot distinguish —
IPP extracts the model from the request body so that Envoy (which only understands
headers/path) can route by content.
In essence it is a **"body → header" translator**.


---
