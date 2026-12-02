module vexim_tcu_v5_tile(
    input logic clk, rst,
    input logic load_slot,
    input logic [7:0] load_valid,
    input logic [1:0] load_bank [8],
    input logic [10:0] load_addr [8],
    input logic [127:0] load_data [8],
    output logic load_ready,
    input logic cmd_valid, cmd_slot,
    output logic cmd_ready, cmd_error,
    input logic [11:0] cmd_k,
    input logic [1:0] cmd_mode,
    input logic cmd_block32,
    input logic signed [9:0] cmd_base,
    input logic out_ready,
    output logic out_valid,
    output logic [4:0] out_col,
    output logic [1023:0] out_data,
    output logic mac_issue,
    output logic [7:0] forwarded,
    output logic [31:0] row_enable,
    output logic [1:0] cycle_phase
`ifdef VERILATOR
    , output logic [47:0] bank_clock_mask,
      output logic [3:0] accum_clock_mask,
      output logic [6:0] fold_clock_mask,
      output logic [31:0] row_clock_mask,
      output logic output_clock_active
`endif
);
`ifdef TCU5_V51
    localparam bit LOW_POWER = 1;
`else
    localparam bit LOW_POWER = 0;
`endif
    logic [1:0] free_slot;
    logic [7:0] write_valid;
    logic [1:0] banks [8];
    logic [10:0] addresses [8];
    logic [127:0] payloads [8];
    logic core_valid, core_issue;
    logic [4:0] core_col;
    logic [1023:0] core_data;
    logic [31:0] core_rows;
    logic [1:0] core_phase;
    wire core_ready = !out_valid || out_ready;
    wire output_update = !rst && core_ready && core_valid;
    wire output_clk;
    if (LOW_POWER) begin : output_gate
        tcu4_clock_gate gate(.clk(clk), .en(output_update), .gated(output_clk));
    end else assign output_clk = clk;

`ifdef VERILATOR
    wire [3:0] bank_event [2][4];
    wire [3:0] scale_event [2][2];
    for (genvar strip=0; strip<2; strip++) begin : sim_clock_strips
        for (genvar bank=0; bank<4; bank++)
            assign bank_clock_mask[16*strip+4*bank+:4] = bank_event[strip][bank];
        for (genvar side=0; side<2; side++)
            assign bank_clock_mask[32+8*strip+4*side+:4] = scale_event[strip][side];
    end
    assign output_clock_active = output_update;
    assign row_clock_mask = core_rows;
`endif

    assign load_ready = !rst && free_slot[load_slot];
    // The ISA orders segments A0/A1/B0/B1. Each SRAM strip takes A/B.
    for (genvar strip=0; strip<2; strip++) begin : ports
        for (genvar lane=0; lane<4; lane++) begin : pair
            localparam int DST = 4*strip + lane;
            localparam int SRC = lane < 2 ? 2*strip+lane : 2+2*strip+lane;
            assign write_valid[DST] = load_ready && load_valid[SRC];
            assign banks[DST] = load_bank[SRC];
            assign addresses[DST] = load_addr[SRC];
            assign payloads[DST] = load_data[SRC];
        end
    end
    vexim_tcu_v42_tile #(.DIM(32), .LOW_POWER(LOW_POWER)) engine(.clk(clk), .rst(rst), .load_slot(load_slot),
        .load_valid(write_valid), .load_bank(banks), .load_addr(addresses), .load_data(payloads),
        .free_slot(free_slot), .cmd_valid(cmd_valid), .cmd_slot(cmd_slot), .cmd_ready(cmd_ready),
        .cmd_error(cmd_error), .cmd_k(cmd_k), .cmd_mode(cmd_mode), .cmd_block32(cmd_block32),
        .cmd_base(cmd_base), .out_ready(core_ready), .out_valid(core_valid), .out_col(core_col),
        .out_data(core_data), .mac_issue(core_issue), .row_enable(core_rows), .cycle_phase(core_phase)
`ifdef VERILATOR
        , .bank_event(bank_event), .scale_event(scale_event), .accum_event(accum_clock_mask),
          .fold_event(fold_clock_mask)
`endif
    );

    always_ff @(posedge output_clk) begin
        if (LOW_POWER || output_update) begin
            out_col <= core_col;
            out_data <= core_data;
        end
    end

    // Isolate the external timing arcs with an elastic output register.
    always_ff @(posedge clk) begin
        forwarded <= load_ready ? load_valid : '0;
        if (rst) begin
            out_valid <= 0;
            mac_issue <= 0;
            row_enable <= 0;
            cycle_phase <= 1;
        end else begin
            if (core_ready) begin
                out_valid <= core_valid;
            end
            mac_issue <= core_issue;
            row_enable <= core_rows;
            cycle_phase <= core_phase;
        end
    end
endmodule
