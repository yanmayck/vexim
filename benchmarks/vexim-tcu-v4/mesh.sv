// Each accepted upload goes to its edge tile and, one clock later, to
// its neighbour. Command launch waits until all four local hops drain.
module vexim_tcu_v4_mesh(
    input logic clk, rst,
    input logic [3:0] load_valid,
    input logic [1:0] load_bank [4],
    input logic [10:0] load_addr [4],
    input logic [127:0] load_data [4],
    output logic load_ready,
    input logic cmd_valid, output logic cmd_ready, cmd_error,
    input logic [11:0] cmd_k,
    input logic [1:0] cmd_mode,
    input logic cmd_block32,
    input logic signed [9:0] cmd_base,
    input logic [3:0] out_ready,
    output logic [3:0] out_valid,
    output logic [3:0] out_col [4],
    output logic [511:0] out_data [4],
    output logic [3:0] mac_issue, forwarded,
    output logic [15:0] row_enable [4]
`ifdef TCU4_PROFILE
    , output logic [1:0] cycle_phase [4]
`endif
);
    logic [3:0] tile_ready, error;
    logic [3:0] hop;
    logic [1:0] peer_bank [4];
    logic [10:0] peer_addr [4];
    logic [127:0] peer_data [4];
    assign cmd_ready = (&tile_ready) && !(|hop) && !(|load_valid);
    assign load_ready = (&tile_ready) && !cmd_valid;
    assign cmd_error = |error;
    assign forwarded = hop;
    for (genvar i=0; i<4; i++) begin : links
        always_ff @(posedge clk) begin
            hop[i] <= !rst && load_ready && load_valid[i];
            if (load_ready && load_valid[i]) begin
                peer_bank[i] <= load_bank[i];
                peer_addr[i] <= load_addr[i];
                peer_data[i] <= load_data[i];
            end
        end
    end
    for (genvar i=0; i<4; i++) begin : tiles
        localparam int Row = i/2;
        localparam int Col = i%2;
        localparam int B = Col+2;
        wire a_valid = Col==0 ? load_valid[Row] && load_ready : hop[Row];
        wire b_valid = Row==0 ? load_valid[B] && load_ready : hop[B];
        wire [1:0] a_bank = Col==0 ? load_bank[Row] : peer_bank[Row];
        wire [1:0] b_bank = Row==0 ? load_bank[B] : peer_bank[B];
        wire [10:0] a_address = Col==0 ? load_addr[Row] : peer_addr[Row];
        wire [10:0] b_address = Row==0 ? load_addr[B] : peer_addr[B];
        wire [127:0] a_bits = Col==0 ? load_data[Row] : peer_data[Row];
        wire [127:0] b_bits = Row==0 ? load_data[B] : peer_data[B];
        logic [3:0] write_bank;
        logic [10:0] address [4];
        logic [127:0] bits_to_write [4];
        for (genvar j=0; j<4; j++) begin : sinks
            assign write_bank[j] = j<2 ? a_valid && a_bank==2'(j) : b_valid && b_bank==2'(j);
            assign address[j] = j<2 ? a_address : b_address;
            assign bits_to_write[j] = j<2 ? a_bits : b_bits;
        end
        vexim_tcu_v4_tile tile(.clk(clk), .rst(rst), .load_valid(write_bank),
            .load_addr(address), .load_data(bits_to_write), .cmd_valid(cmd_valid && cmd_ready),
            .cmd_ready(tile_ready[i]), .cmd_error(error[i]), .cmd_k(cmd_k), .cmd_mode(cmd_mode),
            .cmd_block32(cmd_block32), .cmd_base(cmd_base), .out_ready(out_ready[i]),
            .out_valid(out_valid[i]), .out_col(out_col[i]), .out_data(out_data[i]),
            .mac_issue(mac_issue[i]), .row_enable(row_enable[i])
`ifdef TCU4_PROFILE
            , .cycle_phase(cycle_phase[i])
`endif
        );
    end
endmodule
