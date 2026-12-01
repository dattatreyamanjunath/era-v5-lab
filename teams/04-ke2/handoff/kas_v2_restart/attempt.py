"""One attempt of Team 5's trainer under Team 7's supervisor (restart_kas_trainer.py builds the command).

    python attempt.py --base-out DIR -- <train_week2.py arguments without --out>

Team 7's supervisor starts the same command after every crash and sets V5_RESTART_COUNT (0 on the first start).
train_week2 wants a fresh --out per run and --resume-committed to restore, so attempt N writes to DIR/attempt-N and
attempts after the first add --resume-committed. Nothing else changes: the trainer is imported, never edited.

Negative control (tests only): with KAS_RESTART_ZERO_MOMENTUM=1, a restored attempt zeroes every Muon momentum
buffer right after Team 7's Checkpointer.restore() returns, so the comparison must fail.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

TEAMS = Path(__file__).resolve().parents[3]
HARNESS = TEAMS / "05-architecture" / "harness"
INFRA = TEAMS / "07-infrastructure"


def zero_momentum_after_restore():
    import torch
    from ckpt import ckpt

    original = ckpt.Checkpointer.restore

    def restore(self, model, optimizers, *args, **kwargs):
        info = original(self, model, optimizers, *args, **kwargs)
        opts = optimizers if isinstance(optimizers, (list, tuple)) else (optimizers,)
        with torch.no_grad():
            for o in opts:
                for state in o.state.values():
                    if "buf" in state:
                        state["buf"].zero_()
        return info

    ckpt.Checkpointer.restore = restore


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 3 or argv[0] != "--base-out" or argv[2] != "--":
        raise SystemExit("usage: attempt.py --base-out DIR -- <train_week2.py arguments>")
    base, rest = Path(argv[1]), argv[3:]
    attempt = int(os.environ.get("V5_RESTART_COUNT", "0"))
    for p in (HARNESS, INFRA):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    if attempt > 0 and os.environ.get("KAS_RESTART_ZERO_MOMENTUM") == "1":
        zero_momentum_after_restore()
    import train_week2

    sys.argv = [str(HARNESS / "train_week2.py"), *rest, "--out", str(base / f"attempt-{attempt}"),
                *(["--resume-committed"] if attempt > 0 else [])]
    return train_week2.main()


if __name__ == "__main__":
    sys.exit(main())
