source $::env(SCRIPTS_DIR)/load.tcl
load_design 5_1_grt.odb
estimate_parasitics -global_routing
set_propagated_clock [all_clocks]
source $::env(VEXIM_GRT_ACTIVITY_FILE)

# Unmeasured inputs start at the same vectorless 0.10 assumption. The measured
# payload rate and gate output pulses replace it only on matched objects.
set_power_activity -input -activity 0.10 -duty 0.5
set payload [get_ports -quiet -regexp {^load_data.*}]
if {[llength $payload] != 1024} {
    error "Expected 1024 load_data bits, found [llength $payload]"
}
set_power_activity -input_ports $payload -activity $tcu51_payload_activity -duty 0.5

set annotated 0
set missing {}
foreach {path duty} $tcu51_icg_activity {
    set pin [sta::find_pin $path]
    if {$pin eq "NULL" || $pin eq ""} {
        lappend missing $path
        continue
    }
    set_power_activity -pins [list $pin] -activity [expr {2 * $duty}] -duty [expr {$duty / 2}]
    incr annotated
}
puts "TCU51_ACTIVITY tokens=$tcu51_workload_tokens gates=$annotated expected=[expr {[llength $tcu51_icg_activity] / 2}] payload_ports=[llength $payload] payload_transitions=$tcu51_payload_activity"
if {[llength $missing]} {
    puts "TCU51_MISSING_GATES $missing"
}
report_activity_annotation
report_power -digits 8
