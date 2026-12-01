"""SIGKILL restart of Team 5's kas_v2 trainer: does the KAS head's state come back bit-equal? (#1113 row T2)

Team 7's restart test (jobs/restart_test) kills and restarts Team 5's week-1 tiny MoE, which has no KAS head. This runs
the real trainer, train_week2.py on configs/arms/kas_v2_smoke.yaml (the full 131,072-id p1536 KAS v2 head on a tiny
body, Muon on every 2D weight and AdamW on the 1D rest, a commit to Team 7's checkpoint store after every step), twice:

* run A: from step 0 to --steps without a stop;
* run B: the same command under Team 7's supervisor (ckpt/supervisor.py). Once the store holds a COMPLETE commit at
  --kill-after-step or later, the trainer gets SIGKILL (no warning, no save). The supervisor starts the command again;
  the new attempt restores the newest COMPLETE commit (--resume-committed) and trains on to --steps.

PASS when the supervisor saw exactly one restart after exit -9, run B's final attempt restored a step >= the kill
threshold, the per-step training loss bits (losses.txt) of run A and run B's final attempt are equal for every step,
and every tensor of the final checkpoint.pt is torch.equal between the runs: the model (the head's unigram prior, beta,
W_out, tok_u, tok_c and everything else) and the optimizer state (Muon momentum buffers ``buf``, AdamW ``exp_avg``,
``exp_avg_sq``, ``step``). The dropout mask's RNG is covered by the loss bits: KASHead draws one mask per step.

    python teams/04-ke2/handoff/kas_v2_restart/restart_kas_trainer.py --out <dir> [--steps 12] [--kill-after-step 6]

Needs teams/03-tokenizer/release/tokenizer.json (Team 3's README). The training and held-out text are heldout_v1
documents 41-400 and 1-40 (a smoke text, as #1098's smoke used): this checks restarts, not quality.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEAMS = HERE.parents[2]
INFRA = TEAMS / "07-infrastructure"
CONFIG = TEAMS / "05-architecture" / "configs" / "arms" / "kas_v2_smoke.yaml"
TOKENIZER = TEAMS / "03-tokenizer" / "release" / "tokenizer.json"
BYTE_TABLE = TEAMS / "04-ke2" / "results" / "tables" / "p1536-s0" / "raw_table_P32.npz"
HELDOUT_V1 = TEAMS / "05-architecture" / "heldout_v1" / "data" / "heldout_v1.jsonl"
HEAD_KEYS = ("model.head.unigram", "model.head.beta", "model.head.W_out", "model.head.tok_u", "model.head.tok_c")


def smoke_text(out: Path):
    lines = HELDOUT_V1.read_text(encoding="utf8").splitlines(keepends=True)
    train, heldout = out / "train.jsonl", out / "heldout.jsonl"
    train.write_text("".join(lines[40:400]), encoding="utf8")
    heldout.write_text("".join(lines[:40]), encoding="utf8")
    return train, heldout


def trainer_args(a, train: Path, heldout: Path, store: Path, run_id: str) -> list:
    return ["--config", str(CONFIG), "--tokenizer-release", "frozen-p1536", "--tokenizer", str(a.tokenizer),
            "--byte-table", str(BYTE_TABLE), "--train-data", str(train), "--heldout-data", str(heldout),
            "--smoke", "--smoke-steps", str(a.steps), "--checkpoint-store", str(store), "--run-id", run_id,
            "--checkpoint-interval-s", "0.001", "--device", "cpu", "--seed", str(a.seed), "--watchdog-s", "0"]


def env_for(extra=None):
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(INFRA), env.get("PYTHONPATH", "")]))
    env.update(extra or {})
    return env


def flatten(prefix, obj, out):
    import torch

    if isinstance(obj, torch.Tensor):
        out[prefix] = obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            flatten(f"{prefix}.{k}" if prefix else str(k), v, out)
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            flatten(f"{prefix}.{i}", v, out)
    return out


def tensor_sha(t) -> str:
    return hashlib.sha256(t.detach().cpu().contiguous().view(-1).view(dtype=__import__("torch").uint8).numpy()
                          .tobytes()).hexdigest() if t.numel() else hashlib.sha256(b"").hexdigest()


def compare_checkpoints(a_path: Path, b_path: Path) -> dict:
    """{name: {a_sha256, b_sha256, equal}} for every tensor of model and optimizer state in two checkpoint.pt."""
    import torch

    a = torch.load(a_path, map_location="cpu", weights_only=False)
    b = torch.load(b_path, map_location="cpu", weights_only=False)
    fa = flatten("", {"model": a["model"], "optimizer": a["optimizer"]}, {})
    fb = flatten("", {"model": b["model"], "optimizer": b["optimizer"]}, {})
    out = {}
    for name in sorted(set(fa) | set(fb)):
        ta, tb = fa.get(name), fb.get(name)
        equal = ta is not None and tb is not None and ta.dtype == tb.dtype and ta.shape == tb.shape and \
            torch.equal(ta, tb)
        out[name] = {"a_sha256": tensor_sha(ta) if ta is not None else None,
                     "b_sha256": tensor_sha(tb) if tb is not None else None, "equal": bool(equal)}
    return out


def loss_lines(path: Path) -> list:
    return [x for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--steps", type=int, default=12)
    p.add_argument("--kill-after-step", type=int, default=6)
    p.add_argument("--seed", type=int, default=1234)
    p.add_argument("--tokenizer", type=Path, default=TOKENIZER)
    p.add_argument("--zero-momentum-after-restore", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if not 0 < a.kill_after_step < a.steps:
        p.error("--kill-after-step must be between 0 and --steps")
    a.out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(INFRA))
    from ckpt.supervisor import Supervisor, last_complete

    train, heldout = smoke_text(a.out)
    attempt_py = [sys.executable, str(HERE / "attempt.py")]
    started = time.time()

    # run A: no stop
    run_a = subprocess.run([*attempt_py, "--base-out", str(a.out / "a"), "--",
                            *trainer_args(a, train, heldout, a.out / "store-a", "kasrestart-a")],
                           env=env_for(), stdout=open(a.out / "a.log", "w"), stderr=subprocess.STDOUT)

    # run B: SIGKILL once a COMPLETE commit at kill_after_step or later exists, then the supervisor restarts it
    run_url = str(a.out / "store-b" / "kasrestart-b")
    killed = {}

    def watch(child):
        while child.poll() is None:
            ck = last_complete(run_url) or {}
            if isinstance(ck.get("step"), int) and ck["step"] >= a.kill_after_step:
                os.kill(child.pid, signal.SIGKILL)
                killed.update(step=ck["step"], pid=child.pid, at=time.time() - started)
                return
            time.sleep(0.05)

    def on_start(child, attempt):
        if attempt == 0:
            threading.Thread(target=watch, args=(child,), daemon=True).start()

    extra = {"KAS_RESTART_ZERO_MOMENTUM": "1"} if a.zero_momentum_after_restore else {}
    cmd = [*attempt_py, "--base-out", str(a.out / "b"), "--",
           *trainer_args(a, train, heldout, a.out / "store-b", "kasrestart-b")]
    os.environ.update(env_for(extra))
    log = open(a.out / "b.log", "w")
    sys.stdout.flush()
    saved = os.dup(1), os.dup(2)
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    try:
        sup = Supervisor(cmd, run_url=run_url, log_path=str(a.out / "supervisor.jsonl"), max_restarts=2, backoff_s=0.5,
                         on_start=on_start)
        sup_rc = sup.run()
    finally:
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        log.close()
    rows = [json.loads(x) for x in (a.out / "supervisor.jsonl").read_text().splitlines() if x.strip()]
    restarts = [r for r in rows if r.get("action") == "restart"]

    # compare
    final_b = a.out / "b" / f"attempt-{len(restarts)}"
    la, lb = loss_lines(a.out / "a" / "attempt-0" / "losses.txt"), loss_lines(final_b / "losses.txt")
    equal_steps = sum(1 for x, y in zip(la, lb) if x == y) if len(la) == len(lb) else 0
    ck_a, ck_b = a.out / "a" / "attempt-0" / "checkpoint.pt", final_b / "checkpoint.pt"
    tensors = compare_checkpoints(ck_a, ck_b) if ck_a.exists() and ck_b.exists() else {}
    restored = restarts[0].get("pointer_step") if restarts else None
    checks = {
        "run_a_exit_0": run_a.returncode == 0,
        "supervisor_exit_0": sup_rc == 0,
        "one_restart_after_sigkill": len(restarts) == 1 and restarts[0].get("rc") == -signal.SIGKILL,
        "restored_at_or_after_kill_threshold": isinstance(restored, int) and a.kill_after_step <= restored < a.steps,
        "loss_bits_equal_every_step": len(la) == a.steps and equal_steps == a.steps,
        "head_tensors_present": all(k in tensors for k in HEAD_KEYS),
        "every_tensor_equal": bool(tensors) and all(v["equal"] for v in tensors.values()),
    }
    status = "pass" if all(checks.values()) else "fail"
    result = {
        "status": status, "checks": checks, "steps": a.steps, "kill_after_step": a.kill_after_step, "seed": a.seed,
        "killed": killed, "killed_rc": restarts[0].get("rc") if restarts else None, "restarts": len(restarts),
        "restored_from_step": restored, "loss_bits_equal_steps": equal_steps, "loss_bits_a": la, "loss_bits_b": lb,
        "negative_control": a.zero_momentum_after_restore, "tensor_count": len(tensors),
        "tensors_not_equal": [k for k, v in tensors.items() if not v["equal"]], "tensors": tensors,
        "config_sha256": hashlib.sha256(CONFIG.read_bytes()).hexdigest(), "wall_s": round(time.time() - started, 1),
    }
    (a.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"{status.upper()}: restarts {len(restarts)} (rc {result['killed_rc']}), restored from step {restored}, "
          f"loss bits equal {equal_steps}/{a.steps}, tensors equal "
          f"{sum(v['equal'] for v in tensors.values())}/{len(tensors)}")
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
