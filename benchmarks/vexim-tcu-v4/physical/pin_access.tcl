# Persist pin access for the exact legalized placement being detailed-routed.
source $::env(SCRIPTS_DIR)/load.tcl
load_stage_input 5_1_grt.odb
pin_access
orfs_write_db [file join $::env(RESULTS_DIR) 5_1_grt_access.odb]
