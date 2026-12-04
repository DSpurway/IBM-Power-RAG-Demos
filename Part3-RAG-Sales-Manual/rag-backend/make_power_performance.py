"""
Convert the "IBM Power rPerf and CPW consolidated data" workbook into power_performance.json.

    python make_power_performance.py "<workbook>.XLSX" [--extra power_performance_extra.json]

Only the XLSX -> JSON step needs openpyxl; the backend reads the JSON and never opens the workbook.
Re-run it when IBM publishes a new version of the workbook.

--extra merges hand-supplied records for servers newer than the workbook (S1112, from IBM's Power11
Facts and Features). It defaults to power_performance_extra.json next to this script, so a regenerate
doesn't drop them. The file is a JSON list of records in the same shape as the "configs" entries
written here (mtm, nickname, arch, gen, cores, rperf, rperf_smt, cpw, cpw_scope, ...). Extra records
replace workbook records with the same (mtm, cores, ghz).

What is cleaned, and why (all measured from v11.2):
  * the Consolidated sheet repeats some rows -> exact duplicates are dropped
  * "-", "n/a", "--", "" and "? 136" are not numbers -> they become null
  * rPerf is published per SMT mode; the column for the architecture's native top SMT mode is used
    (SMT8 POWER8+, SMT4 POWER7, SMT2 POWER5/6, SMT1 older) and recorded in rperf_smt
  * on some POWER10/11 servers one IBM i partition is limited to 4 cores, and the CPW published is for
    that one partition (comment "IBM i LPAR size = N cores"; Facts and Features: "Max LPAR size:
    4-core"). A bigger server hosts several such partitions. Those rows get cpw_scope="lpar" and
    cpw_lpar_cores=N, and the service treats cpw as the per-partition figure
  * the workbook lists the L1024 under MTM 9105-42A (the S1024's); it is 9786-42H
"""

import argparse
import json
import os
import re
import sys

# Column positions on the "Consolidated" sheet.
(C_MTM, C_NICK, C_ARCH, C_SOCKETS, C_CPS, C_CORES, C_GHZ, _L1, _L2, C_CPW, C_IMTM,
 C_SMT1, C_SMT2, C_SMT4, C_SMT8, _PER_CORE, C_AIX_TIER, C_I_TIER, C_COMMENT) = range(19)

# Native top SMT mode per column, highest first.
_SMT_COLUMNS = ((C_SMT8, 8), (C_SMT4, 4), (C_SMT2, 2), (C_SMT1, 1))

# 9009-22A and 9009-42A rows carry the comment "same rPerfs/CPWs" on the G model. 9009-41A does not
# (the S914-G has "new rPerfs/CPWs"), so it is deliberately not aliased.
MTM_ALIASES = {'9009-22A': '9009-22G', '9009-42A': '9009-42G'}

_LPAR_RE = re.compile(r'IBM i LPAR size\s*=\s*(\d+)\s*cores?', re.IGNORECASE)

# Workbook rows whose "IBM i LPAR size" comment is wrong. The S1014 8-core says "4 cores" but carries
# 205,300 CPW, and the 4-core S1014 is 106,300: one 4-core partition can't be 205,300, so this is the
# 8-core whole-server figure (the S1022s 8-core, 198,200, is labelled "8 cores").
CPW_SCOPE_CORRECTIONS = {('9105-41B', 8): 'server'}


