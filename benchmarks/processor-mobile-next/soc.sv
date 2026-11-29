// The RV32I CPU and sensor DMA share the byte-enabled SRAM and its read port.
module mobile_sensor_soc #(parameter integer OFFLOAD = 1) (
    input wire clk, rst,
    output reg started, done,
    output reg [31:0] checksum,
    output wire fault,
    output wire retire
);
    wire fetch_en, mem_en;
    wire [31:0] fetch_addr, mem_addr, mem_wdata;
    wire [3:0] mem_we;
    wire [31:0] mem_rdata;
    reg [31:0] instr;
    reg [31:0] rom [0:511];
    reg [31:0] ram [0:511];
    initial $readmemh("firmware.hex", rom);

    wire in_rom = fetch_addr[31:11] == 0;
    wire in_ram = mem_addr[31:11] == 21'h20000;
    wire full_write = mem_we == 4'hf;
    wire read_word = mem_we == 0;
    wire start_access = mem_addr == 32'h20000000 && full_write;
    wire done_access = mem_addr == 32'h20000004 && full_write;
    wire base_access = OFFLOAD && mem_addr == 32'h20000010 && full_write;
    wire count_access = OFFLOAD && mem_addr == 32'h20000014 && full_write;
    wire command_access = OFFLOAD && mem_addr == 32'h20000018 && full_write;
    wire status_access = OFFLOAD && mem_addr == 32'h20000018 && read_word;
    wire digest_access = OFFLOAD && mem_addr == 32'h2000001c && read_word;
    wire running = !rst && !done && !fault;
    wire illegal_bus = mem_en && !(in_ram || start_access || done_access || base_access ||
                                   count_access || command_access || status_access || digest_access);
    reg bus_fault;
    wire cpu_fault;
    assign fault = bus_fault || cpu_fault;

    rv32_pipeline #(.STAGES(3)) cpu (
        .clk(clk), .rst(rst), .fetch_en(fetch_en), .fetch_addr(fetch_addr), .instr(instr),
        .mem_en(mem_en), .mem_we(mem_we), .mem_addr(mem_addr), .mem_wdata(mem_wdata),
        .mem_rdata(mem_rdata), .fault(cpu_fault), .retire(retire)
    );

    reg [31:0] ram_read_data, mmio_read_data;
    reg reading_mmio;
    wire [31:0] dma_status, dma_digest;
    wire [8:0] dma_read_address;
    wire dma_request, dma_feed_valid, dma_feed_last;
    wire cpu_sram = running && mem_en && in_ram;
    wire dma_grant = running && dma_request && !cpu_sram;
    wire [8:0] read_address = cpu_sram ? mem_addr[10:2] : dma_read_address;
    assign mem_rdata = reading_mmio ? mmio_read_data : ram_read_data;

    generate if (OFFLOAD) begin : peripheral
        sensor_dma dma (
            .clk(clk), .rst(rst),
            .config_base(running && mem_en && base_access),
            .config_count(running && mem_en && count_access),
            .command_start(running && mem_en && command_access && mem_wdata[0]),
            .write_data(mem_wdata), .status(dma_status), .digest(dma_digest),
            .read_request(dma_request), .read_grant(dma_grant), .read_address(dma_read_address),
            .read_data(ram_read_data), .feed_valid(dma_feed_valid), .feed_last(dma_feed_last)
        );
    end else begin : inactive
        assign dma_status = 0;
        assign dma_digest = 0;
        assign dma_request = 0;
        assign dma_read_address = 0;
        assign dma_feed_valid = 0;
        assign dma_feed_last = 0;
    end endgenerate

    always @(posedge clk) begin
        if (running && fetch_en)
            instr <= in_rom ? rom[fetch_addr[10:2]] : 32'd0;
        if ((cpu_sram && read_word) || dma_grant)
            ram_read_data <= ram[read_address];
        if (cpu_sram) begin
            for (integer i = 0; i < 4; i = i + 1)
                if (mem_we[i]) ram[mem_addr[10:2]][8*i +: 8] <= mem_wdata[8*i +: 8];
        end
        if (running && mem_en && read_word) begin
            reading_mmio <= status_access || digest_access;
            if (status_access || digest_access)
                mmio_read_data <= status_access ? dma_status : dma_digest;
        end
        if (rst) begin
            started <= 0;
            done <= 0;
            bus_fault <= 0;
            reading_mmio <= 0;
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
