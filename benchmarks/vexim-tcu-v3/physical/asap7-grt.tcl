# Rebuild guides after the post-route resizer introduced new signal nets.
source $::env(SCRIPTS_DIR)/load.tcl
load_design 4_cts.odb
set_propagated_clock [all_clocks]
# The extracted input still has detailed wires attached to nets whose
# endpoints changed during repair. Keep the special PDN wires.
set removed 0
foreach net [[ord::get_db_block] getNets] {
    set wire [$net getWire]
    if {![$net isSpecial] && $wire ne "NULL"} {
        odb::dbWire_destroy $wire
        incr removed
    }
}
puts "TCU_CLOSURE removed_stale_signal_wires=$removed"
set_routing_layers -signal $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) \
    -clock $::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
pin_access
global_route -congestion_iterations 30
estimate_parasitics -global_routing
if {[info exists ::env(DONT_USE_CELLS)] && $::env(DONT_USE_CELLS) ne ""} {
    set_dont_use $::env(DONT_USE_CELLS)
}
global_route -start_incremental
repair_design -slew_margin 35
detailed_placement
global_route -end_incremental
estimate_parasitics -global_routing
global_route -start_incremental
repair_timing -setup -repair_tns 100
repair_timing -hold -hold_margin 10
detailed_placement
check_placement -verbose
global_route -end_incremental
estimate_parasitics -global_routing
puts "TCU_CLOSURE global_route slew=[sta::max_slew_violation_count] setup=[sta::time_sta_ui [sta::worst_slack_cmd max]] hold=[sta::time_sta_ui [sta::worst_slack_cmd min]]"
write_guides [file join $::env(RESULTS_DIR) route.guide]
orfs_write_db [file join $::env(RESULTS_DIR) 5_1_grt.odb] 0
