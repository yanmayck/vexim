// Simulate the application-class RV64 CVA6 profile against deterministic AXI memory.
`include "axi_types.svh"

module tb;
    localparam config_pkg::cva6_cfg_t Cfg = build_config_pkg::build_config(cva6_config_pkg::cva6_cfg);
    typedef `AXI_AR_CHAN_T(Cfg) axi_ar_chan_t;
    typedef `AXI_AW_CHAN_T(Cfg) axi_aw_chan_t;
    typedef `AXI_W_CHAN_T(Cfg) axi_w_chan_t;
    typedef `AXI_B_CHAN_T(Cfg) axi_b_chan_t;
    typedef `AXI_R_CHAN_T(Cfg) axi_r_chan_t;
    typedef `AXI_REQ_T(Cfg) req_t;
    typedef `AXI_RSP_T(Cfg) rsp_t;
    localparam logic [63:0] Boot = 64'h8000_0000;
    localparam logic [63:0] Mailbox = 64'h1000_0000;

    logic clk = 0;
    always #5 clk = !clk;
    logic rst_n = 0;
    req_t request;
    rsp_t response;
    cva6_example_axi cpu (
        .clk_i(clk), .rst_ni(rst_n), .boot_addr_i(Cfg.VLEN'(Boot)),
        .hart_id_i('0), .irq_i('0), .ipi_i(1'b0), .time_irq_i(1'b0),
        .debug_req_i(1'b0), .rvfi_probes_o(), .cvxif_req_o(), .cvxif_resp_i('0),
        .noc_req_o(request), .noc_resp_i(response), .dcls_alarm_o()
    );

    logic [63:0] memory [0:131071];
    axi_ar_chan_t pending_reads [16];
    int due [16];
    logic [4:0] read_head = 0, read_tail = 0;
    wire [4:0] depth = read_tail - read_head;
    wire [3:0] head = read_head[3:0], tail = read_tail[3:0];
    logic sending_read = 0;
    axi_r_chan_t read_beat;

    axi_aw_chan_t pending_write;
    logic write_active = 0, write_result = 0;
    axi_b_chan_t write_ack;

    int latency = 8;
    int cycle = 0, start_at = -1;
    int reads = 0, peak_reads = 0;
    logic [63:0] retired = 0;
    string firmware;
    bit trace_bus;
    initial begin
        if (!$value$plusargs("firmware=%s", firmware)) $fatal(1, "missing firmware path");
        if ($value$plusargs("latency=%d", latency) && latency < 1) $fatal(1, "invalid latency");
        trace_bus = $test$plusargs("axi_trace");
        $readmemh(firmware, memory);
        repeat (5) @(negedge clk);
        rst_n = 1;
    end

    function automatic bit valid_ram(input logic [63:0] addr);
        return addr >= Boot && addr < Boot + 64'h0010_0000;
    endfunction

    function automatic int ram_word(input logic [63:0] addr);
        return int'((addr - Boot) >> 3);
    endfunction

    always_comb begin
        response = '0;
        response.ar_ready = depth < 16;
        response.r_valid = sending_read;
        response.r = read_beat;
        response.aw_ready = !write_active && !write_result;
        response.w_ready = write_active;
        response.b_valid = write_result;
        response.b = write_ack;
    end

    always @(posedge clk) begin
        if (rst_n) begin
            cycle <= cycle + 1;
            if (cycle == 500000) $fatal(1, "timeout, start=%d AR=%d rdepth=%d AW=%b", start_at, reads, depth, write_active);

            if (trace_bus) begin
                if (request.ar_valid && response.ar_ready)
                    $display("AXI %0d AR %h", cycle, request.ar);
                if (response.r_valid && request.r_ready)
                    $display("AXI %0d R %h", cycle, response.r);
                if (request.aw_valid && response.aw_ready)
                    $display("AXI %0d AW %h", cycle, request.aw);
                if (request.w_valid && response.w_ready)
                    $display("AXI %0d W %h", cycle, request.w);
                if (response.b_valid && request.b_ready)
                    $display("AXI %0d B %h", cycle, response.b);
            end

            if (request.ar_valid && response.ar_ready) begin
                if (!valid_ram(request.ar.addr) || request.ar.burst != axi_pkg::BURST_INCR ||
                    request.ar.size > 3 || request.ar.lock)
                    $fatal(1, "unsupported read at %h", request.ar.addr);
                pending_reads[tail] <= request.ar;
                due[tail] <= cycle + latency;
                read_tail <= read_tail + 1'b1;
                if (start_at >= 0) begin
                    reads <= reads + 1;
                    if (int'(depth) + 1 > peak_reads) peak_reads <= int'(depth) + 1;
                end
            end
            if (sending_read && request.r_ready) sending_read <= 0;
            if (!sending_read && depth != 0 && due[head] <= cycle) begin
                if (!valid_ram(pending_reads[head].addr)) $fatal(1, "read escaped memory");
                sending_read <= 1;
                read_beat <= '{id: pending_reads[head].id,
                               data: memory[ram_word(pending_reads[head].addr)],
                               resp: axi_pkg::RESP_OKAY,
                               last: pending_reads[head].len == 0,
                               user: '0};
                if (pending_reads[head].len == 0) begin
                    read_head <= read_head + 1'b1;
                end else begin
                    pending_reads[head].addr <= pending_reads[head].addr + (64'd1 << pending_reads[head].size);
                    pending_reads[head].len <= pending_reads[head].len - 1'b1;
                end
            end

            if (request.aw_valid && response.aw_ready) begin
                if (request.aw.burst != axi_pkg::BURST_INCR || request.aw.size > 3 ||
                    request.aw.atop != 0 || request.aw.lock)
                    $fatal(1, "unsupported write at %h", request.aw.addr);
                pending_write <= request.aw;
                write_active <= 1;
            end
            if (request.w_valid && response.w_ready) begin
                if (valid_ram(pending_write.addr)) begin
                    for (int b = 0; b < 8; b++)
                        if (request.w.strb[b])
                            memory[ram_word(pending_write.addr)][b*8 +: 8] <= request.w.data[b*8 +: 8];
                end else begin
                    if (request.w.strb != 8'hff || pending_write.len != 0 || pending_write.size != 3)
                        $fatal(1, "invalid mailbox write");
                    case (pending_write.addr)
                        Mailbox: begin
                            start_at <= cycle;
                            $display("START cycle=%0d", cycle);
                        end
                        Mailbox + 8: retired <= request.w.data;
                        Mailbox + 16: begin
                            if (start_at < 0 || retired == 0) $fatal(1, "incomplete measurement");
                            $display("RESULT %08h %0d %0d %0d %0d",
                                     request.w.data[31:0], cycle - start_at, retired, reads, peak_reads);
                            $finish;
                        end
                        Mailbox + 24: $fatal(1, "firmware trapped: mcause=%h", request.w.data);
                        default: $fatal(1, "unmapped write at %h", pending_write.addr);
                    endcase
                end
                if (request.w.last != (pending_write.len == 0)) $fatal(1, "malformed write burst");
                if (pending_write.len == 0) begin
                    write_active <= 0;
                    write_result <= 1;
                    write_ack <= '{id: pending_write.id, resp: axi_pkg::RESP_OKAY, user: '0};
                end else begin
                    pending_write.addr <= pending_write.addr + (64'd1 << pending_write.size);
                    pending_write.len <= pending_write.len - 1'b1;
                end
            end
            if (write_result && request.b_ready) write_result <= 0;
        end
    end
endmodule
