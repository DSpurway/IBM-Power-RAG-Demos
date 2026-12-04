"""
Power Performance Service: look up performance, compare IBM Power servers, and size a replacement.

Answers:
  - "What is the CPW / rPerf of <server>?" (single server performance lookup)
  - "How much faster is a <new server> than a <old server>?" (comparison)
  - "How many cores of <new generation> replace this <old server>?" (sizing)
  - "What is CPW / rPerf?" (benchmark metric explanations)

from power_performance.json (generated from IBM's rPerf and CPW consolidated workbook by
make_power_performance.py). Deterministic: no LLM and no OpenSearch.

    rperf  relative AIX performance
    cpw    relative IBM i performance (only for servers that can run IBM i)

The two scales are never mixed. Every public function takes the metric explicitly.

IBM i partition limit: on some servers (S1022, S1122 and others) one IBM i partition (LPAR) is limited to
4 cores, and the published CPW is for that one partition. A bigger server hosts several partitions, so its
CPW is estimated as (cores // 4) x the per-partition figure. That is an estimate that assumes the workload
can be split; answers say so, and say when a single partition is not enough.

Each function returns a dict with 'success' and a Markdown 'answer'. When the question is ambiguous
(several servers match, or a server has several core/GHz configurations) 'success' is False,
'needs' says what to ask for ('server' or 'cores') and 'options' lists the choices; answer again
with the choice filled in (a server option's 'value' is an MTM; a cores option carries 'cores'/'ghz').
"""

import json
import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_DATA_PATH = os.environ.get('POWER_PERFORMANCE_FILE',
                            os.path.join(os.path.dirname(os.path.abspath(__file__)), 'power_performance.json'))

METRICS = {
    'rperf': {'label': 'rPerf', 'workload': 'AIX'},
    'cpw': {'label': 'CPW', 'workload': 'IBM i'},
}

# Linux-only models (L1022, L1024, L1122, L1124): the workbook gives them rPerf, but AIX and IBM i can't run on
# them, so they can be compared yet are never offered as a replacement for an AIX or IBM i server.
_LINUX_ONLY_RE = re.compile(r'L\d{4}')

_MTM_RE = re.compile(r'\d{4}-[0-9A-Z]{3}')
_NAME_NOISE = re.compile(r'\b(IBM|POWER|SYSTEMS?)\b', re.IGNORECASE)

_data: Optional[dict] = None


def _load() -> dict:
    global _data
    if _data is None:
        try:
            with open(_DATA_PATH, encoding='utf-8') as f:
                _data = json.load(f)
        except (OSError, ValueError) as e:
            logger.error(f"Cannot load {_DATA_PATH}: {e}. Power performance lookups will be empty.")
            _data = {'version': None, 'mtm_aliases': {}, 'configs': []}
    return _data


def _disclaimer(*cfgs: dict) -> str:
    version = _load().get('version') or 'unknown version'
    extra = (", plus IBM Power11 Facts and Features for the S1112"
             if any('Facts and Features' in (c.get('comment') or '') for c in cfgs) else '')
    return (f"_Source: IBM Power rPerf and CPW consolidated data {version}{extra}. The workbook's author notes the "
            f"contents are best efforts and should be verified before use for sizing comparisons._")


# ---------------------------------------------------------------- finding servers and configurations

def find_configs(ref: str) -> Tuple[List[dict], Optional[str]]:
    """
    Configurations for a server reference: an MTM ("9009-42G"), or a model name ("S924", "IBM Power S1124",
    "E880C", "570"). Returns (configs, note). note says when an MTM was redirected to the model that carries its figures.
    """
    data = _load()
    configs = data['configs']
    text = _NAME_NOISE.sub(' ', ref or '').upper().strip()
    text = re.sub(r'\s+', ' ', text)
    if _MTM_RE.fullmatch(text):
        target = data.get('mtm_aliases', {}).get(text)
        wanted = target or text
        found = [c for c in configs if c['mtm'].upper() == wanted]
        note = (f"The workbook lists {text} under {target}, which carries the same rPerf and CPW figures."
                if target and found else None)
        return found, note
    for candidate in (text, re.sub(r'-[A-Z]$', '', text)):       # "S924-G" -> "S924"
        found = [c for c in configs if c['nickname'].upper() == candidate]
        if found:
            return found, None
    return [], None


def _server_label(cfg: dict) -> str:
    return f"{cfg['nickname']} ({cfg['mtm']})"


def _config_label(cfg: dict) -> str:
    sockets = f"{cfg['sockets']} socket{'s' if cfg['sockets'] != 1 else ''}, " if cfg['sockets'] else ''
    ghz = f", {cfg['ghz']} GHz" if cfg['ghz'] else ''
    return f"{cfg['cores']} cores ({sockets}{cfg['arch'] or 'iSeries'}{ghz})"


def _partitioned(cfg: dict, metric: str) -> bool:
    """True when the CPW is per IBM i partition (one partition limited to a few cores), not per server."""
    return metric == 'cpw' and cfg['cpw_scope'] == 'lpar' and bool(cfg['cpw_lpar_cores'])


def _partitions(cfg: dict) -> int:
    return cfg['cores'] // cfg['cpw_lpar_cores']


def _value(cfg: dict, metric: str) -> Optional[float]:
    """The server's figure, or None. For partition-limited CPW it is the estimate: partitions x per-partition CPW."""
    if metric == 'cpw':
        if cfg['cpw'] is None:
            return None
        return cfg['cpw'] * _partitions(cfg) if _partitioned(cfg, metric) else cfg['cpw']
    return cfg['rperf']


