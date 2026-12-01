# Use the extracted layout. Exclude only simulator observation ports from the
# functional timing view and retain the original production I/O constraints.
source $::env(SCRIPTS_DIR)/load.tcl
load_design 6_final.odb
read_spef [file join $::env(RESULTS_DIR) 6_final.spef]
set_propagated_clock [all_clocks]
set diagnostics [get_ports mac_issue]
foreach {bus width} {row_enable 16 cycle_phase 2} {
    for {set bit 0} {$bit < $width} {incr bit} {
        lappend diagnostics {*}[get_ports [format {%s[%d]} $bus $bit]]
    }
}
if {[llength $diagnostics] != 19} { error "Expected 19 diagnostic outputs." }
set_false_path -to $diagnostics

foreach period {1350 1250} {
    create_clock -name clk -period $period [get_ports clk]
    set_propagated_clock [all_clocks]
    set data_inputs [get_ports -filter {direction == input && name != clk} *]
    set_input_delay -clock [get_clocks clk] [expr {$period / 10.0}] $data_inputs
    set_output_delay -clock [get_clocks clk] [expr {$period / 10.0}] [all_outputs]
    puts "TCU_FUNCTIONAL period_ps=$period setup=[sta::time_sta_ui [sta::worst_slack_cmd max]] hold=[sta::time_sta_ui [sta::worst_slack_cmd min]] slew=[sta::max_slew_violation_count]"
    report_clock_min_period -include_port_paths
    report_checks -path_delay max -group_path_count 1
}
