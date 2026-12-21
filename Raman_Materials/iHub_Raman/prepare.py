"""Extract only original, hash-checked, instrument-specific components."""
import argparse
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARCHIVE = Path(r"D:\PCL\Raman_Materials\Portable_Raman_Local_Win64.zip")
PREFIX = "Portable_Raman_Local_Win64/"

def prepare(archive, installer=None):
    with zipfile.ZipFile(archive) as bundle:
        sums = dict(line.split("  ", 1)[::-1] for line in bundle.read(PREFIX+"SHA256.txt").decode("utf-8-sig").splitlines() if line.strip())
        files = {
            "Run/handshake_v2/backend/wrrusb2a.dll": "raman/wrrusb2a.dll",
            "Install/Thorlabs/Drivers/USB Driver/amd64/ftd2xx64.dll": "motor/ftd2xx.dll",
        }
        for name in ["Thorlabs.MotionControl.DeviceManager.dll", "Thorlabs.MotionControl.KCube.DCServo.dll"]:
            files["Run/handshake_v2/motor/"+name] = "motor/"+name
        for name in ["winusb2.0wrraman.cat", "winusb2.0wrraman.inf", "WdfCoInstaller01009.dll","winusbcoinstaller2.dll"]:
            files["Install/Hamamatsu/Driver/"+name] = "drivers/Hamamatsu/"+name
        if installer:
            files["Install/Thorlabs/kinesis_24776_setup_x64.exe"] = Path(installer).resolve()/"kinesis_24776_setup_x64.exe"
        for name, relative in files.items():
            data = bundle.read(PREFIX+name)
            if hashlib.sha256(data).hexdigest() != sums[name]:
                raise ValueError("Hash mismatch: "+name)
            target = ROOT / "vendor" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != sums[name]:
                target.write_bytes(data)
            print("Verified",target.name)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--installer-dir", type=Path)
    args = parser.parse_args()
    prepare(args.archive, args.installer_dir)
