// Timing wrapper only. The TCU instance is the generated Vexim RTL.
module timing_top(input clk, rst, serial_in, output reg serial_out);
    reg [278:0] in;
    always @(posedge clk) in <= {in[277:0], serial_in};

    wire busy, done, load_ready, sys_ready, read_valid, response_ready, write_valid;
    wire [23:0] read_addr;
    wire [30:0] write_addr;
    wire [63:0] write_lo, write_hi, total, active, read_bytes, write_bytes;

    vexim_tcu_top dut (
        .clk(clk), .rst(rst), .begin_job(in[0]),
        .load_cmd(in[32:1]), .sys_cmd(in[64:33]), .vec_cmd(in[96:65]), .store_cmd(in[128:97]),
        .config_valid(in[129]), .config_index(in[133:130]), .config_bias(in[165:134]),
        .dma_rd_ready(in[166]), .dma_rsp_valid(in[167]),
        .dma_rsp_lo(response_lo), .dma_rsp_hi(response_hi), .dma_wr_ready(in[168]),
        .busy(busy), .done(done), .load_ready(load_ready), .sys_ready(sys_ready),
        .dma_rd_valid(read_valid), .dma_rd_address(read_addr), .dma_rsp_ready(response_ready),
        .dma_wr_valid(write_valid), .dma_wr_address(write_addr), .dma_wr_lo(write_lo),
        .dma_wr_hi(write_hi), .pmu_total_cycles(total), .pmu_mac_active_cycles(active),
        .pmu_dma_read_bytes(read_bytes), .pmu_dma_write_bytes(write_bytes)
    );
    reg [127:0] response_payload;
    wire [63:0] response_lo = response_payload[63:0];
    wire [63:0] response_hi = response_payload[127:64];
    always @(posedge clk) response_payload <= {response_payload[126:0], in[278]};
    wire [447:0] observe = {busy, done, load_ready, sys_ready, read_valid, response_ready,
                            write_valid, read_addr, write_addr, write_lo, write_hi,
                            total, active, read_bytes, write_bytes, 2'b0};
    reg [447:0] capture;
    reg [55:0] reduced;
    always @(posedge clk) begin
        capture <= observe;
        serial_out <= ^reduced;
    end
    for (genvar i = 0; i < 56; i = i + 1) begin : fold
        always @(posedge clk) reduced[i] <= ^capture[8*i +: 8];
    end
endmodule
