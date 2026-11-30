# Split the distant branches identified by STA on the extracted reference layouts.
switch -- $::env(TCU_ASAP_SOURCE_VARIANT) {
    base {
        set tcu4_buffers {
            span2318 BUFx12f_ASAP7_75t_R 183 201 {_190739_/A2 _191815_/A2 _192446_/A2 _193420_/A2}
            span3102 BUFx12f_ASAP7_75t_R 171 200 {_153262_/A _157856_/A _157863_/A _159348_/A _159372_/A}
            span3299 BUFx8_ASAP7_75t_R 177 204 {_136782_/A2 _236751_/A2 _236770_/A2}
            span085793 BUFx8_ASAP7_75t_R 169 188 {_249815_/A1 _249823_/A1 _249826_/A1 _249829_/A1 _249837_/A1}
        }
    }
    targeted {
        set tcu4_buffers {
            span117234 BUFx8_ASAP7_75t_R 168 190 {_197034_/A2 _197698_/A2 _197702_/B _198314_/A2 _200375_/B}
        }
    }
    default {error "The extracted sink list is available for base and targeted."}
}

# Keep the ECO legalization, timing checks, and wire invalidation in the shared flow.
rename repair_design tcu4_automatic_repair_design
proc repair_design {args} {
    foreach {name cell x y sinks} $::tcu4_buffers {
        insert_buffer -buffer_cell $cell -load_pins $sinks -location [list $x $y] -buffer_name $name
        puts "TCU_TARGETED_ECO inserted $name at $x $y for $sinks"
    }
}
source [file join [file dirname [info script]] asap7-eco.tcl]
