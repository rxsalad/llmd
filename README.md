# llm-d Lab on DOKS

Hands-on experiment notes and reproducible materials for running **[llm-d](https://llm-d.ai)** (distributed LLM serving on Kubernetes) on **DigitalOcean Managed Kubernetes (DOKS)** with heterogeneous GPUs (NVIDIA H100 + AMD MI325X).

> [中文版 README](README.zh-CN.md) · This repo is a learning lab: experiment first, document everything, keep it reproducible.

## What's Inside

Two deployment modes of the llm-d Router, both fully executed and verified:

| Mode | Model | Key experiment | Status |
|---|---|---|---|
| **Standalone** (basic1.md) | Qwen3-8B, 2×H100 | Prefix-cache affinity: cold round load-balances 4/4, warm round pins to the cache holder 5/1; vLLM APC hit-rate 0%→32% | Done, cleaned up |
| **Gateway** (medium1.md) | Qwen3-8B (2×H100) + Qwen3-32B (1×MI325X) | Multi-model routing: one Istio Gateway entry, two-level decision (IPP picks the pool → EPP picks the Pod); 8/8 e2e checks pass, load test 412 req / 0 errors | Done, **running** |

Plus a full observability stack: Prometheus + Grafana (NFS-persisted), 43 dashboards, four metric pipelines (vLLM / EPP / NVIDIA DCGM / AMD GPU), each with per-pod attribution.

## Documentation Map

| File | What it covers |
|---|---|
| [basic1-en.md](basic1-en.md) | Environment setup, Standalone mode quickstart, prefix-affinity experiment, cleanup record |
| [medium1-en.md](medium1-en.md) | Gateway mode step-by-step (Istio install → Gateway → IPP → heterogeneous pools → HTTPRoute → verification), pitfalls included |
| [llmd-arch-en.md](llmd-arch-en.md) | llm-d architecture: Router, InferencePool, GAIE standard, ext_proc, gateway selection |
| [concepts.md](concepts.md) | General concepts: scheduling plugin chains, helm/kustomize mechanics, platform notes |
| [monitoring.md](monitoring.md) | Prometheus + Grafana deployment practice: pitfalls, dashboard injection, GPU monitoring |
| [kube-prometheus-stack.md](kube-prometheus-stack.md) | Monitoring theory: Operator pattern, pull model, scrape registry, TSDB internals, PromQL, dashboard JSON |
| [nfs.md](nfs.md) | Kubernetes storage concepts and NFS experiments |
| [others.md](others.md) | Roadmap: EPP algorithm comparison, auth/multi-tenancy, P/D disaggregation, KEDA, models catalog |

## Materials (reproducible assets)

```
basic/     Standalone experiment: kustomize overlays, storage PVs, scripts, live-YAML snapshots
medium/    Gateway experiment: Istio recipe, heterogeneous pool overlays, HTTPRoutes,
           PodMonitors, verify-gateway.sh (8 e2e checks), traffic-generator.py
monitoring/  NFS PVs, PodMonitors (DCGM/AMD), dashboards (JSON + annotated versions,
             raw metric samples from both exporters)
llm-d/     Upstream llm-d repo checkout (release-1.0) — reference only, not authored here
```

Everything under `basic/` and `medium/` is "apply-and-run": each experiment doc references its
materials inline, including the exact commands and the pitfalls hit along the way.

**Language convention**: the three core docs above are bilingual — `*-en.md` (English)
and the Chinese originals (`basic1.md`, `medium1.md`, `llmd-arch.md`). The remaining
docs (concepts, monitoring theory, storage, roadmap) are currently Chinese-only.

## Verified Takeaways

- **Two ext_proc calls per request** (IPP picks the model pool, EPP picks the Pod) — both are
  bypass consults; Envoy is the only forwarder. Wiring: IPP via EnvoyFilter, EPP via GAIE
  route translation.
- **InferencePool is a reference card** (selector → model servers, endpointPickerRef → EPP),
  not a container of anything.
- **Heterogeneous GPU serving works out of the box**: same chart, NVIDIA and AMD pools differ
  only in image and device plugin (DOKS 1.37+ requires explicitly enabling the AMD plugin).
- **Scrape auth is a property of the target**, not of Prometheus: EPP /metrics demands a
  Bearer token (TokenReview + RBAC); everything else is scraped anonymously.

## Warning

Experiment-grade setup, not production: the LLM Gateway NodePort is intentionally
unauthenticated for testing. Cluster IPs and endpoints in the docs are real at the time
of writing — redact before sharing publicly.

## License

[MIT](LICENSE)
