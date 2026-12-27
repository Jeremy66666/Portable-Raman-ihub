"""Install only the Raman ML kernelspec and private CPU environment in the iHub user volume."""
import json
import os
from pathlib import Path
import subprocess
import sys
from jupyter_core.paths import jupyter_data_dir

work = Path.home() / "work"
if os.getuid() == 0 or not work.is_mount():
    sys.exit("Run as the iHub notebook user with the persistent work volume mounted.")
home = work / ".raman-ml"
env = home / "env"
py = env / "bin/python"
# The local hub already searches this persistent kernelspec registry at startup.
registry = work / ".pcl-kernels/share/jupyter/kernels"
if not (registry / "pcl-meep-adjoint/kernel.json").is_file():
    sys.exit("Check the persistent Jupyter kernelspec registry.")
spec = registry / "raman-ml"
link = Path(jupyter_data_dir()) / "kernels" / spec.name
if (link.exists() or link.is_symlink()) and link.resolve() != spec.resolve():
    sys.exit("An unrelated kernel already uses this name.")
if spec.exists() and json.loads((spec / "kernel.json").read_text())["argv"][0] != str(py):
    sys.exit("An unrelated persistent kernel uses this name.")
if not env.exists():
    home.mkdir(exist_ok=True, mode=0o700)
    subprocess.run([sys.executable, "-I", "-m", "venv", env], check=True)
if not py.is_file() or not (env / "pyvenv.cfg").is_file():
    sys.exit("Invalid Raman ML virtual environment.")

def run(*args):
    subprocess.run([py, "-I", "-B", *args], check=True)

pip = ["-m", "pip", "--disable-pip-version-check", "install", "--only-binary=:all:",
       "--no-cache-dir", "--progress-bar", "off", "--timeout", "90"]
run(*pip, "ipykernel==7.1.0", "numpy==2.5.5", "scipy==1.18.1", "scikit-learn==1.8.0",
    "joblib==1.6.0", "threadpoolctl==3.8.0", "matplotlib==3.11.2")
run(*pip, "--index-url", "https://download.pytorch.org/whl/cpu", "torch==2.16.0+cpu")
run("-m", "pip", "--disable-pip-version-check", "check")
run("-c", "import torch, sklearn, ipykernel, matplotlib; print(torch.__version__, sklearn.__version__)")
if not spec.exists():
    settings = dict(argv=[str(py), "-I", "-B", "-m", "ipykernel_launcher", "-f", "{connection_file}"],
                    display_name="Python (Raman ML)", language="python", metadata={"debugger": True},
                    env={"OPENBLAS_NUM_THREADS":"1", "OMP_NUM_THREADS":"1", "MKL_NUM_THREADS":"1",
                         "MPLCONFIGDIR":str(home / "mpl"), "MPLBACKEND":"Agg"})
    spec.mkdir()
    (spec / "kernel.json").write_text(json.dumps(settings, indent=2))
link.parent.mkdir(exist_ok=True, parents=True)
if not link.exists():
    link.symlink_to(spec, target_is_directory=True)
print("Python (Raman ML) ready", spec)