def _fmt(metric: str, value: float) -> str:
    return f"{value:,.0f}" if metric == 'cpw' else f"{value:,.1f}"


def _partition_note(cfg: dict, side: str) -> str:
    return (f"{side} {_server_label(cfg)} limits one IBM i partition to {cfg['cpw_lpar_cores']} cores "
            f"({cfg['cpw']:,.0f} CPW each). Its CPW here is an estimate: {_partitions(cfg)} partitions x "
            f"{cfg['cpw']:,.0f}, which assumes the workload can be split across partitions.")


def _error(message: str, **extra) -> Dict[str, Any]:
    return {'success': False, 'answer': message, **extra}


def resolve_config(ref: str, metric: str, cores: Optional[int] = None,
                   ghz: Optional[str] = None) -> Tuple[Optional[dict], Optional[str], Optional[dict]]:
    """Pick the one configuration a reference means. Returns (config, note, problem); problem is an error/clarification dict."""
    if metric not in METRICS:
        return None, None, _error(f"Unknown metric '{metric}'. Use 'rperf' (AIX) or 'cpw' (IBM i).")
    label = METRICS[metric]['label']
    configs, note = find_configs(ref)
    if not configs:
        return None, None, _error(f"I don't have performance data for '{ref}'. It may be newer than the data, "
                                  f"or a model with no AIX or IBM i figures.", needs=None)

    usable = [c for c in configs if _value(c, metric) is not None]
    if not usable:
        reason = " (usually because it can't run IBM i)" if metric == 'cpw' else ''
        return None, None, _error(f"{_server_label(configs[0])} has no {label} figure in the data{reason}.")

    if cores is not None:
        usable = [c for c in usable if c['cores'] == cores]
        if not usable:
            have = sorted({c['cores'] for c in configs if _value(c, metric) is not None})
            return None, None, _error(f"{_server_label(configs[0])} has no {cores}-core configuration with a {label} "
                                      f"figure. Available core counts: {', '.join(map(str, have))}.")
    if ghz is not None:
        usable = [c for c in usable if c['ghz'] == str(ghz)]
        if not usable:
            return None, None, _error(f"No configuration of {_server_label(configs[0])} at {ghz} GHz.")

    # Same cores, GHz and figure under two MTMs (S1112 rack and tower) is one choice, not two.
    choices: Dict[tuple, dict] = {}
    for c in usable:
        choices.setdefault((c['cores'], c['ghz'], _value(c, metric)), c)
    picks = list(choices.values())
    if len(picks) > 1:
        mtms = list(dict.fromkeys(c['mtm'] for c in picks))
        if len(mtms) > 1:
            options = [{'label': f"{next(c for c in picks if c['mtm'] == m)['nickname']} ({m}, "
                                 f"{next(c for c in picks if c['mtm'] == m)['arch'] or 'iSeries'})", 'value': m}
                       for m in mtms]
            return None, None, _error(f"'{ref}' matches more than one server. Which one do you mean?",
                                      needs='server', options=options)
        options = [{'label': _config_label(c), 'cores': c['cores'], 'ghz': c['ghz']} for c in picks]
        return None, None, _error(f"{_server_label(picks[0])} comes in several configurations. Which one?",
                                  needs='cores', options=options)

    cfg = picks[0]
    same = [c['mtm'] for c in usable
            if (c['cores'], c['ghz'], _value(c, metric)) == (cfg['cores'], cfg['ghz'], _value(cfg, metric))
            and c['mtm'] != cfg['mtm']]
    if same:
        extra = f"{cfg['nickname']} is also sold as {', '.join(dict.fromkeys(same))}, with the same figures."
        note = f"{note} {extra}" if note else extra
    return cfg, note, None


# ---------------------------------------------------------------- compare

def compare(old_ref: str, new_ref: str, metric: str,
            old_cores: Optional[int] = None, old_ghz: Optional[str] = None,
            new_cores: Optional[int] = None, new_ghz: Optional[str] = None) -> Dict[str, Any]:
    """How much faster (or slower) is `new_ref` than `old_ref`, for the given metric?"""
    old, old_note, problem = resolve_config(old_ref, metric, old_cores, old_ghz)
    if problem:
        return {**problem, 'which': 'old'}
    new, new_note, problem = resolve_config(new_ref, metric, new_cores, new_ghz)
    if problem:
        return {**problem, 'which': 'new'}

    label = METRICS[metric]['label']
    old_v, new_v = _value(old, metric), _value(new, metric)
    ratio = new_v / old_v
    old_pc, new_pc = old_v / old['cores'], new_v / new['cores']
    pc_ratio = new_pc / old_pc

    if ratio >= 1:
        headline = f"{ratio:.2f}x the {label} (+{(ratio - 1) * 100:.0f}%)"
    else:
        headline = f"only {ratio:.2f}x the {label} ({(ratio - 1) * 100:.0f}%)"
    lines = [
        f"**{_server_label(new)}, {_config_label(new)}** delivers {headline} "
        f"of **{_server_label(old)}, {_config_label(old)}**.",
        '',
        f"| | Old | New |",
        f"|---|---|---|",
        f"| Server | {_server_label(old)} | {_server_label(new)} |",
        f"| Cores | {old['cores']} | {new['cores']} |",
        f"| {label} | {_fmt(metric, old_v)} | {_fmt(metric, new_v)} |",
        f"| {label} per core | {_fmt(metric, old_pc)} | {_fmt(metric, new_pc)} |",
        '',
        f"Each core is {pc_ratio:.2f}x as fast as an old core.",
    ]
    notes = [n for n in (old_note, new_note) if n]
    for cfg, side in ((old, 'Old'), (new, 'New')):
        if _partitioned(cfg, metric):
            notes.append(_partition_note(cfg, side))
    if _partitioned(new, metric) and old_v > new['cpw']:
        notes.append(f"One IBM i partition on the new server tops out at {new['cpw']:,.0f} CPW, below the old "
                     f"server's {old_v:,.0f}, so a workload that is a single partition today would have to be split.")
    if metric == 'rperf' and old['rperf_smt'] != new['rperf_smt']:
        notes.append(f"rPerf is quoted at each generation's own top SMT mode (SMT{old['rperf_smt']} for the old "
                     f"server, SMT{new['rperf_smt']} for the new).")
    lines += [f"- {n}" for n in notes] + ['', _disclaimer(old, new)]
    return {'success': True, 'answer': '\n'.join(lines), 'metric': metric, 'ratio': ratio,
            'per_core_ratio': pc_ratio, 'old': old, 'new': new,
            'estimated': _partitioned(old, metric) or _partitioned(new, metric)}


