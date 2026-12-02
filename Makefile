# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
VENV    ?= .venv
PYTHON  ?= $(VENV)/bin/python
PYTEST  ?= $(PYTHON) -m pytest

# Package
PKG_SRC := $(sort $(wildcard rtl/pkg/*.sv))

# the cores (docs/cores/README.md): units shared by the cores, the in-order core Sol, the reference core;
# scripts/rtl_files.py lists the same folders
RTL_DIRS := rtl/common rtl/sol rtl/ref
MOD_SRC := $(shell grep -l '^[[:space:]]*module[[:space:]]' $(sort $(wildcard $(addsuffix /*.sv,$(RTL_DIRS)) rtl/vec/*.sv rtl/gpu/*.sv rtl/soc/*.sv rtl/cache/*.sv)) 2>/dev/null)

XLENS   := 64 32
VLINT   := verilator --lint-only -Wall

.PHONY: help lint struct unit synth sim compare pipeview socview regress irq smp litmus pm fuzz release-check riscv-tests coremark bench energy area schematics schematics-all floorplan docs-img mutate spdx clean

help:
	@echo "make lint            lint every module for XLEN = 64 and 32"
	@echo "make struct          Yosys: no latches, async resets, loops or multiple drivers (chip rules)"
	@echo "make unit            all cocotb tests (tb/unit)"
	@echo "make unit T=alu      only tb/unit/test_alu.py"
	@echo "make synth           Yosys: cell count of every module"
	@echo "make sim PROG=fib    build sw/fib.c and run it on the core (commit log and counters)"
	@echo "make compare PROG=fib  compare the core commit log with Spike"
	@echo "make regress           compare every program in sw/ with Spike (CORE=pipe: the pipelined core)"
	@echo "make fuzz SEEDS='1 2 3'  random programs (scripts/gen_prog.py) against Spike"
	@echo "make release-check   the release build of the pipeline (DEBUG = 0) behaves like the debug build"
	@echo "make pipeview PROG=fib  interactive cycle-by-cycle view of the pipeline: build/pipeview/<PROG>.html"
	@echo "make socview PROG=counter  the viewer for the SoC (sw/smp programs): every hart, arbiters, atomics, CLINT"
	@echo "make smp             programs for several harts (sw/smp) on the cached SoC and on Spike (NHARTS=2|4, SOC=flat)"
	@echo "make pm              power management programs (sw/pm) on the cached SoC (NHARTS=2|4, PARAMS=START_OFF=<mask>)"
	@echo "make litmus          litmus tests (sw/litmus) on the SoC: MP, SB, LB, CoRR, IRIW (NHARTS=4), MP over an IPI; ITER=1000"
	@echo "make irq             programs with interrupts (sw/irq) on the pipelined core and on Spike: exit code 0"
	@echo "make riscv-tests     riscv-tests rv64ui-p, rv64um-p, rv64ua-p, rv64mi-p on the pipelined core (git submodule third_party/riscv-tests)"
	@echo "make coremark        CoreMark/MHz on the pipelined core, release build (git submodule third_party/coremark; CM_ITER=10)"
	@echo "make bench           CoreMark, riscv-tests benchmarks, Embench-IoT: cycles (FP ones in soft-float; SOFTFP=0: integer only); BASELINE=<json> compares"
	@echo "make energy          switching-energy estimate from the gate netlist (scripts/energy.py, ADR 016); PARAMS='MUL_BITS=4'"
	@echo "                     ENERGY_ARGS=--clockgate: with ICGs from the flip-flop enables (plan 5)"
	@echo "make area            area and logic delay of the modules (scripts/area.py); RELEASE=1: core_pipe without debug parts"
	@echo "make schematics      schematics drawn from the RTL (scripts/schematic.py, needs npm --prefix tools ci)"
	@echo "make schematics-all  every module at every level, in parallel (J=8 to limit the jobs)"
	@echo "make floorplan       die floorplan estimate of core_pipe (TOP=core for the reference): block areas, placement, buses"
	@echo "make docs-img        regenerate docs/img/generated/ (committed, shown on GitHub by docs/diagrams.md)"
	@echo "make mutate M=alu    mutation check of a module's tests (scripts/mutate.py)"
	@echo "make spdx            check the SPDX headers"
	@echo "make clean           remove build artefacts"

lint:
	@if [ -z "$(MOD_SRC)" ]; then echo "lint: no modules yet, checking the package only"; fi
	@for x in $(XLENS); do \
	  echo "== lint XLEN=$$x packages"; \
	  $(VLINT) -Wno-UNUSEDPARAM -DXLEN=$$x $(PKG_SRC) || exit 1; \
	  for f in $(MOD_SRC); do \
	    top=$$(basename $$f .sv); \
	    echo "== lint XLEN=$$x $$top"; \
	    $(VLINT) -Wno-UNUSEDPARAM -DXLEN=$$x --top-module $$top $(PKG_SRC) $(MOD_SRC) || exit 1; \
	  done; \
	done
	@echo "lint: OK"

# Structural rules that a chip flow needs (ADR 011): after `proc` no latches (except the one in clk_gate, the
# clock-gate cell, checked before `flatten` while its module boundary is still there), no asynchronous
# set/reset flip-flops (the project uses synchronous rst_ni), no combinational loops, no signal
# with several drivers, no undriven wire used. `check -assert` fails on loops and multiple drivers
struct:
	@for top in core core_pipe; do for x in $(XLENS); do \
	  echo "== struct XLEN=$$x $$top"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=$$x $(PKG_SRC) $(CORE_SRC); hierarchy -check -top $$top; proc; select -assert-none */t:\$$dlatch */t:\$$adlatch %u clk_gate/* %d; flatten; \
	    check -assert; select -assert-none t:\$$sr t:\$$dffsr t:\$$adff t:\$$aldff t:\$$adffe t:\$$dffsre" || exit 1; \
	done; done
	@for x in $(XLENS); do \
	  echo "== struct XLEN=$$x l1i (4 sets x 4 ways)"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=$$x -DSYNTHESIS $(PKG_SRC) $(SOC_SRC); chparam -set WAYS 4 -set BYTES 1024 l1i; hierarchy -check -top l1i; proc; select -assert-none */t:\$$dlatch */t:\$$adlatch %u clk_gate/* %d; flatten; \
	    check -assert; select -assert-none t:\$$sr t:\$$dffsr t:\$$adff t:\$$aldff t:\$$adffe t:\$$dffsre" || exit 1; \
	  echo "== struct XLEN=$$x l1d (4 sets x 4 ways)"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=$$x $(PKG_SRC) $(SOC_SRC); chparam -set WAYS 4 -set BYTES 1024 l1d; hierarchy -check -top l1d; proc; select -assert-none */t:\$$dlatch */t:\$$adlatch %u clk_gate/* %d; flatten; \
	    check -assert; select -assert-none t:\$$sr t:\$$dffsr t:\$$adff t:\$$aldff t:\$$adffe t:\$$dffsre" || exit 1; \
	  echo "== struct XLEN=$$x l2_bank (2 sets x 4 ways)"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=$$x $(PKG_SRC) $(SOC_SRC); chparam -set WAYS 4 -set BYTES 512 l2_bank; hierarchy -check -top l2_bank; proc; select -assert-none */t:\$$dlatch */t:\$$adlatch %u clk_gate/* %d; flatten; \
	    check -assert; select -assert-none t:\$$sr t:\$$dffsr t:\$$adff t:\$$aldff t:\$$adffe t:\$$dffsre" || exit 1; \
	done
	@for x in $(XLENS); do \
	  echo "== struct XLEN=$$x soc_flat"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=$$x -DSYNTHESIS $(PKG_SRC) $(CORE_SRC) $(SOC_SRC); hierarchy -check -top soc_flat; proc; select -assert-none */t:\$$dlatch */t:\$$adlatch %u clk_gate/* %d; flatten; \
	    check -assert; select -assert-none t:\$$sr t:\$$dffsr t:\$$adff t:\$$aldff t:\$$adffe t:\$$dffsre" || exit 1; \
	  echo "== struct XLEN=$$x soc_top (small caches)"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=$$x -DSYNTHESIS $(PKG_SRC) $(CORE_SRC) $(SOC_SRC); chparam -set L1I_BYTES 1024 -set L1D_BYTES 1024 -set L2_BYTES 2048 -set L2_WAYS 4 soc_top; hierarchy -check -top soc_top; proc; select -assert-none */t:\$$dlatch */t:\$$adlatch %u clk_gate/* %d; flatten; \
	    check -assert; select -assert-none t:\$$sr t:\$$dffsr t:\$$adff t:\$$aldff t:\$$adffe t:\$$dffsre" || exit 1; \
	done
	@echo "struct: OK"

unit:
	@if ls tb/unit/test_*.py >/dev/null 2>&1; then \
	  $(PYTEST) -v $(if $(T),tb/unit/test_$(T).py,tb/unit); \
	else echo "unit: no tests in tb/unit yet"; fi

# the caches are synthesised with small sizes (as in struct): generic synth turns their arrays into flip-flops,
# and the default 256 KiB L2 needs more memory than a CI runner has. This checks that they synthesise; their
# area at real sizes needs SRAM macros (an ASIC flow) or BRAM (an FPGA flow)
synth:
	@for f in $(MOD_SRC); do \
	  top=$$(basename $$f .sv); \
	  case $$top in \
	    l1d|l1i) par="chparam -set BYTES 1024 $$top;" ;; \
	    l2_bank) par="chparam -set BYTES 2048 -set WAYS 4 $$top;" ;; \
	    soc_top) par="chparam -set L1I_BYTES 1024 -set L1D_BYTES 1024 -set L2_BYTES 2048 -set L2_WAYS 4 $$top;" ;; \
	    *) par="" ;; \
	  esac; \
	  echo "== synth $$top$${par:+ (small caches)}"; \
	  yosys -q -p "read_verilog -defer -sv -DXLEN=64 $(PKG_SRC) $(MOD_SRC); $$par synth -top $$top; stat" || exit 1; \
	done

# Software and simulation (RV64I: one ELF runs on Spike and on the core)
BUILD    := build
CROSS    ?= riscv64-elf-
CC       := $(CROSS)gcc
CFLAGS   := -march=rv64ima_zicsr -mabi=lp64 -mcmodel=medany -O2 -ffreestanding -nostdlib -nostartfiles
SPIKE    := spike
PROGS    := $(basename $(notdir $(wildcard sw/*.c)))
# programs with atomics (A extension, ADR 019): only the pipelined core runs them
PROGS_A  := $(basename $(notdir $(wildcard sw/a/*.c)))
PROGS_CORE = $(PROGS) $(if $(filter pipe soc,$(CORE)),$(PROGS_A))
# self-checking programs with interrupts (ADR 019): timing-dependent, so exit codes are checked, not logs
PROGS_IRQ := $(basename $(notdir $(wildcard sw/irq/*.c)))
CORE_SRC := $(sort $(wildcard $(addsuffix /*.sv,$(RTL_DIRS))))

# keep the ELF: Spike and nm need it after the .bin is built
.PRECIOUS: $(BUILD)/%.elf $(BUILD)/fuzz_%.S

$(BUILD)/%.elf: sw/%.c sw/crt0.S sw/link.ld
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $< -o $@
	$(CROSS)objdump -d $@ > $(BUILD)/$*.dis

$(BUILD)/%.elf: sw/smp/%.c sw/crt0.S sw/link.ld
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -DSMP -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $< -o $@
	$(CROSS)objdump -d $@ > $(BUILD)/$*.dis

$(BUILD)/%.elf: sw/irq/%.c sw/crt0.S sw/link.ld
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $< -o $@
	$(CROSS)objdump -d $@ > $(BUILD)/$*.dis

$(BUILD)/%.elf: sw/a/%.c sw/crt0.S sw/link.ld
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $< -o $@
	$(CROSS)objdump -d $@ > $(BUILD)/$*.dis

# generated programs: build/fuzz_<seed>.S from scripts/gen_prog.py
$(BUILD)/fuzz_%.S: scripts/gen_prog.py
	@mkdir -p $(BUILD)
	$(PYTHON) scripts/gen_prog.py --seed $* -o $@

$(BUILD)/%.elf: $(BUILD)/%.S sw/crt0.S sw/link.ld
	$(CC) $(CFLAGS) -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $< -o $@
	$(CROSS)objdump -d $@ > $(BUILD)/$*.dis

$(BUILD)/%.bin: $(BUILD)/%.elf
	$(CROSS)objcopy -O binary $< $@

# PARAMS="NAME=VALUE ...": parameters of the pipelined core (for example MUL_BITS=4); every set gets its
# own simulation binaries, so builds with different parameters do not overwrite each other
empty    :=
space    := $(empty) $(empty)
PARAMS   ?=
# CONFIG=sol1 | sol2 | sol2-bp: a named parameter set of Sol (rtl/sol/configs.json) instead of PARAMS
ifneq ($(CONFIG),)
PARAMS   := $(shell python3 scripts/rtl_files.py params $(CONFIG))
ifeq ($(PARAMS),)
$(error unknown CONFIG=$(CONFIG); see rtl/sol/configs.json)
endif
endif
# NBANKS=N: the cached SoC (CORE=soc, make smp) with N L2 banks (plan 4.3); a parameter like the others
ifneq ($(NBANKS),)
PARAMS   := $(strip $(PARAMS) NBANKS=$(NBANKS))
endif
PTAG     := $(if $(strip $(PARAMS)),_$(subst =,,$(subst $(space),_,$(strip $(PARAMS)))))
GPARAMS  := $(addprefix -G,$(PARAMS))
PIPE_SIM := $(BUILD)/core_pipe$(PTAG)_sim
REL_SIM  := $(BUILD)/core_pipe_rel$(PTAG)_sim

# CORE=single (default): the single-cycle core; CORE=pipe: the pipelined core (ADR 013).
# For the pipeline, env MEM_STALL (0..1) makes the memory stall at random, MEM_SEED picks the run
CORE ?= single
ifeq ($(CORE),pipe)
SIM_BIN := $(PIPE_SIM)
else ifeq ($(CORE),soc)
SIM_BIN := $(BUILD)/soc_n1$(PTAG)_sim
else ifeq ($(CORE),pipe-release)
SIM_BIN := $(REL_SIM)
else
SIM_BIN := $(BUILD)/core_sim
endif
export MEM_STALL MEM_SEED MEM_LAT X_SEED END_ON_STORE

VERILATOR_SIM = verilator --cc --exe --build -j 4 -O2 -Wno-fatal -DXLEN=64 --prefix Vtop \
  --x-assign unique --x-initial unique

$(BUILD)/core_sim: $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --top-module core --Mdir $(BUILD)/obj_core -o core_sim $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	cp $(BUILD)/obj_core/core_sim $@

$(PIPE_SIM): $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --top-module core_pipe $(GPARAMS) -CFLAGS -DPIPE --Mdir $(BUILD)/obj_core_pipe$(PTAG) -o core_pipe_sim \
	  $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	cp $(BUILD)/obj_core_pipe$(PTAG)/core_pipe_sim $@

# the pipeline with waves (--trace): one VCD sample per cycle, for scripts/pipeview.py
TRACE_SIM := $(BUILD)/core_pipe_trace$(PTAG)_sim
$(TRACE_SIM): $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --trace --top-module core_pipe $(GPARAMS) -CFLAGS -DPIPE --Mdir $(BUILD)/obj_core_pipe_trace$(PTAG) \
	  -o core_pipe_trace_sim $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	cp $(BUILD)/obj_core_pipe_trace$(PTAG)/core_pipe_trace_sim $@

# an interactive cycle-by-cycle view of the pipeline running a program: build/pipeview/<PROG>.html
PIPEVIEW_CYCLES ?= 4000
pipeview: $(TRACE_SIM) $(BUILD)/$(PROG).bin
	$(PYTHON) scripts/pipeview.py --sim $(TRACE_SIM) --elf $(BUILD)/$(PROG).elf --cycles $(PIPEVIEW_CYCLES) \
	  $(if $(PARAMS),--params "$(PARAMS)") --out $(BUILD)/pipeview/$(PROG).html

# the SoCs: rtl/soc/soc_flat.sv (ADR 021, no caches: the reference) with tb/soc/flat.cpp, and rtl/soc/soc_top.sv
# (ADR 022: L1I, L1D, crossbar, L2 bank) with tb/soc/main.cpp. SOC=cached (default) or SOC=flat picks the
# one `make smp` runs (`make socview` shows soc_flat); CORE=soc runs the cached SoC with one hart for sim,
# compare, regress, fuzz, riscv-tests and coremark
NHARTS  ?= 2
SOC     ?= cached
SOC_SRC := $(sort $(wildcard rtl/soc/*.sv rtl/cache/*.sv))
SOC_HDR := tb/soc/harness.h
FLAT_SIM  := $(BUILD)/soc_flat_n$(NHARTS)$(PTAG)_sim
CACHE_SIM := $(BUILD)/soc_n$(NHARTS)$(PTAG)_sim
SOC1_SIM  := $(BUILD)/soc_n1$(PTAG)_sim
SOC_SIM   := $(if $(filter cached,$(SOC)),$(CACHE_SIM),$(FLAT_SIM))
$(FLAT_SIM): $(PKG_SRC) $(CORE_SRC) $(SOC_SRC) tb/soc/flat.cpp $(SOC_HDR)
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --top-module soc_flat -GNHARTS=$(NHARTS) $(GPARAMS) -CFLAGS -DNHARTS=$(NHARTS) \
	  --Mdir $(BUILD)/obj_soc_flat_n$(NHARTS)$(PTAG) -o soc_flat_sim $(PKG_SRC) $(CORE_SRC) $(SOC_SRC) tb/soc/flat.cpp
	cp $(BUILD)/obj_soc_flat_n$(NHARTS)$(PTAG)/soc_flat_sim $@
$(BUILD)/soc_n%$(PTAG)_sim: $(PKG_SRC) $(CORE_SRC) $(SOC_SRC) tb/soc/main.cpp $(SOC_HDR)
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --top-module soc_top -GNHARTS=$* $(GPARAMS) -CFLAGS -DNHARTS=$* \
	  --Mdir $(BUILD)/obj_soc_n$*$(PTAG) -o soc_sim $(PKG_SRC) $(CORE_SRC) $(SOC_SRC) tb/soc/main.cpp
	cp $(BUILD)/obj_soc_n$*$(PTAG)/soc_sim $@

SOC_TRACE_SIM := $(BUILD)/soc_flat_trace_n$(NHARTS)$(PTAG)_sim
$(SOC_TRACE_SIM): $(PKG_SRC) $(CORE_SRC) $(SOC_SRC) tb/soc/flat.cpp $(SOC_HDR)
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --trace --top-module soc_flat -GNHARTS=$(NHARTS) $(GPARAMS) -CFLAGS -DNHARTS=$(NHARTS) \
	  --Mdir $(BUILD)/obj_soc_flat_trace_n$(NHARTS)$(PTAG) -o soc_flat_trace_sim $(PKG_SRC) $(CORE_SRC) $(SOC_SRC) tb/soc/flat.cpp
	cp $(BUILD)/obj_soc_flat_trace_n$(NHARTS)$(PTAG)/soc_flat_trace_sim $@

# the same viewer for the SoC: every hart's pipeline, the arbiters, the atomics unit, the CLINT
socview: $(SOC_TRACE_SIM) $(BUILD)/$(PROG).bin
	$(PYTHON) scripts/pipeview.py --soc $(NHARTS) --sim $(SOC_TRACE_SIM) --elf $(BUILD)/$(PROG).elf \
	  --cycles $(PIPEVIEW_CYCLES) $(if $(PARAMS),--params "$(PARAMS)") --out $(BUILD)/pipeview/$(PROG)-soc.html

# programs for several harts (sw/smp, crt0 with -DSMP): on the SoC and on spike -p<NHARTS>, both must
# exit with 0; programs whose harts do not race (sw/smp/*.c with "race-free" in the first lines) are
# also compared with Spike hart by hart. Each NHARTS gets its own builds of the programs (-DHARTS)
PROGS_SMP := $(basename $(notdir $(wildcard sw/smp/*.c)))
SMP_DIR   := $(BUILD)/smp_n$(NHARTS)
.PRECIOUS: $(SMP_DIR)/%.elf
$(SMP_DIR)/%.elf: sw/smp/%.c sw/crt0.S sw/link.ld
	@mkdir -p $(SMP_DIR)
	$(CC) $(CFLAGS) -DSMP -DHARTS=$(NHARTS) -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $< -o $@
	$(CROSS)objdump -d $@ > $(SMP_DIR)/$*.dis
smp: $(SOC_SIM)
	@echo "== smp on $(if $(filter cached,$(SOC)),soc_top (caches),soc_flat), $(NHARTS) harts"
	@for p in $(PROGS_SMP); do \
	  $(MAKE) --no-print-directory -s $(SMP_DIR)/$$p.bin >/dev/null || exit 1; \
	  b=$(SMP_DIR)/$$p; th=$$($(CROSS)nm $$b.elf | awk '$$3=="tohost"{print $$1}'); \
	  TRAP_STOP=0 $(SOC_SIM) $$b.bin $$b.soc.log $$th 50000000 > $$b.smp.out 2>&1; c=$$?; \
	  $(SPIKE) -p$(NHARTS) --isa=rv64ima -m0x80000000:0x100000 --log-commits $$b.elf 2> $$b.spike.log; s=$$?; \
	  if [ $$c -ne 0 ] || [ $$s -ne 0 ]; then echo "  FAIL  $$p: SoC $$c, Spike $$s"; tail -4 $$b.smp.out; exit 1; fi; \
	  cmp=""; if head -5 sw/smp/$$p.c | grep -q race-free; then \
	    for h in $$(seq 0 $$(($(NHARTS) - 1))); do \
	      $(PYTHON) scripts/compare.py $$b.soc.log $$b.spike.log --hart $$h > $$b.cmp$$h.log || \
	        { echo "  FAIL  $$p: hart $$h differs from Spike"; cat $$b.cmp$$h.log; exit 1; }; \
	      cmp="$$cmp, hart $$h: $$(tail -1 $$b.cmp$$h.log | sed 's/compare: //')"; done; fi; \
	  echo "  pass  $$p: $$(grep -E '^hart 0' $$b.smp.out)$$cmp"; \
	done; echo "smp: OK"

# litmus tests (sw/litmus, plan 4.2): ITER rounds each on the SoC; every test prints the count of each outcome
# and exits with the number of forbidden ones (litmus.h has the table); iriw needs NHARTS=4
LITMUS    := mp mp_fence sb sb_fence lb corr mp_ipi iriw
ITER      ?= 1000
LIT_DIR   := $(BUILD)/litmus_n$(NHARTS)_i$(ITER)
.PRECIOUS: $(LIT_DIR)/%.elf
$(LIT_DIR)/%.elf: sw/litmus/%.c sw/litmus/litmus.h sw/litmus/litmus_main.h sw/lib/printf.c sw/crt0.S sw/link.ld
	@mkdir -p $(LIT_DIR)
	$(CC) $(CFLAGS) -DSMP -DHARTS=$(NHARTS) -DITER=$(ITER) -Wl,--no-warn-rwx-segments -T sw/link.ld \
	  sw/crt0.S $< sw/lib/printf.c -o $@
	$(CROSS)objdump -d $@ > $(LIT_DIR)/$*.dis
litmus: $(SOC_SIM)
	@echo "== litmus on $(if $(filter cached,$(SOC)),soc_top (caches),soc_flat), $(NHARTS) harts, $(ITER) rounds"
	@for p in $(LITMUS); do \
	  if [ $$p = iriw ] && [ $(NHARTS) -lt 4 ]; then echo "  skip  iriw (NHARTS=4)"; continue; fi; \
	  $(MAKE) --no-print-directory -s $(LIT_DIR)/$$p.bin >/dev/null || exit 1; \
	  b=$(LIT_DIR)/$$p; th=$$($(CROSS)nm $$b.elf | awk '$$3=="tohost"{print $$1}'); \
	  TRAP_STOP=0 $(SOC_SIM) $$b.bin /dev/null $$th 400000000 > $$b.out 2>&1; c=$$?; \
	  grep -E '^  (allowed|forbidden)' $$b.out | sed "s/^/  $$p/"; \
	  if [ $$c -ne 0 ]; then echo "  FAIL  $$p: exit $$c"; tail -3 $$b.out; exit 1; fi; \
	done; echo "litmus: OK"

# power management (sw/pm, plan 6): programs that suspend, stop and start harts through the power controller
# (sw/lib/hsm.c, crt0 with -DPM), on the cached SoC only (Spike has no power controller); each exits with 0 or
# the number of its failed check. PARAMS=START_OFF=<mask> starts harts in OFF (start_stop then starts them)
PROGS_PM := $(basename $(notdir $(wildcard sw/pm/*.c)))
PM_DIR    := $(BUILD)/pm_n$(NHARTS)
PM_LIB    := sw/lib/hsm.c sw/lib/hsm_entry.S sw/lib/printf.c
.PRECIOUS: $(PM_DIR)/%.elf
$(PM_DIR)/%.elf: sw/pm/%.c sw/pm/pm.h $(PM_LIB) sw/lib/include/hsm.h sw/crt0.S sw/link.ld
	@mkdir -p $(PM_DIR)
	$(CC) $(CFLAGS) -DSMP -DPM -DHARTS=$(NHARTS) -Isw/lib/include -Wl,--no-warn-rwx-segments -T sw/link.ld \
	  sw/crt0.S $< $(PM_LIB) -o $@
	$(CROSS)objdump -d $@ > $(PM_DIR)/$*.dis
pm: $(CACHE_SIM)
	@echo "== pm on soc_top (caches), $(NHARTS) harts$(if $(PARAMS), $(PARAMS))"
	@for p in $(PROGS_PM); do \
	  $(MAKE) --no-print-directory -s $(PM_DIR)/$$p.bin >/dev/null || exit 1; \
	  b=$(PM_DIR)/$$p; th=$$($(CROSS)nm $$b.elf | awk '$$3=="tohost"{print $$1}'); \
	  TRAP_STOP=0 $(CACHE_SIM) $$b.bin /dev/null $$th 50000000 > $$b$(PTAG).out 2>&1; c=$$?; \
	  if [ $$c -ne 0 ]; then echo "  FAIL  $$p: exit $$c"; tail -4 $$b$(PTAG).out; exit 1; fi; \
	  echo "  pass  $$p: $$(grep -E '^hart 0' $$b$(PTAG).out)"; \
	done; echo "pm: OK"

# the release build of the pipeline (DEBUG = 0): no commit trace
$(REL_SIM): $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	@mkdir -p $(BUILD)
	$(VERILATOR_SIM) --top-module core_pipe -GDEBUG=0 $(GPARAMS) -CFLAGS "-DPIPE -DRELEASE" --Mdir $(BUILD)/obj_core_pipe_rel$(PTAG) \
	  -o core_pipe_rel_sim $(PKG_SRC) $(CORE_SRC) tb/core/main.cpp
	cp $(BUILD)/obj_core_pipe_rel$(PTAG)/core_pipe_rel_sim $@

# the release build must behave like the debug build: same exit code, cycles and instret at the
# store to tohost, for every program and fuzz seed (also with MEM_STALL); the stall and flush
# counters exist only in the debug build and are not compared
release-check: $(PIPE_SIM) $(REL_SIM)
	@for p in $(PROGS) $(PROGS_A) $(addprefix fuzz_,$(SEEDS)); do \
	  $(MAKE) --no-print-directory -s $(BUILD)/$$p.bin >/dev/null || exit 1; \
	  th=$$($(CROSS)nm $(BUILD)/$$p.elf | awk '$$3=="tohost"{print $$1}'); \
	  d=$$(END_ON_STORE=1 $(PIPE_SIM) $(BUILD)/$$p.bin /dev/null $$th 2>&1 | grep -E "^(exit code|cycles)" | sed -E 's/ stalls.*//'); \
	  r=$$($(REL_SIM) $(BUILD)/$$p.bin /dev/null $$th 2>&1 | grep -E "^(exit code|cycles)" | sed -E 's/ stalls.*//'); \
	  if [ "$$d" = "$$r" ]; then echo "  same  $$p: $$(echo $$d | tr '\n' ' ')"; \
	  else echo "  DIFFERENT $$p"; echo "    debug:   $$d"; echo "    release: $$r"; exit 1; fi; \
	done; echo "release-check: OK"

ifneq ($(filter sim compare pipeview socview,$(MAKECMDGOALS)),)
ifeq ($(PROG),)
$(error set PROG=<name from sw/>, for example: make compare PROG=fib)
endif
endif

sim: $(SIM_BIN) $(BUILD)/$(PROG).bin
	$(SIM_BIN) $(BUILD)/$(PROG).bin $(BUILD)/$(PROG).$(CORE).log \
	  $$($(CROSS)nm $(BUILD)/$(PROG).elf | awk '$$3=="tohost"{print $$1}')

compare: sim
	-$(SPIKE) --isa=rv64ima -m0x80000000:0x100000 --log-commits $(BUILD)/$(PROG).elf 2> $(BUILD)/$(PROG).spike.log
	$(PYTHON) scripts/compare.py $(BUILD)/$(PROG).$(CORE).log $(BUILD)/$(PROG).spike.log

regress:
	@mkdir -p $(BUILD)
	@for p in $(PROGS_CORE); do \
	  echo "== compare $$p"; \
	  $(MAKE) --no-print-directory compare PROG=$$p CORE=$(CORE) > $(BUILD)/$$p.$(CORE).regress.log 2>&1 || { tail -15 $(BUILD)/$$p.$(CORE).regress.log; exit 1; }; \
	  tail -1 $(BUILD)/$$p.$(CORE).regress.log; \
	done

# programs with interrupts on the pipelined core (TRAP_STOP=0: the core takes them itself) and on Spike:
# both must exit with 0
irq: $(PIPE_SIM)
	@for p in $(PROGS_IRQ); do \
	  $(MAKE) --no-print-directory -s $(BUILD)/$$p.bin >/dev/null || exit 1; \
	  th=$$($(CROSS)nm $(BUILD)/$$p.elf | awk '$$3=="tohost"{print $$1}'); \
	  TRAP_STOP=0 $(PIPE_SIM) $(BUILD)/$$p.bin /dev/null $$th 50000000 > $(BUILD)/$$p.irq.log 2>&1; c=$$?; \
	  $(SPIKE) --isa=rv64ima -m0x80000000:0x100000 $(BUILD)/$$p.elf; s=$$?; \
	  if [ $$c -eq 0 ] && [ $$s -eq 0 ]; then echo "  pass  $$p: $$(grep -E '^(cycles|exceptions)' $(BUILD)/$$p.irq.log | tr '\n' ' ')"; \
	  else echo "  FAIL  $$p: core $$c, Spike $$s"; tail -3 $(BUILD)/$$p.irq.log; exit 1; fi; \
	done; echo "irq: OK"

SEEDS ?= 1 2 3 4 5 6 7 8
fuzz:
	@mkdir -p $(BUILD)
	@for n in $(SEEDS); do \
	  echo "== fuzz seed $$n"; \
	  $(MAKE) --no-print-directory compare PROG=fuzz_$$n CORE=$(CORE) > $(BUILD)/fuzz_$$n.$(CORE).regress.log 2>&1 || { tail -15 $(BUILD)/fuzz_$$n.$(CORE).regress.log; exit 1; }; \
	  tail -1 $(BUILD)/fuzz_$$n.$(CORE).regress.log; \
	done

# riscv-tests (git submodule, with its env submodule): self-checking ISA tests; the core takes their
# exceptions itself (TRAP_STOP=0 in the script). MEM_STALL works here too
RISCV_TESTS ?= third_party/riscv-tests
RT_SUITES   ?= rv64ui rv64um rv64ua rv64mi
RT_SIM := $(if $(filter soc,$(CORE)),$(BUILD)/soc_n1$(PTAG)_sim,$(PIPE_SIM))
riscv-tests: $(RT_SIM)
	$(PYTHON) scripts/riscv_tests.py --sim $(RT_SIM) --src $(RISCV_TESTS) --cross $(CROSS) \
	  --suites $(RT_SUITES) --out $(BUILD)/riscv-tests

# CoreMark (git submodule): its benchmark sources with our port in sw/coremark; one tick = one cycle.
# Runs the release build (no commit log: millions of instructions); CORE_SIM picks another build,
# MEM_STALL works here too
COREMARK  ?= third_party/coremark
CM_ITER   ?= 10
# without the toolchain's C library headers, as scripts/bench.py builds (sw/lib/include)
CM_CFLAGS := $(CFLAGS) -nostdinc -isystem $(shell $(CC) -print-file-name=include) -isystem sw/lib/include
CM_SRC    := $(addprefix $(COREMARK)/,core_list_join.c core_main.c core_matrix.c core_state.c core_util.c) \
             sw/coremark/core_portme.c sw/lib/printf.c
CORE_SIM  ?= $(if $(filter soc,$(CORE)),$(BUILD)/soc_n1$(PTAG)_sim,$(REL_SIM))

$(BUILD)/coremark.elf: $(CM_SRC) sw/coremark/core_portme.h sw/lib/libc.c sw/crt0.S sw/link.ld
	@mkdir -p $(BUILD)
	$(CC) $(CM_CFLAGS) -Isw/coremark -I$(COREMARK) -DPERFORMANCE_RUN=1 -DITERATIONS=$(CM_ITER) \
	  -DFLAGS_STR='"$(CM_CFLAGS)"' -Wl,--no-warn-rwx-segments -T sw/link.ld sw/crt0.S $(CM_SRC) sw/lib/libc.c -o $@
	$(CROSS)objdump -d $@ > $(BUILD)/coremark.dis

# the ELF depends on CM_ITER: rebuild every time
.PHONY: $(BUILD)/coremark.elf
coremark: $(CORE_SIM) $(BUILD)/coremark.bin
	$(PYTHON) scripts/coremark.py --sim $(CORE_SIM) --elf $(BUILD)/coremark.elf --bin $(BUILD)/coremark.bin --cross $(CROSS)

# all benchmark suites (scripts/bench.py): CoreMark, riscv-tests benchmarks, Embench-IoT 1.0 (git
# submodules); results in build/bench/results.json, BASELINE=<earlier json> prints the speedups
# The floating-point benchmarks use a soft-float library (scripts/softfp.py: compiler-rt and fdlibm
# from pinned release archives, downloaded once); SOFTFP=0 runs only the integer ones
EMBENCH ?= third_party/embench-iot
SOFTFP  ?= 1
SOFTFP_LIB := $(BUILD)/softfp/libsoftfp.a
$(SOFTFP_LIB): scripts/softfp.py sw/softfp/libm_shim.c
	$(PYTHON) scripts/softfp.py --out $(BUILD)/softfp --cross $(CROSS)

bench: $(CORE_SIM) $(if $(filter 1,$(SOFTFP)),$(SOFTFP_LIB))
	$(PYTHON) scripts/bench.py --sim $(CORE_SIM) --cross $(CROSS) --coremark $(COREMARK) \
	  --riscv-tests $(RISCV_TESTS) --embench $(EMBENCH) --cm-iter $(CM_ITER) \
	  $(if $(filter 1,$(SOFTFP)),--softfp $(SOFTFP_LIB)) \
	  --json $(BUILD)/bench/results.json $(if $(BASELINE),--baseline $(BASELINE)) \
	  $(if $(CORE_NAME),--core "$(CORE_NAME)") $(if $(COMMIT),--commit $(COMMIT))

# energy estimate (scripts/energy.py, ADR 016): the release core as a gate netlist, toggle counts on
# benchmarks; PARAMS="NAME=VALUE ..." sets core_pipe parameters, ENERGY_BENCH picks the programs
ENERGY_BENCH ?= coremark rt-qsort rt-dhrystone
energy: $(if $(filter 1,$(SOFTFP)),$(SOFTFP_LIB))
	$(PYTHON) scripts/bench.py --build-only --sim none --cross $(CROSS) --coremark $(COREMARK) \
	  --riscv-tests $(RISCV_TESTS) --embench $(EMBENCH) $(if $(filter 1,$(SOFTFP)),--softfp $(SOFTFP_LIB))
	$(PYTHON) scripts/energy.py --cross $(CROSS) --coremark $(COREMARK) $(addprefix --param ,$(PARAMS)) \
	  $(addprefix --bench ,$(ENERGY_BENCH)) $(ENERGY_ARGS) --json $(BUILD)/energy/results.json \
	  $(if $(CORE_NAME),--core "$(CORE_NAME)") $(if $(COMMIT),--commit $(COMMIT))

area:
	@mkdir -p $(BUILD)
	$(PYTHON) scripts/area.py --xc7 $(if $(RELEASE),--release) $(addprefix --param ,$(PARAMS)) $(if $(COMMIT),--commit $(COMMIT)) --json $(BUILD)/area$(PTAG).json

schematics:
	$(PYTHON) scripts/schematic.py $(if $(M),$(M) --level $(or $(LEVEL),rtl)) $(if $(XLEN),--xlen $(XLEN))

schematics-all:
	$(PYTHON) scripts/schematic.py --all $(if $(J),-j $(J)) $(if $(XLEN),--xlen $(XLEN))

floorplan:
	$(PYTHON) scripts/floorplan.py --top $(or $(TOP),core_pipe) $(if $(J),-j $(J)) $(if $(XLEN),--xlen $(XLEN)) $(if $(NEST),--nest)

# Three simple generated diagrams that are committed and shown on GitHub (docs/diagrams.md); the dense
# ones (block diagrams, gate-level, netlist graphs) stay local: make schematics-all.
# Every file is deterministic (fixed seeds, no dates), so it only changes when the RTL changes.
# The numbers depend on the Yosys version: regenerate with the same tools before comparing
DOCS_GEN := docs/img/generated
DOCS_TMP := $(BUILD)/docs-img
docs-img:
	@rm -rf $(DOCS_TMP)
	$(PYTHON) scripts/schematic.py core_pipe --level map --out $(DOCS_TMP)
	$(PYTHON) scripts/schematic.py branch_unit --level rtl --out $(DOCS_TMP)
	$(PYTHON) scripts/floorplan.py --top core_pipe --out $(DOCS_TMP)/floorplan
	$(PYTHON) scripts/floorplan.py --top soc_flat --nest --out $(DOCS_TMP)/floorplan
	@rm -rf $(DOCS_GEN)
	@mkdir -p $(DOCS_GEN)
	cp $(DOCS_TMP)/floorplan/core_pipe_xlen64.svg     $(DOCS_GEN)/core_pipe_floorplan.svg
	cp $(DOCS_TMP)/floorplan/soc_flat_xlen64_nested.svg $(DOCS_GEN)/soc_floorplan.svg
	cp $(DOCS_TMP)/map/core_pipe_xlen64.svg           $(DOCS_GEN)/core_pipe_gate_map.svg
	cp $(DOCS_TMP)/rtl/branch_unit_xlen64.svg         $(DOCS_GEN)/branch_unit_rtl.svg
	@ls -l $(DOCS_GEN)

mutate:
	@test -n "$(M)" || { echo "mutate: set M=<name from scripts/mutants>"; exit 1; }
	$(PYTHON) scripts/mutate.py $(M)

spdx:
	$(PYTHON) scripts/check_spdx.py

clean:
	rm -rf $(BUILD) obj_dir sim_build tb/unit/sim_build tb/unit/__pycache__ .pytest_cache
	find . -path ./.venv -prune -o -name 'dump.vcd' -print -delete
