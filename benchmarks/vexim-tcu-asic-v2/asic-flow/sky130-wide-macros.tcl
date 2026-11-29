# Keep each logical SRAM bank together and leave signal-routing channels
# across the center of the 10 mm by 8 mm floorplan.
set block [ord::get_db_block]
foreach {bank x_origin y_origin} {a0 80 60 a1 5340 60 b0 80 4520 b1 5340 4520} {
  for {set shard 0} {$shard < 8} {incr shard} {
    for {set stripe 0} {$stripe < 4} {incr stripe} {
      set index [expr {4 * $shard + $stripe}]
      set x [expr {$x_origin + 780 * ($index % 6)}]
      set y [expr {$y_origin + 570 * ($index / 6)}]
      set name "sram_${bank}.ram_${shard}_${stripe}"
      place_macro -macro_name $name -location [list $x $y] -orientation R0 -exact
      set inst [$block findInst $name]
      $inst setPlacementStatus LOCKED
    }
  }
}
