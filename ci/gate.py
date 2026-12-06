#!/usr/bin/env python3
"""Merge the logs of a suite run's jobs into one result directory as tools/gcp/suite_body.sh leaves it, and add a FAIL
line for every expected case or files test that no job reported (a lost job is no silent SKIP).

  gate.py LOGS PLAN OUT

LOGS: one directory per job (the jobs' log artifacts, logs-<job>), PLAN: the plan directory (matrix.json,
expected.txt, mode.txt), OUT: gets suite.log (every job's case lines, the missing cases as FAIL, the SUITE line and
"exit N"), files.log, idealfiles.log, diff.log, ctest.log, ctest_sp.log (a CPU FP32 build's ctest tests), unit.log,
selftest.log, setup.out, jobs.txt (job, CPU, wall time, data time) and times.txt (case seconds). tools/gcp/suite_status.sh OUT then gives the summary.
"""
import glob
import json
import os
import re
import sys

logs, plan, out = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
jobs = json.load(open(os.path.join(plan, "matrix.json")))["include"]
expected = [x.strip() for x in open(os.path.join(plan, "expected.txt")) if x.strip()]
mode = open(os.path.join(plan, "mode.txt")).read().strip()


def read(p):
    return open(p, errors="replace").read() if os.path.exists(p) else ""


lines, setup, files, jobrows, times = [], [], [], [], []
other = {k: [] for k in ("idealfiles", "diff", "ctest", "ctest_sp", "unit", "selftest")}
diff_expected = set()  # the tests the diff parts must run between them (ci/job.sh diff K/N: diff_expected.txt)
for j in jobs:
    d = os.path.join(logs, f"logs-{j['name']}")
    s = read(os.path.join(d, "setup.out")).strip()
    if s:
        setup += [f"{j['name']}: {x}" for x in s.splitlines()]
    if not os.path.isdir(d):
        setup.append(f"{j['name']}: NO_LOGS (the job did not finish)")
    v = read(os.path.join(d, "versions.txt"))
    cpu = re.search(r"model name\s*:\s*(.*)", v)
    wall = read(os.path.join(d, "wall.txt")).split()
    dsec = sum(int(x.split()[3]) + int(x.split()[4]) for x in read(os.path.join(d, "data.txt")).splitlines()
               if x.startswith("TAR ") and len(x.split()) >= 5)
    pk = re.search(r"^PACKS \d+ (\d+)$", read(os.path.join(d, "data.txt")), re.M)
    if pk:  # the packs layout: packs fetched several at once, the PACKS line has the wall time
        dsec = int(pk.group(1))
    jobrows.append(f"{j['name']:12s} {wall[1] if len(wall) > 1 else '-':>6s} s  data {dsec:5d} s  "
                   f"{cpu.group(1).strip() if cpu else '-'}")
    if j["kind"] == "suite":
        for x in read(os.path.join(d, "suite.log")).splitlines():
            if re.match(r"^(PASS|FAIL|SKIP|ERROR) ", x):
                lines.append(x)
                m = re.match(r"^PASS +(\S+) .*\((\d+) s\)$", x)
                if m:
                    times.append(f"{m.group(1)} {m.group(2)}")
    elif j["kind"] == "files":
        for c in j["cases"].split(","):
            t = read(os.path.join(d, f"files_{c}.log"))
            if not re.search(rf"^exit \d+ {re.escape(c)}$", t, re.M):
                t += f"FAIL {c} (no result: the job did not finish)\nexit 1 {c}\n"
            files.append(t)
    elif j["kind"] == "idealfiles":
        other["idealfiles"].append(read(os.path.join(d, "idealfiles.log")))
    elif j["kind"] == "diff" and j["cases"] == "sp":  # the CPU FP32 build's ctest tests (plan.py's ctest-sp)
        other["ctest_sp"].append(read(os.path.join(d, "ctest_sp.log")))
    elif j["kind"] == "diff":
        other["diff"].append(read(os.path.join(d, "diff.log")))
        other["ctest"].append(read(os.path.join(d, "ctest.log")))
        diff_expected |= set(read(os.path.join(d, "diff_expected.txt")).split())
    elif j["kind"] == "checks":
        other["unit"].append(read(os.path.join(d, "unit.log")))
        other["selftest"].append(read(os.path.join(d, "selftest.log")))