# ---------------------------------------------------------------- size a replacement

def _cores_to_match(cfg: dict, metric: str, required: float) -> int:
    """
    Approximate cores of this configuration needed to reach `required`, assuming the figure scales with cores
    and cores can be activated individually. Partition-limited IBM i CPW moves in whole partitions.
    """
    if _partitioned(cfg, metric):
        return min(cfg['cores'], math.ceil(required / cfg['cpw'] - 1e-9) * cfg['cpw_lpar_cores'])
    per_core = _value(cfg, metric) / cfg['cores']
    return max(1, min(cfg['cores'], math.ceil(required / per_core - 1e-9)))


def _newest_generation(metric: str) -> int:
    return max(c['gen'] for c in _load()['configs'] if c['gen'] and _value(c, metric) is not None)


def size_replacement(old_ref: str, metric: str, old_cores: Optional[int] = None, old_ghz: Optional[str] = None,
                     headroom_pct: float = 0.0, target_ref: Optional[str] = None,
                     target_gen: Optional[int] = None) -> Dict[str, Any]:
    """
    Smallest configuration of each candidate model whose figure meets the old server's (plus headroom_pct).

    Candidates are the models of `target_ref` when given, otherwise every model of generation `target_gen`
    (default: the newest generation in the data that has the metric), leaving out Linux-only models.
    """
    old, old_note, problem = resolve_config(old_ref, metric, old_cores, old_ghz)
    if problem:
        return {**problem, 'which': 'old'}
    label = METRICS[metric]['label']
    if headroom_pct < 0:
        return _error("Headroom can't be negative.")
    old_v = _value(old, metric)
    required = old_v * (1 + headroom_pct / 100.0)

    if target_ref:
        pool, _ = find_configs(target_ref)
        if not pool:
            return _error(f"I don't have performance data for '{target_ref}'.")
        gen_text = _server_label(pool[0])
    else:
        gen = target_gen or _newest_generation(metric)
        pool = [c for c in _load()['configs'] if c['gen'] == gen and not _LINUX_ONLY_RE.fullmatch(c['nickname'])]
        gen_text = f"POWER{gen}"

    models: Dict[Tuple[str, str], List[dict]] = {}
    for c in pool:
        models.setdefault((c['mtm'], c['nickname']), []).append(c)

    fits, short, no_figure = [], [], []
    for (mtm, nickname), cfgs in models.items():
        usable = sorted((c for c in cfgs if _value(c, metric) is not None), key=lambda c: (_value(c, metric), c['cores']))
        if not usable:
            no_figure.append(nickname)
            continue
        meeting = [c for c in usable if _value(c, metric) >= required]
        if meeting:
            fits.append(meeting[0])
        else:
            short.append(usable[-1])

    # The same server sold as rack and tower (S1112) is one model: list it once, with its largest
    # configuration, and don't call it short when another MTM of the same model fits.
    fitted = {c['nickname'] for c in fits}
    best_short: Dict[str, dict] = {}
    for c in short:
        if c['nickname'] not in fitted and (c['nickname'] not in best_short
                                            or _value(c, metric) > _value(best_short[c['nickname']], metric)):
            best_short[c['nickname']] = c
    short = list(best_short.values())

    if not fits and not short:
        return _error(f"None of the {gen_text} models has a {label} figure to size against.")

    def partition_text(cfg: dict) -> str:
        if not _partitioned(cfg, metric):
            return ''
        needed = math.ceil(required / cfg['cpw'])
        split = (f"split across at least {needed} IBM i partitions" if needed > 1 else "fits in one partition")
        return f"{_partitions(cfg)} partitions of up to {cfg['cpw_lpar_cores']} cores ({cfg['cpw']:,.0f} each); {split}"

    fits.sort(key=lambda c: (c['cores'], _value(c, metric)))
    head = (f" plus {headroom_pct:g}% headroom (target {_fmt(metric, required)})" if headroom_pct else '')
    lines = [f"To replace **{_server_label(old)}, {_config_label(old)}** ({_fmt(metric, old_v)} {label}){head}, "
             f"the smallest {gen_text} configuration of each model that meets it:", '']
    if fits:
        with_notes = any(_partitioned(c, metric) for c in fits)
        lines += [f"| Server | Cores | {label} | Margin | Approx. cores to match | Approx. cores vs old ({old['cores']}) |"
                  + (" IBM i partitions |" if with_notes else ''),
                  "|---|---|---|---|---|---|" + ("---|" if with_notes else '')]
        for c in fits:
            v = _value(c, metric)
            needed = _cores_to_match(c, metric, required)
            change = (needed - old['cores']) / old['cores'] * 100
            lines.append(f"| {_server_label(c)}, {c['ghz'] or '?'} GHz | {c['cores']} | {_fmt(metric, v)} | "
                         f"+{(v / required - 1) * 100:.0f}% | ~{needed} | {change:+.0f}% |"
                         + (f" {partition_text(c) or 'no limit'} |" if with_notes else ''))
    else:
        lines.append("No model reaches that on its own.")
    if short:
        lines += ['', f"Not in the table: these models can't reach {_fmt(metric, required)} {label}, even at their "
                  f"largest configuration that has a {label} figure: " +
                  '; '.join(f"{_server_label(c)}: largest is {c['cores']} cores at "
                            f"{_fmt(metric, _value(c, metric))} {label}" for c in short) + '.']
    notes = [old_note] if old_note else []
    if _partitioned(old, metric):
        notes.append(_partition_note(old, 'Old'))
    if any(_partitioned(c, metric) for c in fits):
        notes.append("Where a model limits one IBM i partition to a few cores, its CPW above is an estimate "
                     "(partitions x per-partition CPW) and assumes the workload can be split across partitions.")
    if no_figure:
        why = " (usually because they can't run IBM i)" if metric == 'cpw' else ''
        notes.append(f"No {label} figure, so not sized{why}: {', '.join(sorted(set(no_figure)))}.")
    if fits:
        notes.append("Approx. cores to match = the target divided by that configuration's per-core figure, rounded "
                     "up. It assumes performance scales with cores and that cores can be activated individually "
                     "(as on E-series and many other models), so check the core counts each model can be ordered or "
                     "activated with.")
    notes.append("Where software is licensed per core, fewer cores usually means fewer licences. Check each "
                 "product's licence terms.")
    lines += [''] + [f"- {n}" for n in notes] + ['', _disclaimer(old, *fits, *short)]
    return {'success': True, 'answer': '\n'.join(lines), 'metric': metric, 'required': required, 'old': old,
            'matches': fits, 'short': short,
            'estimated': any(_partitioned(c, metric) for c in fits) or _partitioned(old, metric)}


