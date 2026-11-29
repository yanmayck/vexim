# Count placed instances by master in the latest completed physical checkpoint.
set dir $::env(RESULTS_DIR)
foreach stage {6_final 5_route 5_1_grt 4_cts} {
  set database $dir/$stage.odb
  if {[file isfile $database]} { break }
}
read_db $database
set block [ord::get_db_block]
set die [$block getDieArea]
set dbu [$block getDbUnitsPerMicron]
set area [expr {double([$die dx]) * [$die dy] / $dbu**2}]
set counts {}
set types {}
foreach inst [$block getInsts] {
  set master [$inst getMaster]
  dict incr counts [$master getName]
  dict incr types [$master getType]
}
puts "TCU_CHECKPOINT $stage $area"
dict for {type count} $types {
  puts "TCU_TYPE $type $count"
}
dict for {master count} $counts {
  puts "TCU_MASTER $master $count"
}
