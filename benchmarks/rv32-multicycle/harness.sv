// Common timing wrapper. Serial stimulus exposes the core on a small package.
module harness #(parameter integer WIDTH = 4) (
    input wire clk, rst, serial_in,
    output reg serial_out
);
    reg [65:0] stimulus;
    wire [31:0] pc, address, wdata, retired_data;
    wire [4:0] rd;
    wire fetch, request, store, retired, fault;

    always @(posedge clk) begin
        stimulus <= {stimulus[64:0], serial_in};
        serial_out <= ^{pc, address, wdata, retired_data, rd, fetch, request, store, retired, fault};
    end

    rv32_multicycle #(.WIDTH(WIDTH)) core (
        .clk(clk), .rst(rst), .pc(pc),
        .instr_valid(fetch), .instr_ready(stimulus[65]), .instr(stimulus[63:32]),
        .mem_valid(request), .mem_write(store), .mem_addr(address), .mem_wdata(wdata),
        .mem_ready(stimulus[64]), .mem_rdata(stimulus[31:0]),
        .retire(retired), .retire_illegal(fault), .retire_rd(rd), .retire_data(retired_data)
    );
endmodule