# ---------------------------------------------------------------- single server lookup & explanations

def lookup_performance(ref: str, metric: Optional[str] = None,
                       cores: Optional[int] = None, ghz: Optional[str] = None) -> Dict[str, Any]:
    """
    Look up performance figures (rPerf, CPW, or both) for a server model or MTM.
    """
    configs, note = find_configs(ref)
    if not configs:
        return _error(f"I don't have performance data for '{ref}'. It may be newer than the data, "
                      f"or a model with no AIX or IBM i figures.", needs=None)

    # Check for ambiguous model names (e.g. "710" matching multiple distinct MTMs)
    distinct_mtms = list(dict.fromkeys(c['mtm'] for c in configs))
    clean_ref = _NAME_NOISE.sub(' ', ref or '').upper().strip()
    if len(distinct_mtms) > 1 and not _MTM_RE.fullmatch(clean_ref):
        options = [{'label': f"{next(c for c in configs if c['mtm'] == m)['nickname']} ({m}, "
                             f"{next(c for c in configs if c['mtm'] == m)['arch'] or 'iSeries'})", 'value': m}
                   for m in distinct_mtms]
        return _error(f"'{ref}' matches more than one server. Which one do you mean?",
                      needs='server', options=options)

    if metric:
        if metric not in METRICS:
            return _error(f"Unknown metric '{metric}'. Use 'rperf' (AIX) or 'cpw' (IBM i).")
        label = METRICS[metric]['label']
        usable = [c for c in configs if _value(c, metric) is not None]
        if not usable:
            reason = " (usually because it can't run IBM i)" if metric == 'cpw' else ''
            return _error(f"{_server_label(configs[0])} has no {label} figure in the data{reason}.")

        if cores is not None:
            usable = [c for c in usable if c['cores'] == cores]
            if not usable:
                have = sorted({c['cores'] for c in configs if _value(c, metric) is not None})
                return _error(f"{_server_label(configs[0])} has no {cores}-core configuration with a {label} "
                              f"figure. Available core counts: {', '.join(map(str, have))}.")
        if ghz is not None:
            usable = [c for c in usable if c['ghz'] == str(ghz)]
            if not usable:
                return _error(f"No configuration of {_server_label(configs[0])} at {ghz} GHz.")

        def _ghz_num(g):
            m = re.search(r'\d+(?:\.\d+)?', str(g or ''))
            return float(m.group(0)) if m else 0.0
        usable.sort(key=lambda c: (c['cores'], _ghz_num(c.get('ghz'))))
        server_name = _server_label(usable[0])
        with_partition = any(_partitioned(c, metric) for c in usable)
        lines = [
            f"**{server_name} — {label} ({METRICS[metric]['workload']}) Performance**\n",
            f"| Cores | Sockets | GHz | Architecture | {label} | {label} per core |"
            + (" IBM i Partition Note |" if with_partition else ""),
            "|---|---|---|---|---|---|" + ("---|" if with_partition else "")
        ]
        for c in usable:
            val = _value(c, metric)
            per_core = val / c['cores']
            part_str = f"LPAR max {c['cpw_lpar_cores']} cores ({c['cpw']:,.0f} CPW/ea)" if _partitioned(c, metric) else "No partition limit"
            lines.append(
                f"| {c['cores']} | {c['sockets']} | {c['ghz'] or '?'} GHz | {c['arch'] or 'POWER'} | "
                f"{_fmt(metric, val)} | {_fmt(metric, per_core)} |"
                + (f" {part_str} |" if with_partition else "")
            )

        notes = [note] if note else []
        if any(_partitioned(c, metric) for c in usable):
            notes.append("Where a model limits one IBM i partition to a few cores, the server CPW is an estimate "
                         "(partitions x per-partition CPW) and assumes the workload is split across partitions.")
        if metric == 'rperf' and usable:
            notes.append(f"rPerf is quoted at native top SMT mode (SMT{usable[0]['rperf_smt']}).")

        lines += [''] + [f"- {n}" for n in notes] + ['', _disclaimer(*usable)]
        return {
            'success': True,
            'answer': '\n'.join(lines),
            'metric': metric,
            'server': server_name,
            'configs': usable,
            'estimated': any(_partitioned(c, metric) for c in usable)
        }
    else:
        # Both rPerf and CPW
        usable = [c for c in configs if c.get('rperf') is not None or c.get('cpw') is not None]
        if not usable:
            return _error(f"{_server_label(configs[0])} has no performance figures in the data.")

        if cores is not None:
            usable = [c for c in usable if c['cores'] == cores]
            if not usable:
                have = sorted({c['cores'] for c in configs if c.get('rperf') is not None or c.get('cpw') is not None})
                return _error(f"{_server_label(configs[0])} has no {cores}-core configuration with performance "
                              f"figures. Available core counts: {', '.join(map(str, have))}.")
        if ghz is not None:
            usable = [c for c in usable if c['ghz'] == str(ghz)]
            if not usable:
                return _error(f"No configuration of {_server_label(configs[0])} at {ghz} GHz.")

        def _ghz_num(g):
            m = re.search(r'\d+(?:\.\d+)?', str(g or ''))
            return float(m.group(0)) if m else 0.0
        usable.sort(key=lambda c: (c['cores'], _ghz_num(c.get('ghz'))))
        server_name = _server_label(usable[0])
        lines = [
            f"**{server_name} — Performance Summary**\n",
            "| Cores | Sockets | GHz | Architecture | rPerf (AIX) | CPW (IBM i) |",
            "|---|---|---|---|---|---|"
        ]
        for c in usable:
            rperf_val = f"{c['rperf']:,.1f}" if c.get('rperf') is not None else "N/A"
            cpw_val = f"{_value(c, 'cpw'):,.0f}" if _value(c, 'cpw') is not None else "N/A"
            if _partitioned(c, 'cpw'):
                cpw_val += f" *({_partitions(c)} LPARs)*"
            lines.append(
                f"| {c['cores']} | {c['sockets']} | {c['ghz'] or '?'} GHz | {c['arch'] or 'POWER'} | "
                f"{rperf_val} | {cpw_val} |"
            )

        notes = [note] if note else []
        notes.append("**rPerf**: Relative Performance benchmark for AIX and Linux workloads.")
        notes.append("**CPW**: Commercial Processing Workload benchmark for IBM i workloads.")
        if any(_partitioned(c, 'cpw') for c in usable):
            notes.append("*Asterisk indicates partition-limited IBM i CPW (estimated across multiple partitions).")
        lines += [''] + [f"- {n}" for n in notes] + ['', _disclaimer(*usable)]
        return {
            'success': True,
            'answer': '\n'.join(lines),
            'server': server_name,
            'configs': usable,
            'estimated': any(_partitioned(c, 'cpw') for c in usable)
        }