def _num(value):
    """float for a real number (or numeric text), None for '-', 'n/a', '--', blanks and junk."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _text(value):
    if value is None:
        return None
    if isinstance(value, float):
        return f"{round(value, 3):g}"
    text = str(value).strip()
    return text or None


def _arch(raw):
    """'p7_' -> 'p7', 'p7+' stays, '970_' -> '970', 'n/a' -> None. Returns (arch, generation)."""
    text = _text(raw)
    if not text or text.lower() == 'n/a':
        return None, None
    text = text.rstrip('_')
    match = re.fullmatch(r'p(\d+)\+?', text)
    return text, (int(match.group(1)) if match else None)


def convert_row(row):
    """One Consolidated row -> record dict, or None when it carries no usable performance number."""
    mtm = _text(row[C_MTM])
    nickname = _text(row[C_NICK])
    cores = _num(row[C_CORES])
    if not nickname or cores is None:
        return None
    mtm = mtm if mtm and mtm.lower() != 'n/a' else None
    if nickname == 'L1024' and mtm == '9105-42A':
        mtm = '9786-42H'
    if mtm is None:                       # pre-POWER5 iSeries rows have only an "i-Series Model-Type"
        mtm = _text(row[C_IMTM])
        if mtm and mtm.lower() == 'n/a':
            mtm = None
    if mtm is None:
        return None

    rperf, rperf_smt = None, None
    for column, smt in _SMT_COLUMNS:
        value = _num(row[column])
        if value is not None:
            rperf, rperf_smt = value, smt
            break

    cpw = _num(row[C_CPW])
    comment = _text(row[C_COMMENT])
    cpw_scope, cpw_lpar_cores = None, None
    if cpw is not None:
        cpw_scope = 'server'
        lpar = _LPAR_RE.search(comment or '')
        if lpar and int(lpar.group(1)) < cores:
            cpw_scope, cpw_lpar_cores = 'lpar', int(lpar.group(1))
        if CPW_SCOPE_CORRECTIONS.get((mtm, int(cores))) == 'server':
            cpw_scope, cpw_lpar_cores = 'server', None

    if rperf is None and cpw is None:
        return None

    arch, gen = _arch(row[C_ARCH])
    sockets = _num(row[C_SOCKETS])
    return {
        'mtm': mtm,
        'nickname': nickname,
        'arch': arch,
        'gen': gen,
        'sockets': int(sockets) if sockets is not None else None,
        'cores_per_socket': _text(row[C_CPS]),
        'cores': int(cores),
        'ghz': _text(row[C_GHZ]),
        'rperf': rperf,
        'rperf_smt': rperf_smt,
        'cpw': cpw,
        'cpw_scope': cpw_scope,
        'cpw_lpar_cores': cpw_lpar_cores,
        'comment': comment,
    }


def _identity(record):
    return (record['mtm'], record['cores'], record['ghz'])


def convert_workbook(path):
    import openpyxl  # only the converter needs it

    workbook = openpyxl.load_workbook(path, data_only=True)
    version = _text(workbook['Change Log']['B2'].value)
    seen, configs = set(), []
    for row in workbook['Consolidated'].iter_rows(min_row=2, values_only=True):
        record = convert_row(list(row))
        if record is None:
            continue
        key = json.dumps(record, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        configs.append(record)
    return version, configs


def merge_extra(configs, extra):
    replaced = {_identity(r) for r in extra}
    return [c for c in configs if _identity(c) not in replaced] + list(extra)


def write_json(path, version, source_name, configs):
    lines = ',\n'.join('    ' + json.dumps(c, ensure_ascii=False) for c in configs)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('{\n')
        f.write(f'  "source": {json.dumps(source_name)},\n')
        f.write(f'  "version": {json.dumps(version)},\n')
        f.write(f'  "mtm_aliases": {json.dumps(MTM_ALIASES)},\n')
        f.write('  "configs": [\n' + lines + '\n  ]\n}\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('workbook')
    here = os.path.dirname(os.path.abspath(__file__))
    default_extra = os.path.join(here, 'power_performance_extra.json')
    parser.add_argument('--extra', default=default_extra if os.path.exists(default_extra) else None,
                        help='JSON list of extra records (servers newer than the workbook)')
    parser.add_argument('--out', default=os.path.join(here, 'power_performance.json'))
    args = parser.parse_args(argv)

    version, configs = convert_workbook(args.workbook)
    if args.extra:
        with open(args.extra, encoding='utf-8') as f:
            configs = merge_extra(configs, json.load(f))
    write_json(args.out, version, os.path.basename(args.workbook), configs)
    print(f"Wrote {len(configs)} configurations ({version}) to {args.out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
