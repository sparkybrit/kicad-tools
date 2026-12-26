"""Gate a board: KiCad's ERC and DRC on a copy, against the board's approved baseline.

    uv run --no-project python -I tools/pcb_check.py [-C DIR] [--keep DIR] [--no-erc]
    uv run --no-project python -I tools/pcb_check.py [-C DIR] --write-baseline

The project in DIR is copied and never written to. On the copy: ERC on the
schematic, then DRC with the zones refilled and the board saved, with schematic
parity and every severity. Each violation, unconnected item and parity issue is
compared with DIR/pcb-baseline.json, the violations someone has looked at and
accepted. A violation matches a baseline entry by severity, type and the
descriptions of its items; positions are not compared, and repeats are counted.

Two things DRC does not report are checked as well. A via whose hole lands on a
surface-mount pad counts as a violation (via_on_smd_pad), which a baseline can
accept. A track stored on a net other than the one its copper is on always
fails: KiCad repairs that silently when it loads the board, so the file is
compared before and after.

Fails (exit 1) on any violation that is not in the baseline. A baseline entry
that no longer appears is a note, not a failure. So is a zone fill in the
project's board that differs from the refilled one: the checked copy, which
--keep leaves in DIR, has the fresh fill. Exit 2 means a check could not run.

--write-baseline writes what was found as the new baseline. Only do that for a
list that has been read and approved.
"""
import argparse
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINE = 'pcb-baseline.json'
# Not part of the design: version control, outputs, KiCad's caches, locks and backups.
SKIP = ('.git', 'fab', 'prints', '.history', '__pycache__', '*-backups', '*.lck',
        '_autosave-*', '*.kicad_prl', 'fp-info-cache', '*.bak', '*.dsn', '*.ses')
MAC_CLI = '/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli'


class CheckError(Exception):
    """A check could not be run at all, which is never a pass."""


def kicad_cli():
    cli = shutil.which('kicad-cli') or (os.path.exists(MAC_CLI) and MAC_CLI)
    if not cli:
        raise CheckError('kicad-cli not found')
    return cli


def find_board(project, name=None):
    """The project's .kicad_pcb: NAME, or the only one in the directory."""
    if name:
        path = os.path.join(project, os.path.basename(name))
        if not os.path.exists(path):
            raise CheckError('no board %s' % path)
        return path
    boards = sorted(f for f in os.listdir(project)
                    if f.endswith('.kicad_pcb') and not f.startswith('_autosave-'))
    if len(boards) != 1:
        raise CheckError('%s: expected one .kicad_pcb, found %s' % (project, boards or 'none'))
    return os.path.join(project, boards[0])


def copy_project(src, dst):
    """Copy a project directory, without what is not design data."""
    shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns(*SKIP))


def sha256(path):
    with open(path, 'rb') as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _report(cmd, out):
    """Run a kicad-cli check that writes a JSON report to OUT; return the report."""
    if os.path.exists(out):
        os.remove(out)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(out):
        raise CheckError('%s\nexit %d\n%s%s' % (' '.join(cmd), r.returncode, r.stdout, r.stderr))
    with open(out) as fh:
        return json.load(fh)


def run_erc(schematic, out):
    return _report([kicad_cli(), 'sch', 'erc', '--format', 'json', '--severity-all',
                    '-o', out, schematic], out)


def run_drc(board, out):
    """DRC with the zones refilled; the board is saved with the fresh fill."""
    return _report([kicad_cli(), 'pcb', 'drc', '--format', 'json', '--severity-all',
                    '--schematic-parity', '--refill-zones', '--save-board',
                    '-o', out, board], out)


def _key(section, v):
    items = tuple(sorted(i.get('description', '') for i in v.get('items', [])))
    return (section, v.get('severity', ''), v.get('type', ''), items)


def drc_entries(report):
    """Counter of (section, severity, type, item descriptions) over a DRC report."""
    c = collections.Counter()
    for section in ('violations', 'unconnected_items', 'schematic_parity'):
        for v in report.get(section, []):
            c[_key(section, v)] += 1
    return c


def erc_entries(report):
    c = collections.Counter()
    for sheet in report.get('sheets', []):
        for v in sheet.get('violations', []):
            c[_key('erc', v)] += 1
    return c


