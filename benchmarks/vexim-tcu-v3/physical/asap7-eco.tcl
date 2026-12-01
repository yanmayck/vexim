# Repair remaining extracted transitions while retaining unaffected wires.
source $::env(SCRIPTS_DIR)/load.tcl
set baseline [file join [file dirname $::env(RESULTS_DIR)] $::env(TCU_ASAP_SOURCE_VARIANT)]
load_design_from $baseline 5_2_route.odb
read_spef [file join $baseline 6_final.spef]
set_propagated_clock [all_clocks]
set block [ord::get_db_block]

proc capture_locations {block} {
    set locations {}
    foreach inst [$block getInsts] {
        dict set locations [$inst getName] [list [$inst getLocation] [$inst getOrient] [[$inst getMaster] getName]]
    }
    return $locations
}

proc terminals {net} {
    set pins {}
    foreach pin [$net getITerms] {
        lappend pins [list [[$pin getInst] getName] [[$pin getMTerm] getName]]
    }
    set ports {}
    foreach port [$net getBTerms] {
        lappend ports [$port getName]
    }
    return [list [lsort $pins] [lsort $ports]]
}

proc discard_moved_wires {block locations original} {
    set removed 0
    foreach net [$block getNets] {
        set wire [$net getWire]
        if {[$net isSpecial] || $wire eq "NULL"} {
            continue
        }
        set name [$net getName]
        set changed [expr {![dict exists $original $name] || [dict get $original $name] ne [terminals $net]}]
        if {!$changed} {
            foreach pin [$net getITerms] {
                set inst [$pin getInst]
                set label [$inst getName]
                if {![dict exists $locations $label] || [dict get $locations $label] ne \
                    [list [$inst getLocation] [$inst getOrient] [[$inst getMaster] getName]]} {
                    set changed 1
                    break
                }
            }
        }
        if {$changed} {
            odb::dbWire_destroy $wire
            incr removed
        }
    }
    return $removed
}

proc sample {label} {
    puts "TCU_ECO $label slew=[sta::max_slew_violation_count] setup=[sta::time_sta_ui [sta::worst_slack_cmd max]] hold=[sta::time_sta_ui [sta::worst_slack_cmd min]]"
}

proc move_ports {block path} {
    set file [open $path r]
    set moves [split [string trim [read $file]] "\n"]
    close $file
    foreach move $moves {
        lassign $move name layer x y
        set port [$block findBTerm $name]
        if {$port eq "NULL" || [llength [$port getBPins]] != 1} {
            error "Expected one placed pin for $name."
        }
        set net [$port getNet]
        if {$net eq "NULL" || [$net isSpecial]} { error "Expected a regular net for $name." }
        place_pin -pin_name $name -layer $layer -location [list $x $y] -force_to_die_boundary
        set wire [$net getWire]
        if {$wire ne "NULL"} { odb::dbWire_destroy $wire }
    }
    puts "TCU_ECO moved_ports=[llength $moves]"
}

set locations [capture_locations $block]
set original {}
foreach net [$block getNets] {
    if {![$net isSpecial] && [$net getWire] ne "NULL"} {
        dict set original [$net getName] [terminals $net]
    }
}
sample extracted
if {[info exists ::env(DONT_USE_CELLS)] && $::env(DONT_USE_CELLS) ne ""} {
    set_dont_use $::env(DONT_USE_CELLS)
}
set extracted_repair [expr {[info exists ::env(TCU_ASAP_EXTRACTED_REPAIR)] &&
                            $::env(TCU_ASAP_EXTRACTED_REPAIR) == 1}]
if {$extracted_repair} {
    repair_design -slew_margin 6 -verbose
    repair_timing -setup -setup_margin 35 -repair_tns 100 -verbose
    repair_timing -hold -hold_margin 8 -repair_tns 100 -verbose
    sample extracted_repaired
} else {
    repair_design -slew_margin 12
}
detailed_placement
puts "TCU_ECO stale_wires=[discard_moved_wires $block $locations $original]"
if {[info exists ::env(TCU_ASAP_PIN_MOVES)] && $::env(TCU_ASAP_PIN_MOVES) ne ""} {
    move_ports $block $::env(TCU_ASAP_PIN_MOVES)
}
if {[info exists ::env(TCU_ASAP_TARGET_NETS)] && $::env(TCU_ASAP_TARGET_NETS) ne ""} {
    set file [open $::env(TCU_ASAP_TARGET_NETS) r]
    set names [split [string trim [read $file]] "\n"]
    close $file
    set removed 0
    foreach name $names {
        set net [$block findNet $name]
        if {$net eq "NULL"} { error "Unknown repair net $name." }
        set wire [$net getWire]
        if {![$net isSpecial] && $wire ne "NULL"} {
            odb::dbWire_destroy $wire
            incr removed
        }
    }
    puts "TCU_ECO targeted_wires_removed=$removed"
}
sample resized
set_routing_layers -signal $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) \
    -clock $::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
if {$extracted_repair} {
    set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) 0.10
}
pin_access
global_route -congestion_iterations 30
estimate_parasitics -global_routing
global_route -start_incremental
repair_timing -setup -repair_tns 100
repair_timing -hold -hold_margin 5
detailed_placement
check_placement -verbose
global_route -end_incremental
puts "TCU_ECO stale_wires_after_timing=[discard_moved_wires $block $locations $original]"
estimate_parasitics -global_routing
sample global_route
write_guides [file join $::env(RESULTS_DIR) route.guide]
orfs_write_db [file join $::env(RESULTS_DIR) 5_1_grt.odb] 0
