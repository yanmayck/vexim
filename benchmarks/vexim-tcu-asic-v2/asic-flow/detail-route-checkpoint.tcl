# ORFS runs the router again after antenna repair. Save completed passes
# separately because the stage ODB is written only after the whole loop.
namespace eval tcu_checkpoint {
  variable pass 0
  variable best_violations Inf
  variable directory [file join $::env(RESULTS_DIR) checkpoints]
  file mkdir $directory
}

rename ::detailed_route ::tcu_checkpoint::route
proc ::detailed_route {args} {
  set result [uplevel 1 [list ::tcu_checkpoint::route {*}$args]]
  set pass [incr ::tcu_checkpoint::pass]
  set violations [detailed_route_num_drvs]
  if {$violations > $::tcu_checkpoint::best_violations || ![design_is_routed]} {
    return $result
  }
  set directory $::tcu_checkpoint::directory
  set checkpoint [file join $directory [format "detail-%02d" $pass]]
  write_sdc -no_timestamp ${checkpoint}.sdc
  write_db ${checkpoint}.odb.tmp
  file rename -force ${checkpoint}.odb.tmp ${checkpoint}.odb
  set ::tcu_checkpoint::best_violations $violations
  puts "TCU_DETAIL_CHECKPOINT $pass $violations ${checkpoint}.odb"
  return $result
}
