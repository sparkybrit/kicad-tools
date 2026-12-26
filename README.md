# kicad-tools

Tools for drawing a system made of modules in KiCad 10. A module can be a board with its own KiCad
project, a PLD, a bought-in board or a labelled breadboard adapter. Each module is drawn as one
**interface symbol**:

- the symbol's pins are the module's connector pins, read from the module's own source;
- the system schematic places these symbols and draws only the wiring between them.

The symbol is generated, so it cannot drift from the source, and a check fails if it has.

Written for [Sparky1](https://github.com/sparkybrit/sparky1), the MC68030 breadboard computer, whose
`KICAD_MODULES.md` has the reasoning. Nothing in the tools is specific to it.

## How it is used

Each repo that defines modules:

- keeps a **project directory**, by convention `module/`, holding:
  - `modules.toml`, which names the library and describes each module;
  - `interfaces/`, generated;
  - the library `<library>.kicad_sym`, generated;
- has this repo as a git submodule at `lib/kicad-tools`;
- has a `Makefile` in the project directory, a single line: `include ../lib/kicad-tools/module.mk`.

```
make -C module          # re-extract every module that has a path, then rebuild the library
make -C module lib      # rebuild the library from interfaces/ only
make -C module check    # fail if the library is not what interfaces/ generate, or if a module's
                        # source no longer matches its interface file; each difference by pin
```

So a board repo checks its own symbol: change the schematic, run `make -C module`, and commit the
schematic, the interface and the symbol together.

A system repo has each module repo as a submodule, pinned to the revision that is actually built, and adds
each library to its `sym-lib-table`:

```
(lib (name "sram-breadboard-adapter")(type "KiCad")(uri "${KIPRJMOD}/lib/sram-breadboard-adapter/module/sram-breadboard-adapter.kicad_sym"))
```

## modules.toml

Top-level keys:

- `library`: the library's name, which is also its file's stem.
- `keywords`: optional; copied into each symbol's keywords.

Each table is one module, and the table's name is the symbol's name.

| Key | What |
|---|---|
| `description` | One line, copied into the symbol's Description |
| `repo` | The module source's URL, for the record |
| `path` | Where the source is checked out, relative to the project directory (`..` for the repo the project sits in). Without it, the checkout is given on the command line |
| `schematic` / `pld` / `label` / `pins` / `stock` | The source, relative to that checkout. Exactly one; see below |
| `connectors` | The references of the connectors that make up the interface, in order |
| `names` | Optional `{connector = text}`, shown on the symbol |
| `reference` | Optional reference prefix; the default is `A` |
| `sides` | Optional `{left = [...], right = [...]}`: one body with the pins down each side, top to bottom, as they sit on the board (for a PCB, as drawn and turned a quarter-turn clockwise). An entry is a whole connector, `CONN:FIRST-LAST` (a run, either direction: `DIP24:24-13`), or `CONN:P,Q,R`. A `TEXT\|ENTRY` prefix heads that run with `TEXT` |
| `body_width` | Optional, in mm, with `sides`: draw the body as wide as the package (a 0.3 in DIP is 7.62), the pin names outside it, the numbers just inside its edge and the name down the middle |

Without `sides`, each connector is its own unit.

## Where a module's pins come from

| Key | Source | Pin types |
|---|---|---|
| `schematic` | the module's KiCad schematic, through `kicad-cli sch export netlist`: each connector pin is named after its net | passive, power for GND and +5V, NC if unconnected |
| `pld` | the `PIN` lines of a GAL16V8 or GAL22V10 `.pld`, plus its `Revision`, which goes into the symbol's Value (`BUSDECODER rev 03`) | input, or output if the pin has an equation; open_collector if its equation is a constant switched by its `.oe` (`X = 'b'1; X.oe = ...;`), which only ever pulls one way |
| `label` | an [ic-label-generator](https://github.com/sparkybrit/ic-label-generator) label definition: names, pin numbers, and the label's input and output lists | from the label; an output also in its optional `open_drain` list is open_collector |
| `pins` | a hand-written list, one `number name type` per line. Its header must name the document it came from. `[REF]` starts the next connector | as written |
| `stock` | a stock KiCad 10 symbol, `Lib:Symbol`, flattened and copied | KiCad's |

Names are cleaned on the way in:

- the sheet path is dropped;
- an overbar left open is closed (`~{BR` becomes `~{BR}`);
- an unconnected pin is named `NC`.

A PLD's undeclared pins follow the chip-diagram convention: an unused input-only pin is `IN<n>` (tied low),
and an unused macrocell pin is `NC`.

Each interface records the source's commit, unless the source is in the same repo as the project directory,
since then they are versioned together. A `stock` interface records the KiCad version instead, so a KiCad
update that changes the symbol fails `check` until it is re-extracted on purpose.

## Pin numbers

A pin's **number** is the connector pin, and its **name** is the module's own signal name.

On a module with several connectors, the number is `CONN.N` (`J1.8`). KiCad treats pins with the same
number on different units as one pin, so plain numbers would join J1 pin 1 to J2 pin 1. A single body
needs the numbers unique anyway. The interface files keep the bare number.

## Files

| Path | What |
|---|---|
| `module.mk` | The make targets above, for a project directory to include |
| `tools/extract.py` | Reads a module's interface from its source into `interfaces/<MODULE>.json` |
| `tools/build_lib.py` | Builds the library from `interfaces/` |
| `tools/check.py` | The check above |
| `tools/kisch.py` | Writes schematic sheets, for a system repo's generator |
| `tools/sexp.py`, `tools/symlib.py` | S-expression and symbol-library helpers |
| `tools/pcb_check.py` | Gates a board: ERC and DRC on a copy, against the board's `pcb-baseline.json` |
| `tools/route.py` | Routes a board with Freerouting on a copy; installs the result only if `pcb_check.py` passes |
| `tools/release-gerbers.sh` | Stamped fabrication export, only from a board that passes `pcb_check.py` |
| `tools/pcbnew_ops.py` | The steps that need KiCad's `pcbnew` module, run as a separate process |
| `tools/test_pcb.py` | Tests for the above that need no KiCad: `uv run --no-project --with pytest pytest tools/test_pcb.py` |

Every tool takes `-C DIR` for the project directory; the default is the current directory.

## Boards: check, route, release

These never write to a board that has not passed its checks, and do their work on a copy of the project.

```sh
uv run --no-project python -I tools/pcb_check.py -C BOARD_REPO                    # exit 0 pass, 1 fail, 2 could not run
uv run --no-project python -I tools/route.py -C BOARD_REPO [--from-scratch]        # route and check; the repo is not touched
uv run --no-project python -I tools/route.py -C BOARD_REPO --ses WORK/out.ses --install
BOARD_REPO/scripts/release-gerbers.sh                                              # a thin wrapper over tools/release-gerbers.sh
```

**`pcb_check.py`** runs KiCad's ERC, then DRC with the zones refilled, schematic parity and every severity, and
compares every violation with `BOARD_REPO/pcb-baseline.json`: the violations someone has read and accepted. A
violation matches by severity, type and its items' descriptions, not by position, and repeats are counted.
Anything not in the baseline fails. Two checks are its own, because DRC cannot see them: a via whose hole is on
a surface-mount pad (`via_on_smd_pad`, which a baseline may accept), and a track stored on a net other than the
one its copper is on, which always fails. KiCad repairs such a track silently on loading, so DRC passes a file
that is wrong. A baseline entry that no longer appears is a note. `--write-baseline` writes what was found: only
for a list that has been approved.

**`route.py`** exports the DSN, prepares it from `BOARD_REPO/route.toml` (`plane_layers`, `via`, `passes`), runs
Freerouting headless with its analytics off, imports the session, and runs `pcb_check`. `--install` replaces the
board only on a pass, and only if the board has not changed meanwhile and KiCad does not have it open.

**`release-gerbers.sh`** refuses a dirty tree, runs `pcb_check`, and exports gerbers and drill files from the
checked copy, whose zone fill is fresh.

`route.py` and the via check need the Python KiCad was built for (the system `python3` on Linux, which is what
`uv run --no-project python` uses there), Freerouting's jar (`$FREEROUTING_JAR` or `~/Applications/freerouting-*.jar`)
and Java.

Requires KiCad 10 (`kicad-cli`) and [uv](https://docs.astral.sh/uv/). Run the tools with
`uv run --no-project python -I tools/<tool>.py`.
