use std::env;
use std::fs;
use std::io::{self, BufWriter, Write};
use std::path::Path;

mod ffn_schedule;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Mode {
    Dense = 1,
    Sparse = 2,
}

struct Matrix {
    values: Vec<i8>,
    scales: Vec<i32>,
    selectors: Vec<[usize; 2]>,
    k: usize,
    block: usize,
}

// Test nearby power-of-two scales to avoid sacrificing a whole bit of
// resolution just to fit the largest value without clipping.
fn block_exponent(group: &[f64]) -> i32 {
    let peak = group.iter().fold(0.0_f64, |peak, &x| peak.max(x.abs()));
    if peak == 0.0 {
        return 0;
    }
    let upper = (peak / 7.0).log2().ceil().clamp(-127.0, 127.0) as i32;
    let loss = |exponent| {
        let step = 2.0_f64.powi(exponent);
        group
            .iter()
            .map(|&x| {
                let code = (x / step).round_ties_even().clamp(-7.0, 7.0);
                (x - code * step).powi(2)
            })
            .sum::<f64>()
    };
    ((upper - 2).max(-127)..=upper)
        .rev()
        .min_by(|&a, &b| loss(a).total_cmp(&loss(b)))
        .unwrap_or(upper)
}

impl Matrix {
    fn quantize(
        input: &[f64],
        lanes: usize,
        original_k: usize,
        k: usize,
        block: usize,
        prune: bool,
    ) -> Self {
        let mut values = vec![0; lanes * k];
        let mut scales = vec![0; lanes * k.div_ceil(block)];
        let mut selectors = vec![[0, 1]; lanes * (k / 4)];
        for lane in 0..lanes {
            let mut row = vec![0.0; k];
            row[..original_k].copy_from_slice(&input[lane * original_k..(lane + 1) * original_k]);
            if prune {
                for (index, group) in row.chunks_exact_mut(4).enumerate() {
                    let mut order = [0, 1, 2, 3];
                    order.sort_by(|&i, &j| group[j].abs().total_cmp(&group[i].abs()));
                    for &i in &order[2..] {
                        group[i] = 0.0;
                    }
                    let mut keep = [order[0], order[1]];
                    keep.sort();
                    selectors[lane * (k / 4) + index] = keep;
                }
            }
            for (index, group) in row.chunks(block).enumerate() {
                let exponent = block_exponent(group);
                scales[lane * k.div_ceil(block) + index] = exponent;
                for (j, &x) in group.iter().enumerate() {
                    values[lane * k + index * block + j] = (x * 2.0_f64.powi(-exponent))
                        .round_ties_even()
                        .clamp(-7.0, 7.0)
                        as i8;
                }
            }
        }
        Self {
            values,
            scales,
            selectors,
            k,
            block,
        }
    }

    // A = 16 * hi + centered_lo + 8. Each K block expands into two
    // blocks so the same dense dot engine can apply 2^4 to the high digit.
    fn split(input: &[f64], lanes: usize, original_k: usize, weights_high: Option<bool>) -> Self {
        let block = 16;
        let k = 2 * original_k.next_multiple_of(block);
        let block_count = k / block;
        let mut values = vec![0; lanes * k];
        let mut scales = vec![0; lanes * block_count];
        for lane in 0..lanes {
            for pos in 0..original_k {
                let x = input[lane * original_k + pos] as i8;
                let lo = (x & 15) - 8;
                let hi = x >> 4;
                let low_address = lane * k + (pos / block) * 2 * block + pos % block;
                if let Some(high) = weights_high {
                    let digit = if high { hi } else { lo };
                    values[low_address] = digit;
                    values[low_address + block] = digit;
                } else {
                    values[low_address] = lo;
                    values[low_address + block] = hi;
                    scales[lane * block_count + 2 * (pos / block) + 1] = 4;
                }
            }
        }
        Self {
            values,
            scales,
            selectors: Vec::new(),
            k,
            block,
        }
    }

