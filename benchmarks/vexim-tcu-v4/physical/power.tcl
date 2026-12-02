# Power at the implementation clock with explicit vectorless activity.
source $::env(SCRIPTS_DIR)/load.tcl
set from_grt [expr {[info exists ::env(TCU4_POWER_FROM_GRT)] && $::env(TCU4_POWER_FROM_GRT) == 1}]
if {$from_grt} {
    load_design 5_1_grt.odb
    estimate_parasitics -global_routing
} else {
    load_design 6_final.odb
    read_spef [file join $::env(RESULTS_DIR) 6_final.spef]
}
set_propagated_clock [all_clocks]
set period [get_property [get_clocks clk] period]
puts "TCU_OPERATING_POINT period_ps=[expr {[sta::time_ui_sta $period] * 1e12}]"
report_check_types -max_slew -violators
set activities {0.05 0.10 0.20}
if {[info exists ::env(TCU4_POWER_ACTIVITY_LIST)]} {
    set activities $::env(TCU4_POWER_ACTIVITY_LIST)
}
foreach activity $activities {
    set_power_activity -global -activity $activity -duty 0.5
    set_power_activity -input -activity $activity -duty 0.5
    puts "TCU_ACTIVITY activity=$activity duty=0.5"
    report_power -digits 8
}

if {$from_grt} {
    return
}

# Recheck the extracted layout at 800 MHz without using that clock for power.
# Keep the same 10% I/O timing constraints as the implementation SDC.
create_clock -name clk -period 1250 [get_ports clk]
set_propagated_clock [all_clocks]
set data_inputs [get_ports -filter {direction == input && name != clk} *]
set_input_delay -clock [get_clocks clk] 125 $data_inputs
set_output_delay -clock [get_clocks clk] 125 [all_outputs]
puts "TCU_800 setup=[sta::time_sta_ui [sta::worst_slack_cmd max]] hold=[sta::time_sta_ui [sta::worst_slack_cmd min]] slew=[sta::max_slew_violation_count]"
