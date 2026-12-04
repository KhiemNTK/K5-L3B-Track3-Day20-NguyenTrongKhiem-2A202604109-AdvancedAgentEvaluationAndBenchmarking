"""Block 3.1 / 3.2 — reliability (pass^k + CI) and unit economics.

Definitions used for the frozen baseline (do not change them after C-M1):
  * trial  = (task_id, trial). Its outcome is the status of its FINAL attempt; 'error' counts as fail.
  * attempt = one line of results.jsonl. Retries are separate attempts and they COST money and time.
  * pass^k per task = C(c, k) / C(n, k)  (c = passed trials, n = trials of the task), averaged over tasks.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from .ofat import final_attempts

Z95 = 1.959963984540054


def pass_hat_k(c: int, n: int, k: int) -> float:
    """Unbiased estimator of P(all k i.i.d. trials pass). Raise ValueError unless 0 <= c <= n and 1 <= k <= n."""
    # TODO(Block 3.1 – pass^k): unbiased estimator C(c,k)/C(n,k)
    if any(not isinstance(value, int) or isinstance(value, bool) for value in (c, n, k)):
        raise ValueError("c, n, and k must be integers")
    if not (0 <= c <= n and 1 <= k <= n):
        raise ValueError("expected 0 <= c <= n and 1 <= k <= n")
    return math.comb(c, k) / math.comb(n, k)


def per_task_counts(records: list[dict]) -> dict[str, tuple[int, int]]:
    """{task_id: (c, n)} computed on FINAL attempts."""
    # TODO(Block 3.2 – per-task counts): (passed trials, trials) per task from final attempts
    finals = final_attempts(records)
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for (task_id, _), rec in finals.items():
        counts[task_id][1] += 1
        counts[task_id][0] += rec["status"] == "pass"
    return {task_id: (values[0], values[1]) for task_id, values in counts.items()}


def pass_k_values(counts: dict[str, tuple[int, int]], k: int) -> list[float]:
    """Per-task pass^k values, in sorted task_id order."""
    return [pass_hat_k(c, n, k) for _, (c, n) in sorted(counts.items())]


def bootstrap_ci(values: list[float], n_boot: int = 2000, seed: int = 20261203, alpha: float = 0.05) -> tuple[float, float]:
    """Percentile bootstrap CI of the MEAN, resampling TASKS with replacement. Must be exactly:
        rng = np.random.default_rng(seed)
        idx = rng.integers(0, N, size=(n_boot, N))
        means = np.asarray(values)[idx].mean(axis=1)
        lo, hi = np.percentile(means, [100*alpha/2, 100*(1-alpha/2)])
    """
    # TODO(Block 3.3 – bootstrap CI): exactly the procedure in the docstring
    if not values:
        raise ValueError("bootstrap CI requires at least one task value")
    if not isinstance(n_boot, int) or isinstance(n_boot, bool) or n_boot < 1:
        raise ValueError("n_boot must be a positive integer")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("seed must be an integer")
    if not math.isfinite(alpha) or not 0 < alpha < 1:
        raise ValueError("alpha must be between 0 and 1")
    samples = np.asarray(values, dtype=float)
    if not np.isfinite(samples).all():
        raise ValueError("bootstrap values must be finite")
    n_values = len(samples)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n_values, size=(n_boot, n_values))
    means = samples[idx].mean(axis=1)
    lo, hi = np.percentile(means, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return float(lo), float(hi)


def wilson_ci(successes: int, total: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion."""
    # TODO(Block 3.4 – Wilson CI): Wilson score interval
    if (not isinstance(successes, int) or isinstance(successes, bool)
            or not isinstance(total, int) or isinstance(total, bool)
            or not 0 <= successes <= total or total == 0):
        raise ValueError("expected integer counts with 0 <= successes <= total and total > 0")
    if not math.isfinite(z) or z <= 0:
        raise ValueError("z must be a positive finite number")
    p = successes / total
    z2 = z * z
    denominator = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denominator
    margin = z * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


# --------------------------------------------------------------------------------------------- money
def alias_to_snapshot(registry: dict) -> dict[str, str]:
    """{alias: snapshot} for every target model and simulator in config/models.yaml."""
    return {e["alias"]: e["snapshot"] for sec in ("targets", "simulators") for e in registry[sec].values()}


def agent_cost_usd(rec: dict, registry: dict, pricing: dict) -> float:
    """Target-agent cost of ONE attempt. Logs carry the ALIAS -> resolve to the snapshot to find the price.
    ``agent_tokens.input`` INCLUDES ``cached_input`` (billed at the cached price)."""
    # TODO(Block 3.5 – agent cost): price one attempt of the target agent
    try:
        alias = rec["config"]["target_model"]
        snapshot = alias_to_snapshot(registry)[alias]
        rates = pricing["snapshots"][snapshot]
        tokens = rec["agent_tokens"]
        input_tokens = tokens["input"]
        cached_tokens = tokens["cached_input"]
        output_tokens = tokens["output"]
    except KeyError as exc:
        raise ValueError(f"missing model, pricing, or token field: {exc}") from exc
    if (any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            or value < 0 for value in (input_tokens, cached_tokens, output_tokens))
            or cached_tokens > input_tokens):
        raise ValueError("agent token counts must be finite, non-negative, and cached_input <= input")
    uncached_tokens = input_tokens - cached_tokens
    return (uncached_tokens * rates["input"] + cached_tokens * rates["cached_input"]
            + output_tokens * rates["output"]) / 1_000_000


