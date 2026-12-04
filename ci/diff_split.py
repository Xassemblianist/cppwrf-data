#!/usr/bin/env python3
"""diff_split.py K N TIMES < names: the differential tests (ctest -L diff names, one per line) of part K of N, the
tests packed longest first (TIMES: "name seconds"; unknown tests 60 s), each to the part that ends earliest; one name
per line, and "#ctest" for the part that runs the other ctest tests too. TIMES's "@ctest SECONDS" is their time: they
are packed as one more item (without it, or with one part, they go to the part with the least time)."""
import sys

k, n = int(sys.argv[1]), int(sys.argv[2])
times = {}
for line in open(sys.argv[3]):
    f = line.split()
    if len(f) == 2 and not line.startswith("#"):
        times[f[0]] = float(f[1])
names = sorted({x.strip() for x in sys.stdin if x.strip()} - {"@ctest"})
items = names + (["@ctest"] if "@ctest" in times else [])
parts = [[0.0, i, []] for i in range(n)]
for t in sorted(items, key=lambda t: (-times.get(t, 60.0), t)):
    p = min(parts)
    p[0] += times.get(t, 60.0)
    p[2].append(t)
mine = parts[k - 1][2]
print("\n".join(x for x in mine if x != "@ctest"))
if "@ctest" in mine or ("@ctest" not in items and min(parts)[1] == k - 1):
    print("#ctest")
print(f"diff part {k}/{n}: {sum(x != '@ctest' for x in mine)} tests{' + ctest' if '@ctest' in mine else ''}, "
      f"{parts[k - 1][0]:.0f} s recorded", file=sys.stderr)