def compare(found, baseline):
    """(new, gone): what was found beyond the baseline, and baseline entries not found."""
    return found - baseline, baseline - found


def baseline_to_json(entries, board, kicad):
    rows = [{'section': s, 'severity': sev, 'type': t, 'items': list(items), 'count': n}
            for (s, sev, t, items), n in sorted(entries.items())]
    return json.dumps({'board': board, 'kicad': kicad, 'expected': rows}, indent=2) + '\n'


def load_baseline(path):
    """Counter from a baseline file; empty if there is none (then nothing is accepted)."""
    if not os.path.exists(path):
        return collections.Counter()
    with open(path) as fh:
        data = json.load(fh)
    c = collections.Counter()
    for row in data['expected']:
        c[(row['section'], row['severity'], row['type'], tuple(sorted(row['items'])))] += row['count']
    return c


def vias_in_pads(board):
    """Vias whose hole touches a surface-mount pad, from pcbnew_ops.py (needs pcbnew)."""
    r = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'pcbnew_ops.py'),
                        'vias-in-pads', board], capture_output=True, text=True)
    if r.returncode != 0:
        raise CheckError('via check could not run:\n%s%s' % (r.stdout, r.stderr))
    return json.loads(r.stdout.strip().splitlines()[-1])


def _blocks(text, heads):
    """Each top-level (HEAD ...) block of a board file, as (head, text)."""
    pos = 0
    while True:
        hits = [(i, h) for h in heads for i in [text.find('\n\t(%s' % h, pos)] if i >= 0]
        if not hits:
            return
        start, head = min(hits)
        start += 2
        if text[start + 1 + len(head)] not in ' \n\t':
            pos = start
            continue
        depth, i = 0, start
        while True:
            ch = text[i]
            if ch == '"':
                i += 1
                while text[i] != '"':
                    i += 2 if text[i] == '\\' else 1
            elif ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth == 0:
                    break
            i += 1
        yield head, text[start:i + 1]
        pos = i


def zone_fills(path):
    """The board file's filled_polygon blocks, whitespace removed, sorted."""
    out = []
    for _, zone in _blocks(open(path).read(), ('zone',)):
        pos = 0
        while True:
            start = zone.find('(filled_polygon', pos)
            if start < 0:
                break
            end = zone.find('\n\t\t)', start)
            out.append(''.join(zone[start:end].split()))
            pos = end
    return sorted(out)


def track_nets(path):
    """{uuid: (kind, net)} for every segment, arc and via in a board file."""
    out = {}
    for head, block in _blocks(open(path).read(), ('segment', 'arc', 'via')):
        uuid = block[block.rindex('(uuid "') + 7:].split('"')[0]
        m = re.search(r'\(net "((?:[^"\\]|\\.)*)"\)', block)
        net = m.group(1) if m else ''
        out[uuid] = (head, net)
    return out


def renetted(before, after):
    """Tracks whose net KiCad changed between two readings: [(kind, uuid, was, now)].

    KiCad gives a track the net of what it touches when it loads a board, so a
    track stored on the wrong net is repaired silently and DRC never sees it."""
    return sorted((before[u][0], u, before[u][1], after[u][1])
                  for u in before if u in after and before[u][1] != after[u][1])


def check(project, board_name=None, erc=True, baseline_path=None):
    """Check the project in PROJECT, in place: PROJECT must already be a copy.

    The board there is saved with its zones refilled. Returns a dict: ok, board,
    found, new, gone, renetted, stale_fill."""
    board = find_board(project, board_name)
    stem = board[:-len('.kicad_pcb')]
    baseline = load_baseline(baseline_path or os.path.join(project, BASELINE))
    fills_before, nets_before = zone_fills(board), track_nets(board)
    found = collections.Counter()
    kicad = ''
    if erc:
        sch = stem + '.kicad_sch'
        if not os.path.exists(sch):
            raise CheckError('no schematic %s' % sch)
        rep = run_erc(sch, stem + '.erc.json')
        found += erc_entries(rep)
        kicad = rep.get('kicad_version', kicad)
    else:
        baseline = collections.Counter({k: n for k, n in baseline.items() if k[0] != 'erc'})
    rep = run_drc(board, stem + '.drc.json')
    found += drc_entries(rep)
    kicad = rep.get('kicad_version', kicad)
    for via in vias_in_pads(board):
        found[('via_on_pad', 'error', 'via_on_smd_pad',
               ('Pad %s of %s' % (via['pad'], via['ref']), 'Via [%s]' % via['net']))] += 1
    new, gone = compare(found, baseline)
    moved = renetted(nets_before, track_nets(board))
    return {'ok': not new and not moved, 'renetted': moved, 'board': board, 'kicad': kicad, 'found': found,
            'new': new, 'gone': gone, 'erc': erc,
            'stale_fill': fills_before != zone_fills(board),
            'has_baseline': os.path.exists(baseline_path or os.path.join(project, BASELINE))}


