# Reuse the platform standard-cell grid. The OpenRAM macro rings land
# on met4; met5 cross straps connect the rings to the chip grid.
add_global_connection -net VDD -inst_pattern {.*} -pin_pattern {^vccd1$} -power
add_global_connection -net VSS -inst_pattern {.*} -pin_pattern {^vssd1$} -ground
global_connect
source $::env(PLATFORM_DIR)/pdn.tcl
