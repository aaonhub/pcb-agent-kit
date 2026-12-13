# Demo board

A small USB-C powered 3.3 V board: USB-C input with CC pull-downs and an ESD array, an adjustable SOT-23-5 LDO, a 2520 oscillator, an I2C header with pull-ups and a status LED. It is unrouted. Supplier codes are placeholders (`CDEMOxxx`).

`tools/gen_demo.py` generates both folders. CI checks that the committed files match it.

| Folder | Contents |
|---|---|
| `good/` | A correct board. Every check passes |
| `buggy/` | The same board with planted bugs |

Each folder has `demo.kicad_pcb`, `demo.net` (kicadsexpr netlist), `bom.csv` and `cpl.csv` (JLCPCB-style), `pinspec.toml` and `assembly-guide.md`.

## Try it

```sh
pcbkit review examples/demo-board/good     # exit 0
pcbkit review examples/demo-board/buggy    # exit 1
```

## Planted bugs and expected findings

| Bug in `buggy/` | Rule | Check |
|---|---|---|
| Y1 oscillator pads drawn from the bottom-view pinout (mirrored top to bottom) | FP002, hint "mirrored top-bottom" | footprint |
| C1 (the only VBUS capacitor) deleted | NL002 on U1 and U2 | netlint |
| R2 (CC2 pull-down) deleted | NL001, NL005 on CC2 | netlint |
| R6 pulls the LDO's EN up to +3V3, the rail the LDO makes, so it can never start | NL012 on U1 | netlint |
| DNP part R9 left in the BOM | BOM003 | bom |
| R3 is 10k in the BOM but 100k on the board | BOM005, BOM007 (its supplier code now covers two values) | bom |
| R7 and R8 given the supplier code of a different part | BOM007, BOM009 | bom |
| C4 shifted 2 mm in the CPL | CPL004 | bom |
| U1 rotated 45° in the CPL | CPL006 | bom |
| Guide has no ESD step or polarity check, powers from USB with no short check or current limit, touches up with no re-check, coats with no cleaning | GL001, GL003, GL005, GL009, GL012, GL014 and more | guide |

The `good/` BOM check still shows CPL007 as a warning. That is the list of polarized parts to check in the vendor's placement preview, which is always a human step.

`tests/test_demo.py` asserts these exact results.

## The bring-up plan

```sh
pcbkit bringup examples/demo-board/good/demo.net --out /tmp/demo-bringup
```

The plan finds both rails (VBUS, +3V3), the test points, the CC pull-downs (expect 5.1 kΩ to GND) and the LDO feedback divider. It gives the cold reading at LDO_FB to GND as 16.7 kΩ to 20 kΩ: R4 (20 kΩ) alone, down to R4 in parallel with R3 (100 kΩ) when +3V3 reads near 0 Ω to GND. It also gives LDO_FB to +3V3: close to R3 (100 kΩ), because an open R3 still leaves LDO_FB to GND reading a normal 20 kΩ.