def merge_ctest(logs):
    """The logs of the diff jobs' parts (ci/job.sh diff K/N) as one: each part's lines (its summary and exit line
    marked as the part's), then the summary over all parts and "exit N" (0: every part ran and ended with exit 0, and some test ran)."""
    out, total, failed, bad = [], 0, 0, False
    for i, t in enumerate(logs, 1):
        if not t.strip():
            bad = True
            out.append(f"part {i}: no log (the job did not finish)\n")
            continue
        m = re.findall(r"tests passed, (\d+) tests? failed out of (\d+)", t)
        if m:
            failed += int(m[-1][0])
            total += int(m[-1][1])
        ex = re.findall(r"^exit (\d+)$", t, re.M)
        bad = bad or not ex or ex[-1] != "0"
        t = re.sub(r"^exit (\d+)$", rf"part {i} exit \1", t, flags=re.M)
        out.append(re.sub(r"tests passed, ", "of the part's tests ok, ", t))
    pct = 100 if not total else int(100 * (total - failed) / total)
    out.append(f"{pct}% tests passed, {failed} tests failed out of {total}\nexit {1 if bad or failed or not total else 0}\n")
    return "".join(out)


if len(other["diff"]) > 1:  # the differential tests in several jobs (plan.py --diff-jobs)
    ran = set(re.findall(r"Test +#\d+: (\S+) [ .]*Passed", "".join(other["diff"] + other["ctest"])))
    other["diff"], other["ctest"] = [merge_ctest(other["diff"])], [merge_ctest(other["ctest"])]
    # every test of the diff build passed in some part (a part's list is the same in each; no list: no part ran)
    miss = sorted(diff_expected - ran) if diff_expected else ["(no part listed its tests: diff_expected.txt)"]
    if miss:  # the merged log's last line "exit N" becomes "exit 1" (suite_status.sh reads any line "exit 0")
        other["ctest"][0] = re.sub(r"exit \d+\n$", "", other["ctest"][0]) + \
            "".join(f"SKIPPED {t} (passed in no diff part)\n" for t in miss) + "exit 1\n"

seen = {}
for x in lines:
    m = re.match(r"^(PASS|FAIL|SKIP) +(\S+)", x)
    if m:
        seen.setdefault(m.group(2), []).append(m.group(1))
for c in expected:
    if c not in seen:
        lines.append(f"FAIL  {c} (no result: missing from every job)")
count = {k: sum(1 for x in lines if x.startswith(k + " ")) for k in ("PASS", "FAIL", "SKIP")}
passed = {c for c, r in seen.items() if r == ["PASS"]}
ok = count["FAIL"] == 0 and count["SKIP"] == 0 and passed == set(expected) and len(lines) == len(expected)
with open(os.path.join(out, "suite.log"), "w") as f:
    f.write("".join(x + "\n" for x in lines))
    f.write(f"SUITE PASS {count['PASS']} FAIL {count['FAIL']} SKIP {count['SKIP']}\nexit {0 if ok else 1}\n")
if files:
    open(os.path.join(out, "files.log"), "w").write("".join(files))
for k, v in other.items():
    if v:
        open(os.path.join(out, f"{k}.log"), "w").write("".join(v))
open(os.path.join(out, "setup.out"), "w").write("".join(x + "\n" for x in setup))
open(os.path.join(out, "jobs.txt"), "w").write("".join(x + "\n" for x in jobrows))
open(os.path.join(out, "times.txt"), "w").write("".join(x + "\n" for x in sorted(times)))
open(os.path.join(out, "mode.txt"), "w").write(mode + "\n")
print("\n".join(jobrows))
