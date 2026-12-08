#!/usr/bin/env python3
"""
llm-d 实验一 · 第 3 步验证客户端（本地运行）

链路：本机 → http://<节点IP>:30080（NodePort）→ Envoy → EPP（选 Pod）→ vLLM

用法：
    pip install requests
    python3 verify_client.py                    # 默认：冒烟 + 批量 + 亲和三轮
    python3 verify_client.py --host 162.243.66.67 --port 30080
    python3 verify_client.py --test smoke       # 只跑单请求

说明：
- 模型名必须与部署一致（方案 B：Qwen/Qwen3-8B）
- 负载分布（请求落在哪个 Pod）客户端看不到——发完用文档里的 kubectl 命令
  看 Pod 日志计数 / Grafana 面板；本脚本只负责"发请求 + 打印结果/延迟"
"""

import argparse
import concurrent.futures
import json
import time

import requests

MODEL = "Qwen/Qwen3-8B"
PREFIX = ("You are a senior Kubernetes engineer writing a training manual "
          "for GPU cluster operators. Chapter 3 covers inference workloads. "
          "Explain in detail the following concept")


def post(url: str, prompt: str, max_tokens: int = 16, timeout: int = 60) -> dict:
    """发一个 /v1/completions 请求，返回 (ok, 状态码, 文本, 延迟秒, 用量)。"""
    body = {"model": MODEL, "prompt": prompt, "max_tokens": max_tokens}
    t0 = time.perf_counter()
    r = requests.post(f"{url}/v1/completions", json=body, timeout=timeout)
    dt = time.perf_counter() - t0
    if r.status_code != 200:
        return {"ok": False, "code": r.status_code, "err": r.text[:200], "sec": dt}
    d = r.json()
    return {
        "ok": True, "code": 200, "sec": dt,
        "text": d["choices"][0]["text"].strip()[:80],
        "usage": d.get("usage", {}),
    }


def smoke(url: str):
    """单请求冒烟：链路通不通、模型回不回。"""
    print(f"\n[smoke] POST {url}/v1/completions  model={MODEL}")
    res = post(url, "How are you today?", max_tokens=30)
    print(f"  -> {'OK' if res['ok'] else 'FAIL'}  {res['sec']:.2f}s  "
          f"{res.get('text') or res.get('err')}")


def batch(url: str, n: int = 8, workers: int = 4):
    """并发批量：观察吞吐/延迟分布（均衡性在服务端看，见文档）。"""
    print(f"\n[batch] {n} 个并发请求（workers={workers}）")
    prompts = [f"Tell me a short story about topic {i}." for i in range(n)]
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        results = list(ex.map(lambda p: post(url, p, max_tokens=8), prompts))
    wall = time.perf_counter() - t0
    ok = [r for r in results if r["ok"]]
    lats = sorted(r["sec"] for r in ok)
    print(f"  -> 成功 {len(ok)}/{n}，墙钟 {wall:.2f}s，"
          f"延迟 min/p50/max = {lats[0]:.2f}/{lats[len(lats)//2]:.2f}/{lats[-1]:.2f}s，"
          f"合计 token {sum(r['usage'].get('completion_tokens', 0) for r in ok)}")


def affinity(url: str, n: int = 8):
    """同前缀两轮：验证 prefix 亲和（第 2 轮应粘住第 1 轮的 Pod、vLLM hit rate 上升）。
    客户端视角看不出来，但两轮的 TTFT/总延迟差是旁证（缓存命中 prefill 变快）。"""
    for rnd in (1, 2):
        print(f"\n[affinity] 第 {rnd} 轮：{n} 个共享长前缀的请求")
        lats = []
        for i in range(n):
            res = post(url, f"{PREFIX} number {rnd * 10 + i}: distributed scheduling",
                       max_tokens=4)
            lats.append(res["sec"])
            assert res["ok"], res
        print(f"  -> 延迟 min/p50/max = {min(lats):.2f}/"
              f"{sorted(lats)[len(lats)//2]:.2f}/{max(lats):.2f}s"
              + ("  （对比两轮：第 2 轮更快则命中缓存旁证）" if rnd == 2 else ""))
    print("  服务端验证（集群侧执行）：")
    print("  1. for p in $(kubectl get pods -n llm-d-basic1 -l llm-d.ai/guide=qwen3b -o name); \\")
    print("       do echo $p: $(kubectl logs -n llm-d-basic1 $p | grep -c 'POST /v1/completions'); done")
    print("  2. Prometheus 查询 vllm:prefix_cache_hits_total（发完应 > 0 并上涨）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="162.243.66.67", help="任一节点外网 IP")
    ap.add_argument("--port", type=int, default=30080)
    ap.add_argument("--test", choices=["smoke", "batch", "affinity", "all"],
                    default="all")
    a = ap.parse_args()
    url = f"http://{a.host}:{a.port}"
    print(f"llm-d verify client → {url}（NodePort → Envoy → EPP → vLLM）")

    if a.test in ("smoke", "all"):
        smoke(url)
    if a.test in ("batch", "all"):
        batch(url)
    if a.test in ("affinity", "all"):
        affinity(url)


if __name__ == "__main__":
    main()
