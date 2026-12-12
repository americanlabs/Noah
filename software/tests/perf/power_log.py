"""Power, temperature and load of the Jetson, one CSV line every few seconds, for
the battery runtime and solar tests. Each line is on disk before the next, so
the last one is when the battery ran out. Records no questions or answers.

    sudo python3 power_log.py OUT.csv [--every 10] [--load idle|chat] [--for SECONDS]
    python3 power_log.py --report OUT.csv

Left running for a battery test (survives the SSH session, not a reboot):
    sudo systemd-run --unit=noah-powerlog python3 /home/aldo/power_log.py /home/aldo/metrics/battery.csv

--load chat asks the local model a fixed question over and over, for the runtime
under use. The sensor is the Jetson's own input (VDD_IN): the e-ink panel, the
keyboard and the losses of a power bank or converter are not in it, so a
wall or USB power meter reads more. It cannot see what a solar panel puts in.
"""
import csv, glob, json, os, sys, threading, time, urllib.request

FIELDS = ["time", "uptime_s", "vdd_in_mw", "cpu_gpu_mw", "soc_mw", "cpu_pct", "gpu_pct", "temp_c", "mem_avail_mb", "busy"]


def rails():
    out = {}
    for d in glob.glob("/sys/bus/i2c/drivers/ina3221/*/hwmon/hwmon*"):
        for lab in glob.glob(d + "/in*_label"):
            n = os.path.basename(lab)[2:-6]
            try:
                name = open(lab).read().strip()
                mv = int(open("%s/in%s_input" % (d, n)).read())
                ma = int(open("%s/curr%s_input" % (d, n)).read())
                out[name] = mv * ma // 1000
            except (OSError, ValueError, TypeError):   # some zones read as nothing
                pass
    return out


def temp():
    vals = []
    for z in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            v = int(open(z).read()) / 1000.0
            if 0 < v < 130:
                vals.append(v)
        except (OSError, ValueError, TypeError):   # some zones read as nothing
            pass
    return max(vals) if vals else 0


def cpu_times():
    v = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    return sum(v), v[3] + v[4]


def mem():
    for ln in open("/proc/meminfo"):
        if ln.startswith("MemAvailable:"):
            return int(ln.split()[1]) // 1024


def gpu():
    for p in ("/sys/devices/platform/17000000.gpu/load", "/sys/devices/gpu.0/load"):
        try:
            return int(open(p).read()) / 10.0
        except (OSError, ValueError, TypeError):   # some zones read as nothing
            pass
    return -1


busy = [0]


def chat_load(stop):
    body = json.dumps({"model": os.environ.get("NOAH_MODEL", "llama3.2:3b"), "stream": False, "keep_alive": -1,
                       "prompt": "Explain in a few short steps how to purify stream water when camping.",
                       "options": {"num_ctx": 4096, "num_predict": 256}}).encode()
    while not stop.is_set():
        busy[0] = 1
        try:
            urllib.request.urlopen(urllib.request.Request("http://localhost:11434/api/generate", data=body,
                                                          headers={"Content-Type": "application/json"}), timeout=300).read()
        except OSError:
            stop.wait(5)
    busy[0] = 0


def log(path, every, load, seconds):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    stop = threading.Event()
    if load == "chat":
        threading.Thread(target=chat_load, args=(stop,), daemon=True).start()
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(FIELDS)
        t0, last = time.monotonic(), cpu_times()
        while seconds is None or time.monotonic() - t0 < seconds:
            samples = []
            end = time.monotonic() + every           # the rail moves fast: average it
            while time.monotonic() < end:
                samples.append(rails())
                time.sleep(0.25)
            now = cpu_times()
            total, idle = now[0] - last[0], now[1] - last[1]
            last = now
            avg = {k: sum(s.get(k, 0) for s in samples) // len(samples) for k in samples[0]} if samples and samples[0] else {}
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), round(float(open("/proc/uptime").read().split()[0])),
                        avg.get("VDD_IN", ""), avg.get("VDD_CPU_GPU_CV", ""), avg.get("VDD_SOC", ""),
                        round(100 * (1 - idle / total)) if total else 0, gpu(), round(temp(), 1), mem(), busy[0]])
            f.flush()
            os.fsync(f.fileno())
    stop.set()


def report(path):
    rows = [r for r in csv.DictReader(open(path)) if (r["vdd_in_mw"] or "").isdigit()]
    if not rows:
        print("no samples")
        return
    p = [int(r["vdd_in_mw"]) / 1000 for r in rows]
    hours = (int(rows[-1]["uptime_s"]) - int(rows[0]["uptime_s"])) / 3600
    print("%d samples over %.2f h: average %.2f W, lowest %.2f, highest %.2f, %.1f Wh, hottest %.1f C"
          % (len(rows), hours, sum(p) / len(p), min(p), max(p), sum(p) / len(p) * hours, max(float(r["temp_c"]) for r in rows)))
    print("first %s, last %s" % (rows[0]["time"], rows[-1]["time"]))


def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


if __name__ == "__main__":
    if "--report" in sys.argv:
        report(arg("--report", ""))
    elif len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        print(__doc__)
    else:
        s = arg("--for", None)
        log(sys.argv[1], float(arg("--every", "10")), arg("--load", "idle"), float(s) if s else None)
