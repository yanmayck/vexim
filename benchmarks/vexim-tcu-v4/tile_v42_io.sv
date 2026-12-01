module vexim_tcu_v42_tile_io(
    input logic clk, rst,
    input logic load_slot,
    input logic [3:0] load_valid,
    input logic [1:0] load_bank [4],
    input logic [10:0] load_addr [4],
    input logic [127:0] load_data [4],
    output logic [1:0] free_slot,
    input logic cmd_valid, cmd_slot,
    output logic cmd_ready, cmd_error,
    input logic [11:0] cmd_k,
    input logic [1:0] cmd_mode,
    input logic cmd_block32,
    input logic signed [9:0] cmd_base,
    input logic out_ready,
    output logic out_valid,
    output logic [3:0] out_col,
    output logic [511:0] out_data,
    output logic mac_issue,
    output logic [15:0] row_enable,
    output logic [1:0] cycle_phase
);
    logic core_valid, core_issue;
    logic [3:0] core_col;
    logic [511:0] core_data;
    logic [15:0] core_rows;
    logic [1:0] core_phase;
    wire core_ready = !out_valid || out_ready;

    vexim_tcu_v42_tile tile(.clk(clk), .rst(rst), .load_slot(load_slot),
        .load_valid(load_valid), .load_bank(load_bank), .load_addr(load_addr),
        .load_data(load_data), .free_slot(free_slot), .cmd_valid(cmd_valid),
        .cmd_slot(cmd_slot), .cmd_ready(cmd_ready), .cmd_error(cmd_error),
        .cmd_k(cmd_k), .cmd_mode(cmd_mode), .cmd_block32(cmd_block32), .cmd_base(cmd_base),
        .out_ready(core_ready), .out_valid(core_valid), .out_col(core_col), .out_data(core_data),
        .mac_issue(core_issue), .row_enable(core_rows), .cycle_phase(core_phase));

    // Sustain a beat per cycle after the first one and hold its payload while stalled.
    always_ff @(posedge clk) begin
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
