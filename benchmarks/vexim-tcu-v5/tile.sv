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
);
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
    vexim_tcu_v42_tile #(.DIM(32)) engine(.clk(clk), .rst(rst), .load_slot(load_slot),
        .load_valid(write_valid), .load_bank(banks), .load_addr(addresses), .load_data(payloads),
        .free_slot(free_slot), .cmd_valid(cmd_valid), .cmd_slot(cmd_slot), .cmd_ready(cmd_ready),
        .cmd_error(cmd_error), .cmd_k(cmd_k), .cmd_mode(cmd_mode), .cmd_block32(cmd_block32),
        .cmd_base(cmd_base), .out_ready(core_ready), .out_valid(core_valid), .out_col(core_col),
        .out_data(core_data), .mac_issue(core_issue), .row_enable(core_rows), .cycle_phase(core_phase));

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
                if (core_valid) begin
                    out_col <= core_col;
                    out_data <= core_data;
                end
            end
            mac_issue <= core_issue;
            row_enable <= core_rows;
            cycle_phase <= core_phase;
        end
    end
endmodule
