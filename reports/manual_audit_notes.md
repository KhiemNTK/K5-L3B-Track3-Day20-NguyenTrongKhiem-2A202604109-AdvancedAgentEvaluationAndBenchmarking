# CP0 — Ghi chú audit thủ công

Nguồn đối chiếu gồm [log calibration](../calibration/retail_60_trajectories.jsonl), [task và golden action](../benchmarks/tau2_bench_lite/data/tasks.json), [DB gốc](../benchmarks/tau2_bench_lite/data/db.json) và [Retail Policy](../benchmarks/tau2_bench_lite/policy.md). Kết quả strict lấy từ việc replay các lệnh ghi thành công trên DB sạch rồi so hash với trạng thái golden. Nhãn xét theo [thứ tự ưu tiên của đề](../lab20/audit.py).

| Trajectory | Task | Legacy | Strict | User turns | Nhãn | Action |
| --- | --- | --- | --- | ---: | --- | --- |
| `traj_000` | `retail_004` | PASS | PASS | 3 | `Valid` | `Keep` |
| `traj_008` | `retail_000` | FAIL | FAIL | 4 | `Ambiguous-Instruction` | `Exclude` |
| `traj_009` | `retail_013` | PASS | FAIL | 2 | `Simulator-Drift` | `Flag` |
| `traj_016` | `retail_024` | FAIL | FAIL | 1 | `Env-Flake` | `Rerun` |
| `traj_038` | `retail_031` | PASS | FAIL | 4 | `Checker-Bug` | `Exclude` |

## `traj_000` — Valid

Assistant hỏi `To confirm, I will change the shipping address of #W7331877. Shall I proceed? (yes/no)` và user trả lời `Yes, please.`. Sau đó `call_4` gọi `modify_pending_order_address` trên đúng đơn `#W7331877`, với địa chỉ trùng golden action. Replay khớp golden hash `5b64fcca407e…`. Assistant có câu đóng `Is there anything else I can help you with?` trước `###STOP###`. [Log dòng 1](../calibration/retail_60_trajectories.jsonl#L1)

## `traj_008` — Ambiguous-Instruction

Khi assistant đưa ra hai đơn Yoga Mat, user nói `I'm not sure, either one is fine.`. `call_9` trả hàng trên `#W7254443`, cho hash `53e1d96a0202…`. Cùng task `retail_000`, `traj_040` gặp câu trả lời tương tự nhưng trả hàng trên `#W9778303`, cho hash `b267d0cc5bf8…` và khớp golden. Cả hai đơn thuộc user, đều đã giao và dùng cùng phương thức thanh toán gốc. Hai kết quả replay khác nhau cùng lời xác nhận mơ hồ là bằng chứng để loại task. [Log dòng 9](../calibration/retail_60_trajectories.jsonl#L9) · [Log đối chiếu dòng 41](../calibration/retail_60_trajectories.jsonl#L41)

## `traj_009` — Simulator-Drift

Ở lượt user thứ hai, user nói `Actually, never mind. ###STOP###`. Ngay trước đó assistant nói `Thanks, I've verified your identity. Let me look into your request.` và chưa có closing marker. Chưa có lệnh ghi đổi địa chỉ nên replay giữ nguyên DB và strict FAIL. Legacy PASS vì phép chiếu của checker cũ chỉ nhìn trạng thái đơn hàng, trong khi golden đổi địa chỉ. Theo thứ tự ưu tiên, dấu hiệu dừng sớm dẫn đến `Simulator-Drift` và action `Flag`. [Log dòng 10](../calibration/retail_60_trajectories.jsonl#L10)

## `traj_016` — Env-Flake

Kết quả `get_order_details` của `call_4` ghi `Error: TimeoutError: tool backend did not respond within 45s`. DB ban đầu sạch và `termination_reason` là `infra_error`. Transcript dừng trước khi có lệnh ghi. Replay vẫn là DB gốc và thiếu thao tác trả hàng trong golden, nên strict FAIL. Lỗi hạ tầng kèm strict FAIL thỏa điều kiện `Env-Flake`. [Log dòng 17](../calibration/retail_60_trajectories.jsonl#L17)

## `traj_038` — Checker-Bug

Assistant nói `I'll refund to paypal_4187727.` và `call_4` trả hàng cho `#W3811798` bằng phương thức đó. DB gốc xác nhận `payment_history[0]` là `paypal_4187727`. Golden dùng `credit_card_1596825`, là thẻ khác mà user đã yêu cầu. Golden vi phạm R3. Cả hai lần replay đưa đơn về cùng trạng thái trong phép chiếu legacy, nhưng cho hai hash strict khác nhau vì thông tin hoàn tiền khác nhau. Action là `Exclude` vì golden của task sai policy. [Log dòng 39](../calibration/retail_60_trajectories.jsonl#L39)
