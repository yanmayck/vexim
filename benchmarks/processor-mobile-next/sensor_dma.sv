// Fetches a bounded frame from SRAM using the CPU-priority data port.
module sensor_dma (
    input wire clk, rst,
    input wire config_base, config_count, command_start,
    input wire [31:0] write_data,
    output wire [31:0] status, digest,
    output wire read_request,
    input wire read_grant,
    output reg [8:0] read_address,
    input wire [31:0] read_data,
    output reg feed_valid,
    output reg feed_last
);
    reg [31:0] frame_base, frame_count;
    reg [8:0] remaining;
    reg busy, finished, invalid;
    wire [9:0] frame_end = {1'b0, frame_base[10:2]} + {1'b0, frame_count[8:0]};
    wire frame_valid = frame_base[31:11] == 21'h20000 && frame_base[1:0] == 0 &&
                       frame_count >= 1 && frame_count <= 256 && frame_end <= 512;
    wire start_frame = command_start && !busy && frame_valid;
    wire window_done;
    assign read_request = busy && remaining != 0;
    assign status = {29'd0, invalid, finished, busy};

    sensor_window window_unit (
        .clk(clk), .clear_frame(rst || start_frame),
        .sample_valid(feed_valid), .sample_last(feed_last), .sample(read_data[9:0]),
        .done(window_done), .digest(digest)
    );

    always @(posedge clk) begin
        if (rst) begin
            frame_base <= 0;
            frame_count <= 0;
            remaining <= 0;
            busy <= 0;
            finished <= 0;
            invalid <= 0;
            feed_valid <= 0;
            feed_last <= 0;
        end else begin
            feed_valid <= read_grant;
            feed_last <= read_grant && remaining == 1;
            if (!busy) begin
                if (config_base) frame_base <= write_data;
                if (config_count) frame_count <= write_data;
                if (command_start) begin
                    busy <= frame_valid;
                    finished <= 0;
                    invalid <= !frame_valid;
                    remaining <= frame_count[8:0];
                    read_address <= frame_base[10:2];
                end
            end
            if (read_grant) begin
                remaining <= remaining - 1'b1;
                read_address <= read_address + 1'b1;
            end
            if (window_done) begin
                busy <= 0;
                finished <= 1;
            end
        end
    end
endmodule
