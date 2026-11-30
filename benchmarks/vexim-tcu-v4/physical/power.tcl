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

# Recheck the extracted layout at 800 MHz without using that clock for power.
# Keep the same 10% I/O timing constraints as the implementation SDC.
create_clock -name clk -period 1250 [get_ports clk]
set_propagated_clock [all_clocks]
set data_inputs [get_ports -filter {direction == input && name != clk} *]
set_input_delay -clock [get_clocks clk] 125 $data_inputs
set_output_delay -clock [get_clocks clk] 125 [all_outputs]
puts "TCU_800 setup=[sta::time_sta_ui [sta::worst_slack_cmd max]] hold=[sta::time_sta_ui [sta::worst_slack_cmd min]] slew=[sta::max_slew_violation_count]"
