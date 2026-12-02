source $::env(SCRIPTS_DIR)/load.tcl
set input $::env(RESULTS_DIR)
if {[info exists ::env(VEXIM_GRT_CTS_INPUT)]} {
    set input $::env(VEXIM_GRT_CTS_INPUT)
}
load_design_from $input 4_cts.odb
set args {}
append_env_var args dbProcessNode -db_process_node 1
append_env_var args VIA_IN_PIN_MIN_LAYER -via_in_pin_bottom_layer 1
append_env_var args VIA_IN_PIN_MAX_LAYER -via_in_pin_top_layer 1
pin_access {*}$args
set checkpoint $::env(VEXIM_GRT_PIN_CHECKPOINT)
file mkdir $checkpoint
file copy -force [file join $input 4_cts.sdc] [file join $checkpoint 4_cts.sdc]
write_db [file join $checkpoint 4_cts.tmp.odb]
file rename -force [file join $checkpoint 4_cts.tmp.odb] [file join $checkpoint 4_cts.odb]
