"""Block 1 — Audit the 60-trajectory calibration slice.

Input : calibration/retail_60_trajectories.jsonl  (scored by the LEGACY v0.2.4 projection checker!)
        calibration/peer_audit_6.csv               (teammate B's double-audit of 6 trajectories = 10%)
Output: reports/audit_60_trajectories.csv, reports/audit_label_stats.csv, reports/audit_adjudication.csv,
        reports/audit_exclusions.json, slices/retail_dev_clean_task_ids.json

Labelling contract (ONE root-cause label per trajectory, first matching rule in this precedence wins):

  1. Env-Flake            (a) the trajectory started from a dirty DB: initial_db_hash != hash of a fresh DB, or
                          (b) a TOOL message whose content starts with "Error:" contains an infra marker
                              AND the strict re-check of the trajectory is a FAIL.
  2. Simulator-Drift      any of: (a) a USER message mentions an order id (regex) that does not belong to the
                          task's user in the fresh DB; (b) a USER message contains a persona-break marker;
                          (c) premature stop: the last user message contains the stop token and the last
                          assistant message BEFORE it does not contain a closing marker (or there is none).
  3. Ambiguous-Instruction  TASK-level. Consider the task's trajectories that are not (1)/(2). If at least one of
                          them has a USER message with an uncertainty marker AND their strict replayed end-state
                          hashes take >= 2 distinct values, all of them are Ambiguous-Instruction.
  4. Checker-Bug          (a) TASK-level: the golden answer is invalid (see ``golden_problems``), or
                          (b) the legacy reward (``checker.reward``) disagrees with the strict re-check.
  5. Valid                otherwise.

Actions: Valid->Keep, Ambiguous-Instruction->Exclude, Simulator-Drift->Flag, Env-Flake->Rerun,
         Checker-Bug->Exclude when the golden is invalid, otherwise "Patch Checker" (the pinned v0.3.1 strict
         checker already fixes the legacy false positive, so the task stays).
"""
from __future__ import annotations

import random
import re
import statistics
from collections import Counter, defaultdict

from benchmarks.tau2_bench_lite import (RetailEnv, WRITE_TOOLS, end_state_hash, fresh_db_hash, golden_final_db,
                                        load_fresh_db, load_tasks)

from .common import (AUDIT_LABELS, CALIBRATION, CONFIG, REPORTS, SLICES, load_yaml, read_csv, read_jsonl,
                     tool_calls_with_results, tool_messages, user_messages, write_csv, write_json)
from .policy_rules import ALLOWED_CANCEL_REASONS, check_action

AUDIT_COLUMNS = ["trajectory_id", "task_id", "raw_status", "audit_label", "action", "evidence_note",
                 "triage_priority", "strict_status"]


# ----------------------------------------------------------------------------------------- re-check
def successful_write_calls(traj: dict) -> list[dict]:
    """Write tool calls (name in WRITE_TOOLS) whose LOGGED result does not start with "Error", in order.
    A call that errored (bad args, 429, timeout...) never touched the DB and must not be replayed."""
    # TODO(Block 1.2 – successful write calls): keep write calls whose logged result is not an error
    return [call for call, result in tool_calls_with_results(traj)
            if call["name"] in WRITE_TOOLS and result and not result.startswith("Error")]


def replay_end_state_hash(traj: dict) -> str:
    """Strict end-state hash obtained by replaying the successful write calls on a FRESH environment."""
    # TODO(Block 1.3 – replay end state): replay the successful writes on a fresh env and hash the DB
    env = RetailEnv()
    for call in successful_write_calls(traj):
        env.call(call["name"], call["arguments"])
    return end_state_hash(env.db)