    fn value(&self, lane: usize, pos: usize) -> i8 {
        self.values.get(lane * self.k + pos).copied().unwrap_or(0)
    }
    fn scale(&self, lane: usize, block: usize) -> i32 {
        self.scales
            .get(lane * self.k.div_ceil(self.block) + block)
            .copied()
            .unwrap_or(0)
    }
    fn select(&self, lane: usize, group: usize) -> [usize; 2] {
        self.selectors
            .get(lane * (self.k / 4) + group)
            .copied()
            .unwrap_or([0, 1])
    }
    fn scale_range(&self) -> (i32, i32) {
        let mut range = None;
        for (group, &exponent) in self.values.chunks(self.block).zip(&self.scales) {
            if group.iter().any(|&x| x != 0) {
                let (lo, hi) = range.unwrap_or((exponent, exponent));
                range = Some((exponent.min(lo), exponent.max(hi)));
            }
        }
        range.unwrap_or((0, 0))
    }
}

fn aligned(value: i32, shift: i32) -> i32 {
    if value == 0 {
        return 0;
    }
    if shift >= 31 {
        return if value > 0 { i32::MAX } else { i32::MIN };
    }
    if shift >= 0 {
        return (i64::from(value) << shift).clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32;
    }
    if shift <= -22 {
        return 0;
    }
    let divisor = 1 << -shift;
    let floor = value.div_euclid(divisor);
    let remainder = value.rem_euclid(divisor);
    floor + i32::from(remainder * 2 > divisor || (remainder * 2 == divisor && floor & 1 == 1))
}

fn nibble(lo: i8, hi: i8) -> u8 {
    (lo as u8 & 15) | ((hi as u8 & 15) << 4)
}

struct Beat {
    bank: u8,
    address: u16,
    data: [u8; 16],
}

fn stream(matrix: &Matrix, lane0: usize, mode: Mode, weights: bool) -> Vec<Beat> {
    let mut beats = Vec::new();
    let mut push = |bank, address: usize, data| {
        beats.push(Beat {
            bank,
            address: address as u16,
            data,
        })
    };
    let lanes = |f: &dyn Fn(usize) -> u8| std::array::from_fn(|lane| f(lane0 + lane));
    let k = matrix.k;
    match mode {
        Mode::Dense => {
            for i in 0..k / 2 {
                let (bank, addr) = if weights {
                    (2, i)
                } else {
                    ((i % 2) as u8, i / 2)
                };
                push(
                    bank,
                    addr,
                    lanes(&|lane| nibble(matrix.value(lane, 2 * i), matrix.value(lane, 2 * i + 1))),
                );
            }
        }
        Mode::Sparse if weights => {
            for group in 0..k / 4 {
                push(
                    2,
                    group,
                    lanes(&|lane| {
                        let [lo, hi] = matrix.select(lane, group);
                        nibble(
                            matrix.value(lane, 4 * group + lo),
                            matrix.value(lane, 4 * group + hi),
                        )
                    }),
                );
            }
            for pair in 0..k / 8 {
                let mut data = [0; 16];
                for (index, byte) in data.iter_mut().enumerate() {
                    let group = 2 * pair + index / 8;
                    let lane = lane0 + 2 * (index % 8);
                    let [a, b] = matrix.select(lane, group);
                    let [c, d] = matrix.select(lane + 1, group);
                    *byte = (a | b << 2 | c << 4 | d << 6) as u8;
                }
                push(3, pair, data);
            }
        }
        Mode::Sparse => {
            for group in 0..k / 4 {
                for bank in 0..2 {
                    let i = 4 * group + 2 * bank;
                    push(
                        bank as u8,
                        group,
                        lanes(&|lane| nibble(matrix.value(lane, i), matrix.value(lane, i + 1))),
                    );
                }
            }
        }
    }
    for index in 0..k / matrix.block {
        push(
            if weights { 3 } else { 0 },
            1024 + index,
            lanes(&|lane| (matrix.scale(lane, index) + 127) as u8),
        );
    }
    beats
}

fn read_input(path: &str, format: &str, count: usize) -> io::Result<Vec<f64>> {
    let raw = fs::read(path)?;
    let values: Vec<f64> = match format {
        "i8" if raw.len() == count => raw.iter().map(|&x| f64::from(x as i8)).collect(),
        "f32" if raw.len() == count * 4 => raw
            .chunks_exact(4)
            .map(|bytes| f64::from(f32::from_le_bytes(bytes.try_into().unwrap())))
            .collect(),
        _ => {
            return Err(io::Error::other(format!(
                "{path}: invalid format or file length"
            )))
        }
    };
    if values.iter().any(|x| !x.is_finite()) {
        return Err(io::Error::other(format!("{path}: non-finite input")));
    }
    Ok(values)
}

fn word(out: &mut impl Write, value: u32) -> io::Result<()> {
    out.write_all(&value.to_le_bytes())
}

