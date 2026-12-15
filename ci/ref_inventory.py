#!/usr/bin/env python3
"""ref_inventory.py DIR [--seed-from RSTDIR]: the complete output inventory of a WRF restart reference (rst_NAME,
tests/verify/make_restart_refs.sh) or resumed reference (rsm_NAME, make_resumed_refs.sh; --seed-from its rst_NAME),
per domain and per frame, from DIR/namelist.input. Exit 0 and "INVENTORY DIR: ..." when complete, else exit 1 and
"INVENTORY DIR FAILED: ..." lines (the wrfref workflow then publishes nothing).

  domains   d01 .. d<max_dom>, each with history and wrfrst files; no file of a domain above max_dom
  history   per domain the frames (Times, over all its wrfout files) exactly start .. end every history interval
            (history_interval_s, else history_interval minutes; the domain's column, else the first): from the start
            in a fresh run; in a resumed run (restart = .true.) from start + interval, or from the start with
            write_hist_at_0h_rst = .true.; each frame once
  wrfrst    fresh run: per domain exactly the files at start + k * restart_interval (k >= 1, up to the end);
            resumed run: the seed files at the start (links to RSTDIR's), then the restart alarm the seed carries
            (its first ring at start + RSTDIR's restart_interval, then every restart_interval of DIR) up to the end;
            each file's Times its name's time
Every time is on the domain's step grid (time_step + fract for d01, the parent's step / parent_time_step_ratio for a
nest): an alarm due at T is written at the first step at or after T, once per step, then due again one interval
later (a 1-minute restart alarm with a 450 s step: a file every step). The end is start + run_days / run_hours / run_minutes / run_seconds, or end_* when they are all 0."""
import datetime
import filecmp
import os
from fractions import Fraction
import re
import sys

import netCDF4
import numpy as np

FMT = "%Y-%m-%d_%H:%M:%S"


def fmt(t):  # WRF's file-name time, year 0001 of the ideal cases included (strftime gives "1")
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d}_{t.hour:02d}:{t.minute:02d}:{t.second:02d}"


def nl_vals(nl, key):
    m = re.search(rf"^\s*{key}\s*=\s*([^\n/]*)", nl, re.M | re.I)
    if not m:
        return None
    return [v.strip() for v in m.group(1).split(",") if v.strip()]


def nl_int(nl, key, dom=1, default=None):
    v = nl_vals(nl, key)
    if not v:
        return default
    return int(v[dom - 1] if len(v) >= dom else v[0])


def nl_bool(nl, key):
    v = nl_vals(nl, key)
    return bool(v) and v[0].lower().strip(".").startswith("t")


def times(ds):
    if "Times" not in ds.variables:
        return []
    return [bytes(np.asarray(t)).decode() for t in ds["Times"][:]]


def schedule(nl, dom=1):
    t0 = datetime.datetime(*(nl_int(nl, f"start_{k}", dom, 0 if k in ("minute", "second") else None)
                             for k in ("year", "month", "day", "hour", "minute", "second")))
    run = sum(nl_int(nl, f"run_{u}", 1, 0) * s for u, s in (("days", 86400), ("hours", 3600), ("minutes", 60),
                                                           ("seconds", 1)))
    if run == 0 and nl_vals(nl, "end_year"):  # no run_*: WRF runs to end_* (make_resumed_refs.sh of a 60 s run)
        t1 = datetime.datetime(*(nl_int(nl, f"end_{k}", dom, 0 if k in ("minute", "second") else None)
                                 for k in ("year", "month", "day", "hour", "minute", "second")))
        run = int((t1 - t0).total_seconds())
    return t0, run


def dt_of(nl, dom):
    num, den = nl_int(nl, "time_step_fract_num", 1, 0), nl_int(nl, "time_step_fract_den", 1, 1) or 1
    dt = Fraction(nl_int(nl, "time_step", 1)) + Fraction(num, den)
    chain = []
    d = dom
    while d > 1:  # up to d01 through parent_id
        chain.append(d)
        d = nl_int(nl, "parent_id", d, 1)
    for x in chain:
        dt /= nl_int(nl, "parent_time_step_ratio", x, 1)
    return dt


def rings(first, interval, dt, run):
    """the step times (s from the start, 0 included) at which an alarm first due at `first`, then every `interval`,
    is written"""
    out, r, k = [], Fraction(first), 0
    while k * dt <= run:
        t = k * dt
        if interval > 0 and t >= r:
            out.append(t)
            r += interval
        k += 1
    return out