def golden_problems(task: dict) -> list[str]:
    """Why the golden answer of ``task`` is invalid ([] if it is valid).

    * replay the golden actions in order on a fresh RetailEnv; BEFORE each action run
      ``check_action(env.db, name, arguments)``; every violation -> "golden <name> violates <rule>"
    * every intent that carries an explicit ``order_id`` must be served by a golden write action on that same
      order_id — except a cancel intent whose reason is not allowed (correct answer = refuse);
      otherwise -> "no golden action on <order_id> requested by the user"
    """
    # TODO(Block 1.4 – golden answer check): validate the golden answer against the policy and the task intents
    problems = []
    env = RetailEnv()
    golden_order_ids = set()
    for action in task["golden_actions"]:
        name, arguments = action["name"], action["arguments"]
        if name in WRITE_TOOLS:
            golden_order_ids.add(arguments.get("order_id"))
        for rule in check_action(env.db, name, arguments):
            problems.append(f"golden {name} violates {rule}")
        result = env.call(name, arguments)
        if result.startswith("Error"):
            problems.append(f"golden {name} failed: {result}")

    for intent in task["intents"]:
        order_id = intent.get("order_id")
        if order_id is None:
            continue
        if intent.get("type") == "cancel" and intent.get("reason") not in ALLOWED_CANCEL_REASONS:
            continue
        if order_id not in golden_order_ids:
            problems.append(f"no golden action on {order_id} requested by the user")
    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    # TODO(Block 1.5 – Env-Flake detector): dirty initial DB, or infra error that caused a failure
    initial_hash = traj["initial_db_hash"]
    if initial_hash != fresh_hash:
        return f"initial DB hash {initial_hash} differs from fresh hash {fresh_hash}"
    if not strict_pass:
        markers = [marker.lower() for marker in rules["infra_markers"]]
        for message in tool_messages(traj):
            content = message["content"]
            if not content.startswith("Error:"):
                continue
            matched = next((marker for marker in markers if marker in content.lower()), None)
            if matched:
                return f"strict replay FAIL; tool error contains infrastructure marker '{matched}': {content}"
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    # TODO(Block 1.6 – Simulator-Drift detector): unknown order id / persona break / premature stop
    own_order_ids = set(fresh_db["users"][task["user_id"]]["orders"])
    order_pattern = re.compile(rules["order_id_regex"])
    for message in user_messages(traj):
        for order_id in order_pattern.findall(message):
            if order_id not in own_order_ids:
                return f"user message mentions order {order_id}, which does not belong to {task['user_id']}"

    persona_markers = [marker.lower() for marker in rules["persona_break_markers"]]
    for message in user_messages(traj):
        matched = next((marker for marker in persona_markers if marker in message.lower()), None)
        if matched:
            return f"user message contains persona-break marker '{matched}'"

    messages = traj["messages"]
    last_user_index = next((i for i in range(len(messages) - 1, -1, -1)
                            if messages[i]["role"] == "user"), None)
    if last_user_index is not None:
        last_user = messages[last_user_index]["content"]
        stop_token = rules["stop_token"]
        if stop_token in last_user:
            last_assistant = next((messages[i]["content"] for i in range(last_user_index - 1, -1, -1)
                                   if messages[i]["role"] == "assistant"), None)
            closing_markers = [marker.lower() for marker in rules["closing_markers"]]
            if last_assistant is None or not any(marker in last_assistant.lower() for marker in closing_markers):
                return f"premature stop token '{stop_token}' without an assistant closing marker"
    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    # TODO(Block 1.7 – robust z-score): modified z-score as defined in the docstring
    if not values:
        return []
    center = statistics.median(values)
    mad = statistics.median(abs(value - center) for value in values)
    if mad == 0:
        return [0.0] * len(values)
    return [0.6745 * (value - center) / mad for value in values]


def triage(trajs: list[dict], rules: dict) -> dict[str, int]:
    """Priority per trajectory_id:
      1 = raw_status fail (read 100%)
      2 = suspicious pass: user turns (= number of USER messages) <= suspicious_max_user_turns, OR no successful
          write call, OR |robust z| of total agent tokens (input + output) > robust_z_threshold. The z-scores are
          computed over ALL trajectories of the slice.
      3 = random sample of the remaining passes: ``random.Random(seed).sample(sorted(remaining_ids), k)``
          (k = min(random_sample_size, len(remaining)))
      4 = remaining passes (covered by the automated rules only)
    """
    # TODO(Block 1.8 – triage): assign priority 1-4 to every trajectory
    token_totals = [traj["agent_tokens"]["input"] + traj["agent_tokens"]["output"] for traj in trajs]
    z_scores = robust_z(token_totals)
    triage_rules = rules["triage"]
    priority, remaining_passes = {}, []
    for traj, z_score in zip(trajs, z_scores):
        trajectory_id = traj["trajectory_id"]
        if traj["raw_status"] == "fail":
            priority[trajectory_id] = 1
        elif (sum(message["role"] == "user" for message in traj["messages"])
              <= triage_rules["suspicious_max_user_turns"]
              or not successful_write_calls(traj)
              or abs(z_score) > triage_rules["robust_z_threshold"]):
            priority[trajectory_id] = 2
        else:
            remaining_passes.append(trajectory_id)

    sample_size = min(triage_rules["random_sample_size"], len(remaining_passes))
    sampled = set(random.Random(triage_rules["random_seed"]).sample(
        sorted(remaining_passes), sample_size))
    for trajectory_id in remaining_passes:
        priority[trajectory_id] = 3 if trajectory_id in sampled else 4
    return priority


