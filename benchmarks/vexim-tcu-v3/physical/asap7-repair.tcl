# Repair the v2 routed checkpoint in its own ORFS variant.
source $::env(SCRIPTS_DIR)/load.tcl
set baseline [file join [file dirname $::env(RESULTS_DIR)] base]
load_design_from $baseline 5_2_route.odb
set_propagated_clock [all_clocks]
read_spef [file join $baseline 6_final.spef]

proc sample {label} {
  puts "TCU_CLOSURE $label slew=[sta::max_slew_violation_count] setup=[sta::time_sta_ui [sta::worst_slack_cmd max]] hold=[sta::time_sta_ui [sta::worst_slack_cmd min]]"
}
sample extracted_baseline
repair_design -slew_margin 25
detailed_placement
check_placement -verbose
# Subsequent phases use a fresh global route and then extract a new SPEF.
sample repaired_estimate
orfs_write_db [file join $::env(RESULTS_DIR) 4_cts.odb] 0
