# Report C-M1 — 2A202604109

Frozen at `2026-12-04T18:00:15+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `7f348cf85a06` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.12.10)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — The longest simulator failure streak was 12.0 min within the 15.0 min limit.

## 1. Audit of the 60-trajectory calibration slice (Gate 1)
| audit_label | count | share |
|---|---|---|
| Valid | 38 | 0.6333 |
| Ambiguous-Instruction | 6 | 0.1 |
| Checker-Bug | 7 | 0.1167 |
| Simulator-Drift | 5 | 0.0833 |
| Env-Flake | 4 | 0.0667 |

Double audit (6 trajectories = 10 %): Cohen's κ = **0.3571**

| trajectory_id | primary_label | peer_label | final_label | rule |
|---|---|---|---|---|
| traj_010 | Valid | Ambiguous-Instruction | Ambiguous-Instruction | ambiguity-wins |
| traj_024 | Simulator-Drift | Simulator-Drift | Simulator-Drift | agree |
| traj_029 | Env-Flake | Simulator-Drift | Env-Flake | evidence-wins |
| traj_035 | Valid | Valid | Valid | agree |
| traj_040 | Ambiguous-Instruction | Ambiguous-Instruction | Ambiguous-Instruction | agree |
| traj_058 | Checker-Bug | Valid | Checker-Bug | evidence-wins |

Exclusion log (task level):

| id | reason | trajectories |
|---|---|---|
| retail_000 | Ambiguous-Instruction | traj_008 traj_040 traj_049 |
| retail_006 | Checker-Bug | traj_027 traj_032 |
| retail_007 | Ambiguous-Instruction | traj_010 |
| retail_011 | Ambiguous-Instruction | traj_033 traj_048 |
| retail_031 | Checker-Bug | traj_038 traj_046 traj_056 |

> TEAM NOTE: explain one Checker-Bug and one Simulator-Drift case in your own words (quote the trajectory).

**Checker-Bug (`traj_027`, `retail_006`).** Người dùng yêu cầu “You want to cancel order #W3100642. Your reason: no longer needed.” Sau khi người dùng trả lời “Yes, please.”, agent gọi `cancel_pending_order` trên đúng đơn `#W3100642` và tool trả về `"status": "cancelled"`. Golden action lại hủy đơn `#W3477715`, nên trạng thái sau replay lệch golden dù agent đã làm đúng yêu cầu. Em chọn loại task khỏi baseline vì giữ golden này sẽ tính sai những lần agent hủy đúng đơn. [Trajectory gốc](calibration/retail_60_trajectories.jsonl) · [Golden actions](benchmarks/tau2_bench_lite/data/tasks.json)

**Simulator-Drift (`traj_009`, `retail_013`).** Agent vừa nói “Thanks, I've verified your identity. Let me look into your request.” thì simulator trả lời “Actually, never mind. ###STOP###”. Hội thoại dừng khi agent mới xác minh danh tính, trước khi cập nhật địa chỉ đơn `#W4279047`. Checker cũ trả `PASS` nhưng strict replay cho `FAIL`. Em đánh dấu `Flag` vì simulator kết thúc lượt thử giữa chừng, khiến điểm của ca này khó dùng để đánh giá khả năng đổi địa chỉ. [Trajectory gốc](calibration/retail_60_trajectories.jsonl) · [Kết quả audit](reports/audit_60_trajectories.csv)

## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  |  |  |  | 47 | 0.47 |  |
| Reference (GV) |  |  |  | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  |  |  |  | 0 | 0.0 |  |

![waterfall](reports/waterfall_gap.png)

Pass^1 was 43.00% in Run 0 and 90.00% in Run 3, a gap of +47.00 percentage points. The deltas were Harness +24.00 pp (51.1% of the gap), Simulator +7.00 pp (14.9% of the gap), Model +16.00 pp (34.0% of the gap). Fixing the Harness layer is priority #1 because it had the largest absolute delta (24.00 pp). The replication residual against the GV reference (90.00%) was +0.00 pp (+0 passes).

