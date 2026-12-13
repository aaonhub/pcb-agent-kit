# Demo board: assembly and first power-up

Hazards carried over from design review: VBUS has no reverse protection; the LDO output depends on the R3/R4 divider.

## Phase 0: before paste
1. Wear a grounded ESD strap and work on an ESD mat.
2. Bare board: measure VBUS to GND and +3V3 to GND with the meter. Expect open (>1 MΩ). Measure VBUS to +3V3. Expect open.
3. Check the stencil against the paste layer.

## Phases 1 to 3: paste, place, reflow
4. Apply paste. Inspect every pad under magnification.
5. Place parts. Check the polarity of D1 (cathode mark) and pin 1 of U1, U2 and Y1 against the assembly drawing.
6. Reflow with the paste maker's profile.

## Phases 4 and 5: inspect and cold checks (no power)
7. Inspect all joints at 10x. Look for bridges on U2 and J1.
8. Short check: VBUS to GND, +3V3 to GND. Expect no short (>1 kΩ after caps charge).
9. Rail-to-rail check: VBUS to +3V3. Expect no short.
10. Feedback cold check: measure the LDO_FB node to GND. Expect 16.7 kΩ to 20 kΩ (R4 in parallel with R3). Measure +3V3 to LDO_FB. Expect about 100 kΩ.
11. If a rail reads low, find the short with milliohm probing or a thermal camera. If you inject current, use 0.5 V and a 100 mA limit with every other source disconnected.

## Phase 6: first power
12. Set the bench supply to 5.0 V with a 50 mA current limit. Connect it to TP1 (VBUS) and TP3 (GND).
13. Power on. Expect under 10 mA. Switch the supply off at once if the current limit trips, a part gets hot or a rail is out of range. Measure +3V3 at TP2. Expect 3.30 V ±5%.
14. Check that D1 lights.
15. Only now connect USB-C power.

## Rework (any phase)
16. Rework (if needed): after any rework, re-run steps 8 and 9 before power.
17. Re-check: repeat the short check on every rail touched by the rework.

## Phase 9: finish
18. Clean flux with IPA and let it dry before any conformal coating.
19. Record every reading in bringup-log.toml.
