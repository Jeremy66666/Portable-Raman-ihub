"""Local scan folder names shared by the controller and saved-session readers."""
import os
import re


AUTO_ID = re.compile(r"raman_[0-9]{8}_[0-9]{6}_[a-f0-9]{8}")
# Keep this pattern compatible with the iHub request schema. A name is one
# path component and is also used in CSV exports and Globus task labels.
SESSION_ID = re.compile(r"[A-Za-z0-9一-鿿](?:[A-Za-z0-9一-鿿 ._()+-]{0,62}[A-Za-z0-9一-鿿_()+-])?")
_RESERVED = {"latest", "laser_checks", "diagnostics", "calibration", "dark_frames", "simulation"}


def valid_session(name):
    return (isinstance(name, str) and SESSION_ID.fullmatch(name) is not None
            and name.lower() not in _RESERVED
            and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9]", name.split(".")[0].rstrip(), re.I))


def check_scan_name(root, name):
    """Fail before acquisition. The final mkdir still refuses races."""
    if name == "":
        return
    if not valid_session(name) or AUTO_ID.fullmatch(name):
        raise ValueError("Choose a non-reserved name (1–64 characters). Start with a letter or number. "
                         "Use letters, digits, spaces, . _ - + ( ) only. No paths or trailing dots.")
    if os.path.lexists(root / name):
        raise ValueError(f"Already exists: {name}. Choose a different scan name.")


def latest_session(root):
    """Pick the most recently written completion marker, independent of the folder name."""
    markers = (p / "completion.json" for p in root.iterdir()
               if valid_session(p.name) and p.is_dir() and not p.is_symlink()
               and (p / "completion.json").is_file() and not (p / "incomplete.json").exists())
    marker = max(markers, key=lambda p: p.stat().st_mtime_ns, default=None)
    return marker.parent.name if marker else ""
