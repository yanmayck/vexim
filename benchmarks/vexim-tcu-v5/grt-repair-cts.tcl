source $::env(SCRIPTS_DIR)/load.tcl
load_design 4_cts.odb
set_propagated_clock [all_clocks]
set_dont_use $::env(DONT_USE_CELLS)
estimate_parasitics -placement
report_worst_slack
report_worst_slack -min
repair_design -slew_margin 5
repair_timing -setup -setup_margin 20 -skip_gate_cloning -skip_last_gasp -max_passes 4 -verbose

# A global hold repair reached the buffer cap, and the ingress-only retry
# plateaued at the same worst path. Keep the unchanged SDC for GRT analysis.
detailed_placement -quiet
estimate_parasitics -placement
report_worst_slack
report_worst_slack -min

set checkpoint $::env(VEXIM_GRT_CTS_CHECKPOINT)
file mkdir $checkpoint
write_sdc -no_timestamp [file join $checkpoint 4_cts.sdc]
write_db [file join $checkpoint 4_cts.tmp.odb]
file rename -force [file join $checkpoint 4_cts.tmp.odb] [file join $checkpoint 4_cts.odb]
