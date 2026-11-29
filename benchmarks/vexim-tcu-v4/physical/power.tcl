# Power at the implementation clock using extracted SPEF. Explicitly set
# the vectorless activity so estimates can be reproduced and varied.
source $::env(SCRIPTS_DIR)/load.tcl
load_design 6_final.odb
read_spef [file join $::env(RESULTS_DIR) 6_final.spef]
set_propagated_clock [all_clocks]
set period [get_property [get_clocks clk] period]
puts "TCU_OPERATING_POINT period_ps=[expr {[sta::time_ui_sta $period] * 1e12}]"
report_check_types -max_slew -violators
foreach activity {0.05 0.10 0.20} {
    set_power_activity -global -activity $activity -duty 0.5
    set_power_activity -input -activity $activity -duty 0.5
    puts "TCU_ACTIVITY activity=$activity duty=0.5"
    report_power -digits 8
}
