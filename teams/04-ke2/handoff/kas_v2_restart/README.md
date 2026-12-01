# KAS v2 head: SIGKILL restart of the real trainer, state bit-equal (#1113 row T2)

**Question (TSAI brief, 28 Nov; Team 7 restart support).** After a kill with no warning, does the KAS v2 head's state
(unigram prior, beta, `W_out`, `tok_u`, `tok_c`, and their Muon and AdamW buffers) come back bit-equal, so that the
restarted run trains exactly the model the unkilled run trains?

**Gap this closes.** Team 7's restart test (`teams/07-infrastructure/jobs/restart_test`) kills and restarts Team 5's
week-1 tiny MoE, which has no KAS head. Team 5's `test_week2_kas_v2.py::test_team7_step_zero_and_committed_resume_with_real_kas_head`
checks a committed resume of the real head in one process. Nothing had killed the `kas_v2` trainer itself (the T2 gap
noted on `lab5_evidence.md`, with `configs/arms/kas_v2_smoke.yaml` as the config).

## What runs

`restart_kas_trainer.py` runs Team 5's `train_week2.py` (imported, never edited) on `kas_v2_smoke.yaml`: the full
131,072-id p1536 KAS v2 head on a tiny body, Muon on every 2D weight and AdamW on the 1D rest (TSAI's rule by shape),
fp32 on CPU, a commit to Team 7's checkpoint store after every step.

* **Run A** trains from step 0 to `--steps` without a stop.
* **Run B** is the same command under Team 7's supervisor (`ckpt/supervisor.py`). Once the store holds a COMPLETE
  commit at `--kill-after-step` or later, the trainer gets **SIGKILL**. The supervisor starts the command again; the new
  attempt restores the newest COMPLETE commit (`--resume-committed`) and trains on to `--steps`.
* `attempt.py` is the command the supervisor runs: it gives attempt N its own `--out` (the trainer refuses a used one)
  and adds `--resume-committed` from the second attempt on. Nothing else changes.

**PASS** needs all of: run A and the supervisor exit 0; exactly one restart, after exit -9; the restore is at or after
the kill threshold; the per-step training-loss bits (`losses.txt`) of run A and run B's final attempt are equal at every
step; and every tensor of the final `checkpoint.pt` is `torch.equal` between the runs, model and optimizer state
(Muon `buf`, AdamW `exp_avg`, `exp_avg_sq`, `step`). KASHead draws one vocabulary-dropout mask per step from the torch
RNG, so equal loss bits after the restart also show that the RNG state came back.

**Negative control.** `--zero-momentum-after-restore` zeroes every Muon momentum buffer right after Team 7's
`Checkpointer.restore()` returns. The same comparison must then FAIL and name the `buf` tensors
(`tests/test_kas_restart.py::test_restart_negative_control_fails`).

## Result (CPU, fp32)

```bash
python teams/04-ke2/handoff/kas_v2_restart/restart_kas_trainer.py --out <dir>          # 12 steps, kill after step 6
```

See `results/restart_kas_trainer_cpu.txt` (the PASS line and the tensor table) and `results/restart_kas_trainer_cpu.json`
(every check, the kill, the loss bits of both runs, and the sha256 of every tensor in both runs).

## What it does not cover

* CPU fp32 only. On a GPU the same command needs `--device cuda` (and `CUBLAS_WORKSPACE_CONFIG=:4096:8`, as Team 7's
  GPU restart test sets); not run here.
* A tiny body (2 layers, width 32): the head is the real p1536 head, the body is not the 49M or main-run model.
* The kill lands after a COMPLETE commit; a kill in the middle of a save is Team 7's checkpoint drills' case.
* The smoke text is heldout_v1 documents 41-400 (training) and 1-40 (held-out): it tests restarts, not quality.

Needs `teams/03-tokenizer/release/tokenizer.json` (Team 3's release README says where to download it).
