source [file join [file dirname [info script]] power.tcl]
utl::set_metrics_stage "globalroute__{}"
report_worst_slack_metric
report_worst_slack_metric -hold
report_fmax_metric
report_erc_metrics
report_design_area_metrics
report_checks -path_delay max -format full_clock_expanded -fields {slew cap input net fanout} \
    > [file join $::env(REPORTS_DIR) grt-setup.rpt]
report_checks -path_delay min -format full_clock_expanded -fields {slew cap input net fanout} \
    > [file join $::env(REPORTS_DIR) grt-hold.rpt]
