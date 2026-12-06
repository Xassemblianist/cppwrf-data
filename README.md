# cppwrf-data

Reference data for the WRF comparison suite of [CPPWRF](https://github.com/Xassemblianist/CPPWRF): WRF v4.8.0
real*8 and real*4 runs and their outputs, published as release assets. Real-data inputs come from public
NOAA GFS 0.25 degree analyses through WPS and real.exe. The references use GNU Fortran 14.2 and Debian 13
glibc 2.41. The repository also contains the continuous integration that uses them on free GitHub-hosted runners.

## Data

Release `data-v1`: the tars of CPPWRF's `tests/verify/vm_data.txt` (unpacked in that file's order, a later tar
replacing an earlier one's files), each split into parts of 512 MiB (`NAME.tar.part000`, ...; `cat` the parts in
order into `tar x`). `SHA256SUMS` lists every part, `TARS.txt` every whole tar (`NAME bytes sha256 parts`),
`INDEX.tsv.gz` every member (`tar type name link-target`). The release notes give the provenance.
The tars were re-packed on the way (owner 0, links into the reference machine's home left out; `upload/`):
`diff_data.tar` is not published (its WRF build trees name that machine's paths): `diff_runs.tar` holds its WRF run
files, and the differential tests use the WRF builds of the `wrf-build` release; `NAME.tar.links` (small tars of
relative links) restore the links between reference directories that the re-pack left out and are unpacked after
all of a job's tars.

Release `data-v3`: the tars after `data-v1` filled up (a GitHub release holds at most 1000 assets), in data-v1's form
(parts, `SHA256SUMS`, `TARS.txt`, `INDEX.tsv.gz`, `NAME.tar.links`). `ci/fetch_data.sh` takes each asset from the
first release that lists it (`DATA_TAG`, then `DATA_EXTRA_TAGS`, default `data-v3`; a release that does not exist yet
is left out) and `suite.yml`'s plan merges the releases' `TARS.txt` / `INDEX.tsv.gz` the same way. Upload a new tar
there with `stage.yml` (`data_tag: data-v3`); the release must exist first (`gh release create data-v3`).

Release `data-v2`: the same data in the packs layout, so that a suite job downloads only the files its checks read
(made on runners from data-v1, which stays as it is; `.github/workflows/scan.yml`, `repack.yml`, `ci/repack/`). The
data is data-v1's tars unpacked in vm_data.txt's order and then the `.links` tars, each file or link in exactly one
pack `SOURCE.HASH.tar` (the files of one data-v1 tar that the same checks read; HASH of its entries), so packs unpack
in any order. `INDEX.tsv.gz` lists `pack type name link size`, `TARS.txt` and `SHA256SUMS` as in data-v1, and the
asset `LAYOUT` (also in SHA256SUMS) tells `suite.yml` / `ci/plan.py --layout packs` and `ci/fetch_data.sh` that the
release is in this layout: `ci/needs.py` gives the files of each check from CPPWRF's tests/verify/case_data.py model
(every entry of the directory of each reference file, the input files of the configuration's directories, links
followed), the files, ideal files, differential and translator jobs take their run directories whole, and
`fetch_data.sh` streams 8 packs at once into tar (`ci/fetch_pack.py`, each part checked). To make or update it:
`scan.yml` on data-v1 (member lists with sha256), `ci/repack/layout.py` (the plan; `--previous` keeps the packs whose
entries did not change, so a new data-v1 tar costs only its own packs), the plan files as assets of the release,
`repack.yml`, `ci/repack/assemble.py` (SHA256SUMS, TARS.txt, INDEX.tsv.gz, LAYOUT) and `scan.yml` on the release with
`ci/repack/check.py` (every entry byte for byte as data-v1 gives it).

The original data-v1 upload helpers in `upload/` accept `CPPWRF_DATA_ARCHIVE_DIR` for their working directory
(with staged helpers under `bin/`), `CPPWRF_DATA_PARTS_DIR` for upload parts, and `CPPWRF_DATA_TARLIST_DIR`
for the older member lists used by `make_index.py`. Use absolute paths for the upload directories.

## Continuous integration

- `.github/workflows/suite.yml`: the CPU FP64 and FP32 suites of one CPPWRF commit. `prep` takes the source (the public
  repository, or a git bundle of an unpushed commit from this repository's `jobs` release) and plans the jobs
  (`ci/plan.py`); `build` compiles the CPU FP64 and FP32 binaries once; the `work` matrix runs the suite cases (packed by their
  recorded times, `ci/times.txt`, each job downloading only its tars: `ci/fetch_data.sh`), the output files tests,
  the ideal files test, the differential and ctest tests, the translator tests and the comparators' self-test
  (`ci/job.sh`); `gate` merges the logs (`ci/gate.py`) and fails unless every job passed and every expected case
  PASSed. Every job runs in a Debian 13 container (gcc 14, gfortran 14, glibc 2.41, NetCDF 4.9) as the machines
  that made the references.
- `.github/workflows/wrfref.yml`: WRF v4.8.0 built as the references were (`ci/wrf_build.sh`: `configure` option
  32, serial gfortran / gcc, basic nesting, in three flavors: default `real*4` (`r4`, via `ci/wrf_build_r4.sh`),
  `-r8` (`r8`), and `-r8 -fdefault-double-8` (`r8d8`); each build is kept as an
  asset of the `wrf-build` release), WRF reference runs of variant namelists on given data (CPPWRF's
  `tools/gcp/wrf_ref_run.py`; the run directories come back as assets of the `wrfref` release) and re-runs of
  existing references compared byte for byte (`ci/wrf_rerun.sh`; a different file variable by variable,
  `ci/nc_same.py`). `wrf.exe` preloads CPPWRF's Intel vector-math wrappers (`tests/phys/libmvec_intel.cpp`):
  `log`, `log10`, `powf`, `acos`, `asin`, `tan`, `acosf`, `asinf` and `tanf`. This reproduces the Intel-made
  references on CPUs where glibc selects different implementations.

Start a suite run with CPPWRF's `tools/ci/ci_submit.sh` (see its header and CPPWRF's docs/USER_GUIDE.md); pushes to
CPPWRF's main run the full suite through CPPWRF's `.github/workflows/wrf_suite.yml`, which calls `suite.yml`.
`probe/` holds the 2026-11-02 check of the runners (CPU, free disk, glibc's vector math functions).

## License

Original scripts and CI recipes are GPL-3.0-or-later. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md) for the
WRF public-domain notice and the separate terms for upstream material, including AER RRTM/RRTMG and UCAR Noah-MP.
