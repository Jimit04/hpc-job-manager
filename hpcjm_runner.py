import os
from pathlib import Path
import subprocess
import threading

PROJECT_ROOT = Path(r"E:\jimit.vyas\scripts\hpc-job-manager").resolve()
PYTHON_DIR = Path(r"C:\Users\Jimit.Vyas\AppData\Local\Python\pythoncore-3.12-64")
PYTHON_EXE = PYTHON_DIR / "python.exe"
script_path = PROJECT_ROOT / "hpc_monitor.py"

def run_external_script():
    # Copy current environment and point Tcl/Tk to Python 3.12's own libraries
    clean_env = os.environ.copy()
    clean_env["TCL_LIBRARY"] = str(PYTHON_DIR / "tcl" / "tcl8.6")
    clean_env["TK_LIBRARY"] = str(PYTHON_DIR / "tcl" / "tk8.6")

    try:
        subprocess.run(
            [str(PYTHON_EXE), str(script_path)],
            cwd=str(PROJECT_ROOT),
            env=clean_env,
            capture_output=True,
            text=True,
            check=True
        )
    except subprocess.CalledProcessError as e:
        print(f"hpc_monitor.py failed (exit code {e.returncode}):")
        print(e.stderr)

t = threading.Thread(target=run_external_script, daemon=True)
t.start()
