"""What the Settings screen says about the device: read only, and only what this
hardware really reports. Anything it does not report is None, and the screen
leaves it out (Noah has no battery gauge, for example, so no percentage is
ever guessed). Nothing here changes a clock, a power mode or a driver."""
import glob, os, platform, re, shutil

VERSION = "2026.12.01"                   # of Noah's software, by date

SYS = os.environ.get("NOAH_SYSFS", "/sys")      # tests point these elsewhere
PROC = os.environ.get("NOAH_PROCFS", "/proc")
DATA = "/home/aldo"                      # the disk Noah's data is on


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().replace("\0", "").strip()
    except (OSError, ValueError, TypeError):     # a powered down thermal zone of the Jetson
        return None


def _int(path):
    try:
        return int(_read(path) or "")
    except ValueError:
        return None


# ---- the machine ---------------------------------------------------------------
def hardware():
    """The board's own name, shortened for one line."""
    name = _read(PROC + "/device-tree/model")
    if not name:
        return platform.machine() or None
    return " ".join(re.sub(r"Engineering Reference|Developer Kit|NVIDIA", "", name).split())


def system():
    """Operating system and kernel."""
    m = re.search(r'^PRETTY_NAME="?([^"\n]+)', _read("/etc/os-release") or "", re.MULTILINE)
    return "  ".join(x for x in (m.group(1) if m else "", "Linux " + platform.release().split("-")[0]) if x)


def memory():
    """(available, total) bytes, or None."""
    info = dict(re.findall(r"^(\w+):\s+(\d+)", _read(PROC + "/meminfo") or "", re.MULTILINE))
    if "MemTotal" not in info:
        return None
    return int(info.get("MemAvailable", 0)) * 1024, int(info["MemTotal"]) * 1024


def storage(path=None):
    """(free, total) bytes of the disk Noah's data is on, or None."""
    path = path or DATA
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    try:
        u = shutil.disk_usage(path or "/")
        return u.free, u.total
    except OSError:
        return None


def folder_size(path):
    """Bytes of the files in a folder (or of one file)."""
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for base, _, names in os.walk(path):
        for n in names:
            try:
                total += os.lstat(os.path.join(base, n)).st_size
            except OSError:
                pass
    return total


def uptime():
    try:
        return float((_read(PROC + "/uptime") or "").split()[0])
    except (IndexError, ValueError):
        return None


# ---- power ---------------------------------------------------------------------
def battery():
    """{"percent", "status"} of a battery the system knows, or None. A power bank
    or a battery behind a plain converter is not one: nothing reports its level.
    A keyboard's or mouse's own battery (scope Device) is not Noah's either."""
    for d in sorted(glob.glob(SYS + "/class/power_supply/*")):
        if _read(d + "/type") == "Battery" and _read(d + "/scope") != "Device":
            pct = _int(d + "/capacity")
            if pct is not None and 0 <= pct <= 100:
                return {"percent": pct, "status": _read(d + "/status") or ""}
    return None


def power_draw():
    """Watts into the Jetson (its own sensor), or None. The panel, the keyboard
    and the losses of a converter are not in it."""
    for lab in glob.glob(SYS + "/bus/i2c/drivers/ina3221/*/hwmon/hwmon*/in*_label"):
        if _read(lab) == "VDD_IN":
            n = os.path.basename(lab)[2:-6]
            mv = _int("%s/in%s_input" % (os.path.dirname(lab), n))
            ma = _int("%s/curr%s_input" % (os.path.dirname(lab), n))
            if mv and ma:
                return mv * ma / 1e6
    return None


def temperature():
    """The hottest sensor, in degrees C, or None."""
    vals = [v / 1000 for v in (_int(p) for p in glob.glob(SYS + "/class/thermal/thermal_zone*/temp"))
            if v is not None and 0 < v < 130000]
    return max(vals) if vals else None


def can_suspend():
    """Whether the system can suspend to RAM (what the power button does)."""
    return "mem" in (_read(SYS + "/power/state") or "").split()


def keyboards():
    """The names of the keyboards connected now (the power button is not one)."""
    out = []
    for block in (_read(PROC + "/bus/input/devices") or "").split("\n\n"):
        name = re.search(r'^N: Name="(.*)"', block, re.MULTILINE)
        if name and re.search(r"^H: Handlers=.*\bsysrq\b.*\bkbd\b|^H: Handlers=.*\bkbd\b.*\bleds\b", block, re.MULTILINE):
            out.append(name.group(1))
    return out


# ---- words -----------------------------------------------------------------------
def size(n):
    """Bytes for the screen, decimal units like the rest of Noah."""
    if n is None:
        return ""
    if n >= 1e8:
        return "%.1f GB" % (n / 1e9)
    return ("%d MB" % round(n / 1e6)) if n >= 1e6 else ("%d KB" % max(0, round(n / 1e3)))


def duration(seconds):
    """2 d 3 h, 4 h 5 min, 6 min."""
    m = int(seconds // 60)
    d, h, m = m // 1440, m // 60 % 24, m % 60
    return "%d d %d h" % (d, h) if d else "%d h %d min" % (h, m) if h else "%d min" % m