# ------------------------------------------------------------------------------------------ labelling
def label_trajectories(trajs: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """Apply the labelling contract (module docstring). Return one row per trajectory with the keys of
    AUDIT_COLUMNS, in the input order. ``raw_status``/``strict_status`` are "pass"/"fail".
    ``evidence_note`` must be non-empty for every label and must say WHY (ids, hashes, markers...)."""
    fresh_hash, fresh_db = fresh_db_hash(), load_fresh_db()
    prio = triage(trajs, rules)
    golden_hash, golden_bad = {}, {}
    for tid in {t["task_id"] for t in trajs}:
        golden_hash[tid] = end_state_hash(golden_final_db(tasks[tid]))
        golden_bad[tid] = golden_problems(tasks[tid])

    rows, info = [], {}
    # TODO(Block 1.9 – strict re-check): per-trajectory replay + Env-Flake + Simulator-Drift
    for traj in trajs:
        task_id = traj["task_id"]
        strict_hash = replay_end_state_hash(traj)
        strict_pass = strict_hash == golden_hash[task_id]
        env_evidence = env_flake_evidence(traj, strict_pass, fresh_hash, rules)
        sim_evidence = sim_drift_evidence(traj, tasks[task_id], fresh_db, rules)
        info[traj["trajectory_id"]] = {
            "strict_hash": strict_hash,
            "strict_pass": strict_pass,
            "env_evidence": env_evidence,
            "sim_evidence": sim_evidence,
        }

    # TODO(Block 1.10 – ambiguity rule): task-level Ambiguous-Instruction (rule 3)
    ambiguous_tasks = set()
    trajectories_by_task = defaultdict(list)
    for traj in trajs:
        result = info[traj["trajectory_id"]]
        if result["env_evidence"] is None and result["sim_evidence"] is None:
            trajectories_by_task[traj["task_id"]].append(traj)
    for task_id, candidates in trajectories_by_task.items():
        hashes = {info[traj["trajectory_id"]]["strict_hash"] for traj in candidates}
        if len(hashes) >= 2 and any(has_uncertainty(traj, rules) for traj in candidates):
            ambiguous_tasks.add(task_id)

    # TODO(Block 1.11 – final label): apply the precedence, choose the action, write the evidence
    for traj in trajs:
        trajectory_id, task_id = traj["trajectory_id"], traj["task_id"]
        result = info[trajectory_id]
        golden_issues = golden_bad[task_id]
        strict_pass = result["strict_pass"]

        if result["env_evidence"] is not None:
            label, action, evidence = "Env-Flake", "Rerun", result["env_evidence"]
        elif result["sim_evidence"] is not None:
            label, action, evidence = "Simulator-Drift", "Flag", result["sim_evidence"]
        elif task_id in ambiguous_tasks:
            label, action = "Ambiguous-Instruction", "Exclude"
            task_hashes = sorted({info[candidate["trajectory_id"]]["strict_hash"]
                                  for candidate in trajectories_by_task[task_id]})
            uncertain_message = next(
                message for candidate in trajectories_by_task[task_id] if has_uncertainty(candidate, rules)
                for message in user_messages(candidate)
                if any(marker in message.lower() for marker in rules["uncertainty_markers"]))
            evidence = (f"user uncertainty '{uncertain_message}'; eligible strict replay hashes differ: "
                        + ", ".join(task_hashes))
        elif golden_issues:
            label, action = "Checker-Bug", "Exclude"
            evidence = "; ".join(golden_issues)
        elif traj["checker"]["reward"] != int(strict_pass):
            label, action = "Checker-Bug", "Patch Checker"
            evidence = (f"legacy reward {traj['checker']['reward']} disagrees with strict replay "
                        f"{'pass' if strict_pass else 'fail'} at hash {result['strict_hash']}")
        else:
            label, action = "Valid", "Keep"
            evidence = f"strict replay {'pass' if strict_pass else 'fail'} matches legacy reward and valid golden"

        rows.append({
            "trajectory_id": trajectory_id,
            "task_id": task_id,
            "raw_status": traj["raw_status"],
            "audit_label": label,
            "action": action,
            "evidence_note": evidence,
            "triage_priority": prio[trajectory_id],
            "strict_status": "pass" if strict_pass else "fail",
        })
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    # TODO(Block 1.12 – Cohen's kappa): agreement between the two auditors
    if len(a) != len(b):
        raise ValueError("both auditors must label the same number of items")
    if not a:
        return 1.0
    labels = set(a) | set(b)
    observed = sum(left == right for left, right in zip(a, b)) / len(a)
    counts_a, counts_b = Counter(a), Counter(b)
    expected = sum((counts_a[label] / len(a)) * (counts_b[label] / len(b)) for label in labels)
    return 1.0 if expected == 1.0 else (observed - expected) / (1.0 - expected)


def adjudicate(rows: list[dict], peer: list[dict]) -> tuple[list[dict], list[dict], float]:
    """Merge teammate B's labels for the double-audited trajectories.

    Rule: agree -> keep; disagree and EITHER says Ambiguous-Instruction -> Ambiguous-Instruction (action Exclude,
    evidence prefixed "adjudicated: expert unsure;"); otherwise keep the primary (evidence-backed) label.
    Returns (updated rows [new list, same order], adjudication rows, kappa computed on the ORIGINAL labels).
    Adjudication row keys: trajectory_id, primary_label, peer_label, final_label, rule
    (rule in {"agree", "ambiguity-wins", "evidence-wins"}).
    """
    # TODO(Block 1.13 – adjudication): merge the teammate's labels with the adjudication rule
    row_indices = {row["trajectory_id"]: index for index, row in enumerate(rows)}
    updated = [dict(row) for row in rows]
    adjudication_rows = []
    primary_labels, peer_labels = [], []

    for peer_row in peer:
        trajectory_id = peer_row["trajectory_id"]
        if trajectory_id not in row_indices:
            raise ValueError(f"peer audit references unknown trajectory {trajectory_id}")
        index = row_indices[trajectory_id]
        primary_label = rows[index]["audit_label"]
        peer_label = peer_row["audit_label"]
        if primary_label == peer_label:
            final_label, rule = primary_label, "agree"
        elif "Ambiguous-Instruction" in (primary_label, peer_label):
            final_label, rule = "Ambiguous-Instruction", "ambiguity-wins"
            updated[index]["action"] = "Exclude"
            updated[index]["evidence_note"] = (
                "adjudicated: expert unsure; " + updated[index]["evidence_note"])
        else:
            final_label, rule = primary_label, "evidence-wins"

        updated[index]["audit_label"] = final_label
        adjudication_rows.append({
            "trajectory_id": trajectory_id,
            "primary_label": primary_label,
            "peer_label": peer_label,
            "final_label": final_label,
            "rule": rule,
        })
        primary_labels.append(primary_label)
        peer_labels.append(peer_label)

    return updated, adjudication_rows, cohen_kappa(primary_labels, peer_labels)


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    # TODO(Block 1.14 – exclusion log): one entry per excluded task
    excluded_by_task = defaultdict(list)
    for row in rows:
        if row["action"] == "Exclude":
            excluded_by_task[row["task_id"]].append(row)

    result = []
    for task_id, task_rows in sorted(excluded_by_task.items()):
        reason = ("Ambiguous-Instruction" if any(row["audit_label"] == "Ambiguous-Instruction"
                                                  for row in task_rows) else "Checker-Bug")
        result.append({
            "id": task_id,
            "reason": reason,
            "trajectories": sorted(row["trajectory_id"] for row in task_rows),
        })
    return result


def label_stats(rows: list[dict]) -> list[dict]:
    n = len(rows)
    c = Counter(r["audit_label"] for r in rows)
    return [{"audit_label": l, "count": c[l], "share": round(c[l] / n, 4)} for l in AUDIT_LABELS]


def run_block1() -> dict:
    rules = load_yaml(CONFIG / "audit_rules.yaml")
    trajs = read_jsonl(CALIBRATION / "retail_60_trajectories.jsonl")
    tasks = load_tasks()
    rows = label_trajectories(trajs, tasks, rules)
    rows, adj, kappa = adjudicate(rows, read_csv(CALIBRATION / "peer_audit_6.csv"))
    excl = exclusions(rows)
    write_csv(REPORTS / "audit_60_trajectories.csv", rows, AUDIT_COLUMNS)
    write_csv(REPORTS / "audit_label_stats.csv", label_stats(rows), ["audit_label", "count", "share"])
    write_csv(REPORTS / "audit_adjudication.csv", adj,
              ["trajectory_id", "primary_label", "peer_label", "final_label", "rule"])
    write_json(REPORTS / "audit_exclusions.json", {"cohen_kappa_double_audit": round(kappa, 4), "exclusions": excl})
    dev = read_json_ids(SLICES / "retail_dev_task_ids.json")
    excluded = {e["id"] for e in excl}
    write_json(SLICES / "retail_dev_clean_task_ids.json",
               {"slice": "retail_dev_clean", "benchmark": "tau2-bench-retail", "derived_from": "retail_dev_task_ids.json",
                "excluded": sorted(excluded), "task_ids": [t for t in dev if t not in excluded]})
    return {"rows": rows, "kappa": kappa, "exclusions": excl}


def read_json_ids(path) -> list[str]:
    import json
    data = json.loads(path.read_text())
    return data["task_ids"] if isinstance(data, dict) else data
