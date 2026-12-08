#!/usr/bin/env python3
"""
llm-d 持续流量发生器（本地运行）——给 Grafana dashboards 供数据

用法：
    python3 traffic-generator.py                          # 默认 2 rps 打到你按 Ctrl-C
    python3 traffic-generator.py --rps 5 --max-tokens 32
    python3 traffic-generator.py --prefix-ratio 0.7      # 70% 请求共享同一长前缀
                                                          # （点亮 prefix cache 曲线）
    python3 traffic-generator.py --duration 300          # 打 5 分钟自动停

观察建议（Grafana → 搜 llm-d）：
    llm-d Router          ：endpoint 负载/亲和——prefix-ratio 高时应看到请求集中
    llm-d vLLM Overview   ：Prefix cache hit rate 随 prefix-ratio 升高而上涨
    Performance Dashboard ：吞吐/延迟
    promstack 的 Nodes/PV  ：GPU 节点资源、NFS PV 使用量
"""

import argparse
import random
import threading
import time

import requests

MODEL = "Qwen/Qwen3-8B"
SHARED_PREFIX = (
    "You are a senior Kubernetes engineer writing a training manual for GPU "
    "cluster operators. Chapter 3 covers inference workloads on Kubernetes. "
    "Explain in detail, with examples and best practices, the following concept"
)
TOPICS = [
    "scheduling", "autoscaling", "networking", "storage", "observability",
    "multi-tenancy", "fault tolerance", "cost optimization", "GPU sharing",
    "batch inference", "streaming responses", "queue management",
]


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.n = 0
        self.ok = 0
        self.fail = 0
        self.lats = []          # 最近 N 个延迟
        self.tokens = 0
        self.t0 = time.time()

    def record(self, ok: bool, sec: float, tokens: int = 0):
        with self.lock:
            self.n += 1
            if ok:
                self.ok += 1
                self.tokens += tokens
                self.lats.append(sec)
                self.lats = self.lats[-500:]   # 滚动窗口
            else:
                self.fail += 1

    def report(self) -> str:
        with self.lock:
            up = time.time() - self.t0
            if not self.lats:
                return f"[{up:6.0f}s] sent={self.n} ok={self.ok} fail={self.fail}"
            ls = sorted(self.lats)
            p50 = ls[len(ls) // 2]
            p95 = ls[int(len(ls) * 0.95)]
            rps = self.ok / up if up else 0
            return (f"[{up:6.0f}s] ok={self.ok} fail={self.fail} "
                    f"rps={rps:.1f} p50={p50*1000:.0f}ms p95={p95*1000:.0f}ms "
                    f"tokens={self.tokens}")


def make_prompt(prefix_ratio: float) -> str:
    """按比例混合：共享长前缀（喂 prefix cache）或随机话题（均衡负载）。"""
    if random.random() < prefix_ratio:
        return f"{SHARED_PREFIX} number {random.randint(1, 50)}: {random.choice(TOPICS)}"
    return f"Write a short note about {random.choice(TOPICS)} in one sentence."


def worker(url: str, args, stats: Stats, stop: threading.Event):
    sess = requests.Session()
    while not stop.is_set():
        t0 = time.perf_counter()
        try:
            r = sess.post(f"{url}/v1/completions",
                          json={"model": MODEL,
                                "prompt": make_prompt(args.prefix_ratio),
                                "max_tokens": args.max_tokens},
                          timeout=60)
            sec = time.perf_counter() - t0
            if r.status_code == 200:
                stats.record(True, sec, r.json().get("usage", {}).get("completion_tokens", 0))
            else:
                stats.record(False, sec)
        except requests.RequestException:
            stats.record(False, time.perf_counter() - t0)
        # 简易限速：sleep 到下一个节拍
        wake = t0 + 1.0 / args.rps_per_worker
        delay = wake - time.perf_counter()
        if delay > 0:
            stop.wait(delay)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="162.243.66.67")
    ap.add_argument("--port", type=int, default=30080)
    ap.add_argument("--rps", type=float, default=2.0, help="总速率（请求/秒）")
    ap.add_argument("--workers", type=int, default=2, help="并发线程数")
    ap.add_argument("--prefix-ratio", type=float, default=0.5,
                    help="共享长前缀的请求占比（0~1），调高点亮 prefix cache")
    ap.add_argument("--max-tokens", type=int, default=16)
    ap.add_argument("--duration", type=int, default=0, help="秒数；0=一直打到 Ctrl-C")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"
    args.rps_per_worker = max(args.rps / args.workers, 0.1)
    stats = Stats()
    stop = threading.Event()
    threads = [threading.Thread(target=worker, args=(url, args, stats, stop),
                                 daemon=True) for _ in range(args.workers)]
    for t in threads:
        t.start()

    print(f"traffic → {url}  rps={args.rps} workers={args.workers} "
          f"prefix-ratio={args.prefix_ratio} max-tokens={args.max_tokens} "
          f"duration={'∞' if not args.duration else f'{args.duration}s'}")
    print("Ctrl-C 停止；每 10s 打一行统计\n")
    try:
        t_end = time.time() + args.duration if args.duration else None
        while True:
            stop.wait(10)
            print(stats.report())
            if t_end and time.time() >= t_end:
                stop.set()
                break
    except KeyboardInterrupt:
        stop.set()
    for t in threads:
        t.join(timeout=5)
    print("\nfinal:", stats.report())


if __name__ == "__main__":
    main()
