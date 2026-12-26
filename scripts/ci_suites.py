"""One shard of the verify suites, for the test workflow (.github/workflows/tests.yml).

  python scripts/ci_suites.py <shard> <shards> [workers]

Every backend/tests/verify_*.py is a suite. A suite that needs a running server is listed and not run, as on a
laptop. The rest are dealt out in name order, one in every <shards> to this shard, and run a few at a time with
`python -m tests.<name>` from backend/. Exit 1 if any suite fails or times out. Each suite's output is kept under
ci-logs/ so a failure can be read from the run's artefacts.
"""
import concurrent.futures as cf
import os
import pathlib
import re
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
BACKEND = REPO / "backend"
LOGS = REPO / "ci-logs"
NEEDS_SERVER = re.compile(r"localhost:\d{4}|127\.0\.0\.1:\d{4}")
LIMIT = 1500  # seconds a suite may take

shard, shards = int(sys.argv[1]), int(sys.argv[2])
workers = int(sys.argv[3]) if len(sys.argv) > 3 else 2
LOGS.mkdir(exist_ok=True)


def server_only(path: pathlib.Path) -> bool:
    text = path.read_text(encoding="utf-8", errors="replace")
    return bool(NEEDS_SERVER.search(text)) and "sqlite" not in text


def run(name: str) -> tuple[str, bool, str]:
    log = LOGS / f"{name}.log"
    started = time.time()
    try:
        with open(log, "w", encoding="utf-8", errors="replace") as handle:
            code = subprocess.run([sys.executable, "-m", f"tests.{name}"], cwd=BACKEND, stdout=handle,
                                  stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"},
                                  timeout=LIMIT, stdin=subprocess.DEVNULL).returncode
    except subprocess.TimeoutExpired:
        code = "timeout"
    text = log.read_text(encoding="utf-8", errors="replace")
    totals = re.findall(r"(\d+) passed(?:, (\d+) failed)?", text)
    total = f"{totals[-1][0]} passed, {totals[-1][1] or 0} failed" if totals else "no total"
    return name, code == 0, f"exit={code} {total} {int(time.time() - started)}s"


runnable, skipped = [], []
for path in sorted((BACKEND / "tests").glob("verify_*.py")):
    (skipped if server_only(path) else runnable).append(path.stem)
mine = [name for i, name in enumerate(runnable) if i % shards == shard]
print(f"shard {shard} of {shards}: {len(mine)} of {len(runnable)} suites, {workers} at a time; "
      f"{len(skipped)} need a running server and are not run", flush=True)

failed = []
with cf.ThreadPoolExecutor(max_workers=workers) as pool:
    for name, ok, detail in (f.result() for f in cf.as_completed([pool.submit(run, n) for n in mine])):
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
        if not ok:
            failed.append(name)

for name in failed:
    print(f"\n===== {name}: last 60 lines =====")
    print("\n".join((LOGS / f"{name}.log").read_text(encoding="utf-8", errors="replace").splitlines()[-60:]))
print(f"\n{len(mine) - len(failed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
