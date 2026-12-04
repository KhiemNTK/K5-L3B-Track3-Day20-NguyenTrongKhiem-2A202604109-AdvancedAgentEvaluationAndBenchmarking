"""Block 3.4 — build, validate and freeze baseline_manifest.yaml (Gate 4)."""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from pathlib import Path

import yaml

from .common import BENCH_DIR, CONFIG, HARNESS_DIR, ROOT, SLICES, load_yaml
from .preflight import check_lockfile, sha256_file, tree_sha256, verify_checksums, verify_harness_pin

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ICT = timezone(timedelta(hours=7))


def harness_commit_sha(path: Path = HARNESS_DIR) -> dict:
    """Commit SHA of the team harness.
    * inside a git work tree whose top level is this lab folder: ``git rev-parse HEAD`` + ``dirty`` =
      (``git status --porcelain -- <path>`` non-empty), source "git";
    * otherwise (e.g. a zip hand-out, or the lab unpacked inside some unrelated outer repository whose HEAD says
      nothing about this harness): sha1 of the tree_sha256 string of the harness folder, source "content-sha1",
      dirty False.
    Return {"sha": 40-hex, "source": ..., "dirty": bool}."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        if Path(top).resolve() != ROOT.resolve():
            raise subprocess.CalledProcessError(1, "git")
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=path, capture_output=True,
                               text=True, check=True).stdout.strip() != ""
        if SHA1_RE.match(sha):
            return {"sha": sha, "source": "git", "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        pass
    return {"sha": hashlib.sha1(tree_sha256(path).encode()).hexdigest(), "source": "content-sha1", "dirty": False}


def compute_budget_cap(full_run_cost_usd: float, sprint_plan: dict) -> float:
    """Hard budget cap for N21-N23 = full_run_cost x (sum of sprint full_runs + regression_runs) x (1 + safety_margin),
    rounded UP to the next cent (beware float noise: round to 6 decimals before the ceiling)."""
    # TODO(Block 3.13 – budget cap N21-N23): round up to the cent without float noise
    try:
        run_cost = Decimal(str(full_run_cost_usd))
        sprints = sprint_plan["sprints"]
        if not isinstance(sprints, dict):
            raise ValueError("sprints must be a mapping")
        run_counts = [sprint["full_runs"] for sprint in sprints.values()]
        regression_runs = sprint_plan["regression_runs"]
        safety_margin = Decimal(str(sprint_plan["safety_margin"]))
    except (KeyError, TypeError, AttributeError, InvalidOperation) as exc:
        raise ValueError("invalid full-run cost or sprint plan") from exc

    if not run_cost.is_finite() or run_cost < 0:
        raise ValueError("full_run_cost_usd must be a finite, non-negative number")
    if (not run_counts or any(not isinstance(count, int) or isinstance(count, bool) or count < 0
                               for count in run_counts)
            or not isinstance(regression_runs, int) or isinstance(regression_runs, bool) or regression_runs < 0):
        raise ValueError("sprint full_runs and regression_runs must be non-negative integers")
    if not safety_margin.is_finite() or safety_margin < 0:
        raise ValueError("safety_margin must be a finite, non-negative number")

    planned_runs = sum(run_counts) + regression_runs
    if planned_runs < 1:
        raise ValueError("sprint plan must include at least one planned run")
    raw_cap = run_cost * planned_runs * (Decimal(1) + safety_margin)
    rounded_six = raw_cap.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    rounded_cent = (rounded_six * 100).to_integral_value(rounding=ROUND_CEILING) / 100
    return float(rounded_cent)


def build_manifest(team_name: str, baseline: dict, exclusions: list[dict], k: int, n_trials: int,
                   harness: str = "team", simulator: str = "ref", model: str = "team",
                   frozen_at: str | None = None) -> dict:
    """Assemble the manifest following the template in the lab guide (same keys, same order).

    * benchmark.repo_commit_sha  <- PIN.json commit_sha (only if the tree hash still matches PIN.json, else raise)
    * benchmark.task_ids_sha256  <- sha256 of the ORIGINAL slices/retail_dev_task_ids.json (must match SHA256SUMS)
    * benchmark.total_tasks      <- number of ids in that file; also add evaluated_tasks (after exclusions)
    * harness.git_commit_sha     <- harness_commit_sha() (the team's own commit) + sha_source + dirty
    * harness.release_sha / release_tree_match <- agent_harness/PIN.json and verify_harness_pin(HARNESS_DIR)
    * harness.system_prompt_sha256 <- sha256 of the prompt file of the harness used for the baseline
    * models.*                   <- SNAPSHOT ids (never aliases) + params from config/models.yaml
    * protocol.hard_budget_cap_usd_n21_n23 <- compute_budget_cap(baseline full_run_cost_usd, sprint_plan)
    * baseline_metrics           <- rounded: rates 4 d.p., USD 4 d.p., seconds 2 d.p.
    * environment                <- python version, requirements.lock sha256 and the INSTALLED versions
                                    (check_lockfile); refuse to build if the lockfile check fails
    """
    registry = load_yaml(CONFIG / "models.yaml")
    guard = load_yaml(CONFIG / "eval_config.yaml")["guardrails"]
    pin = json.loads((BENCH_DIR / "PIN.json").read_text())
    rel = baseline["reliability"]
    econ = baseline["economics"]
    # TODO(Block 3.14 – build manifest): fill every field; refuse an unpinned benchmark or a wrong lockfile
    pin_result = {"ok": tree_sha256(BENCH_DIR) == pin["tree_sha256"]}
    if not pin_result["ok"]:
        raise ValueError("benchmark tree does not match benchmarks/tau2_bench_lite/PIN.json")

    sums = verify_checksums(SLICES / "SHA256SUMS")
    if not sums or not all(sums.values()):
        raise ValueError("one or more slice files do not match slices/SHA256SUMS")
    task_ids_path = SLICES / "retail_dev_task_ids.json"
    task_ids_data = json.loads(task_ids_path.read_text(encoding="utf-8"))
    task_ids = task_ids_data["task_ids"] if isinstance(task_ids_data, dict) else task_ids_data
    if (not isinstance(task_ids, list) or not task_ids
            or any(not isinstance(task_id, str) or not task_id for task_id in task_ids)
            or len(task_ids) != len(set(task_ids))):
        raise ValueError("the original retail dev slice must contain unique, non-empty task IDs")

    exclusion_rows = sorted((dict(item) for item in exclusions), key=lambda item: str(item.get("id", "")))
    excluded_ids = [item.get("id") for item in exclusion_rows]
    if (any(not isinstance(task_id, str) or not task_id for task_id in excluded_ids)
            or len(excluded_ids) != len(set(excluded_ids))
            or not set(excluded_ids) <= set(task_ids)):
        raise ValueError("audit exclusions must have unique IDs contained in the original retail dev slice")
    evaluated_tasks = len(task_ids) - len(excluded_ids)
    if evaluated_tasks < 1 or rel.get("N_tasks") != evaluated_tasks or baseline["metadata"].get("N") != evaluated_tasks:
        raise ValueError("baseline task count does not match the original slice minus audit exclusions")

    baseline_config = baseline["metadata"].get("config")
    requested_config = {"harness": harness, "simulator": simulator, "model": model}
    if baseline_config != requested_config:
        raise ValueError("manifest config does not match the configuration measured by the baseline")
    if rel.get("k") != k or rel.get("n_trials") != n_trials or baseline["metadata"].get("k") != k \
            or baseline["metadata"].get("n") != n_trials:
        raise ValueError("manifest k/n_trials do not match the measured baseline")

    harness_pin = verify_harness_pin(HARNESS_DIR)
    if not harness_pin["ok"]:
        raise ValueError("team harness does not match the instructor-pinned C-M1 release")
    harness_sha = harness_commit_sha()
    prompt_path = ROOT / registry["harnesses"][harness]["system_prompt"]
    if not prompt_path.is_file():
        raise ValueError(f"configured system prompt does not exist: {prompt_path}")

    target = registry["targets"][model]
    user_simulator = registry["simulators"][simulator]
    lock_path = ROOT / "requirements.lock"
    lock = check_lockfile(lock_path)
    if not lock["ok"]:
        raise ValueError("requirements.lock does not match the installed environment: "
                         + "; ".join(lock["mismatches"]))

    sprint_plan = load_yaml(CONFIG / "sprint_plan.yaml")
    eval_config = load_yaml(CONFIG / "eval_config.yaml")
    guard = eval_config["guardrails"]
    frozen_timestamp = (datetime.now(ICT).isoformat(timespec="seconds")
                        if frozen_at is None else frozen_at)
    manifest = {
        "team_name": team_name,
        "frozen_at": frozen_timestamp,
        "benchmark": {
            "name": baseline["metadata"]["domain"],
            "version": pin.get("version"),
            "repo_commit_sha": pin["commit_sha"],
            "task_ids_sha256": sha256_file(task_ids_path),
            "total_tasks": len(task_ids),
            "evaluated_tasks": evaluated_tasks,
            "audit_exclusions": exclusion_rows,
        },
        "harness": {
            "git_commit_sha": harness_sha["sha"],
            "sha_source": harness_sha["source"],
            "dirty": harness_sha["dirty"],
            "release_sha": harness_pin["release_sha"],
            "release_tree_match": harness_pin["ok"],
            "system_prompt_sha256": sha256_file(prompt_path),
        },
        "models": {
            "target_model": target["snapshot"],
            "target_model_params": dict(target["params"]),
            "user_simulator": user_simulator["snapshot"],
            "user_simulator_params": dict(user_simulator["params"]),
        },
        "protocol": {
            "k": k,
            "n_trials": n_trials,
            "hard_budget_cap_usd_n21_n23": compute_budget_cap(econ["full_run_cost_usd"], sprint_plan),
            "max_turns": guard["max_turns"],
            "max_budget_usd": guard["max_budget_usd"],
            "request_timeout_sec": guard["request_timeout_sec"],
            "max_retries": guard["max_retries"],
            "seed": eval_config["seed"],
        },
        "baseline_metrics": {
            "pass_1": round(rel["pass_1"], 4),
            "pass_k": round(rel["pass_k"], 4),
            "ci_95_pass_k": [round(value, 4) for value in rel["pass_k_bootstrap_ci"]],
            "cost_per_solved_task_usd": round(econ["cost_per_solved_task_usd"], 4),
            "latency_per_solved_task_sec": round(econ["latency_per_solved_task_sec"], 2),
            "p95_latency_sec": round(econ["p95_latency_sec"], 2),
            "eval_overhead_usd": round(econ["eval_overhead_usd"], 4),
        },
        "environment": {
            "python": lock["python"],
            "requirements_lock_sha256": sha256_file(lock_path),
            "packages": lock["packages"],
        },
    }
    problems = validate_manifest(manifest)
    if problems:
        raise ValueError("cannot build invalid manifest:\n - " + "\n - ".join(problems))
    return manifest


def validate_manifest(m: dict) -> list[str]:
    """Gate 4 checks. Return problems (empty == OK):
      * team_name set and not a template placeholder (contains '<' or '>');
      * frozen_at parses as ISO-8601 WITH a timezone offset;
      * benchmark.repo_commit_sha and harness.git_commit_sha are 40 lowercase hex;
        benchmark.task_ids_sha256 and harness.system_prompt_sha256 are 64 lowercase hex;
      * models.target_model / models.user_simulator present and contain neither 'latest' nor 'preview';
      * protocol: 1 <= k <= n_trials (ints) and hard_budget_cap_usd_n21_n23 > 0;
      * baseline_metrics: pass_1, pass_k in [0, 1]; ci_95_pass_k = [lo, hi] with lo <= pass_k <= hi;
        cost/latency/overhead values >= 0;
      * every audit_exclusions entry has id and reason in {Ambiguous-Instruction, Checker-Bug}.
      * harness.dirty is not True: a manifest frozen from uncommitted harness changes is not reproducible.
    """
    # TODO(Block 3.15 – validate manifest): Gate 4 checks listed in the docstring
    problems = []
    if not isinstance(m, dict):
        return ["manifest must be a mapping"]

    def section(name: str) -> dict:
        value = m.get(name)
        if not isinstance(value, dict):
            problems.append(f"missing or invalid {name} section")
            return {}
        return value

    team_name = m.get("team_name")
    if not isinstance(team_name, str) or not team_name.strip() or "<" in team_name or ">" in team_name:
        problems.append("team_name must be set and must not contain a template placeholder")

    frozen_at = m.get("frozen_at")
    if not isinstance(frozen_at, str):
        problems.append("frozen_at must be an ISO-8601 timestamp with a timezone offset")
    else:
        try:
            timestamp = datetime.fromisoformat(frozen_at.replace("Z", "+00:00"))
            if timestamp.utcoffset() is None:
                problems.append("frozen_at must include a timezone offset")
        except ValueError:
            problems.append("frozen_at must be a valid ISO-8601 timestamp with a timezone offset")

    benchmark = section("benchmark")
    if not SHA1_RE.fullmatch(str(benchmark.get("repo_commit_sha", ""))):
        problems.append("benchmark.repo_commit_sha must be 40 lowercase hex characters")
    if not SHA256_RE.fullmatch(str(benchmark.get("task_ids_sha256", ""))):
        problems.append("benchmark.task_ids_sha256 must be 64 lowercase hex characters")

    harness = section("harness")
    if not SHA1_RE.fullmatch(str(harness.get("git_commit_sha", ""))):
        problems.append("harness.git_commit_sha must be 40 lowercase hex characters")
    if not SHA256_RE.fullmatch(str(harness.get("system_prompt_sha256", ""))):
        problems.append("harness.system_prompt_sha256 must be 64 lowercase hex characters")
    if "dirty" in harness and not isinstance(harness["dirty"], bool):
        problems.append("harness.dirty must be a boolean")
    elif harness.get("dirty") is True:
        problems.append("harness.dirty must be false for a reproducible frozen manifest")

    models = section("models")
    for key in ("target_model", "user_simulator"):
        value = models.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"models.{key} must be set to a snapshot ID")
        elif any(marker in value.lower() for marker in ("latest", "preview")):
            problems.append(f"models.{key} must not be a moving latest/preview alias")

    protocol = section("protocol")
    k, n_trials = protocol.get("k"), protocol.get("n_trials")
    if (not isinstance(k, int) or isinstance(k, bool) or not isinstance(n_trials, int)
            or isinstance(n_trials, bool) or k < 1 or n_trials < 1 or k > n_trials):
        problems.append("protocol must have integer counts satisfying 1 <= k <= n_trials")
    budget_cap = protocol.get("hard_budget_cap_usd_n21_n23")
    if (not isinstance(budget_cap, (int, float)) or isinstance(budget_cap, bool)
            or not math.isfinite(budget_cap) or budget_cap <= 0):
        problems.append("protocol.hard_budget_cap_usd_n21_n23 must be a positive finite number")

    baseline = section("baseline_metrics")
    for key in ("pass_1", "pass_k"):
        value = baseline.get(key)
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or not 0 <= value <= 1):
            problems.append(f"baseline_metrics.{key} must be a finite rate in [0, 1]")
    pass_k = baseline.get("pass_k")
    ci = baseline.get("ci_95_pass_k")
    if (not isinstance(ci, (list, tuple)) or len(ci) != 2
            or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                   or not math.isfinite(value) or not 0 <= value <= 1 for value in ci)
            or isinstance(pass_k, bool) or not isinstance(pass_k, (int, float))
            or not math.isfinite(pass_k) or not ci[0] <= pass_k <= ci[1]):
        problems.append("baseline_metrics.ci_95_pass_k must bound pass_k with finite values in [0, 1]")
    for key in ("cost_per_solved_task_usd", "latency_per_solved_task_sec", "p95_latency_sec", "eval_overhead_usd"):
        value = baseline.get(key)
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            problems.append(f"baseline_metrics.{key} must be a finite, non-negative number")

    exclusions = benchmark.get("audit_exclusions")
    if not isinstance(exclusions, list):
        problems.append("benchmark.audit_exclusions must be a list")
    else:
        allowed_reasons = {"Ambiguous-Instruction", "Checker-Bug"}
        seen_ids = set()
        for index, item in enumerate(exclusions):
            if not isinstance(item, dict):
                problems.append(f"benchmark.audit_exclusions[{index}] must be a mapping")
                continue
            task_id, reason = item.get("id"), item.get("reason")
            if not isinstance(task_id, str) or not task_id:
                problems.append(f"benchmark.audit_exclusions[{index}].id must be set")
            elif task_id in seen_ids:
                problems.append(f"benchmark.audit_exclusions has duplicate id {task_id!r}")
            else:
                seen_ids.add(task_id)
            if reason not in allowed_reasons:
                problems.append(f"benchmark.audit_exclusions[{index}].reason is invalid")
    return problems


def write_manifest(m: dict, path: Path) -> None:
    problems = validate_manifest(m)
    if problems:
        raise ValueError("manifest invalid:\n - " + "\n - ".join(problems))
    path.write_text("# Frozen baseline contract — Milestone C-M1. Do NOT edit by hand after the freeze.\n"
                    + yaml.safe_dump(m, sort_keys=False, allow_unicode=True), encoding="utf-8")
