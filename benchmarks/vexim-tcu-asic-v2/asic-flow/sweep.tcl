# Re-evaluate the routed design at different periods. This includes
# falling-to-rising SRAM paths and preserves the I/O budget fraction.
source $::env(SCRIPTS_DIR)/load.tcl
load_design 6_final.odb
read_spef $::env(RESULTS_DIR)/6_final.spef
set clock_port [get_ports clk]
set initial [get_property [get_clocks clk] period]
set inputs [lsearch -all -inline -not -exact [all_inputs] $clock_port]
set outputs [all_outputs]

proc assess {period} {
  global clock_port inputs outputs
  create_clock -name clk -period $period $clock_port
  set_propagated_clock [get_clocks clk]
  set_input_delay -clock clk [expr {$period * 0.1}] $inputs
  set_output_delay -clock clk [expr {$period * 0.1}] $outputs
  return [sta::time_sta_ui [sta::worst_slack_cmd max]]
}

# Bound the period with passing setup. Hold is reported independently,
# since a positive setup slack cannot repair a short routed path.
set high $initial
set low 0.0
for {set tries 0} {$tries < 8 && [assess $high] < 0} {incr tries} {
  set high [expr {$high * 2}]
}
if {[assess $high] < 0} {
  error "No setup-passing point found"
}
for {set iter 0} {$iter < 12} {incr iter} {
  set mid [expr {0.5 * ($low + $high)}]
  if {[assess $mid] < 0} {
    set low $mid
  } else {
    set high $mid
  }
}
set setup [assess $high]
set hold [sta::time_sta_ui [sta::worst_slack_cmd min]]
set period_ns [expr {[sta::time_ui_sta $high] * 1e9}]
puts "TCU_SWEEP period_ns=$period_ns setup_ns=[expr {[sta::time_ui_sta $setup] * 1e9}] hold_ns=[expr {[sta::time_ui_sta $hold] * 1e9}]"
report_checks -path_delay max -format full_clock_expanded
report_checks -path_delay min -format full_clock_expanded

# A slower clock can recover an I/O hold violation under the fractional
# I/O delays. Report power at a point that actually passes both checks.
foreach factor {1.0 1.025 1.05 1.1 1.2 1.5 2.0} {
  set test_period [expr {$high * $factor}]
  set setup [assess $test_period]
  set hold [sta::time_sta_ui [sta::worst_slack_cmd min]]
  if {$setup >= 0 && $hold >= 0} {
    puts "TCU_POWER_POINT period_ns=[expr {[sta::time_ui_sta $test_period] * 1e9}] setup_ns=[expr {[sta::time_ui_sta $setup] * 1e9}] hold_ns=[expr {[sta::time_ui_sta $hold] * 1e9}]"
    report_power -digits 8
    break
  }
}
