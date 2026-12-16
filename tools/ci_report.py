"""Used by the CI workflow: show a step's output as a note on the run's page (readable without opening the logs).

    python tools/ci_report.py run  "title" command args...     run it, pass the output through, keep its exit code
    python tools/ci_report.py file "title" path                show what is in a file the step produced
"""
import subprocess
import sys
from pathlib import Path

LIMIT = 3500                                            # the end of the output is where the failure is


def note(level: str, title: str, text: str) -> None:
    text = text[-LIMIT:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")   # GitHub's escaping for one-line commands
    print(f"::{level} title={title}::{text or '(no output)'}", flush=True)


def main(argv) -> int:
    mode, title, rest = argv[0], argv[1], argv[2:]
    if mode == "file":
        p = Path(rest[0])
        note("notice" if p.exists() else "error", title, p.read_text(errors="replace") if p.exists() else f"{p} is missing")
        return 0
    done = subprocess.run(rest, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = done.stdout.decode("utf-8", errors="replace")
    sys.stdout.buffer.write(done.stdout)
    sys.stdout.flush()
    note("notice" if done.returncode == 0 else "error", f"{title} (exit {done.returncode})", out)
    return done.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
