"""Publish status atomically to the dedicated 47 fallback location."""

import json
import shlex
import subprocess


STATUS_PATH = "/var/lib/cretas/lsmdemo-daily/status.json"
REMOTE = """
import json, os, sys, tempfile
from pathlib import Path

path = Path(sys.argv[1])
data = json.load(sys.stdin)
if data['factory_id'] != 'LSMDEMO' or data['exit_code'] not in (0, 1, 2):
    raise SystemExit(1)
pending = None
try:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', delete=False) as out:
        pending = Path(out.name)
        json.dump(data, out, ensure_ascii=True)
        out.write('\\n')
        out.flush()
        os.fsync(out.fileno())
    pending.replace(path)
finally:
    if pending is not None:
        pending.unlink(missing_ok=True)
print(json.loads(path.read_text(encoding='utf-8'))['run_id'])
"""


def publish(host, status):
    command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host,
               shlex.join(("python3", "-c", REMOTE, STATUS_PATH))]
    try:
        result = subprocess.run(command, input=json.dumps(status).encode(), capture_output=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise RuntimeError("47 status write timed out") from None
    if result.returncode or result.stdout.decode().strip() != status["run_id"]:
        raise RuntimeError("47 status write or readback failed")