const PREFETCH: u32 = 1;
const DMA_LOAD_ASYNC: u32 = 2;
const BARRIER: u32 = 3;
const EXEC: u32 = 4;
const RESIDENT_A: u32 = 1;
const RESIDENT_OUTPUT: u32 = 2;
const RESIDENT_B: u32 = 4;
const PIN_LOCAL_B: u32 = 8;
const WEIGHT_STATIONARY: u32 = 16;

fn plan_ffn(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let [m, d, h] = args else {
        return Err("usage: vexim-nn ffn-plan TOKENS MODEL_WIDTH HIDDEN_WIDTH".into());
    };
    let (m, d, h) = (
        m.parse::<usize>()?,
        d.parse::<usize>()?,
        h.parse::<usize>()?,
    );
    if !(1..=4096).contains(&m) || !(1..=2048).contains(&d) || !(1..=2048).contains(&h) {
        return Err("FFN tokens must be 1..4096 and dimensions must be 1..2048".into());
    }
    let rows = m.next_multiple_of(32);
    let packed_input = rows * d.next_multiple_of(16) * 9 / 16;
    let hidden_bytes = rows * h.next_multiple_of(32) * 4;
    let resident = packed_input + 2 * hidden_bytes;
    if resident > 288 * 1024 {
        return Err("FFN requires more than 288 KiB of resident L2 workspace".into());
    }
    println!(
        concat!(
            "{{\"shape\":[{},{},{}],\"input_bytes\":{},\"hidden_bytes\":{},",
            "\"resident_bytes\":{},\"stages\":[",
            "{{\"name\":\"up\",\"resident_a\":true,\"resident_output\":true}},",
            "{{\"name\":\"gate\",\"resident_a\":true,\"resident_output\":true}},",
            "{{\"name\":\"down\",\"resident_a\":true,\"resident_output\":false}}]}}",
        ),
        m, d, h, packed_input, hidden_bytes, resident
    );
    Ok(())
}

fn pack_f32(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let [rows, width, src, dst] = args else {
        return Err("usage: vexim-nn pack-f32 ROWS WIDTH INPUT OUTPUT".into());
    };
    let (rows, width) = (rows.parse::<usize>()?, width.parse::<usize>()?);
    if !(1..=4096).contains(&rows) || !(1..=2048).contains(&width) {
        return Err("packed activation requires 1..4096 rows and 1..2048 columns".into());
    }
    let input = read_input(src, "f32", rows * width)?;
    let block = 16;
    let q = Matrix::quantize(
        &input,
        rows,
        width,
        width.next_multiple_of(block),
        block,
        false,
    );
    let mut out = BufWriter::new(fs::File::create(dst)?);
    for (values, exponent) in q.values.chunks_exact(block).zip(q.scales) {
        let mut encoded = [0; 9];
        for (byte, pair) in encoded.iter_mut().zip(values.chunks_exact(2)) {
            *byte = nibble(pair[0], pair[1]);
        }
        encoded[8] = (exponent + 127) as u8;
        out.write_all(&encoded)?;
    }
    out.flush()?;
    Ok(())
}

fn write_stream(out: &mut impl Write, beats: &[Beat]) -> io::Result<()> {
    word(out, beats.len() as u32)?;
    for beat in beats {
        out.write_all(&beat.address.to_le_bytes())?;
        out.write_all(&[beat.bank])?;
        out.write_all(&beat.data)?;
    }
    Ok(())
}

