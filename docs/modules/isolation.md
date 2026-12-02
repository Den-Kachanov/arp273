# Isolation of a power domain (`rtl/common/iso.sv`, `rtl/common/poison.sv`, `rtl/soc/dom_out.sv`)

Every output of a hart's power domain (core, L1I, L1D) passes through a `dom_out` on its way into the
always-on logic ([ADR 029](../adr/029-power-controller.md)). While the domain is isolated (from the ISO step of
the power controller until the domain is back online), the output is clamped to 0.

![One output of a power domain](../img/isolation.svg)

| Module | What it does | In synthesis |
|---|---|---|
| `iso` | `q_o = iso_en_i ? CLAMP : d_i` (`CLAMP` = 0 by default): the isolation cell | One AND per bit (an isolation cell of the library on a chip) |
| `poison` | While `en_i` is set, a new random value every cycle (`$urandom` per 32-bit word), as a powered-off block drives undefined values | A wire (`SYNTHESIS` defined): 0 cells |
| `dom_out` | `poison` then `iso`, with `bypass_i` (tests only) to leave the iso cell open | The iso cell |

`soc_top` uses one `dom_out` per signal or bus, not one wide vector: a single vector would join unrelated
handshakes and the simulator would report a false combinational loop.

**Why the poison.** Without it, a missing iso cell is invisible in simulation: a sleeping domain's outputs
just hold their last values. With it, an output that misses its iso cell carries garbage into the crossbar, the
banks or the power controller, and the tests fail. `test_pmu_soc.py` builds the SoC with `TEST_ISO_BYPASS` (the
last hart's iso cells left open) and checks that this build fails.

## Testing

`tb/unit/test_iso.py` (the cells on their own), `tb/unit/test_pmu_soc.py` (the domain in the SoC, and the bypass
build). Mutation check: `scripts/mutants/iso.py` (3), `poison.py` (3), `dom_out.py` (3), all caught.
