# Characterize one abstract L2 bank at the implementation voltage and rate.
read_lef [file join $::env(PLATFORM_DIR) lef/asap7_tech_1x_201209.lef]
read_lef [file join $::env(PLATFORM_DIR) lef/fakeram7_256x256.lef]
read_liberty [file join $::env(PLATFORM_DIR) lib/NLDM/fakeram7_256x256.lib]
read_verilog [file join [file dirname [info script]] l2-probe.v]
link_design tcu42_l2_probe
create_clock -name clk -period 1.35 [get_ports clk]
set_input_transition 0.05 [all_inputs]
set_load 0.001 [all_outputs]
set_power_activity -global -activity 0.10 -duty 0.5
set_power_activity -input -activity 0.10 -duty 0.5
puts "TCU_L2_ACTIVITY activity=0.10 duty=0.5 period_ns=1.35 output_load_pf=0.001"
report_power -digits 8
