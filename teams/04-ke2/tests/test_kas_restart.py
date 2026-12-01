"""SIGKILL restart of Team 5's kas_v2 trainer (evidence row T2 on #1113): the KAS head's state comes back bit-equal.

Runs the real trainer (train_week2.py on configs/arms/kas_v2_smoke.yaml: the full 131,072-id p1536 KAS head on a tiny
body) on CPU, so it needs the p1536 tokenizer.json in teams/03-tokenizer/release/ (Team 3's README says where to get
it); without it the tests are skipped. About a minute per test on a laptop.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

TEAMS = Path(__file__).resolve().parents[2]
DRIVER = TEAMS / "04-ke2" / "handoff" / "kas_v2_restart" / "restart_kas_trainer.py"
TOKENIZER = TEAMS / "03-tokenizer" / "release" / "tokenizer.json"

pytestmark = [pytest.mark.no_kronecker,
              pytest.mark.skipif(not TOKENIZER.exists(), reason="needs teams/03-tokenizer/release/tokenizer.json")]


def run_driver(tmp_path, *extra):
    r = subprocess.run([sys.executable, str(DRIVER), "--out", str(tmp_path), "--steps", "8", "--kill-after-step", "4",
                        *extra], capture_output=True, text=True, timeout=1200)
    res = json.loads((tmp_path / "result.json").read_text()) if (tmp_path / "result.json").exists() else None
    return r, res


def test_restart_kas_trainer_passes(tmp_path):
    r, res = run_driver(tmp_path)
    assert res is not None, r.stdout[-2000:] + r.stderr[-2000:]
    assert r.returncode == 0 and res["status"] == "pass", json.dumps(res)[:2000]
    assert res["restarts"] == 1 and res["killed_rc"] == -9
    assert 0 < res["restored_from_step"] < 8 and res["restored_from_step"] >= 4
    assert res["loss_bits_equal_steps"] == 8
    for name in ("model.head.unigram", "model.head.beta", "model.head.W_out", "model.head.tok_u", "model.head.tok_c"):
        assert res["tensors"][name]["equal"], name
    assert any(k.startswith("optimizer.muon.") and k.endswith(".buf") and v["equal"] for k, v in res["tensors"].items())
    assert any(k.startswith("optimizer.adamw.") and v["equal"] for k, v in res["tensors"].items())
    assert all(v["equal"] for v in res["tensors"].values())


def test_restart_negative_control_fails(tmp_path):
    """Zeroing the Muon momentum right after the restore must be caught."""
    r, res = run_driver(tmp_path, "--zero-momentum-after-restore")
    assert res is not None, r.stdout[-2000:] + r.stderr[-2000:]
    assert r.returncode != 0 and res["status"] == "fail"
    assert any(k.endswith(".buf") and not v["equal"] for k, v in res["tensors"].items())