def sim_cost_usd(rec: dict, registry: dict, pricing: dict) -> float:
    """User-simulator cost of ONE attempt (eval overhead, never cached)."""
    # TODO(Block 3.6 – simulator cost): price one attempt of the user simulator
    try:
        alias = rec["config"]["user_simulator"]
        snapshot = alias_to_snapshot(registry)[alias]
        rates = pricing["snapshots"][snapshot]
        tokens = rec["sim_tokens"]
        input_tokens, output_tokens = tokens["input"], tokens["output"]
    except KeyError as exc:
        raise ValueError(f"missing simulator, pricing, or token field: {exc}") from exc
    if any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
           or value < 0 for value in (input_tokens, output_tokens)):
        raise ValueError("simulator token counts must be finite and non-negative")
    return (input_tokens * rates["input"] + output_tokens * rates["output"]) / 1_000_000


def unit_economics(records: list[dict], registry: dict, pricing: dict) -> dict:
    """Return a dict with (USD / seconds, NOT rounded):
      n_attempts, n_trials, n_solved                 (n_solved = trials whose final attempt passed)
      agent_cost_total_usd                           all attempts: pass + fail + error retries
      eval_overhead_usd                              simulator cost of all attempts (+ judge: none here)
      cost_per_solved_task_usd = agent_cost_total_usd / n_solved
      wall_clock_total_sec                           all attempts
      latency_per_solved_task_sec = wall_clock_total_sec / n_solved
      p50_latency_sec, p95_latency_sec               over SOLVED trials, where a trial's latency is the SUM of the
                                                     wall_clock_sec of all its attempts; np.percentile (linear)
      full_run_cost_usd = agent_cost_total_usd + eval_overhead_usd
    If n_solved == 0 the per-solved values are float('inf').
    """
    # TODO(Block 3.7 – unit economics): cost and latency per solved task, P50/P95, eval overhead
    finals = final_attempts(records)
    n_solved = sum(rec["status"] == "pass" for rec in finals.values())
    agent_cost = sum(agent_cost_usd(rec, registry, pricing) for rec in records)
    eval_overhead = sum(sim_cost_usd(rec, registry, pricing) for rec in records)
    wall_clock_total = sum(rec["wall_clock_sec"] for rec in records)

    latency_by_trial: dict[tuple[str, int], float] = defaultdict(float)
    for rec in records:
        latency_by_trial[(rec["task_id"], rec["trial"])] += rec["wall_clock_sec"]
    solved_latencies = [latency_by_trial[key] for key, rec in finals.items() if rec["status"] == "pass"]
    if solved_latencies:
        p50, p95 = np.percentile(solved_latencies, [50, 95], method="linear")
        p50, p95 = float(p50), float(p95)
    else:
        p50 = p95 = float("inf")
    per_solved_cost = agent_cost / n_solved if n_solved else float("inf")
    per_solved_latency = wall_clock_total / n_solved if n_solved else float("inf")
    return {
        "n_attempts": len(records),
        "n_trials": len(finals),
        "n_solved": n_solved,
        "agent_cost_total_usd": agent_cost,
        "eval_overhead_usd": eval_overhead,
        "cost_per_solved_task_usd": per_solved_cost,
        "wall_clock_total_sec": wall_clock_total,
        "latency_per_solved_task_sec": per_solved_latency,
        "p50_latency_sec": p50,
        "p95_latency_sec": p95,
        "full_run_cost_usd": agent_cost + eval_overhead,
    }


def reliability(records: list[dict], k: int) -> dict:
    """pass^1 (+ Wilson CI over all trials, + bootstrap CI), pass^k (+ bootstrap CI) and the pass^j curve
    for j = 1..min n. Requires every task to have n >= k trials (raise ValueError otherwise)."""
    counts = per_task_counts(records)
    if not counts:
        raise ValueError("reliability requires at least one completed trial")
    if any(n < k for _, n in counts.values()):
        raise ValueError("some task has fewer than k trials — rerun before reporting pass^k")
    v1, vk = pass_k_values(counts, 1), pass_k_values(counts, k)
    succ, tot = sum(c for c, _ in counts.values()), sum(n for _, n in counts.values())
    n_min = min(n for _, n in counts.values())
    return {
        "N_tasks": len(counts), "n_trials": n_min, "k": k,
        "pass_1": float(np.mean(v1)), "pass_1_wilson_ci": list(wilson_ci(succ, tot)),
        "pass_1_bootstrap_ci": list(bootstrap_ci(v1)),
        "pass_k": float(np.mean(vk)), "pass_k_bootstrap_ci": list(bootstrap_ci(vk)),
        "pass_curve": {j: float(np.mean(pass_k_values(counts, j))) for j in range(1, n_min + 1)},
    }