def _lines(entries):
    for (section, sev, typ, items), n in sorted(entries.items()):
        where = {'violations': 'DRC', 'unconnected_items': 'unconnected', 'schematic_parity': 'parity',
                 'erc': 'ERC', 'via_on_pad': 'via on pad'}[section]
        yield '  %-11s %-7s %s: %s%s' % (where, sev, typ, ' | '.join(items),
                                         '  (%d times)' % n if n > 1 else '')


def print_result(res, out=sys.stdout):
    p = lambda s: print(s, file=out)
    name = os.path.basename(res['board'])
    p('%s: KiCad %s, %s, DRC with zones refilled: %d found, %d in the baseline%s'
      % (name, res['kicad'], 'ERC' if res['erc'] else 'no ERC', sum(res['found'].values()),
         sum(res['found'].values()) - sum(res['new'].values()),
         '' if res['has_baseline'] else ' (no %s: nothing is accepted)' % BASELINE))
    if res['new']:
        p('NOT IN THE BASELINE (%d):' % sum(res['new'].values()))
        for line in _lines(res['new']):
            p(line)
    if res['renetted']:
        p('TRACKS STORED ON THE WRONG NET, which KiCad changed on loading (%d):' % len(res['renetted']))
        for kind, uuid, was, now in res['renetted']:
            p('  %s %s: stored as [%s], connected to [%s]' % (kind, uuid, was, now))
    if res['gone']:
        p('note: in the baseline but not found (%d):' % sum(res['gone'].values()))
        for line in _lines(res['gone']):
            p(line)
    if res['stale_fill']:
        p("note: the project board's zone fill differs from the refilled one")
    p('%s: %s' % (name, 'PASS' if res['ok'] else 'FAIL'))


def check_copy(project, keep=None, **kw):
    """Copy PROJECT (to KEEP, or a temporary directory) and check the copy.

    Returns (result, directory). With KEEP the copy is left there, the checked
    board included; without, it is removed and result['board'] no longer exists."""
    if keep:
        if os.path.exists(keep):
            raise CheckError('%s exists: give a new directory' % keep)
        copy_project(project, keep)
        return check(keep, **kw), keep
    with tempfile.TemporaryDirectory(prefix='pcb-check-') as tmp:
        work = os.path.join(tmp, os.path.basename(os.path.abspath(project)))
        copy_project(project, work)
        return check(work, **kw), None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('-C', dest='project', default='.', help='project directory')
    ap.add_argument('board', nargs='?', help='board file, if the directory has more than one')
    ap.add_argument('--keep', metavar='DIR', help='leave the checked copy in DIR (must not exist)')
    ap.add_argument('--no-erc', action='store_true', help='skip the schematic check')
    ap.add_argument('--write-baseline', action='store_true',
                    help='write what is found to %s' % BASELINE)
    a = ap.parse_args()
    try:
        find_board(a.project, a.board)
        res, _ = check_copy(a.project, keep=a.keep, board_name=a.board, erc=not a.no_erc)
    except CheckError as e:
        print('pcb_check: %s' % e, file=sys.stderr)
        sys.exit(2)
    if a.write_baseline:
        if res['renetted']:
            print_result(res)
            sys.exit(1)
        path = os.path.join(a.project, BASELINE)
        with open(path, 'w') as fh:
            fh.write(baseline_to_json(res['found'], os.path.basename(res['board']), res['kicad']))
        print('%s: %d entries written' % (path, sum(res['found'].values())))
        return
    print_result(res)
    sys.exit(0 if res['ok'] else 1)


if __name__ == '__main__':
    main()
