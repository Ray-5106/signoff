"""Fair play and packaging: what must never be in this repository."""

import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
OURS = [p for p in [ROOT / "serve.py", ROOT / "harness.py", ROOT / "submission.yaml", *ROOT.glob("signoff/*.py")]]
# Words that identify public dev tasks, their projects or their folders. The
# harness must not know them: it may not detect a task and branch on it.
DEV_WORDS = """mep-routing fire-test eor-review foundation-strategy landscape-sheet
site-model engineers-estimate footing-settlement solar- witness-test frame-extension
fire-solve les-mesh conveyance device-takeoff division-26 heat-rejection flush-plan
diaphragm roof-deck fill-compaction shoring spillway pre-application permission-to-operate
backfeed lv-cable __blind hall_seed DCBim Thelbridge Alleniom Callaway Pset_DCM openproject
verifier paper_score /tests /logs/verifier""".split()


def test_no_dev_task_is_named_in_the_harness():
  for path in OURS:
    text = path.read_text().lower()
    found = [w for w in DEV_WORDS if w.lower() in text]
    assert not found, f"{path.name}: {found}"


def test_upstream_files_are_unmodified():
  import hashlib
  known = {
      "engine.py": "2346c0a74485c941489b3a46da610b2d6f87ce756af195e38c42eb45fa2a1a1b",
      "taskbridge.py": "2f15766091ff1be44d58128d690177c7756c75e06650a46f706533e6b31b12a6",
  }
  for name, digest in known.items():
    data = (ROOT / "upstream" / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == digest, name


def test_no_keys_in_tracked_files():
  listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT,
                          capture_output=True, text=True, check=False).stdout.split("\n")
  pattern = re.compile(r"AIza[0-9A-Za-z_\-]{30,}|hf_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9_\-]{30,}|gh[pousr]_[A-Za-z0-9]{30,}")
  for name in filter(None, listed):
    path = ROOT / name
    if path.is_file() and path.stat().st_size < 5_000_000 and not name.startswith("artifacts/"):
      assert not pattern.search(path.read_text("utf-8", "ignore")), name
