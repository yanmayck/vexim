# The NoC netlist was mapped with the tile as a black box. Replacing that
# box by the mapped tile elaborates its cells and memory macros four times.
set result $::env(RESULTS_DIR)
set tile [file join $::env(WORK_HOME) .. tile-mapped.v]
set mesh [file join $result 1_2_yosys.v]
if {![file exists $tile] || ![file exists $mesh]} {
    error "run tile and mesh synthesis before linking the mesh"
}
set connected [file join $result linked.v]
set output [open $connected w]
set input [open $tile r]
fcopy $input $output
close $input
set input [open $mesh r]
set shell [read $input]
close $input
# Slang emits implicit generate loop indices as parameters on the
# blackboxed instance. They are absent from the separately mapped tile.
set indices {vexim_tcu_v4_tile #\(\n(?:    \.(?:bank|c|r)\(32'b[01]{32}\),?\n){3}  \)}
if {[regsub -all $indices $shell {vexim_tcu_v4_tile} shell] != 4} {
    error "unexpected generated tile instance parameters"
}
puts $output \n$shell
close $output
file copy -force [file join $::env(WORK_HOME) .. clock.sdc] [file join $result linked.sdc]
source $::env(SCRIPTS_DIR)/load.tcl
load_design linked.v

set count 0
set macros 0
set icgs 0
set standard_area 0
set macro_area 0
set block [ord::get_db_block]
foreach inst [$block getInsts] {
    set master [$inst getMaster]
    set area [expr {wide([$master getWidth]) * [$master getHeight]}]
    if {[$master isBlock]} {
        incr macros
        incr macro_area $area
    } else {
        incr count
        incr standard_area $area
        if {[string match ICGx1_ASAP7* [$master getName]]} {incr icgs}
    }
}
if {$macros != 16 || $icgs != 64} {
    error "unexpected mesh hierarchy: macros=$macros icgs=$icgs"
}
set factor [expr {double([$block getDbUnitsPerMicron]) ** 2}]
set metrics [open [file join $result mapped.json] w]
puts $metrics [format {{"tile_variant": "%s", "standard_cells": %d, "sram_macros": %d, "clock_gates": %d, "standard_um2": %.6f, "sram_um2": %.6f, "mapped_um2": %.6f}} \
    $::env(TCU_TILE_VARIANT) $count $macros $icgs [expr {$standard_area / $factor}] [expr {$macro_area / $factor}] \
    [expr {($macro_area + $standard_area) / $factor}]]
close $metrics
write_db [file join $result linked.odb]
