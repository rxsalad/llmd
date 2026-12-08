#!/usr/bin/env python3
"""Gateway 大流量压测：持续给 2 个模型发请求（medium1 实验）

用法（在 NUC 上运行）：
  python3 medium/traffic-generator.py                        # 默认：8 并发，跑 60s
  python3 medium/traffic-generator.py -c 16 -d 300           # 16 并发，5 分钟
  python3 medium/traffic-generator.py -c 4 -d 60 -m 8b       # 只打 8B（可选 8b/32b/both）

原理：每线程一个死循环——发请求 → 等 P50 一拍 → 立刻发下一个；两个模型交替/并行打。
Qwen3 关思考模式（enable_thinking=false）+ 小 max_tokens → 单请求快，靠并发撑吞吐。
Ctrl+C 随时停，打印汇总。
"""
import argparse
import json
import random
import signal
import threading
import time

import requests

GATEWAY_URL = "http://162.243.66.67:30080"   # 任一节点外网 IP + NodePort
MODELS = {
    "8b":  "Qwen/Qwen3-8B",
    "32b": "Qwen/Qwen3-32B",
}
PROMPTS = [
    "讲一个关于龙的故事，两句话",
    "Explain how HTTP routing works, in 3 sentences.",
    "用 Python 写一个快速排序，只给代码",
    "What is the capital of France? Answer briefly.",
    "简要介绍 Kubernetes 的核心组件",
    "Summarize the plot of Hamlet in 2 sentences.",
    "9.11 和 9.8 哪个大？为什么？",
    "List 3 healthy breakfast ideas, one line each.",
]

stop = threading.Event()
stats_lock = threading.Lock()
stats = {}


def new_stat(model):
    return {"sent": 0, "ok": 0, "fail": 0, "wrong_route": 0,
            "latencies": [], "tokens": 0}


def worker(model_key):
    model = MODELS[model_key]
    s = requests.Session()
    while not stop.is_set():
        prompt = random.choice(PROMPTS)
        t0 = time.perf_counter()
        try:
            r = s.post(f"{GATEWAY_URL}/v1/chat/completions", timeout=60, json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 60,
                # Qwen3 关思考模式：否则 max_tokens 被思考吃掉、响应变慢
                "chat_template_kwargs": {"enable_thinking": False},
            })
            dt = time.perf_counter() - t0
            data = r.json()
            got = data.get("model")
            with stats_lock:
                st = stats.setdefault(model_key, new_stat(model))
                st["sent"] += 1
                if r.status_code == 200 and got == model:
                    st["ok"] += 1
                    st["latencies"].append(dt)
                    st["tokens"] += (data.get("usage", {}).get("completion_tokens") or 0)
                elif r.status_code == 200:
                    st["wrong_route"] += 1          # 200 但路由错模型（不应发生）
                    st["fail"] += 1
                else:
                    st["fail"] += 1
        except Exception:
            with stats_lock:
                st = stats.setdefault(model_key, new_stat(model))
                st["sent"] += 1
                st["fail"] += 1


def pct(xs, p):
    if not xs:
        return 0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p / 100))]


def progress():
    line = []
    total_ok = 0
    with stats_lock:
        for k, st in sorted(stats.items()):
            total_ok += st["ok"]
            line.append(f"{k}:{st['ok']}ok/{st['fail']}err P50={pct(st['latencies'],50)*1000:.0f}ms")
    print(f"[{time.strftime('%H:%M:%S')}] " + " | ".join(line), flush=True)
    return total_ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--concurrency", type=int, default=8,
                    help="总并发线程数（两模型均分）")
    ap.add_argument("-d", "--duration", type=int, default=60,
                    help="持续秒数（0=不限，Ctrl+C 停）")
    ap.add_argument("-m", "--models", choices=["both", "8b", "32b"], default="both")
    args = ap.parse_args()

    targets = ["8b", "32b"] if args.models == "both" else [args.models]
    per = max(1, args.concurrency // len(targets))
    print(f"入口: {GATEWAY_URL}")
    print(f"模型: {[MODELS[t] for t in targets]} | 每模型 {per} 线程 | "
          f"时长 {'∞' if not args.duration else str(args.duration)+'s'}（Ctrl+C 停）")

    threads = []
    for t in targets:
        for _ in range(per):
            th = threading.Thread(target=worker, args=(t,), daemon=True)
            th.start()
            threads.append(th)

    signal.signal(signal.SIGINT, lambda *_: stop.set())
    t0 = time.time()
    last_ok = 0
    while not stop.is_set():
        stop.wait(5)
        ok = progress()
        rate = (ok - last_ok) / 5
        last_ok = ok
        print(f"  吞吐 ≈ {rate:.1f} req/s", flush=True)
        if args.duration and time.time() - t0 >= args.duration:
            stop.set()

    for th in threads:
        th.join(timeout=5)

    print("\n════ 汇总 ════")
    total_ok = total_tokens = 0
    with stats_lock:
        for k, st in sorted(stats.items()):
            lat = st["latencies"]
            total_ok += st["ok"]
            total_tokens += st["tokens"]
            print(f"{MODELS[k]:15s} ok={st['ok']} err={st['fail']} "
                  f"路由错={st['wrong_route']} "
                  f"P50={pct(lat,50)*1000:.0f}ms P95={pct(lat,95)*1000:.0f}ms "
                  f"出字={st['tokens']}")
    dt = time.time() - t0
    print(f"合计: {total_ok} 请求 / {dt:.0f}s ≈ {total_ok/dt:.1f} req/s，"
          f"生成 {total_tokens} tokens")


if __name__ == "__main__":
    main()
