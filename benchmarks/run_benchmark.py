#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Benchmark harness for the voice audit framework.

Run directly::

    python benchmarks/run_benchmark.py --calls 5000 --concurrency 10

Or through the module entry point (also used inside the container)::

    python -m benchmarks.run_benchmark --calls 10000 --concurrency 10

Without ``--base-url`` the benchmark drives the ASGI app in-process; with
``--base-url`` it drives a running API over HTTP.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from statistics import quantiles

import httpx

try:  # ``resource`` is POSIX-only; benchmarks must also run on Windows.
    import resource
except ImportError:  # pragma: no cover - exercised on Windows
    resource = None  # type: ignore[assignment]

try:  # module execution: ``python -m benchmarks.run_benchmark``
    from .generate_data import generate
except ImportError:  # direct execution: ``python benchmarks/run_benchmark.py``
    # A directly executed script gets benchmarks/ on sys.path, not the repo
    # root, so add the root explicitly to keep ``import src`` working.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from generate_data import generate  # type: ignore[no-redef]


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer greater than zero") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be an integer greater than zero")
    return parsed


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return quantiles(values, n=100, method="inclusive")[int(p) - 1]


def peak_memory_mb() -> float | None:
    """Return peak RSS in MiB, or ``None`` where ``resource`` is unavailable."""
    if resource is None:
        return None
    # Linux reports KiB, macOS reports bytes; this project targets Linux/Docker.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


async def run(args: argparse.Namespace) -> dict:
    temp_dir = None
    if args.base_url:
        client_context = httpx.AsyncClient(base_url=args.base_url, timeout=args.timeout)
    else:
        from src.app import create_app
        # On Windows SQLite may still hold the file handle when the benchmark
        # finishes; cleanup failure must not turn a successful run into an error.
        temp_dir = tempfile.TemporaryDirectory(
            prefix="voice-audit-bench-", ignore_cleanup_errors=True
        )
        app = create_app(Path(temp_dir.name) / "audit.sqlite3", "policies/rules.yaml")
        client_context = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://benchmark", timeout=args.timeout
        )
    events = generate(args.calls, args.turns, args.seed)
    latencies: list[float] = []
    failures = 0
    successful_events = 0
    successful_calls = 0
    predictions: list[tuple[set[str], set[str]]] = []
    started = time.perf_counter()
    semaphore = asyncio.Semaphore(args.concurrency)

    calls = [events[index:index + args.turns] for index in range(0, len(events), args.turns)]
    async with client_context as client:
        async def submit_call(call_events: list[dict]) -> None:
            nonlocal failures, successful_events, successful_calls
            call_succeeded = True
            async with semaphore:
                for event in call_events:
                    clean = {key: value for key, value in event.items() if key != "labelled_rule_ids"}
                    expected = set(event["labelled_rule_ids"])
                    t0 = time.perf_counter()
                    try:
                        response = await client.post("/interactions", json=clean)
                        elapsed = (time.perf_counter() - t0) * 1000
                        latencies.append(elapsed)
                        if response.status_code != 200:
                            failures += 1
                            call_succeeded = False
                            predictions.append((expected, set()))
                            continue
                        body = response.json()
                        predicted = {item["rule_id"] for item in body.get("violations", [])}
                        predictions.append((expected, predicted))
                        successful_events += 1
                    except Exception:
                        failures += 1
                        call_succeeded = False
                        predictions.append((expected, set()))
                if call_succeeded:
                    successful_calls += 1

        await asyncio.gather(*(submit_call(call_events) for call_events in calls))
    elapsed = time.perf_counter() - started
    expected_pairs = len(predictions)
    tp = sum(len(expected & predicted) for expected, predicted in predictions)
    fp = sum(len(predicted - expected) for expected, predicted in predictions)
    fn = sum(len(expected - predicted) for expected, predicted in predictions)
    event_tp = sum(bool(expected) and bool(predicted) for expected, predicted in predictions)
    event_fp = sum(not expected and bool(predicted) for expected, predicted in predictions)
    event_fn = sum(bool(expected) and not predicted for expected, predicted in predictions)
    event_tn = sum(not expected and not predicted for expected, predicted in predictions)
    result = {
        "benchmark_config": {
            "calls": args.calls,
            "turns_per_call": args.turns,
            "events": len(events),
            "average_turns_per_call": len(events) / args.calls if args.calls else 0,
            "seed": args.seed,
            "concurrency": args.concurrency,
            "llm_enabled": False,
        },
        "results": {
            "calls_processed_per_second": successful_calls / elapsed if elapsed else 0,
            "events_processed_per_second": successful_events / elapsed if elapsed else 0,
            "latency_ms": {"p50": percentile(sorted(latencies), 50),
                           "p95": percentile(sorted(latencies), 95),
                           "p99": percentile(sorted(latencies), 99)},
            "peak_memory_mb": peak_memory_mb(),
            "processing_failures": failures,
            "successful_calls": successful_calls,
            "successful_events": successful_events,
            "labelled_events_evaluated": expected_pairs,
            "detection": {
                "rule_true_positives": tp,
                "rule_false_positives": fp,
                "rule_false_negatives": fn,
                "event_true_positives": event_tp,
                "event_false_positives": event_fp,
                "event_false_negatives": event_fn,
                "event_true_negatives": event_tn,
                "precision": event_tp / (event_tp + event_fp) if event_tp + event_fp else None,
                "recall": event_tp / (event_tp + event_fn) if event_tp + event_fn else None,
                "false_positive_rate": event_fp / (event_fp + event_tn) if event_fp + event_tn else None,
                "labelled_positive_events": event_tp + event_fn,
                "predicted_positive_events": event_tp + event_fp,
            },
        },
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "sqlite": sqlite3.sqlite_version,
        },
    }
    if temp_dir is not None:
        temp_dir.cleanup()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a labelled voice-audit benchmark")
    parser.add_argument("--calls", type=positive_int, default=10000)
    parser.add_argument("--turns", type=positive_int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--concurrency", type=positive_int, default=32)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--base-url")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args))
    text = json.dumps(result, indent=2, sort_keys=True)
    print(text)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
