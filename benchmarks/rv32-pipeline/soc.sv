// Synchronous 2 KiB instruction ROM, 2 KiB byte-enabled data RAM, and mailbox.
module pipeline_soc #(parameter integer STAGES = 2) (
    input wire clk, rst,
    output reg started, done,
    output reg [31:0] checksum,
    output wire fault,
    output wire retire
);
    wire fetch_en, mem_en;
    wire [31:0] fetch_addr, mem_addr, mem_wdata;
    wire [3:0] mem_we;
    reg [31:0] instr, mem_rdata;
    reg [31:0] rom [0:511];
    reg [31:0] ram [0:511];
    initial $readmemh("firmware.hex", rom);

    wire in_rom = fetch_addr[31:11] == 0;
    wire in_ram = mem_addr[31:11] == 21'h20000;
    wire start_access = mem_addr == 32'h20000000 && mem_we == 4'hf;
    wire done_access = mem_addr == 32'h20000004 && mem_we == 4'hf;
    wire running = !rst && !done && !fault;
    wire illegal_bus = mem_en && !(in_ram || start_access || done_access);
    reg bus_fault;
    wire cpu_fault;
    assign fault = bus_fault || cpu_fault;

    rv32_pipeline #(.STAGES(STAGES)) cpu (
        .clk(clk), .rst(rst), .fetch_en(fetch_en), .fetch_addr(fetch_addr), .instr(instr),
        .mem_en(mem_en), .mem_we(mem_we), .mem_addr(mem_addr), .mem_wdata(mem_wdata),
        .mem_rdata(mem_rdata), .fault(cpu_fault), .retire(retire)
    );

    always @(posedge clk) begin
        if (running && fetch_en)
            instr <= in_rom ? rom[fetch_addr[10:2]] : 32'd0;
        if (running && mem_en && in_ram) begin
            if (mem_we == 0) mem_rdata <= ram[mem_addr[10:2]];
            for (integer i = 0; i < 4; i = i + 1)
                if (mem_we[i]) ram[mem_addr[10:2]][8*i +: 8] <= mem_wdata[8*i +: 8];
        end
        if (rst) begin
            started <= 0;
            done <= 0;
            bus_fault <= 0;
        end else if (running && mem_en) begin
            if (illegal_bus) bus_fault <= 1;
            if (start_access) started <= 1;
            if (done_access) begin
                checksum <= mem_wdata;
                done <= 1;
            end
        end
    end
endmodule
