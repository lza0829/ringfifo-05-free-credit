`timescale 1ns/1ps

// 环队对拍台：水位 / 满空 / 剩余可写信用 同拍同票
// 钉死口径：
//   1) 未满时信用不得为零；满时信用必须为零；空时信用必须等于深度
//   2) 入队后信用降一，出队后信用升一，同拍读写后信用保持
//   3) 满写抑制沿与信用归零沿同拍；满态读出一拍后信用回升且满落
//   4) 浅(8)/中(16)/深(32) 每档至少三轮 满<->半满 往返；
//      满态附近断言每档累计至少五轮
//   5) 切档后旧档信用账不得串到新档
module tb_ring_fifo;
    reg clk = 0;
    reg rst_n = 0;
    reg [1:0] depth_sel = 0;
    reg wr_en = 0;
    reg [7:0] wr_data = 0;
    reg rd_en = 0;
    wire full, almost_full, empty, almost_empty;
    wire [7:0] rd_data;
    wire [5:0] level;
    wire [5:0] free_credit;

    always #5 clk = ~clk;

    ring_fifo_top dut (
        .clk(clk), .rst_n(rst_n), .depth_sel(depth_sel),
        .wr_en(wr_en), .wr_data(wr_data), .full(full), .almost_full(almost_full),
        .rd_en(rd_en), .rd_data(rd_data), .empty(empty), .almost_empty(almost_empty),
        .level(level), .free_credit(free_credit)
    );

    integer cycle;
    integer fail;
    integer i;
    integer depth;
    integer prev_sel;
    integer prev_full;
    integer prev_cr;
    integer prev_lvl;
    integer prev_reset;
    integer near_full_checks;
    integer round_count [0:2];
    integer near_by_depth [0:2];

    function integer depth_of(input integer sel);
        begin
            depth_of = (sel == 0) ? 8 : (sel == 1) ? 16 : 32;
        end
    endfunction

    task fail_one(input [255:0] msg);
        begin
            $display("FAIL %0s @%0d sel=%0d lvl=%0d cr=%0d full=%0d empty=%0d",
                msg, cycle, depth_sel, level, free_credit, full, empty);
            fail = fail + 1;
        end
    endtask

    // 每拍收口：先打票，再核信用四律与满沿同拍
    task tick;
        begin
            @(posedge clk);
            #1;
            cycle = cycle + 1;
            depth = depth_of(depth_sel);
            $display("ROW %0d sel=%0d wr=%0d wd=%02h rd=%0d rdv=%02h full=%0d empty=%0d af=%0d ae=%0d lvl=%0d cr=%0d rst=%0d",
                cycle, depth_sel, wr_en, wr_data, rd_en, rd_data, full, empty, almost_full, almost_empty, level, free_credit, rst_n);

            // 律一：水位 + 信用 = 该档深度（信用不得与满空无关）
            if ((level + free_credit) != depth) begin
                fail_one("credit-sum");
            end

            if (rst_n) begin
                // 律二：未满时信用不得为零；满时信用必须为零
                if (!full && (free_credit == 0)) fail_one("credit-zero-while-not-full");
                if (full && (free_credit != 0)) fail_one("credit-nonzero-while-full");
                if (empty && (free_credit != depth)) fail_one("credit-not-depth-while-empty");

                // 律三：满沿与信用归零沿同拍
                if (!prev_full && full) begin
                    if (free_credit != 0) fail_one("full-rise-credit-not-zero");
                    if (prev_cr != 1) fail_one("full-rise-prev-credit-not-one");
                end
                if (prev_full && !full) begin
                    if (free_credit == 0) fail_one("full-fall-credit-still-zero");
                    if (prev_cr != 0) fail_one("full-fall-prev-credit-not-zero");
                end

                // 律四：信用只随入队/出队单步走（跨档、复位后首拍不核）
                if ((depth_sel == prev_sel) && !prev_reset) begin
                    if (prev_full && full && wr_en && !rd_en) begin
                        if (free_credit != prev_cr) fail_one("full-write-credit-moved");
                    end else if (wr_en && !rd_en) begin
                        if (free_credit != prev_cr - 1) fail_one("enqueue-credit-not-minus-1");
                    end else if (!wr_en && rd_en && prev_lvl != 0) begin
                        if (free_credit != prev_cr + 1) fail_one("dequeue-credit-not-plus-1");
                    end else if (wr_en && rd_en && prev_lvl != 0) begin
                        if (free_credit != prev_cr) fail_one("concurrent-credit-moved");
                    end else if (!wr_en && !rd_en) begin
                        if (free_credit != prev_cr) fail_one("idle-credit-moved");
                    end
                end

                // 满态附近断言计数（满沿前两格与满态本身）
                if (level >= depth - 2) near_full_checks = near_full_checks + 1;
                if (level >= depth - 2) near_by_depth[depth_sel] = near_by_depth[depth_sel] + 1;
            end

            prev_sel = depth_sel;
            prev_full = full;
            prev_cr = free_credit;
            prev_lvl = level;
            prev_reset = !rst_n;
        end
    endtask

    task expect_level(input integer exp);
        begin
            if (level !== exp) begin
                $display("FAIL level got=%0d exp=%0d @%0d", level, exp, cycle);
                fail = fail + 1;
            end
        end
    endtask

    task expect_credit(input integer exp);
        begin
            if (free_credit !== exp) begin
                $display("FAIL credit got=%0d exp=%0d @%0d sel=%0d lvl=%0d",
                    free_credit, exp, cycle, depth_sel, level);
                fail = fail + 1;
            end
        end
    endtask

    task idle(input integer n);
        integer k;
        begin
            wr_en = 0; rd_en = 0;
            for (k = 0; k < n; k = k + 1) tick;
        end
    endtask

    task write_n(input integer n, input [7:0] base);
        integer k;
        begin
            for (k = 0; k < n; k = k + 1) begin
                wr_en = 1; rd_en = 0; wr_data = base + k[7:0]; tick;
            end
            wr_en = 0; tick;
        end
    endtask

    task read_n(input integer n);
        integer k;
        begin
            for (k = 0; k < n; k = k + 1) begin
                wr_en = 0; rd_en = 1; tick;
            end
            rd_en = 0; tick;
        end
    endtask

    // 按「还可写几格」投数：从当前水位起，恰好写 credit 笔必须撞满且信用归零；
    // 再多写一拍必须被抑制（水位/信用都不动）。这钉死「多写一拍撞满」与「提前归零少写」。
    task fill_by_credit;
        integer k;
        integer n;
        integer lvl_before;
        begin
            lvl_before = level;
            n = free_credit;
            if (level + n != depth_of(depth_sel)) fail_one("fill-credit-sum");
            for (k = 0; k < n; k = k + 1) begin
                wr_en = 1; rd_en = 0; wr_data = 8'hF0 + k[7:0]; tick;
            end
            wr_en = 0; tick;
            if (!full) fail_one("fill-by-credit-not-full");
            expect_level(depth_of(depth_sel));
            expect_credit(0);
            $display("FULLSNAP sel=%0d round=%0d lvl=%0d cr=%0d mode=credit from=%0d n=%0d",
                depth_sel, round_count[depth_sel] + 1, level, free_credit, lvl_before, n);
            // 多写一拍：满写抑制，水位与信用均不得动
            wr_en = 1; wr_data = 8'hEE; tick; wr_en = 0; tick;
            expect_level(depth_of(depth_sel));
            expect_credit(0);
        end
    endtask

    // 满态退到半满：读 depth/2 笔，核水位与信用
    task full_to_half;
        integer k;
        integer half;
        begin
            half = depth_of(depth_sel) / 2;
            for (k = 0; k < half; k = k + 1) begin
                wr_en = 0; rd_en = 1; tick;
            end
            rd_en = 0; tick;
            expect_level(half);
            expect_credit(half);
            $display("HALFSNAP sel=%0d round=%0d lvl=%0d cr=%0d",
                depth_sel, round_count[depth_sel] + 1, level, free_credit);
        end
    endtask

    initial begin
        cycle = 0;
        fail = 0;
        near_full_checks = 0;
        for (i = 0; i < 3; i = i + 1) begin
            round_count[i] = 0;
            near_by_depth[i] = 0;
        end
        prev_sel = 0; prev_full = 0; prev_cr = 8; prev_lvl = 0;
        prev_reset = 1;
        $display("BEGIN ringfifo tb");

        rst_n = 0;
        wr_en = 0; rd_en = 0; wr_data = 0; depth_sel = 0;
        repeat (3) tick;
        rst_n = 1;
        tick;
        expect_level(0);
        expect_credit(8);

        // 空读不得下水：信用保持等于深度
        rd_en = 1; tick; rd_en = 0; tick;
        expect_level(0);
        expect_credit(8);

        // 逐笔入队：每笔信用降一
        wr_en = 1; wr_data = 8'h10; tick;
        expect_credit(7);
        write_n(4, 8'h11);
        expect_level(5);
        expect_credit(3);

        // 逐笔出队：每笔信用升一
        rd_en = 1; tick; expect_credit(4);
        rd_en = 1; tick; expect_credit(5);
        rd_en = 0; tick;
        expect_level(3);
        expect_credit(5);

        // 同拍读写（未满）：水位与信用都保持
        wr_en = 1; rd_en = 1; wr_data = 8'h77; tick;
        wr_en = 0; rd_en = 0; tick;
        expect_level(3);
        expect_credit(5);

        // 填到满：末拍满沿与信用归零同拍
        write_n(5, 8'hA0);
        expect_level(8);
        expect_credit(0);
        if (!full) fail_one("not-full-after-fill");
        if (!almost_full) fail_one("almost-full-missing");

        // 满写抑制：信用与水位都不得动
        wr_en = 1; wr_data = 8'hFF; tick; wr_en = 0; tick;
        expect_level(8);
        expect_credit(0);

        // 满态同拍读写：信用保持为零
        wr_en = 1; rd_en = 1; wr_data = 8'h55; tick;
        wr_en = 0; rd_en = 0; tick;
        expect_level(8);
        expect_credit(0);
        if (!full) fail_one("not-full-after-concurrent");

        // 满态单读：下一拍满落，信用回升到一
        rd_en = 1; tick; rd_en = 0; tick;
        expect_level(7);
        expect_credit(1);
        if (full) fail_one("still-full-after-read");

        // 浅档三轮 满<->半满；填满按「还可写几格」投数，再多写一拍验抑制
        for (i = 0; i < 3; i = i + 1) begin
            fill_by_credit;
            full_to_half;
            round_count[0] = round_count[0] + 1;
        end

        // 中档：复位后三轮 满<->半满
        rst_n = 0; tick; rst_n = 1; tick;
        depth_sel = 1; idle(2);
        expect_level(0);
        expect_credit(16);
        for (i = 0; i < 3; i = i + 1) begin
            fill_by_credit;
            full_to_half;
            round_count[1] = round_count[1] + 1;
        end

        // 深档：复位后三轮 满<->半满
        rst_n = 0; tick; rst_n = 1; tick;
        depth_sel = 2; idle(2);
        expect_level(0);
        expect_credit(32);
        for (i = 0; i < 3; i = i + 1) begin
            fill_by_credit;
            full_to_half;
            round_count[2] = round_count[2] + 1;
        end

        // 切档隔离：旧档信用账不得串到新档
        rst_n = 0; tick; rst_n = 1; tick;
        depth_sel = 0; idle(2);
        write_n(3, 8'hC0);
        expect_level(3);
        expect_credit(5);
        depth_sel = 1; idle(2);
        expect_level(0);
        expect_credit(16);
        write_n(5, 8'hD0);
        expect_level(5);
        expect_credit(11);
        depth_sel = 0; idle(2);
        expect_level(3);
        expect_credit(5);
        depth_sel = 2; idle(2);
        expect_level(0);
        expect_credit(32);

        // 复位清零：信用回到满额
        rst_n = 0; tick; rst_n = 1; tick;
        idle(2);
        expect_credit(32);

        // 轮次与满态累计断言
        for (i = 0; i < 3; i = i + 1) begin
            $display("ROUNDS sel=%0d rounds=%0d near_full=%0d", i, round_count[i], near_by_depth[i]);
            if (round_count[i] < 3) fail_one("rounds-below-3");
            if (near_by_depth[i] < 5) fail_one("near-full-below-5");
        end
        if (near_full_checks < 15) fail_one("near-full-cum-below-15");

        if (fail == 0) $display("PASS all");
        else $display("FAIL count=%0d", fail);
        $display("END ringfifo tb");
        $finish;
    end

    // 看门狗：仿真不得悬挂
    initial begin
        #400000;
        $display("FAIL watchdog timeout");
        $display("FAIL count=1");
        $display("END ringfifo tb");
        $finish;
    end
endmodule
