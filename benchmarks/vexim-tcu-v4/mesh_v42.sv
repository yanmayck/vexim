// Two beats per A row or B column. Multicast to the ingress registers of
// both consumers. The tile holds launch until its selected upload drains.
module vexim_tcu_v42_mesh(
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
    input logic [3:0] out_ready,
    output logic [3:0] out_valid,
    output logic [3:0] out_col [4],
    output logic [511:0] out_data [4],
    output logic [3:0] mac_issue,
    output logic [7:0] forwarded,
    output logic [15:0] row_enable [4],
    output logic [1:0] cycle_phase [4]
);
    logic [3:0] tile_ready, error;
    logic [1:0] slots_free [4];
    assign cmd_ready = &tile_ready;
    assign load_ready = !rst && slots_free[0][load_slot] && slots_free[1][load_slot] &&
                               slots_free[2][load_slot] && slots_free[3][load_slot];
    assign cmd_error = |error;
    always_ff @(posedge clk)
        forwarded <= !rst && load_ready ? load_valid : 8'd0;
    for (genvar tile=0; tile<4; tile++) begin : tiles
        localparam int A = (tile/2)*2;
        localparam int B = 4+(tile%2)*2;
        logic [3:0] write_valid;
        logic [1:0] banks [4];
        logic [10:0] addresses [4];
        logic [127:0] payloads [4];
        for (genvar lane=0; lane<4; lane++) begin : receive
            localparam int SRC = lane < 2 ? A+lane : B+lane-2;
            assign write_valid[lane] = load_ready && load_valid[SRC];
            assign banks[lane] = load_bank[SRC];
            assign addresses[lane] = load_addr[SRC];
            assign payloads[lane] = load_data[SRC];
        end
`ifdef TCU4_REGISTERED_IO
        vexim_tcu_v42_tile_io
`else
        vexim_tcu_v42_tile
`endif
        engine(.clk(clk), .rst(rst), .load_slot(load_slot),
            .load_valid(write_valid), .load_bank(banks), .load_addr(addresses), .load_data(payloads),
            .free_slot(slots_free[tile]), .cmd_valid(cmd_valid && cmd_ready), .cmd_slot(cmd_slot),
            .cmd_ready(tile_ready[tile]), .cmd_error(error[tile]), .cmd_k(cmd_k), .cmd_mode(cmd_mode),
            .cmd_block32(cmd_block32), .cmd_base(cmd_base), .out_ready(out_ready[tile]),
            .out_valid(out_valid[tile]), .out_col(out_col[tile]), .out_data(out_data[tile]),
            .mac_issue(mac_issue[tile]), .row_enable(row_enable[tile]), .cycle_phase(cycle_phase[tile]));
    end
endmodule