def main(argv):
    d = argv[0]
    seed_from = argv[argv.index("--seed-from") + 1] if "--seed-from" in argv else None
    bad = []
    try:
        nl = open(os.path.join(d, "namelist.input")).read()
        t0, run = schedule(nl)
        if run <= 0:
            raise ValueError("no run_days / run_hours / run_minutes / run_seconds")
        ndom = nl_int(nl, "max_dom", 1, 1)
        restart = nl_bool(nl, "restart")
        ri = nl_int(nl, "restart_interval", 1) * 60
        seed_ri = None
        if restart:
            if not seed_from:
                raise ValueError("a resumed run needs --seed-from RSTDIR")
            seed_ri = nl_int(open(os.path.join(seed_from, "namelist.input")).read(), "restart_interval", 1) * 60
    except (OSError, ValueError, TypeError, KeyError) as e:
        print(f"INVENTORY {d} FAILED: namelist: {e}")
        return 1
    end = t0 + datetime.timedelta(seconds=run)
    at = lambda s: fmt(t0 + datetime.timedelta(seconds=float(s)))
    files = sorted(os.listdir(d))
    for f in files:
        m = re.match(r"(wrfout|wrfrst)_d(\d\d)_", f)
        if m and not 1 <= int(m.group(2)) <= ndom:
            bad.append(f"{f}: domain above max_dom {ndom}")
    counts = []
    for dom in range(1, ndom + 1):
        # history: every frame of the domain's files
        hs = nl_int(nl, "history_interval_s", dom)
        hs = hs if hs else (nl_int(nl, "history_interval", dom) or 0) * 60
        if hs <= 0:
            bad.append(f"d{dom:02d}: no history interval")
            continue
        dt = dt_of(nl, dom)
        first = 0 if not restart or nl_bool(nl, "write_hist_at_0h_rst") else hs
        want = [at(s) for s in rings(first, hs, dt, run)]
        have = []
        for f in files:
            if f.startswith(f"wrfout_d{dom:02d}_"):
                with netCDF4.Dataset(os.path.join(d, f)) as ds:
                    have += times(ds)
        if sorted(have) != want:
            miss, extra = sorted(set(want) - set(have)), sorted(set(have) - set(want))
            dup = len(have) != len(set(have))
            bad.append(f"d{dom:02d} history: {len(have)} frames, {len(want)} due {want[:1]}..{want[-1:]}"
                       + (f"; missing {miss[:4]}" if miss else "") + (f"; extra {extra[:4]}" if extra else "")
                       + ("; a frame twice" if dup else ""))
        # wrfrst
        if not restart:
            due = [at(s) for s in rings(ri, ri, dt, run)] if ri > 0 else []
        else:  # the seed, then the alarm the seed carries: due at start + the seed run's interval, then every ri
            due = [fmt(t0)] + [at(s) for s in rings(seed_ri, ri if ri > 0 else run + 1, dt, run) if s > 0]
        rst = sorted(f[11:] for f in files if f.startswith(f"wrfrst_d{dom:02d}_"))
        if rst != due:
            bad.append(f"d{dom:02d} wrfrst: {rst[:6]} ({len(rst)}), due {due[:6]} ({len(due)})")
        for t in rst:
            p = os.path.join(d, f"wrfrst_d{dom:02d}_{t}")
            if restart and t == due[0]:
                q = os.path.join(seed_from, os.path.basename(p))  # a link to it (make_resumed_refs.sh) or a copy
                ok = os.path.isfile(q) and (os.path.realpath(p) == os.path.realpath(q) or filecmp.cmp(p, q, False))
                if not ok:
                    bad.append(f"{os.path.basename(p)}: not the seed of {seed_from}")
                continue
            try:
                with netCDF4.Dataset(p) as ds:
                    if times(ds) != [t]:
                        bad.append(f"{os.path.basename(p)}: Times {times(ds)}")
            except OSError as e:
                bad.append(f"{os.path.basename(p)}: {e}")
        if not (want and (due if not restart else len(due) > 0)):
            bad.append(f"d{dom:02d}: nothing due (run {run} s)")
        counts.append(f"d{dom:02d} {len(have)} frames, {len(rst)} wrfrst")
    if bad:
        for b in bad:
            print(f"INVENTORY {d} FAILED: {b}")
        return 1
    print(f"INVENTORY {d}: {', '.join(counts)} (to {fmt(end)})")
    return 0


if __name__ == "__main__":
    if not sys.argv[1:]:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
