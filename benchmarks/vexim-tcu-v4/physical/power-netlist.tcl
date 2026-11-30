# Compare synthesized tiles at the same clock and activity before wire RC/CTS.
source $::env(SCRIPTS_DIR)/load.tcl
load_design 1_synth.odb
set period [get_property [get_clocks clk] period]
puts "TCU_NETLIST_POWER period_ps=[expr {[sta::time_ui_sta $period] * 1e12}] activity=0.10 duty=0.5"
set_power_activity -global -activity 0.10 -duty 0.5
set_power_activity -input -activity 0.10 -duty 0.5
report_power -digits 8
