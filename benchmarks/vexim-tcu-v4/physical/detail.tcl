# Run TritonRoute on smaller work windows to bound each worker's memory.
# The nine step_dr arguments follow FlexDR::SearchRepairArgs in OpenROAD.
utl::set_metrics_stage "detailedroute__{}"
source $::env(SCRIPTS_DIR)/load.tcl
load_design 5_1_grt_access.odb
set_propagated_clock [all_clocks]
set drc_report [file join $::env(REPORTS_DIR) 5_route_drc.rpt]
detailed_route -single_step_dr -no_pin_access -verbose 1 -output_drc $drc_report

set window $::env(TCU4_ROUTE_WINDOW)
if {![string is integer -strict $window] || $window < 1 || $window > 4} {
    error "TCU4_ROUTE_WINDOW must be 1, 2, 3 or 4."
}
set observed {}
for {set offset 0} {$offset > -$window && $offset > -3} {incr offset -1} {
    set marker_cost [expr {$offset == 0 ? 0 : 8}]
    drt::step_dr $window $offset 3 8 $marker_cost 8 0.95 1 true
    set count [detailed_route_num_drvs]
    lappend observed $count
    puts "TCU4 detailed routing markers: $count"
    if {$count == 0} {break}
}

# Shift the worker grid between rounds so violations near boundaries can
# be repaired. Larger windows are used only for the final local repairs.
foreach {cost markers fixed iterations decay} {
    8   32  16  8  0.95
    16  32  32  8  0.95
    32  64  80  8  0.95
    64  64  160 16 0.99
    128 128 400 16 0.99
} {
    if {$count == 0} {break}
    set windows [expr {$count < 1000 ? 3 : ($count < 5000 ? 2 : $window)}]
    for {set offset 0} {$offset > -$windows && $count != 0} {incr offset -1} {
        drt::step_dr $windows $offset $iterations $cost $markers $fixed $decay 0 false
        set count [detailed_route_num_drvs]
        lappend observed $count
        puts "TCU4 detailed routing markers: $count"
    }
}
drt::step_end
set count [detailed_route_num_drvs]
check_antennas -report_file [file join $::env(REPORTS_DIR) drt_antennas.log]
if {![design_is_routed]} {
    error "Detailed route left disconnected nets."
}
report_design_area
orfs_write_db [file join $::env(RESULTS_DIR) 5_2_route.odb]
set report [open [file join $::env(LOG_DIR) 5_2_route.json] w]
puts $report [format {{"detailedroute__route__drc_errors": %d, "iteration_drc_errors": [%s]}} $count [join $observed ", "]]
close $report
