"""Tests for the parts of pcb_check.py and route.py that need no KiCad.

    uv run --no-project --with pytest pytest tools/test_pcb.py
"""
import collections
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcb_check
import route


def v(sev, typ, *items):
    return {'severity': sev, 'type': typ, 'items': [{'description': d, 'pos': {'x': 1, 'y': 2}} for d in items]}


DRC = {'violations': [v('warning', 'silk_overlap', 'Segment of J1', 'Segment of J2'),
                      v('warning', 'silk_overlap', 'Segment of J2', 'Segment of J1')],
       'unconnected_items': [v('error', 'unconnected_items', 'Pad 1 of C1', 'Pad 2 of C2')],
       'schematic_parity': [v('warning', 'net_conflict', 'Pad 1 [GND] of R5')]}


def test_entries_ignore_item_order_and_position_and_count_repeats():
    e = pcb_check.drc_entries(DRC)
    assert e[('violations', 'warning', 'silk_overlap', ('Segment of J1', 'Segment of J2'))] == 2
    assert e[('unconnected_items', 'error', 'unconnected_items', ('Pad 1 of C1', 'Pad 2 of C2'))] == 1
    assert e[('schematic_parity', 'warning', 'net_conflict', ('Pad 1 [GND] of R5',))] == 1


def test_erc_entries_come_from_every_sheet():
    rep = {'sheets': [{'violations': [v('error', 'pin_not_driven', 'Pin 3')]},
                      {'violations': [v('error', 'pin_not_driven', 'Pin 3')]}]}
    assert pcb_check.erc_entries(rep) == {('erc', 'error', 'pin_not_driven', ('Pin 3',)): 2}


def test_baseline_round_trip_and_compare(tmp_path):
    found = pcb_check.drc_entries(DRC)
    path = tmp_path / 'pcb-baseline.json'
    path.write_text(pcb_check.baseline_to_json(found, 'b.kicad_pcb', '10.0.9'))
    base = pcb_check.load_baseline(str(path))
    assert pcb_check.compare(found, base) == (collections.Counter(), collections.Counter())
    # A third copy of an accepted violation is new; a different part is new.
    more = found + pcb_check.drc_entries({'violations': [v('warning', 'silk_overlap', 'Segment of J1', 'Segment of J2'),
                                                         v('warning', 'silk_overlap', 'Segment of J3', 'Segment of J4')]})
    new, gone = pcb_check.compare(more, base)
    assert sum(new.values()) == 2 and not gone
    # One that has gone is reported as gone, not new.
    new, gone = pcb_check.compare(collections.Counter(), base)
    assert not new and sum(gone.values()) == 4


def test_no_baseline_file_accepts_nothing(tmp_path):
    assert pcb_check.load_baseline(str(tmp_path / 'none.json')) == collections.Counter()


BOARD = '''(kicad_pcb
\t(version 20260206)
\t(setup
\t\t(via_size 0.6)
\t)
\t(footprint "X"
\t\t(pad "1" smd rect
\t\t\t(net "GND")
\t\t\t(uuid "p1")
\t\t)
\t)
\t(segment
\t\t(start 1 2)
\t\t(end 3 4)
\t\t(net "/A (0)")
\t\t(uuid "s1")
\t)
\t(via
\t\t(at 1 2)
\t\t(net "GND")
\t\t(uuid "v1")
\t)
\t(zone
\t\t(net "GND")
\t\t(uuid "z1")
\t\t(filled_polygon
\t\t\t(layer "F.Cu")
\t\t\t(pts
\t\t\t\t(xy 0 0) (xy 1 0) (xy 1 1)
\t\t\t)
\t\t)
\t)
)
'''


def test_track_nets_reads_segments_and_vias_only(tmp_path):
    p = tmp_path / 'b.kicad_pcb'
    p.write_text(BOARD)
    assert pcb_check.track_nets(str(p)) == {'s1': ('segment', '/A (0)'), 'v1': ('via', 'GND')}
    assert pcb_check.zone_fills(str(p)) == ['(filled_polygon(layer"F.Cu")(pts(xy00)(xy10)(xy11))']


def test_renetted_names_the_track_kicad_changed():
    before = {'s1': ('segment', '/A1'), 'v1': ('via', 'GND'), 'gone': ('segment', 'X')}
    after = {'s1': ('segment', '/VBAT'), 'v1': ('via', 'GND'), 'added': ('segment', 'Y')}
    assert pcb_check.renetted(before, after) == [('segment', 's1', '/A1', '/VBAT')]


DSN = '''(pcb x
  (parser
    (string_quote ")
  )
  (structure
    (layer F.Cu
      (type signal)
    )
    (layer In1.Cu
      (type signal)
    )
    (plane GND (polygon F.Cu 0  0 0  1 0
            1 1))
    (plane GND (polygon In1.Cu 0  0 0  1 0
            1 1))
    (rule
      (width 200)
    )
  )
  (network
    (class kicad_default "/A(1)" /B
    )
    (class Power GND
    )
  )
  (wiring
    (wire (path F.Cu 200  0 0  1 1)(net "/A(1)")(type route))
    (via "Via[0-1]" 5 5 (net /B))
  )
)
'''


def test_edit_dsn_planes_and_wiring():
    text, notes = route.edit_dsn(DSN, plane_layers=['In1.Cu'], from_scratch=True)
    assert '(polygon F.Cu' not in text and '(polygon In1.Cu' in text
    assert '(layer In1.Cu\n      (type power)' in text and '(layer F.Cu\n      (type signal)' in text
    assert '(wire ' not in text and '(wiring\n  )\n)' in text and '(rule' in text
    assert notes == ['deleted plane GND on F.Cu', 'In1.Cu is a power layer', 'wiring emptied (2 wires and vias)']


def test_edit_dsn_keeps_wiring_by_default_and_deletes_every_pour():
    text, notes = route.edit_dsn(DSN)
    assert '(plane ' not in text and '(wire (path F.Cu' in text
    assert notes == ['deleted plane GND on F.Cu', 'deleted plane GND on In1.Cu']


def test_edit_dsn_refuses_a_plane_layer_that_is_not_there():
    with pytest.raises(route.RouteError):
        route.edit_dsn(DSN, plane_layers=['In2.Cu'])


def test_missing_classes(tmp_path):
    pro = tmp_path / 'p.kicad_pro'
    pro.write_text(json.dumps({'net_settings': {'classes': [{'name': 'Default'}, {'name': 'Power'}, {'name': 'HV'}]}}))
    assert route.missing_classes(DSN, str(pro)) == ['HV']