fn write_panels(
    out: &mut impl Write,
    a: &Matrix,
    b: &Matrix,
    mode: Mode,
    m: usize,
    n: usize,
    residency: u32,
) -> io::Result<()> {
    // Two L2 slots with up to 288 KiB of packed operands each. Reducing the
    // panel for long K also keeps legacy padded inputs within that capacity.
    let panel = if a.k <= 1024 { 256 } else { 128 };
    let stationary = residency & WEIGHT_STATIONARY != 0;
    let pin_local_b = residency & PIN_LOCAL_B != 0;
    // A stripe is identical in every rectangular panel that uses it.
    let a_streams: Vec<_> = (0..m.next_multiple_of(32))
        .step_by(16)
        .map(|row| stream(a, row, mode, false))
        .collect();
    let b_streams: Vec<_> = (0..n.next_multiple_of(32))
        .step_by(16)
        .map(|col| stream(b, col, mode, true))
        .collect();
    let (panel_rows, panel_cols) = if stationary {
        let bytes_per_pair = a_streams[0].len() * 2 * 16;
        let weight_bytes = b_streams[0].len() * 2 * 16;
        let groups = ((288 * 1024 - weight_bytes) / bytes_per_pair).clamp(1, 16);
        (groups * 32, 32)
    } else {
        (panel, panel)
    };
    word(out, panel_rows as u32)?;
    if stationary {
        word(out, panel_cols as u32)?;
    }
    let mut slot = 0;
    let row_groups = m.div_ceil(panel_rows);
    let col_groups = n.div_ceil(panel_cols);
    let (outer_groups, inner_groups) = if stationary {
        (col_groups, row_groups)
    } else {
        (row_groups, col_groups)
    };
    for outer_group in 0..outer_groups {
        for inner_group in 0..inner_groups {
            let (row_group, col_group) = if stationary {
                (inner_group, outer_group)
            } else {
                (outer_group, inner_group)
            };
            let panel_row = row_group * panel_rows;
            let panel_col = col_group * panel_cols;
            let rows = (m - panel_row).min(panel_rows).next_multiple_of(32);
            let cols = (n - panel_col).min(panel_cols).next_multiple_of(32);
            word(out, PREFETCH)?;
            for row in (0..rows).step_by(16) {
                write_stream(out, &a_streams[(panel_row + row) / 16])?;
            }
            for col in (0..cols).step_by(16) {
                write_stream(out, &b_streams[(panel_col + col) / 16])?;
            }
            // Column-major issue lets both ping-pong slots reuse their B stripe
            // while the DMA streams successive A stripes across the panel.
            let (outer_limit, inner_limit) = if pin_local_b {
                (cols, rows)
            } else {
                (rows, cols)
            };
            for outer in (0..outer_limit).step_by(32) {
                for inner in (0..inner_limit).step_by(32) {
                    let (row, col) = if pin_local_b {
                        (inner, outer)
                    } else {
                        (outer, inner)
                    };
                    for value in [
                        DMA_LOAD_ASYNC,
                        slot,
                        row as u32,
                        col as u32,
                        BARRIER,
                        slot,
                        EXEC,
                        slot,
                    ] {
                        word(out, value)?;
                    }
                    slot ^= 1;
                }
            }
        }
    }
    Ok(())
}

fn write_reference(out: &mut impl Write, a: &Matrix, b: &Matrix, base: i32) -> io::Result<()> {
    const DOT_VALUES: usize = 16;
    let blocks = a.k / DOT_VALUES;
    let a_rows = a
        .values
        .chunks_exact(a.k)
        .zip(a.scales.chunks_exact(blocks));
    let b_columns = b
        .values
        .chunks_exact(b.k)
        .zip(b.scales.chunks_exact(blocks));
    for (a_values, a_scales) in a_rows {
        for (b_values, b_scales) in b_columns.clone() {
            let values = a_values
                .chunks_exact(DOT_VALUES)
                .zip(b_values.chunks_exact(DOT_VALUES));
            let mut sum = 0_i32;
            for ((lhs, rhs), (&a_scale, &b_scale)) in values.zip(a_scales.iter().zip(b_scales)) {
                let product = lhs
                    .iter()
                    .zip(rhs)
                    .map(|(&x, &y)| i32::from(x) * i32::from(y))
                    .sum();
                sum = sum.saturating_add(aligned(product, a_scale + b_scale - base));
            }
            word(out, sum as u32)?;
        }
    }
    Ok(())
}

