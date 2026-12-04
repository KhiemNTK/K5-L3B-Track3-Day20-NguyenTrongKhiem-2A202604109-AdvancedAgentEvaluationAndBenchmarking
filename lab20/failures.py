"""Block 3.3 — 5-bucket MECE failure breakdown of the dev-baseline run.

Every FAILED trial (final attempt status 'fail' or 'error') gets exactly ONE bucket: the first rule that fires.

  5a Harness / Infra Error        status == 'error' OR termination_reason in {'infra_error', 'max_turns'}
  4 Simulator / Ambiguity Breakdown   audit.sim_drift_evidence(...) fires OR audit.has_uncertainty(...)
  2 Tool Schema / Arg Error       a WRITE tool call returned "Error: ..." and no LATER call to the same tool name
                                  succeeded (the agent never recovered)
  1 Policy / Reasoning Violation  replaying the successful write calls in order on a fresh env, at least one
                                  violates policy_rules.check_action (evaluated on the DB *before* that call)
  5b Harness / Infra Error        some TOOL message contains "[truncated by harness]" AND the trajectory has no
                                  successful write call (the agent never saw the data it needed)
  3 Context / State Tracking Loss  the agent performed FEWER successful write calls than the golden answer has,
                                  or wrote to an order that no golden action touches
  Other                           none of the above (should stay < 15 %)

Evaluation order: 5a -> 4 -> 2 -> 1 -> 5b -> 3 -> Other (MECE by construction).
"""
from __future__ import annotations

import copy
from collections import Counter

from benchmarks.tau2_bench_lite import RetailEnv, WRITE_TOOLS, load_fresh_db

from . import audit
from .common import FAILURE_BUCKETS, OTHER_BUCKET, tool_calls_with_results, tool_messages, user_messages
from .ofat import final_attempts
from .policy_rules import check_action

TRUNC = "[truncated by harness]"


def classify_failure(rec: dict, task: dict, rules: dict, fresh_db: dict | None = None) -> tuple[str, str]:
    """Return (bucket, evidence) for ONE failed final attempt."""
    fresh_db = load_fresh_db() if fresh_db is None else fresh_db
    calls = tool_calls_with_results(rec)
    good_writes = audit.successful_write_calls(rec)
    # TODO(Block 3.8 – failure rules: infra & simulator): rules 5a and 4
    if rec.get("status") == "error" or rec.get("termination_reason") in {"infra_error", "max_turns"}:
        return (FAILURE_BUCKETS[4],
                f"status={rec.get('status')}; termination_reason={rec.get('termination_reason')}")

    sim_evidence = audit.sim_drift_evidence(rec, task, fresh_db, rules)
    if sim_evidence is not None:
        return FAILURE_BUCKETS[3], sim_evidence
    if audit.has_uncertainty(rec, rules):
        markers = [marker for marker in rules["uncertainty_markers"]
                   if any(marker.lower() in message.lower() for message in user_messages(rec))]
        return FAILURE_BUCKETS[3], f"user uncertainty marker(s): {', '.join(markers)}"
    # TODO(Block 3.9 – failure rule: tool error): rule 2 (unrecovered tool error)
    for index, (call, result) in enumerate(calls):
        if call.get("name") not in WRITE_TOOLS or not isinstance(result, str) or not result.startswith("Error:"):
            continue
        recovered = any(later.get("name") == call["name"] and later_result
                        and not later_result.startswith("Error:")
                        for later, later_result in calls[index + 1:])
        if not recovered:
            call_id = call.get("id", "unknown")
            return FAILURE_BUCKETS[1], (f"write call {call_id} ({call['name']}) returned {result} "
                                        "with no later successful call to that tool")
    # TODO(Block 3.10 – failure rule: policy): rule 1 (replay, check before applying each write)
    env = RetailEnv(db=copy.deepcopy(fresh_db))
    violations = []
    for call in good_writes:
        args = call.get("arguments", {})
        rule_ids = check_action(env.db, call["name"], args)
        if rule_ids:
            violations.append(f"{call.get('id', 'unknown')} {call['name']} violates {','.join(rule_ids)}")
        env.call(call["name"], args)
    if violations:
        return FAILURE_BUCKETS[0], "; ".join(violations)
    # TODO(Block 3.11 – failure rules: truncation & state): rule 5b, rule 3, else Other
    truncated = any(TRUNC in message.get("content", "") for message in tool_messages(rec))
    if truncated and not good_writes:
        return FAILURE_BUCKETS[4], f"tool output contains {TRUNC!r} and there are no successful write calls"

    golden_writes = [action for action in task["golden_actions"] if action["name"] in WRITE_TOOLS]
    if len(good_writes) < len(golden_writes):
        return (FAILURE_BUCKETS[2],
                f"successful write calls {len(good_writes)} < golden write actions {len(golden_writes)}")
    golden_orders = {action["arguments"].get("order_id") for action in golden_writes}
    extra_orders = sorted({call.get("arguments", {}).get("order_id") for call in good_writes} - golden_orders,
                          key=lambda value: "" if value is None else str(value))
    if extra_orders:
        return FAILURE_BUCKETS[2], f"successful writes touched order(s) absent from golden actions: {extra_orders}"
    return (OTHER_BUCKET,
            f"no failure rule matched ({len(good_writes)} successful write calls; "
            f"{len(golden_writes)} golden write actions)")


def failure_breakdown(records: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """One row per failed trial, sorted by (task_id, trial): task_id, trial, attempt, status, bucket, evidence."""
    fresh = load_fresh_db()
    rows = []
    for (tid, trial), r in sorted(final_attempts(records).items()):
        if r["status"] == "pass":
            continue
        bucket, ev = classify_failure(r, tasks[tid], rules, fresh)
        rows.append({"task_id": tid, "trial": trial, "attempt": r["attempt"], "status": r["status"],
                     "bucket": bucket, "evidence": ev})
    return rows


def prioritise(rows: list[dict], leverage: dict[str, float]) -> list[dict]:
    """Frequency x Fix-Leverage matrix. One row per bucket in FAILURE_BUCKETS + [OTHER_BUCKET] with keys
    bucket, count, share (= count / total failures, round 4), leverage, priority_score (= share * leverage,
    round 4), rank (1 = highest score; ties broken by higher count, then bucket name). Sorted by rank."""
    # TODO(Block 3.12 – prioritisation): Frequency x Fix-Leverage ranking
    buckets = [*FAILURE_BUCKETS, OTHER_BUCKET]
    unknown = {row["bucket"] for row in rows} - set(buckets)
    if unknown:
        raise ValueError(f"unknown failure bucket(s): {sorted(unknown)}")
    missing_leverage = set(buckets) - set(leverage)
    if missing_leverage:
        raise ValueError(f"missing fix leverage for bucket(s): {sorted(missing_leverage)}")
    for bucket in buckets:
        value = leverage[bucket]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
            raise ValueError(f"fix leverage for {bucket!r} must be between 0 and 1")

    counts = Counter(row["bucket"] for row in rows)
    total = len(rows)
    result = []
    for bucket in buckets:
        share = round(counts[bucket] / total, 4) if total else 0.0
        fix_leverage = float(leverage[bucket])
        result.append({
            "bucket": bucket,
            "count": counts[bucket],
            "share": share,
            "leverage": fix_leverage,
            "priority_score": round(share * fix_leverage, 4),
        })
    result.sort(key=lambda row: (-row["priority_score"], -row["count"], row["bucket"]))
    for rank, row in enumerate(result, start=1):
        row["rank"] = rank
    return result
