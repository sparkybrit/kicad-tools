"""Route a board with Freerouting on a copy; install the result only if pcb_check passes.

    uv run --no-project python -I tools/route.py [-C DIR] [--from-scratch] [--install]
                                                 [--work DIR] [--ses FILE] [--passes N]

The project in DIR is copied to a work directory and everything happens there:

  1. pcbnew exports the Specctra DSN from the copy (the .kicad_pro beside it under
     the same name, or the export uses default rules and has no net classes).
  2. The DSN is edited: plane entries are deleted except on route.toml's
     plane_layers, which become (type power) so no signal is routed through
     them; with --from-scratch the wiring is emptied (without, the tracks there
     are kept and only what is unrouted is routed). Every net class of the
     project must be in the DSN.
  3. Freerouting runs headless, in a clean environment, its analytics off.
  4. pcbnew imports the session into the copy (it replaces unlocked tracks and
     vias) and sets every via to route.toml's size.
  5. pcb_check runs on the copy: ERC, DRC with the zones refilled and saved,
     schematic parity, vias on pads, against DIR/pcb-baseline.json.

Without --install the project is never written to. With it, the checked board
replaces the project's board only if the check passed, the project's board has
not changed since it was copied, and KiCad does not have it open. Either way
the work directory is kept and its path printed. --ses FILE skips step 3 and
imports FILE: to install a session already routed and looked at.

DIR/route.toml, all optional:

    plane_layers = ["In1.Cu", "In2.Cu"]   # whole-layer planes; default none
    via = [0.6, 0.3]                       # diameter and drill in mm; default: as imported
    passes = 200                           # Freerouting's -mp

Freerouting's jar: $FREEROUTING_JAR, or the newest ~/Applications/freerouting-*.jar.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pcb_check


class RouteError(Exception):
    pass


def _block_end(text, start):
    """Index of the ')' closing the '(' at START; quoted strings are skipped."""
    depth, i = 0, start
    while True:
        ch = text[i]
        if ch == '"':
            i = text.index('"', i + 1)
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i
        i += 1


def edit_dsn(text, plane_layers=(), from_scratch=False):
    """Return (text, notes): the DSN prepared for Freerouting.

    Plane entries on layers not in PLANE_LAYERS are deleted (a copper pour is
    not a plane, and as one it blocks its layer); PLANE_LAYERS become power
    layers; FROM_SCRATCH empties the wiring."""
    notes, pos, kept = [], 0, set()
    while True:
        start = text.find('(plane ', pos)
        if start < 0:
            break
        end = _block_end(text, start)
        m = re.match(r'\(plane\s+(\S+)\s+\(polygon\s+(\S+)', text[start:end])
        if not m:
            raise RouteError('DSN: a plane entry this tool cannot read: %r' % text[start:start + 60])
        if m.group(2) in plane_layers:
            kept.add(m.group(2))
            pos = end
        else:
            line = text.rfind('\n', 0, start) + 1
            text = text[:line] + text[end + 1:].lstrip(' ').removeprefix('\n')
            notes.append('deleted plane %s on %s' % (m.group(1), m.group(2)))
            pos = line
    for layer in plane_layers:
        pat = re.compile(r'(\(layer\s+%s\s*\(type\s+)signal(\s*\))' % re.escape(layer))
        text, n = pat.subn(r'\1power\2', text)
        if n != 1 or layer not in kept:
            raise RouteError('DSN: plane layer %s has no layer entry or no plane' % layer)
        notes.append('%s is a power layer' % layer)
    if from_scratch:
        start = text.find('\n  (wiring')
        if start < 0:
            raise RouteError('DSN: no wiring section')
        start += 1
        end = _block_end(text, start + 2)
        wires = text[start:end].count('(wire ') + text[start:end].count('(via ')
        text = text[:start] + '  (wiring\n  )' + text[end + 1:]
        notes.append('wiring emptied (%d wires and vias)' % wires)
    return text, notes


def missing_classes(dsn_text, project_file):
    """Net classes of the project (other than Default) that the DSN does not have."""
    with open(project_file) as fh:
        classes = json.load(fh).get('net_settings', {}).get('classes', [])
    names = [c['name'] for c in classes if c['name'] != 'Default']
    return [n for n in names if not re.search(r'\(class\s+%s\s' % re.escape(n), dsn_text)]


def ops(*args):
    """Run pcbnew_ops.py; return the JSON it printed last."""
    r = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'pcbnew_ops.py')] + list(args),
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RouteError('pcbnew_ops %s failed (exit %d):\n%s%s'
                         % (args[0], r.returncode, r.stdout, r.stderr))
    return json.loads(r.stdout.strip().splitlines()[-1])


def freerouting_jar():
    jar = os.environ.get('FREEROUTING_JAR')
    if not jar:
        found = sorted(glob.glob(os.path.expanduser('~/Applications/freerouting-*.jar')))
        jar = found[-1] if found else None
    if not jar or not os.path.exists(jar):
        raise RouteError('Freerouting jar not found: set FREEROUTING_JAR')
    return jar


def run_freerouting(dsn, ses, passes, log):
    """Headless, with nothing of the caller's environment (VS Code's snap breaks Java)."""
    java = shutil.which('java', path='/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin')
    if not java:
        raise RouteError('java not found')
    cmd = ['env', '-i', 'HOME=%s' % os.path.expanduser('~'), 'PATH=/usr/bin:/bin', java,
           '-Djava.awt.headless=true', '-jar', freerouting_jar(), '--gui.enabled=false',
           '--usage_and_diagnostic_data.disable_analytics=true', '-de', dsn, '-do', ses, '-mp', str(passes)]
    if os.path.exists(ses):
        os.remove(ses)
    with open(log, 'w') as fh:
        r = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=os.path.dirname(dsn))
    if r.returncode != 0 or not os.path.exists(ses) or not os.path.getsize(ses):
        raise RouteError('Freerouting failed (exit %d): see %s' % (r.returncode, log))


def lock_file(board):
    return os.path.join(os.path.dirname(board), '~%s.lck' % os.path.basename(board))


def install(checked, target, digest):
    """Replace TARGET with CHECKED, if TARGET is still the board that was copied."""
    if os.path.exists(lock_file(target)):
        raise RouteError('%s is open in KiCad: close it, then install with --ses' % target)
    if pcb_check.sha256(target) != digest:
        raise RouteError('%s changed while this ran: not replaced' % target)
    tmp = target + '.new'
    shutil.copyfile(checked, tmp)
    os.replace(tmp, target)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('-C', dest='project', default='.', help='project directory')
    ap.add_argument('--from-scratch', action='store_true', help='discard the existing routing')
    ap.add_argument('--install', action='store_true',
                    help="replace the project's board if the result passes pcb_check")
    ap.add_argument('--work', metavar='DIR', help='work directory (must not exist); default a new temporary one')
    ap.add_argument('--ses', metavar='FILE', help='import this session and skip Freerouting')
    ap.add_argument('--passes', type=int, help="Freerouting's -mp")
    a = ap.parse_args()
    project = os.path.abspath(a.project)
    try:
        target = pcb_check.find_board(project)
        digest = pcb_check.sha256(target)
        if a.install and os.path.exists(lock_file(target)):
            raise RouteError('%s is open in KiCad: close it first' % target)
        cfg = {}
        if os.path.exists(os.path.join(project, 'route.toml')):
            with open(os.path.join(project, 'route.toml'), 'rb') as fh:
                cfg = tomllib.load(fh)
        unknown = set(cfg) - {'plane_layers', 'via', 'passes'}
        if unknown:
            raise RouteError('route.toml: unknown keys %s' % sorted(unknown))

        if a.work:
            if os.path.exists(a.work):
                raise RouteError('%s exists: give a new directory' % a.work)
            os.makedirs(a.work)
            top = os.path.abspath(a.work)
        else:
            top = tempfile.mkdtemp(prefix='route-')
        work = os.path.join(top, os.path.basename(project))
        pcb_check.copy_project(project, work)
        board = pcb_check.find_board(work)
        pro = board[:-len('.kicad_pcb')] + '.kicad_pro'
        if not os.path.exists(pro):
            raise RouteError('no project file %s' % pro)
        with open(pro, 'rb') as fh:
            pro_bytes = fh.read()

        def restore_pro():
            # Saving a board from pcbnew can write a default project file beside it.
            with open(pro, 'wb') as fh:
                fh.write(pro_bytes)

        print('work directory: %s' % top)
        raw, dsn, ses = (os.path.join(top, n) for n in ('exported.dsn', 'in.dsn', 'out.ses'))
        ops('export-dsn', board, raw)
        restore_pro()
        text = open(raw).read()
        gone = missing_classes(text, pro)
        if gone:
            raise RouteError('the DSN lacks the net classes %s' % gone)
        text, notes = edit_dsn(text, cfg.get('plane_layers', ()), a.from_scratch)
        with open(dsn, 'w') as fh:
            fh.write(text)
        print('DSN: %s' % ('; '.join(notes) or 'unchanged'))

        if a.ses:
            shutil.copyfile(a.ses, ses)
            print('session: %s (Freerouting not run)' % a.ses)
        else:
            passes = a.passes or cfg.get('passes', 200)
            print('Freerouting, up to %d passes ...' % passes, flush=True)
            run_freerouting(dsn, ses, passes, os.path.join(top, 'freerouting.log'))
        via = [str(x) for x in cfg['via']] if 'via' in cfg else []
        got = ops('import-ses', board, ses, *(['--via'] + via if via else []))
        restore_pro()
        print('imported: %(tracks_before)d tracks and vias before, %(tracks_after)d after, '
              '%(vias)d vias, %(vias_resized)d resized' % got)

        res = pcb_check.check(work)
        pcb_check.print_result(res)
        if not res['ok']:
            print('NOT INSTALLED: %s is unchanged. The failed board is %s' % (target, res['board']))
            sys.exit(1)
        if a.install:
            install(res['board'], target, digest)
            print('installed: %s' % target)
        else:
            print('not installed (no --install). To install this result: --ses %s --install' % ses)
    except (RouteError, pcb_check.CheckError) as e:
        print('route: %s' % e, file=sys.stderr)
        print('NOT INSTALLED', file=sys.stderr)
        sys.exit(2)


if __name__ == '__main__':
    main()