def explain_metric(metric: Optional[str] = None) -> Dict[str, Any]:
    """Explain CPW, rPerf, or both benchmark metrics."""
    if metric == 'cpw':
        answer = (
            "### CPW (Commercial Processing Workload)\n\n"
            "**CPW** is IBM's standard benchmark metric used to measure the relative performance "
            "and processing capacity of IBM Power systems running **IBM i** (formerly OS/400).\n\n"
            "- **Workload Focus**: Sizing IBM i database, batch processing, and interactive transaction processing.\n"
            "- **Benchmark Origin**: Derived from real-world online transaction processing (OLTP) and batch database workloads on IBM i.\n"
            "- **Partition Constraints**: On certain scale-out models (such as S1022 or S1122), individual IBM i partitions (LPARs) are capped at a specific number of cores (e.g. 4 cores), with total server CPW scaled across multiple partitions.\n"
            "- **Rule**: CPW applies strictly to IBM i workloads and cannot be directly converted to rPerf.\n\n"
            + _disclaimer()
        )
    elif metric == 'rperf':
        answer = (
            "### rPerf (Relative Performance)\n\n"
            "**rPerf** is IBM's standard benchmark metric used to measure the relative processing "
            "capacity of IBM Power systems running **AIX** and **Linux**.\n\n"
            "- **Workload Focus**: Sizing commercial and compute-intensive applications on AIX and Linux.\n"
            "- **Scale**: Scaled relative to a reference 1.0 system baseline.\n"
            "- **SMT Scaling**: rPerf is published at each generation's native top Simultaneous Multithreading mode (e.g., SMT8 on POWER8, POWER9, POWER10, and POWER11; SMT4 on POWER7).\n"
            "- **Rule**: rPerf applies strictly to AIX/Linux workloads and cannot be directly converted to CPW.\n\n"
            + _disclaimer()
        )
    else:
        answer = (
            "### IBM Power Performance Metrics: rPerf vs CPW\n\n"
            "IBM uses two distinct benchmark metrics to size and compare IBM Power servers:\n\n"
            "1. **rPerf (Relative Performance) — for AIX & Linux**:\n"
            "   - Measures processing capacity for AIX and Linux workloads.\n"
            "   - Scaled against a baseline reference system.\n"
            "   - Quoted at the native top SMT mode (e.g. SMT8 for POWER8/9/10/11).\n\n"
            "2. **CPW (Commercial Processing Workload) — for IBM i**:\n"
            "   - Measures database and transaction capacity specifically for IBM i workloads.\n"
            "   - Accounts for IBM i partition limits on scale-out servers where applicable.\n\n"
            "**Key Rule**: The two metrics measure different operating environments and cannot be directly converted or mixed.\n\n"
            + _disclaimer()
        )
    return {'success': True, 'answer': answer, 'metric': metric}


