# Run TritonRoute on smaller work windows to bound each worker's memory.
# The nine step_dr arguments follow FlexDR::SearchRepairArgs in OpenROAD.
utl::set_metrics_stage "detailedroute__{}"
source $::env(SCRIPTS_DIR)/load.tcl
set resume [expr {[info exists ::env(TCU4_DRT_RESUME)] && $::env(TCU4_DRT_RESUME) == 1}]
if {$resume} {
    load_stage_input 5_2_route.odb
} else {
    load_design 5_1_grt_access.odb
}
set_propagated_clock [all_clocks]
set drc_report [file join $::env(REPORTS_DIR) 5_route_drc.rpt]
if {$::env(TCU4_DRT_STOCK) == 1} {
    set limit {}
    if {[info exists ::env(TCU4_DRT_END_ITER)] && $::env(TCU4_DRT_END_ITER) ne ""} {
        set limit [list -droute_end_iter $::env(TCU4_DRT_END_ITER)]
    }
    if {[info exists ::env(TCU4_DRT_SNAPSHOT_DIR)] && $::env(TCU4_DRT_SNAPSHOT_DIR) ne ""} {
        file mkdir $::env(TCU4_DRT_SNAPSHOT_DIR)
        detailed_route_debug -snapshot_dir $::env(TCU4_DRT_SNAPSHOT_DIR)
        set_debug_level DRT snapshot 1
    }
    detailed_route -no_pin_access -verbose 1 -drc_report_iter_step 5 -output_drc $drc_report {*}$limit
    set observed [list [detailed_route_num_drvs]]
} else {
    detailed_route -single_step_dr -no_pin_access -verbose 1 -output_drc $drc_report

    set window $::env(TCU4_ROUTE_WINDOW)
    if {![string is integer -strict $window] || $window < 1 || $window > 4} {
        error "TCU4_ROUTE_WINDOW must be 1, 2, 3 or 4."
    }
    set observed {}
    if {$resume} {
        drt::step_dr $window 0 3 8 0 8 0.95 0 false
    } else {
        drt::step_dr $window 0 3 8 0 8 0.95 1 true
    }
    set count [detailed_route_num_drvs]
    lappend observed $count
    puts "TCU4 detailed routing markers: $count"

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
}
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
