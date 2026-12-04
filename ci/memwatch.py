#!/usr/bin/env python3
"""memwatch.py LOG PEAKS [SECONDS]: the memory of the container while a job runs, written as it goes (a job killed
for memory keeps what it wrote). Every SECONDS (default 15): one LOG line "HH:MM:SS cg <cgroup MiB> peak <MiB>
avail <MemAvailable MiB> | <RSS MiB> <command> ; ..." (the four largest processes); PEAKS is rewritten each time with
the largest high-water marks (VmHWM) seen per command, largest first: "<MiB> <seconds seen> <command>". Stops when
LOG's directory holds memwatch.stop."""
import os
import sys
import time

log, peaks_path = sys.argv[1], sys.argv[2]
every = float(sys.argv[3]) if len(sys.argv) > 3 else 15.0
stop = os.path.join(os.path.dirname(os.path.abspath(log)), "memwatch.stop")


def cg(name):
    try:
        return int(open(f"/sys/fs/cgroup/{name}").read().split()[0]) >> 20
    except (OSError, ValueError, IndexError):
        return -1


def avail():
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) >> 10
    except OSError:
        pass
    return -1


def procs():
    out = []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            st = dict(x.split(":", 1) for x in open(f"/proc/{p}/status") if ":" in x)
            rss = int(st.get("VmRSS", "0 kB").split()[0]) >> 10
            hwm = int(st.get("VmHWM", "0 kB").split()[0]) >> 10
            cmd = open(f"/proc/{p}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace").strip()
        except (OSError, ValueError):
            continue
        if cmd:
            out.append((rss, hwm, p, cmd[:160]))
    return out


peak = {}  # command -> [hwm MiB, first seen, last seen]
t0 = time.monotonic()
with open(log, "a", buffering=1) as f:
    while not os.path.exists(stop):
        ps = procs()
        now = time.monotonic() - t0
        for rss, hwm, _, cmd in ps:
            e = peak.setdefault(cmd, [0, now, now])
            e[0], e[2] = max(e[0], hwm), now
        top = sorted(ps, reverse=True)[:4]
        f.write(f"{time.strftime('%H:%M:%S')} cg {cg('memory.current')} peak {cg('memory.peak')} avail {avail()} | "
                + " ; ".join(f"{r} {c[:90]}" for r, _, _, c in top) + "\n")
        rows = sorted(((v[0], v[2] - v[1], k) for k, v in peak.items()), reverse=True)[:40]
        tmp = peaks_path + ".tmp"
        with open(tmp, "w") as g:
            g.write("".join(f"{m} {s:.0f} {c}\n" for m, s, c in rows))
        os.replace(tmp, peaks_path)
        time.sleep(every)
    f.write(f"{time.strftime('%H:%M:%S')} end cg peak {cg('memory.peak')} MiB\n")
