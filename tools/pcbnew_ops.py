"""The board operations that need KiCad's own pcbnew module, one per run.

    python -I tools/pcbnew_ops.py vias-in-pads BOARD
    python -I tools/pcbnew_ops.py export-dsn BOARD OUT.dsn
    python -I tools/pcbnew_ops.py import-ses BOARD IN.ses [--via DIAMETER DRILL]

Run by pcb_check.py and route.py as a separate process, on a copy of the board:
pcbnew can crash the interpreter, and saving a board writes a project file
beside it. The Python must be the one KiCad was built for (the system python3
on Linux). The last line printed is JSON.

Only loads, adds, changes sizes and saves: BOARD.Remove() and
FOOTPRINT.Remove() segfault in KiCad 10.0.8's module.
"""
import argparse
import json
import sys

try:
    import pcbnew
except ImportError:
    sys.exit('pcbnew_ops: this Python (%s) has no pcbnew module' % sys.executable)


def vias(board):
    return [t for t in board.GetTracks() if t.Type() == pcbnew.PCB_VIA_T]


def vias_in_pads(board):
    """Vias whose hole reaches a surface-mount pad on a layer the via is on."""
    smd = [(fp.GetReference(), pad) for fp in board.GetFootprints() for pad in fp.Pads()
           if pad.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
    out = []
    for via in vias(board):
        pos, radius = via.GetPosition(), via.GetDrill() // 2
        for ref, pad in smd:
            for layer in pad.GetLayerSet().CuStack():
                if via.IsOnLayer(layer) and pad.GetEffectiveShape(layer).Collide(pos, radius):
                    out.append({'net': via.GetNetname(), 'x': pcbnew.ToMM(pos.x),
                                'y': pcbnew.ToMM(pos.y), 'ref': ref, 'pad': pad.GetNumber()})
                    break
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('vias-in-pads')
    p.add_argument('board')
    p = sub.add_parser('export-dsn')
    p.add_argument('board')
    p.add_argument('dsn')
    p = sub.add_parser('import-ses')
    p.add_argument('board')
    p.add_argument('ses')
    p.add_argument('--via', nargs=2, type=float, metavar=('DIAMETER', 'DRILL'),
                   help='set every via to this size, in mm, after the import')
    a = ap.parse_args()
    board = pcbnew.LoadBoard(a.board)
    if a.cmd == 'vias-in-pads':
        print(json.dumps(vias_in_pads(board)))
    elif a.cmd == 'export-dsn':
        if not pcbnew.ExportSpecctraDSN(board, a.dsn):
            sys.exit('pcbnew_ops: DSN export failed')
        print(json.dumps({'dsn': a.dsn}))
    else:
        before = len(board.GetTracks())
        if not pcbnew.ImportSpecctraSES(board, a.ses):
            sys.exit('pcbnew_ops: session import failed')
        resized = 0
        if a.via:
            width, drill = pcbnew.FromMM(a.via[0]), pcbnew.FromMM(a.via[1])
            for via in vias(board):
                if via.GetWidth(pcbnew.F_Cu) != width or via.GetDrill() != drill:
                    via.SetWidth(pcbnew.F_Cu, width)
                    via.SetDrill(drill)
                    resized += 1
        board.Save(a.board)
        print(json.dumps({'tracks_before': before, 'tracks_after': len(board.GetTracks()),
                          'vias': len(vias(board)), 'vias_resized': resized}))


if __name__ == '__main__':
    main()
