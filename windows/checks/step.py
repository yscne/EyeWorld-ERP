"""Run a build step; when it fails, put the end of its output on the run's summary page.

    python windows/checks/step.py <command> [arguments]
"""
import shutil
import subprocess
import sys

r = subprocess.run([shutil.which(sys.argv[1]) or sys.argv[1], *sys.argv[2:]], stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, text=True, errors="replace")
print(r.stdout, flush=True)
if r.returncode:
    tail = r.stdout[-3500:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
    print(f"::error::{sys.argv[1]} ended with {r.returncode}%0A{tail}", flush=True)
sys.exit(r.returncode)