# ---------------------------------------------------------------- entity & intent parsing helpers

_METRIC_CPW_RE = re.compile(r'\b(?:cpws?|ibm\s*i|os/?400|iseries|as/?400)\b', re.IGNORECASE)
_METRIC_RPERF_RE = re.compile(r'\b(?:rperfs?|r-perfs?|aix)\b', re.IGNORECASE)
_HEADROOM_RE = re.compile(r'(\d+(?:\.\d+)?)\s*%\s*(?:headroom|margin|growth)', re.IGNORECASE)
_GEN_RE = re.compile(r'\b(?:power\s*([4-9]|1[01])|p([4-9]|1[01]))\b', re.IGNORECASE)
_CORE_RE = re.compile(r'\b(\d+)\s*(?:-|\s)?cores?\b|\bcores?\s*(?:=|:|\s)?\s*(\d+)\b', re.IGNORECASE)
_GHZ_RE = re.compile(r'\b(\d+(?:\.\d+)?)\s*ghz\b', re.IGNORECASE)

_COMPARE_VERBS_RE = re.compile(
    r'\b(?:compare|comparison|versus|\bvs\b|faster\s+than|slower\s+than|difference\s+between|how\s+does\s+.*\s+compare)\b',
    re.IGNORECASE)

_SIZING_VERBS_RE = re.compile(
    r'\b(?:replace|replaces|replacing|replacement|size|sizing|upgrade\s+from|migrate\s+from|how\s+many\s+cores\s+(?:of\s+.*)?to\s+replace)\b',
    re.IGNORECASE)

_EXPLAIN_RE = re.compile(
    r'\b(?:what\s+is\s+(?:the\s+)?(?:difference\s+between\s+)?(?:cpw|rperf|r-perf)|explain\s+(?:cpw|rperf|r-perf)|how\s+is\s+power\s+performance\s+measured)\b',
    re.IGNORECASE)


def extract_metric(text: str) -> Optional[str]:
    """Extract 'cpw' or 'rperf' if named in text, else None."""
    if _METRIC_CPW_RE.search(text):
        return 'cpw'
    if _METRIC_RPERF_RE.search(text):
        return 'rperf'
    return None


def extract_headroom(text: str) -> float:
    """Extract percentage headroom (e.g. '20% headroom' -> 20.0), default 0.0."""
    m = _HEADROOM_RE.search(text)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return 0.0
    return 0.0


def extract_target_generation(text: str) -> Optional[int]:
    """Extract Power generation (e.g. 'Power10' -> 10, 'Power11' -> 11)."""
    m = _GEN_RE.search(text)
    if m:
        val = m.group(1) or m.group(2)
        try:
            return int(val)
        except ValueError:
            return None
    return None


def extract_server_entities(text: str) -> List[Dict[str, Any]]:
    """
    Find server mentions and nearby core counts / GHz in query text.
    Returns list of dicts with keys: 'ref', 'cores', 'ghz', 'start', 'end'.
    """
    data = _load()
    configs = data['configs']
    found: List[Tuple[int, int, str]] = []

    # 1. MTMs first
    for m in _MTM_RE.finditer(text):
        found.append((m.start(), m.end(), m.group(1).upper()))

    # 2. Known model nicknames, longest first
    nicknames = sorted({c['nickname'] for c in configs}, key=len, reverse=True)
    for nick in nicknames:
        # Avoid matching numeric nicknames unless bounded or preceded by Power/System/Server
        escaped = re.escape(nick).replace(r'\-', r'[-\s]?')
        if nick.isdigit():
            pattern = re.compile(rf'(?:\b(?:IBM\s+)?Power\s+(?:System\s+)?|\bserver\s+|\bp){escaped}\b|\b{escaped}\b', re.IGNORECASE)
        else:
            pattern = re.compile(rf'(?<![A-Z0-9]){escaped}(?![A-Z0-9])', re.IGNORECASE)

        for m in pattern.finditer(text):
            # Check overlap with already found MTMs or longer names
            if not any(f[0] <= m.start() < f[1] or f[0] < m.end() <= f[1] for f in found):
                found.append((m.start(), m.end(), nick))

    found.sort(key=lambda x: x[0])

    results: List[Dict[str, Any]] = []
    for i, (start, end, ref) in enumerate(found):
        # Bound search window so it does not cross previous or next entity
        prev_end = found[i - 1][1] if i > 0 else 0
        next_start = found[i + 1][0] if i + 1 < len(found) else len(text)

        window_start = max(prev_end, start - 25)
        window_end = min(next_start, end + 30)
        window_before = text[window_start:start]
        window_after = text[end:window_end]

        cores = None
        # Check before first (e.g. "24-core S924"), then after (e.g. "S924 with 48 cores")
        for win in (window_before, window_after):
            m_core = _CORE_RE.search(win)
            if m_core:
                c_str = m_core.group(1) or m_core.group(2)
                try:
                    cores = int(c_str)
                    break
                except ValueError:
                    pass

        ghz = None
        for win in (window_before, window_after):
            m_ghz = _GHZ_RE.search(win)
            if m_ghz:
                ghz = m_ghz.group(1)
                break

        results.append({
            'ref': ref,
            'cores': cores,
            'ghz': ghz,
            'start': start,
            'end': end
        })

    return results


