from pathlib import Path
import sys

PROJECT_ROOT = Path(r"E:\jimit.vyas\scripts\hpc-job-manager").resolve()


try:
    sys.path.append(str(PROJECT_ROOT))
    from hpcjm.gui.app import run
    run("monitor")
finally:
    if str(PROJECT_ROOT) in sys.path:
        sys.path.remove(str(PROJECT_ROOT))
    