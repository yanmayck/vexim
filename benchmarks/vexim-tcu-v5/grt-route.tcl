source $::env(SCRIPTS_DIR)/load.tcl
load_stage_input 4_cts.odb
set_global_routing_layer_adjustment M2-M7 0.10
global_route -allow_congestion -congestion_iterations 8 -congestion_report_iter_step 5 -verbose \
    -congestion_report_file [file join $::env(REPORTS_DIR) congestion.rpt]
write_guides [file join $::env(RESULTS_DIR) route.guide]
orfs_write_db [file join $::env(RESULTS_DIR) 5_1_grt.odb] 0