def is_performance_query(query: str) -> bool:
    """Check if query is asking for performance numbers, comparison, sizing, or explanations."""
    q = query.lower()
    if _EXPLAIN_RE.search(q):
        return True
    if _METRIC_CPW_RE.search(q) or _METRIC_RPERF_RE.search(q):
        return True
    if _SIZING_VERBS_RE.search(q) and any(c.search(q) for c in [re.compile(r'\b(?:power|server|cores?)\b', re.I)]):
        return True
    if _COMPARE_VERBS_RE.search(q) and len(extract_server_entities(query)) >= 2:
        return True
    if re.search(r'\b(?:performance|faster|slower|speed|throughput|benchmark)\b', q) and len(extract_server_entities(query)) >= 1:
        return True
    return False


def handle_query(prompt: str, data: Optional[dict] = None) -> Optional[Dict[str, Any]]:
    """
    High-level query handler for performance queries.
    Returns a result dict ready for API response, or None if not a performance query.
    """
    data = data or {}
    metric_req = data.get('perf_metric') or data.get('metric') or extract_metric(prompt)
    server_override = data.get('server_mtm') or data.get('server_model')

    # 1. Concept explanation query (no specific server, asks what CPW/rPerf is)
    entities = extract_server_entities(prompt)
    if not entities and not server_override:
        if _EXPLAIN_RE.search(prompt) or (re.search(r'\bwhat\s+is\s+(?:cpw|rperf|r-perf)\b', prompt, re.I)):
            res = explain_metric(metric_req)
            return {
                'success': True,
                'content': res['answer'],
                'query_type': 'perf_lookup',
                'ai_services_used': ['power_performance_service'],
                'processing_method': 'power_performance_lookup',
            }
        return None

    headroom = float(data.get('headroom_pct', 0.0)) or extract_headroom(prompt)
    target_gen = data.get('target_gen') or extract_target_generation(prompt)

    # 2. Sizing / Replacement query
    is_sizing = bool(data.get('is_sizing')) or bool(_SIZING_VERBS_RE.search(prompt))
    if is_sizing and (entities or server_override):
        metric = metric_req or 'rperf'
        if len(entities) >= 2:
            # e.g. "replace S924 with S1024" or "how many cores of S1024 to replace S924"
            # Look for order: "of <target> to replace <old>" vs "replace <old> with <target>"
            m_replace_with = re.search(r'replace\s+(.*?)\s+with\s+(.*)', prompt, re.I)
            m_cores_of = re.search(r'cores\s+of\s+(.*?)\s+to\s+replace\s+(.*)', prompt, re.I)
            if m_cores_of:
                target_cand = extract_server_entities(m_cores_of.group(1))
                old_cand = extract_server_entities(m_cores_of.group(2))
                old_ent = old_cand[0] if old_cand else entities[0]
                target_ent = target_cand[0] if target_cand else entities[1]
            elif m_replace_with:
                old_cand = extract_server_entities(m_replace_with.group(1))
                target_cand = extract_server_entities(m_replace_with.group(2))
                old_ent = old_cand[0] if old_cand else entities[0]
                target_ent = target_cand[0] if target_cand else entities[1]
            else:
                old_ent = entities[0]
                target_ent = entities[1]

            old_cores = data.get('old_cores') or old_ent.get('cores')
            old_ghz = data.get('old_ghz') or old_ent.get('ghz')
            res = size_replacement(old_ent['ref'], metric, old_cores=old_cores, old_ghz=old_ghz,
                                   headroom_pct=headroom, target_ref=target_ent['ref'])
        else:
            old_ent = entities[0] if entities else {'ref': server_override, 'cores': None, 'ghz': None}
            old_cores = data.get('old_cores') or data.get('cores') or old_ent.get('cores')
            old_ghz = data.get('old_ghz') or data.get('ghz') or old_ent.get('ghz')
            res = size_replacement(old_ent['ref'], metric, old_cores=old_cores, old_ghz=old_ghz,
                                   headroom_pct=headroom, target_gen=target_gen)

        if not res.get('success') and res.get('needs'):
            return {
                'success': True,
                'content': res['answer'],
                'query_type': f"perf_{res['needs']}_clarification_needed",
                'clarification_options': res.get('options', []),
                'clarification_param': 'server_mtm' if res['needs'] == 'server' else 'cores',
                'ai_services_used': ['power_performance_service'],
                'processing_method': 'power_performance_sizing',
            }
        return {
            'success': res.get('success', False),
            'content': res.get('answer', ''),
            'query_type': 'perf_sizing',
            'metric': metric,
            'ai_services_used': ['power_performance_service'],
            'processing_method': 'power_performance_sizing',
        }

    # 3. Comparison query
    is_compare = bool(data.get('is_compare')) or bool(_COMPARE_VERBS_RE.search(prompt)) or len(entities) >= 2
    if is_compare and len(entities) >= 2:
        metric = metric_req or 'rperf'
        ent1 = entities[0]
        ent2 = entities[1]

        # Determine old vs new: "faster is <new> than <old>" -> new=ent1, old=ent2
        m_faster_than = re.search(r'faster\s+(?:is\s+)?(.*?)\s+than\s+(.*)', prompt, re.I)
        if m_faster_than:
            new_cand = extract_server_entities(m_faster_than.group(1))
            old_cand = extract_server_entities(m_faster_than.group(2))
            new_ent = new_cand[0] if new_cand else ent1
            old_ent = old_cand[0] if old_cand else ent2
        else:
            # Check generation: older generation -> old, newer -> new
            cfg1, _ = find_configs(ent1['ref'])
            cfg2, _ = find_configs(ent2['ref'])
            gen1 = cfg1[0]['gen'] if cfg1 and cfg1[0].get('gen') else 0
            gen2 = cfg2[0]['gen'] if cfg2 and cfg2[0].get('gen') else 0
            if gen1 < gen2:
                old_ent, new_ent = ent1, ent2
            elif gen1 > gen2:
                old_ent, new_ent = ent2, ent1
            else:
                old_ent, new_ent = ent1, ent2

        old_cores = data.get('old_cores') or old_ent.get('cores')
        old_ghz = data.get('old_ghz') or old_ent.get('ghz')
        new_cores = data.get('new_cores') or new_ent.get('cores')
        new_ghz = data.get('new_ghz') or new_ent.get('ghz')

        res = compare(old_ent['ref'], new_ent['ref'], metric,
                      old_cores=old_cores, old_ghz=old_ghz,
                      new_cores=new_cores, new_ghz=new_ghz)

        if not res.get('success') and res.get('needs'):
            return {
                'success': True,
                'content': res['answer'],
                'query_type': f"perf_{res['needs']}_clarification_needed",
                'clarification_options': res.get('options', []),
                'clarification_param': 'server_mtm' if res['needs'] == 'server' else 'cores',
                'ai_services_used': ['power_performance_service'],
                'processing_method': 'power_performance_comparison',
            }
        return {
            'success': res.get('success', False),
            'content': res.get('answer', ''),
            'query_type': 'perf_compare',
            'metric': metric,
            'ai_services_used': ['power_performance_service'],
            'processing_method': 'power_performance_comparison',
        }

    # 4. Single Server Lookup query
    server_ref = server_override or (entities[0]['ref'] if entities else None)
    if server_ref:
        cores = data.get('cores') or (entities[0].get('cores') if entities else None)
        ghz = data.get('ghz') or (entities[0].get('ghz') if entities else None)
        res = lookup_performance(server_ref, metric=metric_req, cores=cores, ghz=ghz)

        if not res.get('success') and res.get('needs'):
            return {
                'success': True,
                'content': res['answer'],
                'query_type': f"perf_{res['needs']}_clarification_needed",
                'clarification_options': res.get('options', []),
                'clarification_param': 'server_mtm' if res['needs'] == 'server' else 'cores',
                'ai_services_used': ['power_performance_service'],
                'processing_method': 'power_performance_lookup',
            }
        return {
            'success': res.get('success', False),
            'content': res.get('answer', ''),
            'query_type': 'perf_lookup',
            'metric': metric_req,
            'ai_services_used': ['power_performance_service'],
            'processing_method': 'power_performance_lookup',
        }

    return None


