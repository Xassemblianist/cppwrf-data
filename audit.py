#!/usr/bin/env python3
"""CPPWRF reference audit, Python 3.11+. See REPORT.md for offline usage."""

import argparse
import csv
import gzip
import hashlib
import http.client
import io
import json
import posixpath as pp
import re
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict, deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE if (HERE / "idx").is_dir() else HERE.parent
REPO = "Xassemblianist/cppwrf-data"
TAGS = ("data-v1", "data-v2", "data-v3")
SHARDS = 15
BUDGET = 106 * 60
BLOCK = 2 << 20
ARCHIVE = re.compile(r"([A-Za-z0-9_.+-]+\.tar(?:\.links)?)(?:\.part(\d+))?")
FAMILIES = ("wrfout", "wrfrst", "wrfinput", "wrfbdy")
CLASSES = ("EQUAL", "DIFFERENT", "NOT IN A LIST", "UNRESOLVED", "ERROR", "DIRECTORY")
PLAN = Path("plan.json")
EXCHANGE = Path("exchange")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def table(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", errors="backslashreplace", newline="") as f:
        writer = csv.DictWriter(f, fields.split(), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def clean(name):
    result = pp.normpath(name)
    require(name and "\0" not in name and not pp.isabs(name)
            and result != ".." and not result.startswith("../"),
            f"unsafe member path {name!r}")
    return result


def key(name):
    first, sep, rest = clean(name).partition("/")
    if sep and first in {"wrf_runs", "wrf_runs_diff", "wrf_ref", "runs"}:
        return rest
    return clean(name)


def references(directory):
    refs = defaultdict(list)
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if not line.startswith("MD5 "):
                continue
            match = re.fullmatch(r"MD5 (.+) ([\da-fA-F]{32})", line)
            require(match, f"bad MD5 {path}:{n}")
            refs[clean(match[1])].append((match[2].lower(), f"{path.name}:{n}"))
    require(refs, f"empty checksum collection {directory}")
    return refs


def inventory(path):
    """Keep all occurrences, including repeated paths and leading spaces."""
    groups = defaultdict(list)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="surrogateescape") as f:
        for line, raw in enumerate(f, 1):
            fields = raw.rstrip("\r\n").split("\t")
            require(len(fields) in (4, 5), f"bad index {path}:{line}")
            tar, kind, name, link = fields[:4]
            size = int(fields[4]) if len(fields) == 5 and fields[4] else None
            groups[tar].append(dict(name=clean(name), type=kind or "0",
                                    link=link, size=size, line=line))
    require(groups, f"empty index {path}")
    return dict(groups)


def indexes():
    return {tag: inventory(ROOT / "idx" / tag[5:] / "INDEX.tsv.gz")
            for tag in TAGS[1:]}


def index_report(out, idx, refs):
    gaps = []
    counts = {}
    by_run = defaultdict(Counter)
    for tag, groups in idx.items():
        stats = Counter()
        for tar, entries in groups.items():
            if all(row["size"] is not None for row in entries):
                # Estimate a GNU tar with one 512-byte header per entry, two
                # end blocks and 10 KiB records. Planning uses exact asset sizes.
                blocks = 2 + sum(1 + (row["size"] + 511) // 512 for row in entries)
                stats["estimated_tar_bytes"] += ((blocks + 19) // 20) * 10240
                stats["payload_bytes"] += sum(row["size"] for row in entries)
            for entry in entries:
                stats["members"] += 1
                name = entry["name"]
                family = next((f for f in FAMILIES if pp.basename(name).startswith(f)), None)
                if family is None:
                    continue
                stats["family_members"] += 1
                if key(name) in refs:
                    stats["listed"] += 1
                    continue
                stats["missing"] += 1
                stats["missing_type_" + entry["type"]] += 1
                by_run[tag, pp.dirname(name)][family] += 1
                gaps.append(dict(entry, release=tag, tar=tar, key=key(name), family=family))
        counts[tag] = stats
    table(out / "index-missing.csv", "release tar line name type link size key family", gaps)
    table(out / "index-by-run.csv", "release directory " + " ".join(FAMILIES) + " total",
          (dict(release=tag, directory=d, total=sum(c.values()),
                **{f: c[f] for f in FAMILIES}) for (tag, d), c in sorted(by_run.items())))
    info = dict(records=sum(map(len, refs.values())), keys=len(refs), by_release=counts,
                multiple_sums=sum(len({d for d, _ in v}) > 1 for v in refs.values()))
    sizes = (ROOT / "idx/v3/TARS.txt").read_text().splitlines()
    v3 = sum(int(line.split()[1]) for line in sizes if line.strip() and not line.startswith("#"))
    estimate = 499_000_000_000 + counts["data-v2"]["estimated_tar_bytes"] + v3
    info.update(v3_bytes=v3, estimated_all_release_bytes=estimate,
                estimated_mean_shard_MBps=round(estimate / SHARDS / BUDGET / 1e6, 3))
    save(out / "index-summary.json", info)
    print(json.dumps(info, indent=2))


def parse_sums(data):
    sums = {}
    for line in data.decode().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        m = re.fullmatch(r"([a-fA-F0-9]{64}) [ *]([a-zA-Z0-9_.+-]+)", line)
        require(m and m[2] not in sums, f"bad or duplicate manifest row {line!r}")
        sums[m[2]] = m[1].lower()
    return sums


def group_assets(tag, sums, sizes):
    """An archive, including every part, always belongs to a single job."""
    grouped = defaultdict(dict)
    for asset, digest in sums.items():
        if asset in {"LAYOUT", "INDEX.tsv.gz", "INDEX.tsv", "TARS.txt", "README", "README.md"}:
            continue
        match = ARCHIVE.fullmatch(asset)
        require(match, f"{tag}: unknown asset {asset}")
        name, part = match.groups()
        number = int(part) if part is not None else -1
        require(number not in grouped[name], f"duplicate part {asset}")
        grouped[name][number] = (asset, digest, sizes.get(asset))
    require(grouped, f"{tag}: no archives")
    jobs = []
    # Preserve the manifest order within each pass. Apply link sidecars last.
    for name in sorted(grouped, key=lambda s: s.endswith(".links")):
        pieces = grouped[name]
        require(sorted(pieces) in ([-1], list(range(len(pieces)))),
                f"{tag}/{name}: part gap or both whole and split")
        parts = [pieces[i] for i in sorted(pieces)]
        jobs.append(dict(tag=tag, tar=name, parts=parts,
                         bytes=sum(size or 0 for _, _, size in parts)))
    return jobs


def download(tag, name):
    return (f"https://github.com/{REPO}/releases/download/{tag}/"
            + urllib.parse.quote(name, safe=""))


def request(url, offset=0):
    headers = {"Accept-Encoding": "identity", "User-Agent": "cppwrf-refaudit"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)


def metadata(url):
    for attempt in range(5):
        try:
            with request(url) as response:
                data = response.read(16 << 20)
                require(data and not response.read(1), f"bad metadata length {url}")
                return data
        except (OSError, http.client.HTTPException):
            if attempt == 4:
                raise
            time.sleep(3 * (attempt + 1))


def release_sizes(tag):
    # Only the planner reads public asset metadata. No archive GET or HEAD here.
    api = f"https://api.github.com/repos/{REPO}/releases"
    release_id = int(json.loads(metadata(f"{api}/tags/{tag}"))["id"])
    sizes = {}
    page = 1
    while True:
        url = f"{api}/{release_id}/assets?per_page=100&page={page}"
        assets = json.loads(metadata(url))
        for asset in assets:
            name = asset["name"]
            if ARCHIVE.fullmatch(name):
                require(name not in sizes and asset["size"] > 0, f"bad release asset {name}")
                sizes[name] = asset["size"]
        if len(assets) < 100:
            return sizes
        page += 1


def check_tars(jobs, path):
    tars = {}
    for line in path.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, size, sha, count = line.split()[:4]
            require(name not in tars, f"duplicate tar {name}")
            tars[name] = int(size), sha.lower(), int(count)
    require(set(tars) == {j["tar"] for j in jobs}, f"{path}: archive set differs")
    for job in jobs:
        size, sha, count = tars[job["tar"]]
        require(count == len(job["parts"]) and job["bytes"] in (0, size),
                f"{job['tar']}: size or part count differs")
        job.update(bytes=size, sha256=sha)


def plan():
    idx = indexes()
    jobs = []
    manifests = {}
    for tag in TAGS:
        data = metadata(download(tag, "SHA256SUMS"))
        manifests[tag] = hashlib.sha256(data).hexdigest()
        sums = parse_sums(data)
        directory = ROOT / "idx" / tag[5:]
        if tag in idx:
            require(sums == parse_sums((directory / "SHA256SUMS").read_bytes()),
                    f"{tag}: published SHA256SUMS changed")
        require(("LAYOUT" in sums) == (tag == "data-v2"), f"{tag}: unexpected layout")
        sizes = release_sizes(tag) if tag != "data-v3" else {}
        group = group_assets(tag, sums, sizes)
        if tag != "data-v3":
            require(set(sizes) == {p[0] for j in group for p in j["parts"]},
                    f"{tag}: asset listing and manifest disagree")
        else:
            check_tars(group, directory / "TARS.txt")
        if tag in idx:
            require(set(idx[tag]) == {j["tar"] for j in group},
                    f"{tag}: archive names disagree with index")
        print(tag, len(group), "archives,", sum(j["bytes"] for j in group), "bytes")
        jobs.extend(group)

    loads = [0] * SHARDS
    for job in sorted(jobs, key=lambda j: -j["bytes"]):
        shard = min(range(SHARDS), key=loads.__getitem__)
        job["shard"] = shard
        loads[shard] += job["bytes"]
    rates = [round(load / BUDGET / 1e6, 3) for load in loads]
    print("Shard bytes", loads, "\nMinimum effective MB/s in 106 minutes", rates)
    save(PLAN, dict(manifests=manifests, jobs=jobs, loads=loads, required_MBps=rates))


def part_blocks(tag, part, directory, deadline):
    name, expected, size = part
    digest = hashlib.sha256()
    got = 0
    for attempt in range(8):
        if time.monotonic() >= deadline:
            raise TimeoutError("scan budget exhausted")
        try:
            if directory is None:
                stream = request(download(tag, name), got)
            else:
                stream = (directory / name).open("rb")
            with stream:
                if directory is None:
                    if got:
                        header = stream.headers.get("Content-Range", "")
                        m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", header)
                        require(stream.status == 206 and m and int(m[1]) == got
                                and size in (None, int(m[3])), f"wrong resume {name} {header}")
                        size = int(m[3])
                    else:
                        require(stream.status == 200, f"bad response {name}")
                        if "Content-Length" in stream.headers:
                            length = int(stream.headers["Content-Length"])
                            require(size in (None, length), f"changed size {name}")
                            size = length
                while chunk := stream.read(BLOCK):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("scan budget exhausted")
                    got += len(chunk)
                    digest.update(chunk)
                    yield chunk
                if size is not None and got != size:
                    raise OSError(f"{name}: received {got} of {size} bytes")
            break
        except (OSError, http.client.HTTPException):
            if directory is not None or attempt == 7 or time.monotonic() >= deadline:
                raise
            time.sleep(3 * (attempt + 1))
    require(got and (not expected or digest.hexdigest() == expected),
            f"{tag}/{name}: empty or SHA256 mismatch")


class Reader(io.RawIOBase):
    def __init__(self, blocks):
        self.blocks = blocks
        self.pending = memoryview(b"")
        self.count = self.last_nonzero = 0
        self.sha = hashlib.sha256()

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.pending:
            chunk = next(self.blocks, b"")
            if not chunk:
                return 0
            self.sha.update(chunk)
            # tarfile can treat an invalid header after a good member as EOF.
            # Track the last nonzero byte even across tarfile's read-ahead.
            used = len(chunk.rstrip(b"\0"))
            if used:
                self.last_nonzero = self.count + used
            self.count += len(chunk)
            self.pending = memoryview(chunk)
        n = min(len(self.pending), len(buffer))
        buffer[:n] = self.pending[:n]
        self.pending = self.pending[n:]
        return n


def scan_archive(job, directory=None, deadline=float("inf")):
    blocks = (block for part in job["parts"]
              for block in part_blocks(job["tag"], part, directory, deadline))
    raw = Reader(blocks)
    members = []
    try:
        with io.BufferedReader(raw, BLOCK) as source:
            with tarfile.open(fileobj=source, mode="r|", bufsize=BLOCK) as tar:
                for ordinal, member in enumerate(tar, 1):
                    name = clean(member.name)
                    digest = link = ""
                    if member.isreg():
                        kind = "0"
                        h = hashlib.md5(usedforsecurity=False)
                        received = 0
                        with tar.extractfile(member) as body:
                            while block := body.read(BLOCK):
                                h.update(block)
                                received += len(block)
                        require(received == member.size, f"short file {name}")
                        digest = h.hexdigest()
                    elif member.issym() or member.islnk():
                        kind = "2" if member.issym() else "1"
                        link = member.linkname
                    elif member.isdir():
                        kind = "5"
                    else:
                        raise ValueError(f"unsupported member {name} {member.type!r}")
                    members.append(dict(ordinal=ordinal, name=name, type=kind, link=link,
                                        size=member.size, md5=digest))
                end = tar.offset
            while source.read(BLOCK):
                pass  # Finish every part hash, even after the first tar EOF block.
    finally:
        blocks.close()
    require(raw.count % 512 == 0 and raw.count >= end + 1024 and raw.last_nonzero <= end,
            "invalid tar header, trailer or missing end blocks")
    require(not job["bytes"] or raw.count == job["bytes"], "wrong tar size")
    sha = raw.sha.hexdigest()
    require(job.get("sha256", sha) == sha, "whole tar SHA256 mismatch")
    return dict(tag=job["tag"], tar=job["tar"], members=members, bytes=raw.count, sha256=sha)


def scan_jobs(jobs, directories=None, deadline=float("inf")):
    archives, errors = [], []
    for job in jobs:
        label = job["tag"] + "/" + job["tar"]
        print("Scanning", label, flush=True)
        if time.monotonic() >= deadline:
            errors.append("scan budget exhausted before " + label)
            break
        try:
            directory = None if directories is None else directories[job["tag"]]
            archives.append(scan_archive(job, directory, deadline))
        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            print(errors[-1], file=sys.stderr)
    return archives, errors


def scan(shard):
    require(0 <= shard < SHARDS, "invalid shard")
    data = PLAN.read_bytes()
    jobs = [j for j in json.loads(data)["jobs"] if j["shard"] == shard]
    start = time.monotonic()
    archives, errors = scan_jobs(jobs, deadline=start + BUDGET)
    EXCHANGE.mkdir(exist_ok=True)
    with gzip.open(EXCHANGE / f"{shard}.json.gz", "wt") as f:
        json.dump(dict(plan=hashlib.sha256(data).hexdigest(), shard=shard,
                       seconds=time.monotonic() - start, archives=archives, errors=errors), f)
    return int(bool(errors))


def reconcile(tag, name, members, entries, errors, extras):
    """Match a multiset. A bad tar still contributes every indexed occurrence."""
    if entries is None:
        return [row for row in members if row["type"] != "5"]
    pending = defaultdict(deque)
    for entry in entries:
        pending[entry["name"], entry["type"], entry["link"], entry["size"]].append(entry)
    rows = []
    for row in members:
        kind = row["type"]
        # v3 one.tar records its two parent directory names with type 0.
        kinds = [kind]
        if (tag, name, kind) == ("data-v3", "one.tar", "5") and row["name"] in {
                "wrf_runs", "wrf_runs/run_A"}:
            kinds.append("0")
        choices = [(row["name"], k, row["link"], size)
                   for k in kinds for size in (row["size"], None)]
        match = next((pending[k] for k in choices if pending.get(k)), None)
        if match:
            row["line"] = match.popleft()["line"]
            rows.append(row)
        elif kind != "5":
            extras.append(dict(row, release=tag, tar=name))
            errors.append(f"{tag}/{name}: unexpected or changed member {row['name']!r}")
    for queue in pending.values():
        for entry in queue:
            rows.append(dict(entry, status="ERROR", md5="", problem="missing indexed member"))
    missing = sum(len(q) for q in pending.values())
    if missing:
        errors.append(f"{tag}/{name}: {missing} indexed members unavailable")
    require(len(entries) == len(rows), f"accounting error {tag}/{name}")
    return rows


def symlink_target(row, final):
    path = row["name"]
    link = row["link"]
    seen = set()
    while True:
        require(link and not pp.isabs(link), f"absolute or empty link {link!r}")
        path = clean(pp.join(pp.dirname(path), link))
        require(path not in seen and len(seen) < 128, f"link cycle or depth at {path}")
        seen.add(path)
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            target = final.get(prefix)
            if target is None or target["type"] == "5":
                continue
            if target["type"] == "2":
                path = prefix
                link = pp.join(target["link"], *parts[i:])
                break
            require(i == len(parts) and target["md5"], f"unresolved target {prefix}")
            return target
        else:
            raise ValueError(f"missing target {path}")


def classify(name, digest, refs):
    candidates = refs.get(key(name), [])
    sources = [src for md5, src in candidates if md5 == digest]
    if not candidates:
        status = "NOT IN A LIST"
    elif not digest:
        status = "UNRESOLVED"
    else:
        status = "EQUAL" if sources else "DIFFERENT"
    return status, " | ".join(sources), json.dumps(candidates)


def compare(rows, refs):
    final = {}
    for row in rows:
        if row.get("status") == "ERROR":
            continue
        if row["type"] == "1":
            # Hard links capture bytes now, before later overlays replace a name.
            try:
                original = final.get(clean(row["link"]))
                require(original and original["md5"], f"missing hard link {row['link']}")
                row.update(target=original.get("target", original["name"]),
                           md5=original["md5"], size=original["size"])
            except ValueError as exc:
                row["problem"] = str(exc)
        final[row["name"]] = row

    for row in rows:
        name = row["name"]
        row.update(key=key(name), effective=int(final.get(name) is row))
        if row.get("status") == "ERROR":
            row["list_status"], row["matched"], row["expected"] = classify(name, "", refs)
            continue
        if row["type"] == "5":
            row["status"] = "DIRECTORY"
            continue
        if row["type"] == "2":
            try:
                target = symlink_target(row, final)
                row.update(target=target.get("target", target["name"]),
                           md5=target["md5"], size=target["size"])
            except ValueError as exc:
                row["problem"] = str(exc)
        if "target" in row:
            row["target_status"], row["target_matched"], _ = classify(
                row["target"], row["md5"], refs)
        own, row["matched"], row["expected"] = classify(name, row["md5"], refs)
        row["list_status"] = own
        row["status"] = "UNRESOLVED" if "problem" in row else own


def copy_key(path):
    # Only the copy report folds a base wrapper. Retain precision and steps.
    pieces = path.split("/")
    if len(pieces) >= 3 and pieces[0].startswith("base_") and pieces[1].startswith("run_"):
        precision = re.search(r"r[48]$", pieces[0])
        pieces.pop(0)
        if precision and not pieces[0].endswith(("_r4", "_r8")):
            pieces[0] += "_" + precision[0]
    elif len(pieces) >= 2 and pieces[0].startswith("base_"):
        pieces[0] = "run_" + pieces[0][5:]
    return "/".join(pieces)


def copies(rows):
    groups = defaultdict(Counter)
    for row in rows:
        if row.get("list_status") == "NOT IN A LIST":
            row["copy_key"] = copy_key(row["key"])
            if row["md5"]:
                groups[row["copy_key"]][row["size"], row["md5"]] += 1
    for row in rows:
        if "copy_key" not in row:
            continue
        group = groups[row["copy_key"]]
        if not row["md5"]:
            row["copies"] = row["status"]
            if row["type"] in ("1", "2"):
                row["size"] = None
        elif len(group) > 1:
            row["copies"] = "DIFFERENT COPIES"
        elif sum(group.values()) > 1:
            row["copies"] = "EQUAL COPIES"
        else:
            row["copies"] = "SINGLE"
        yield row


FIELDS = ("release tar ordinal line name key type link effective size md5 status "
          "list_status matched expected target target_status target_matched problem")


def report(out, jobs, archives, idx, refs, errors):
    by_archive = {}
    rows, extras = [], []
    expected = {(j["tag"], j["tar"]) for j in jobs}
    require(len(expected) == len(jobs), "duplicate planned archive")
    for arc in archives:
        identity = arc["tag"], arc["tar"]
        if identity not in expected or identity in by_archive:
            errors.append(f"unexpected or duplicate archive {identity}")
            continue
        by_archive[identity] = arc

    by_release = {}
    totals = Counter(dict.fromkeys(CLASSES, 0))
    for tag in dict.fromkeys([j["tag"] for j in jobs] + list(idx)):
        group = []
        names = [j["tar"] for j in jobs if j["tag"] == tag]
        if tag in idx:
            for name in idx[tag]:
                if (tag, name) not in expected:
                    names.append(name)
        for name in names:
            arc = by_archive.get((tag, name))
            if arc is None:
                errors.append(f"missing archive {tag}/{name}")
            entries = None
            if tag in idx:
                entries = idx[tag].get(name, [])
                if not entries:
                    errors.append(f"archive absent from index {tag}/{name}")
            members = arc["members"] if arc else []
            for row in reconcile(tag, name, members, entries, errors, extras):
                row.update(release=tag, tar=name)
                group.append(row)
        compare(group, refs)
        counts = Counter(dict.fromkeys(CLASSES, 0))
        counts.update(r["status"] for r in group)
        indexed = sum(map(len, idx[tag].values())) if tag in idx else None
        if indexed is not None:
            require(sum(counts.values()) == indexed, f"{tag}: class total differs from index")
        by_release[tag] = dict(index_members=indexed, members=len(group), counts=counts)
        totals.update(counts)
        rows.extend(group)

    different = [r for r in rows if r["status"] == "DIFFERENT"]
    unlisted = sorted(copies(rows), key=lambda r: (r["copy_key"], r["release"], r["name"]))
    missing = [] if errors else sorted(refs.keys() - {r["key"] for r in rows})
    table(out / "members.csv", FIELDS, rows)
    table(out / "different.csv", FIELDS, different)
    table(out / "unlisted.csv", "name size release tar md5 copies copy_key ordinal line type "
          "link target target_status problem", unlisted)
    table(out / "unresolved.csv", FIELDS, (r for r in rows if r["status"] == "UNRESOLVED"))
    table(out / "unexpected.csv", FIELDS, extras)
    table(out / "not-released.csv", "key expected",
          (dict(key=k, expected=json.dumps(refs[k])) for k in missing))
    table(out / "reruns.csv", "key expected",
          (dict(key=k, expected=json.dumps(v)) for k, v in refs.items()
           if len({d for d, _ in v}) > 1))
    table(out / "archives.csv", "tag tar bytes sha256 members",
          (dict(a, members=len(a["members"])) for a in by_archive.values()))
    summary = dict(complete_archive_scan=not errors, expected_archives=len(expected),
                   scanned_archives=len(by_archive), member_occurrences=len(rows),
                   counts=totals, by_release=by_release, errors=errors,
                   copy_counts=Counter(r["copies"] for r in unlisted),
                   not_released=None if errors else len(missing))
    save(out / "summary.json", summary)
    print(json.dumps(summary, indent=2))
    print("DIFFERENT files", len(different))
    for row in different:
        print("DIFFERENT", row["release"], row["tar"], repr(row["name"]), row["md5"])
    return int(bool(errors or different or totals["UNRESOLVED"] or totals["ERROR"]))


def merge(out, refs):
    idx = indexes()
    index_report(out, idx, refs)
    try:
        data = PLAN.read_bytes()
        plan_data = json.loads(data)
        require(plan_data["jobs"], "empty plan")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Still produce an artifact accounting for every supplied index row.
        return report(out, [], [], idx, refs, [f"no usable release plan, v1 unknown: {exc}"])
    save(out / "plan.json", plan_data)
    archives, errors, timing = [], [], []
    for shard in range(SHARDS):
        try:
            with gzip.open(EXCHANGE / f"{shard}.json.gz", "rt") as f:
                result = json.load(f)
            require(result["plan"] == hashlib.sha256(data).hexdigest()
                    and result["shard"] == shard, "wrong plan or shard")
            assigned = {(j["tag"], j["tar"]): j for j in plan_data["jobs"]
                        if j["shard"] == shard}
            for arc in result["archives"]:
                job = assigned[arc["tag"], arc["tar"]]
                require(job["bytes"] == arc["bytes"] and
                        job.get("sha256", arc["sha256"]) == arc["sha256"],
                        f"size or SHA256 mismatch {arc['tar']}")
                archives.append(arc)
            errors.extend(result["errors"])
            timing.append(dict(shard=shard, seconds=result["seconds"],
                               archives=len(result["archives"])))
        except Exception as exc:
            errors.append(f"shard {shard}: {exc}")
    table(out / "shards.csv", "shard seconds archives", timing)
    return report(out, plan_data["jobs"], archives, idx, refs, errors)


def local(directories, out, refs):
    """Offline counterpart of plan/scan/merge. A directory represents a release."""
    idx, paths, jobs, errors = {}, {}, [], []
    for directory in directories:
        tag = directory.resolve().name
        require(tag not in paths, f"duplicate release {tag}")
        paths[tag] = directory
        for filename in ("INDEX.tsv.gz", "INDEX.tsv"):
            if (directory / filename).exists():
                idx[tag] = inventory(directory / filename)
                break
        try:
            sizes = {f.name: f.stat().st_size for f in sorted(directory.iterdir())
                     if ARCHIVE.fullmatch(f.name)}
            manifest = directory / "SHA256SUMS"
            if manifest.exists():
                sums = parse_sums(manifest.read_bytes())
                if set(sizes) != {name for name in sums if ARCHIVE.fullmatch(name)}:
                    errors.append(f"{tag}: manifest and local files disagree")
            else:
                sums = dict.fromkeys(sizes, "")
            group = group_assets(tag, sums, sizes)
            if (directory / "TARS.txt").exists():
                check_tars(group, directory / "TARS.txt")
            jobs.extend(group)
        except (OSError, ValueError) as exc:
            errors.append(f"{tag}: {exc}")
    archives, failures = scan_jobs(jobs, paths)
    return report(out, jobs, archives, idx, refs, errors + failures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--md5", type=Path, default=ROOT / "md5")
    parser.add_argument("--output", type=Path, default=Path("report"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("index")
    commands.add_parser("plan")
    commands.add_parser("scan").add_argument("shard", type=int)
    commands.add_parser("merge")
    commands.add_parser("local").add_argument("directories", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "plan":
        return plan()
    if args.command == "scan":
        return scan(args.shard)
    refs = references(args.md5)
    if args.command == "index":
        return index_report(args.output, indexes(), refs)
    if args.command == "local":
        return local(args.directories, args.output, refs)
    return merge(args.output, refs)


if __name__ == "__main__":
    sys.exit(main())