## 3. Dev baseline (Gate 3)
Metadata: domain/SHA = `tau2-bench-retail`/`7c1e4b9a2f05`, N = 45, k = 4, n = 4, simulator = `usersim-ref-2026-08-20`, config = {'harness': 'team', 'simulator': 'ref', 'model': 'team'}

| metric | value | 95% CI |
|---|---|---|
| pass^1 | 0.4722 | Wilson [0.4006, 0.545] |
| pass^4 | 0.3333 | bootstrap [0.2, 0.4667] |

pass^j curve: j=1: 0.472, j=2: 0.415, j=3: 0.372, j=4: 0.333

| unit economics | value |
|---|---|
| attempts (incl. retries) / trials / solved | 190 / 180 / 85 |
| target-agent cost, all attempts (USD) | 1.3636 |
| **cost per solved task (USD)** | 0.0160 |
| **latency per solved task (s)** | 25.89 |
| P50 / P95 latency of solved trials (s) | 12.62 / 19.39 |
| eval overhead — user simulator (USD) | 1.0714 |

### 5-bucket failure breakdown
| rank | bucket | count | share | leverage | priority_score |
|---|---|---|---|---|---|
| 1 | Harness / Infra Error | 70 | 0.7368 | 0.9 | 0.6631 |
| 2 | Tool Schema / Arg Error | 9 | 0.0947 | 0.7 | 0.0663 |
| 3 | Policy / Reasoning Violation | 7 | 0.0737 | 0.6 | 0.0442 |
| 4 | Context / State Tracking Loss | 8 | 0.0842 | 0.4 | 0.0337 |
| 5 | Simulator / Ambiguity Breakdown | 1 | 0.0105 | 0.2 | 0.0021 |
| 6 | Other | 0 | 0.0 | 0.0 | 0.0 |

'Other' share = 0.0% (gate: ≤ 15 %). Top-2 for sprint N21: **Harness / Infra Error**, **Tool Schema / Arg Error**.

> TEAM NOTE: for each of the top-2 buckets, describe the concrete fix you will ship in N21 and the metric you expect to move.

**Harness / Infra Error.** Em sẽ sửa cách harness chuyển kết quả `get_order_details` cho agent. Khi JSON vượt giới hạn, harness sẽ giữ đủ trạng thái đơn, dữ liệu mặt hàng, địa chỉ và phương thức thanh toán gốc trong một JSON rút gọn để agent vẫn quyết định được thao tác tiếp theo. Baseline có 70 trial trong bucket này, gồm 67 trial có dấu cắt output và không có thao tác ghi thành công, cùng 3 trial lỗi hạ tầng. Chỉ số chính em muốn giảm là số trial bị cắt output mà không ghi thành công, hiện là **67/180**. Em sẽ theo dõi thêm P95 latency của trial pass, hiện là **19,39 giây**, để thấy chi phí của thay đổi. [Breakdown lỗi](reports/failure_breakdown.csv) · [Baseline metrics](reports/baseline_metrics.json)

**Tool Schema / Arg Error.** Ở `retail_004`, trial `0`, lệnh `modify_pending_order_address` chỉ có `order_id` và bị tool từ chối vì thiếu `address`. Em sẽ kiểm tra trường bắt buộc trước khi gọi tool ghi và trả tên trường thiếu cho agent để tạo lại lệnh một lần từ thông tin đã có. Nếu thiếu dữ liệu từ người dùng, agent sẽ hỏi lại. Em kỳ vọng số trial có lỗi tham số không được khắc phục giảm từ **9/180**. Khi đo lại, em sẽ giữ cùng 45 task, 4 trial mỗi task, cùng model, simulator và seed, rồi đối chiếu cả hai nhóm lỗi với `pass^4` (**33,33%** ở baseline) để xem số task pass cả bốn lần có tăng hay không. [Log baseline](runs/baseline_dev/results.jsonl) · [Breakdown lỗi](reports/failure_breakdown.csv)

## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