def get_table_data() -> Dict[str, Any]:
    """Return all performance benchmark configurations and metadata for the explorer table."""
    data = _load()
    raw_configs = data.get('configs', [])
    configs = []
    for c in raw_configs:
        rperf_val = c.get('rperf')
        cpw_val = _value(c, 'cpw')
        cores = c.get('cores') or 1
        rperf_per_core = (rperf_val / cores) if rperf_val is not None else None
        cpw_per_core = (cpw_val / cores) if cpw_val is not None else None

        cfg_entry = dict(c)
        cfg_entry['rperf_per_core'] = round(rperf_per_core, 2) if rperf_per_core is not None else None
        cfg_entry['cpw_per_core'] = round(cpw_per_core, 1) if cpw_per_core is not None else None
        cfg_entry['cpw_total'] = cpw_val
        cfg_entry['is_partitioned'] = _partitioned(c, 'cpw')
        configs.append(cfg_entry)

    return {
        'version': data.get('version', 'v11.2'),
        'source': data.get('source', 'IBM Power rPerf and CPW consolidated data'),
        'author': data.get('author', 'Stuart Cunliffe'),
        'credit': data.get('author_credit', 'Consolidated performance benchmark data compiled and supplied by Stuart Cunliffe (IBM).'),
        'count': len(configs),
        'configs': configs,
    }