fn run(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    match args.first().map(String::as_str) {
        Some("ffn-plan") => return plan_ffn(&args[1..]),
        Some("ffn-plan-v5") => {
            return ffn_schedule::write_plan(&args[1..], &mut io::stdout().lock(), false)
        }
        Some("ffn-plan-v51") => {
            return ffn_schedule::write_plan(&args[1..], &mut io::stdout().lock(), true)
        }
        Some("pack-f32") => return pack_f32(&args[1..]),
        _ => (),
    }
    let pipelined = args.first().is_some_and(|arg| arg == "--v42");
    let mut args = &args[usize::from(pipelined)..];
    let mut memory_flags = 0;
    while pipelined {
        let flag = match args.first().map(String::as_str) {
            Some("--resident-a") => RESIDENT_A,
            Some("--resident-output") => RESIDENT_OUTPUT,
            Some("--resident-b") => RESIDENT_B,
            Some("--pin-local-b") => PIN_LOCAL_B,
            Some("--weight-stationary") => PIN_LOCAL_B | WEIGHT_STATIONARY,
            _ => break,
        };
        memory_flags |= flag;
        args = &args[1..];
    }
    let [m, n, k, mode, block, format, a_path, b_path, output] = args else {
        return Err(
            "usage: vexim-nn [--v42 [--resident-a] [--resident-b] [--resident-output] [--pin-local-b|--weight-stationary]] M N K int8-lo|int8-hi|mx4|mx4-2:4 16 i8|f32 A B OUTPUT".into(),
        );
    };
    let (m, n, original_k, block) = (
        m.parse::<usize>()?,
        n.parse::<usize>()?,
        k.parse::<usize>()?,
        block.parse::<usize>()?,
    );
    if !(1..=4096).contains(&m)
        || !(1..=4096).contains(&n)
        || !(1..=2048).contains(&original_k)
        || block != 16
    {
        return Err("M/N must be 1..4096, K 1..2048, block 16".into());
    }
    let split = match mode.as_str() {
        "int8-lo" => Some(false),
        "int8-hi" => Some(true),
        _ => None,
    };
    if split.is_some() && (original_k > 1024 || format != "i8") {
        return Err("each split INT8 pass expects i8 input and K 1..1024".into());
    }
    let mode = match mode.as_str() {
        "int8-lo" | "int8-hi" | "mx4" => Mode::Dense,
        "mx4-2:4" => Mode::Sparse,
        _ => return Err("unknown execution mode".into()),
    };
    let a_input = read_input(a_path, format, m * original_k)?;
    let b_input = read_input(b_path, format, original_k * n)?;
    let mut transposed = vec![0.0; b_input.len()];
    for x in 0..original_k {
        for y in 0..n {
            transposed[y * original_k + x] = b_input[x * n + y];
        }
    }
    let (a, b) = if let Some(high) = split {
        (
            Matrix::split(&a_input, m, original_k, None),
            Matrix::split(&transposed, n, original_k, Some(high)),
        )
    } else {
        let k = original_k.next_multiple_of(block);
        (
            Matrix::quantize(&a_input, m, original_k, k, block, false),
            Matrix::quantize(&transposed, n, original_k, k, block, mode == Mode::Sparse),
        )
    };
    let k = a.k;
    let (a_lo, a_hi) = a.scale_range();
    let (b_lo, b_hi) = b.scale_range();
    let capacity_bits = (k * 64).next_power_of_two().ilog2() as i32;
    let base = if split.is_some() {
        0
    } else {
        (a_lo + b_lo).max(a_hi + b_hi + capacity_bits - 29)
    };
    let mut out = BufWriter::new(fs::File::create(Path::new(output))?);
    out.write_all(if memory_flags & WEIGHT_STATIONARY != 0 {
        b"VXM9"
    } else if memory_flags & PIN_LOCAL_B != 0 {
        b"VXM8"
    } else if memory_flags & RESIDENT_B != 0 {
        b"VXM7"
    } else if memory_flags != 0 {
        b"VXM6"
    } else if pipelined {
        b"VXM5"
    } else {
        b"VXM4"
    })?;
    for value in [
        m as u32,
        n as u32,
        original_k as u32,
        k as u32,
        mode as u32,
        block as u32,
        base as u32,
        (m.div_ceil(32) * n.div_ceil(32)) as u32,
    ] {
        word(&mut out, value)?;
    }
    if memory_flags != 0 {
        word(&mut out, memory_flags)?;
    }
    if pipelined {
        write_panels(&mut out, &a, &b, mode, m, n, memory_flags)?;
    } else {
        for row in (0..m).step_by(32) {
            for col in (0..n).step_by(32) {
                for (matrix, start, weights) in [
                    (&a, row, false),
                    (&a, row + 16, false),
                    (&b, col, true),
                    (&b, col + 16, true),
                ] {
                    write_stream(&mut out, &stream(matrix, start, mode, weights))?;
                }
            }
        }
    }
    write_reference(&mut out, &a, &b, base)?;
    out.flush()?;
    Ok(())
}

fn main() -> std::process::ExitCode {
    match run(&env::args().skip(1).collect::<Vec<_>>()) {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            std::process::ExitCode::FAILURE
        }
    }
}
