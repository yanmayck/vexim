// Four-level, 4 KiB stage-1 address walk. Inputs are already canonicalized.
// This block classifies descriptors and checks AF. Its caller must enforce
// permissions, physical address size, and other architectural policy.
module arm64_walk (
    input wire clk, rst,
    input wire request_valid,
    output wire request_ready,
    input wire [47:0] va,
    input wire [35:0] root_page,
    output wire read_valid,
    input wire read_ready,
    output wire [47:0] read_address,
    input wire [63:0] read_data,
    input wire read_error,
    output wire result_valid,
    input wire result_ready,
    output reg [47:0] result_address,
    output reg [1:0] result_fault
);
    localparam [1:0] IDLE = 0, WALK = 1, RESULT = 2;
    localparam [1:0] OK = 0, TRANSLATION = 1, ACCESS_FLAG = 2, BUS = 3;
    reg [1:0] state, level;
    reg [47:0] saved_va;
    reg [35:0] current_page;
    reg [8:0] index;
    wire table_desc, leaf, af;
    wire [47:0] decoded_address;

    arm64_descriptor decode (
        .level(level), .entry(read_data), .va(saved_va), .table_desc(table_desc),
        .leaf(leaf), .af(af), .address(decoded_address)
    );

    always @* begin
        case (level)
            0: index = saved_va[47:39];
            1: index = saved_va[38:30];
            2: index = saved_va[29:21];
            default: index = saved_va[20:12];
        endcase
    end

    assign request_ready = !rst && state == IDLE;
    assign read_valid = !rst && state == WALK;
    assign read_address = {current_page, index, 3'b000};
    assign result_valid = !rst && state == RESULT;

    always @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
        end else begin
            case (state)
                IDLE: if (request_valid) begin
                    saved_va <= va;
                    current_page <= root_page;
                    level <= 0;
                    state <= WALK;
                end
                WALK: if (read_ready) begin
                    if (!read_error && table_desc) begin
                        current_page <= decoded_address[47:12];
                        level <= level + 1'b1;
                    end else begin
                        result_address <= !read_error && leaf && af ? decoded_address : 48'd0;
                        if (read_error)
                            result_fault <= BUS;
                        else if (!leaf)
                            result_fault <= TRANSLATION;
                        else
                            result_fault <= af ? OK : ACCESS_FLAG;
                        state <= RESULT;
                    end
                end
                RESULT: if (result_ready) state <= IDLE;
                default: state <= IDLE;
            endcase
        end
    end
endmodule
