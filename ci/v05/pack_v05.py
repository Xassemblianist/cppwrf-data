"""Runner-only data-v1 slices and data-v3 registration. No archive extraction to member paths."""
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
from collections import defaultdict

HERE = Path(__file__).resolve().parent
OUT, WORK = Path('parts'), Path('work')
REPO = 'Xassemblianist/cppwrf-data'
API = f'repos/{REPO}/releases'
PART = 512 << 20
GROUPS = {'conus6': (49, 4813178880), 'mynn6': (41, 1794099200)}
META = ('INDEX.tsv.gz', 'TARS.txt', 'SHA256SUMS')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def allow(group):
    rows = [line.split('\t') for line in (HERE / (group+'.tsv')).read_text().splitlines()]
    require(rows == sorted(rows) and len(rows) == len({p for t,p in rows}) == GROUPS[group][0], group)
    for t,p in rows:
        require(t in ('v05_files_data.tar','v05_files_links.tar','suite_data.tar','v05_iofields.tar')
                and p.startswith('wrf_runs/') and '..' not in PurePosixPath(p).parts and str(PurePosixPath(p)) == p, p)
    return sorted(rows, key=lambda r:r[1])


def slices():
    wanted = {(t,p) for group in GROUPS for t,p in allow(group)}
    db, pieces = {}, defaultdict(list)
    for line in (HERE/'offsets.tsv').read_text().splitlines():
        t,p,o,n,m,d,h = line.split('\t')
        o,n = int(o),int(n)
        require((t,p) in wanted and p not in db and o >= 512 and not o%512 and n > 0
                and re.fullmatch('[0-9a-f]{64}', h), p)
        file = WORK/str(len(db))
        file.touch(exist_ok=False)
        db[p] = file,n,int(m,8),int(d),h
        for i in range(o//PART, (o+n-1)//PART+1):
            start,end = max(o,i*PART),min(o+n,(i+1)*PART)
            pieces[f'{t}.part{i:03d}'].append((start-i*PART,file,start-o,end-start))
    require(len(db) == len(wanted) == 90, 'incomplete offsets')
    sums = {}
    for line in (WORK/'SHA256SUMS').read_text().splitlines():
        h,name = line.split()
        require(name not in sums, name)
        sums[name] = h
    for name,ranges in sorted(pieces.items()):
        print('reading', name, flush=True)
        path = WORK/name
        gh('release','download','data-v1','-R',REPO,'-p',name,'-D',WORK)
        require(digest(path) == sums[name], name)
        with path.open('rb') as src:
            for at,file,pos,left in ranges:
                src.seek(at)
                with file.open('r+b') as dst:
                    dst.seek(pos)
                    while left:
                        chunk = src.read(min(left,8<<20))
                        require(chunk, 'short read '+name)
                        dst.write(chunk)
                        left -= len(chunk)
        path.unlink()
    return db


def pack():
    db = slices()
    with (OUT/'whole.txt').open('x') as whole:
        for group,(count,size) in GROUPS.items():
            path = WORK/f'v05_{group}_data.tar'
            names = [p for t,p in allow(group)]
            with tarfile.open(path,'w',format=tarfile.GNU_FORMAT) as z:
                for p in names:
                    file,n,m,d,h = db[p]
                    x = tarfile.TarInfo(p)
                    x.size,x.mode,x.mtime = n,m,d
                    x.uid = x.gid = 0
                    x.uname = x.gname = ''
                    with file.open('rb') as f:
                        z.addfile(x,f)
                    file.unlink()
            require(path.stat().st_size == size, path)
            with tarfile.open(path,'r:') as z:
                require(z.getnames() == names, group)
                for x in z:
                    _,n,m,d,h = db[x.name]
                    require(x.isreg() and (x.size,x.mode,x.mtime)==(n,m,d)
                            and hashlib.file_digest(z.extractfile(x),'sha256').hexdigest()==h, x.name)
            report = WORK/(path.name+'.txt')
            with path.open('rb') as f:
                subprocess.run([sys.executable,'-I','upload/scan_tar.py',report],stdin=f,check=True)
            summary = report.read_text().strip()
            require(re.fullmatch(f'SUMMARY members={count} bytes=[0-9]+ hits_text=0 hits_binary=0 '
                                 'hits_netcdf=0 hits_symlink=0 hits_name=0 unames=:',summary), 'scan failed')
            print(summary)
            print(path.name,size,digest(path),(size+PART-1)//PART,file=whole)
            subprocess.run(['split','-b','512M','-d','-a','3',path,OUT/(path.name+'.part')],check=True)
            path.unlink()
    with (OUT/'parts.txt').open('x') as f:
        for path in sorted(OUT.glob('*.part*')):
            print(digest(path),'',path.name,file=f)
    print((OUT/'whole.txt').read_text(),(OUT/'parts.txt').read_text())


def inventory():
    release = gh('api',API+'/tags/data-v3','--jq','.id')
    lines = gh('api','--paginate',f'{API}/{int(release)}/assets','--jq',
               '.[] | [.name,.id,.size,.state,(.digest // "-")] | @tsv')
    return {n:(int(i),int(s),state,h) for n,i,s,state,h in
            (line.split('\t') for line in lines.splitlines())}


def live(folder):
    folder.mkdir()
    gh('release','download','data-v3','-R',REPO,'-D',folder,*[a for m in META for a in ('-p',m)])
    return {m:(folder/m).read_bytes() for m in META}


def rename(asset, name):
    print('rename',asset,'to',name,flush=True)
    gh('api','--method','PATCH',f'{API}/assets/{asset}','-f','name='+name,'--silent')


def additions():
    # Recompute both whole and part hashes after crossing the job boundary.
    sums, tars, index, files = [], [], [], {}
    for group,(_,size) in GROUPS.items():
        name = f'v05_{group}_data.tar'
        count = (size+PART-1)//PART
        h = hashlib.sha256()
        for i in range(count):
            part = f'{name}.part{i:03d}'
            file = OUT/part
            require(not file.is_symlink() and file.stat().st_size == min(PART,size-i*PART), part)
            sha = hashlib.sha256()
            with file.open('rb') as f:
                while chunk := f.read(8<<20):
                    h.update(chunk)
                    sha.update(chunk)
            files[part] = file
            sums.append(f'{sha.hexdigest()}  {part}\n')
        tars.append(f'{name} {size} {h.hexdigest()} {count}\n')
        index.extend(f'{name}\t0\t{p}\t\n' for _,p in allow(group))
    require(''.join(tars)==(OUT/'whole.txt').read_text() and ''.join(sums)==(OUT/'parts.txt').read_text(),
            'artifact mismatch')
    return files,dict(zip(META,(''.join(x).encode() for x in (index,tars,sums))))


def publish():
    require(os.environ.get('PUBLISH')=='true' and os.environ.get('GITHUB_EVENT_NAME')=='workflow_dispatch',
            'explicit publish required')
    files,rows = additions()
    root = Path('recovery')
    root.mkdir()
    suffix = 'v05-'+os.environ['GITHUB_RUN_ID']+'-'+os.environ['GITHUB_RUN_ATTEMPT']
    before = inventory()
    archives = tuple('v05_'+k+'_data.tar' for k in GROUPS)
    require(not any(n.startswith(archives) or n.endswith(suffix) for n in before), 'asset already exists')
    original = {m:before[m] for m in META}
    old = live(root/'before')
    # Refuse an incomplete earlier registration, including split metadata generations.
    tars = {}
    for line in old['TARS.txt'].splitlines():
        name,size,h,count = line.split()
        require(name not in tars and int(count)==(int(size)+PART-1)//PART and int(size)>0
                and re.fullmatch(b'[a-f0-9]{64}',h), line)
        tars[name] = int(count)
    expected_parts = {name+b'.part%03d'%i for name,count in tars.items() for i in range(count)}
    for line in old['SHA256SUMS'].splitlines():
        h,name = line.split()
        require(name in expected_parts and re.fullmatch(b'[a-f0-9]{64}',h),line)
        expected_parts.remove(name)
    indexed = set()
    for line in gzip.decompress(old['INDEX.tsv.gz']).splitlines():
        name,kind,member,link = line.split(b'\t')
        require(member and kind in (b'0',b'1',b'2',b'5'), 'bad INDEX')
        indexed.add(name)
    require(not expected_parts and indexed==set(tars), 'inconsistent data-v3 metadata')
    candidate = root/'candidate'
    candidate.mkdir()
    merged = {}
    for m in META:
        data = gzip.decompress(old[m]) if m.endswith('.gz') else old[m]
        require(data.endswith(b'\n') and not any(a.encode() in data for a in archives), 'conflict in '+m)
        data += rows[m]
        merged[m] = gzip.compress(data,mtime=0) if m.endswith('.gz') else data
        # Upload under a private-to-this-run staging name. Keep all old assets.
        path = candidate/(m+'.new-'+suffix)
        path.write_bytes(merged[m])
        files[path.name] = path
    (root/'original.json').write_text(json.dumps(original))
    print('original assets',original,flush=True)
    for name,path in files.items():
        print('upload',name,flush=True)
        gh('release','upload','data-v3','-R',REPO,path)
    staged = inventory()
    ids = {}
    for name,path in files.items():
        asset,n,state,h = staged[name]
        require((n,state,h)==(path.stat().st_size,'uploaded','sha256:'+digest(path)), name)
        ids[name] = asset
    (root/'uploaded.json').write_text(json.dumps(ids))
    print('uploaded assets',ids,flush=True)
    expected = old.copy()
    current = original.copy()
    for i,m in enumerate(META):  # checksum manifest last
        stage = m+'.new-'+suffix
        backup = m+'.old-'+suffix
        now = inventory()
        require(all(now.get(k)==v for k,v in current.items()) and now.get(stage)==staged[stage]
                and backup not in now and live(root/f'check-{i}')==expected, 'concurrent change')
        rename(original[m][0],backup)
        try:
            rename(ids[stage],m)
        except Exception:
            if m not in inventory():
                rename(original[m][0],m)
            raise
        expected[m] = merged[m]
        current[m] = staged[stage]
    require(live(root/'after')==merged, 'metadata read-back failed')
    now = inventory()
    require(all(now.get(k)==v for k,v in current.items())
            and all(now.get(k)==staged[k] for k in files if k.startswith(archives)), 'release changed')
    print('Verified data-v3. Backups retained with suffix .old-'+suffix)


if __name__ == '__main__':
    require(os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('GITHUB_REPOSITORY')==REPO,'runner only')
    {'pack':pack,'publish':publish}[sys.argv[1]]()
