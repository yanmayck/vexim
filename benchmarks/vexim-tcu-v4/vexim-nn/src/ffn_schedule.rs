//! Static L2 residency and DMA order for the v5 SwiGLU reference harness.
use std::io::{self, Write};

const TILE_ROWS: usize = 32;
const SCALE_BLOCK: usize = 16;
const PANEL_BYTES: usize = 288 * 1024;
const DEFAULT_L2_BYTES: usize = 4 * 1024 * 1024;
const STREAM_L2_BYTES: usize = 5 * 1024 * 1024;
const MAX_CHUNK_ROWS: usize = 128;
const MAX_STREAM_CHUNK_ROWS: usize = 384;
const STREAM_FIFO_BYTES: usize = 2 * SCALE_BLOCK * TILE_ROWS * 4;

#[derive(Clone, Copy)]
struct Region {
    name: &'static str,
    offset: usize,
    bytes: usize,
}

impl Region {
    fn end(self) -> usize {
        self.offset + self.bytes
    }

    fn overlaps(self, other: Self) -> bool {
        self.offset < other.end() && other.offset < self.end()
    }

    fn write_json(self, out: &mut impl Write) -> io::Result<()> {
        write!(
            out,
            "{{\"name\":\"{}\",\"offset\":{},\"bytes\":{}}}",
            self.name, self.offset, self.bytes
        )
    }
}

struct LiveRegion {
    range: Region,
    first_step: usize,
    last_step: usize,
}

struct Layout {
    weights: [Region; 3],
    scratch: Vec<LiveRegion>,
}

impl Layout {
    fn new(
        rows: usize,
        d: usize,
        h: usize,
        weight_bytes_per_block: usize,
        streaming: bool,
    ) -> Self {
        let up_bytes =
            d.div_ceil(SCALE_BLOCK) * h.next_multiple_of(TILE_ROWS) * weight_bytes_per_block;
        let down_bytes =
            h.div_ceil(SCALE_BLOCK) * d.next_multiple_of(TILE_ROWS) * weight_bytes_per_block;
        let weights = [
            Region {
                name: "up",
                offset: 2 * PANEL_BYTES,
                bytes: up_bytes,
            },
            Region {
                name: "gate",
                offset: 2 * PANEL_BYTES + up_bytes,
                bytes: up_bytes,
            },
            Region {
                name: "down",
                offset: 2 * PANEL_BYTES + 2 * up_bytes,
                bytes: down_bytes,
            },
        ];
        let base = weights[2].end();
        let product_bytes = packed_bytes(rows, h);
        let activation_bytes = packed_bytes(rows, d);
        let hidden_i32_bytes = 4 * rows * h.next_multiple_of(TILE_ROWS);
        let output_i32_bytes = 4 * rows * d.next_multiple_of(TILE_ROWS);
        let activation_offset = base + product_bytes;
        let accumulator_offset = activation_offset + activation_bytes;
        let live = |name, offset, bytes, first_step, last_step| LiveRegion {
            range: Region {
                name,
                offset,
                bytes,
            },
            first_step,
            last_step,
        };
        let scratch = if streaming {
            let output_offset = accumulator_offset + hidden_i32_bytes;
            vec![
                live("activation", activation_offset, activation_bytes, 0, 2),
                live("up_i32", accumulator_offset, hidden_i32_bytes, 1, 3),
                live("product", base, product_bytes, 2, 4),
                live("packed_output", output_offset, activation_bytes, 4, 6),
                live(
                    "next_activation",
                    output_offset + activation_bytes,
                    activation_bytes,
                    0,
                    6,
                ),
                live(
                    "previous_output",
                    output_offset + 2 * activation_bytes,
                    activation_bytes,
                    0,
                    6,
                ),
                live(
                    "stream_fifo",
                    output_offset + 3 * activation_bytes,
                    STREAM_FIFO_BYTES,
                    2,
                    5,
                ),
            ]
        } else {
            vec![
                live("activation", activation_offset, activation_bytes, 0, 2),
                live("up_i32", accumulator_offset, hidden_i32_bytes, 1, 3),
                live(
                    "gate_i32",
                    accumulator_offset + hidden_i32_bytes,
                    hidden_i32_bytes,
                    2,
                    3,
                ),
                live("product", base, product_bytes, 3, 4),
                live("output_i32", accumulator_offset, output_i32_bytes, 4, 5),
                live("packed_output", activation_offset, activation_bytes, 5, 6),
            ]
        };
        Self { weights, scratch }
    }

    fn peak_bytes(&self) -> usize {
        self.scratch
            .iter()
            .map(|entry| entry.range.end())
            .max()
            .unwrap()
    }

    fn weights_bytes(&self) -> usize {
        self.weights.iter().map(|region| region.bytes).sum()
    }

    fn is_valid(&self, l2_bytes: usize) -> bool {
        self.peak_bytes() <= l2_bytes
            && self.scratch.iter().enumerate().all(|(index, a)| {
                a.range.offset >= self.weights[2].end()
                    && self.scratch[index + 1..].iter().all(|b| {
                        let live_together =
                            a.first_step <= b.last_step && b.first_step <= a.last_step;
                        !live_together || !a.range.overlaps(b.range)
                    })
            })
    }

    fn write_json(&self, out: &mut impl Write) -> io::Result<()> {
        write!(
            out,
            "{{\"peak_bytes\":{},\"weight_loads\":[",
            self.peak_bytes()
        )?;
        comma_separated(out, &self.weights, |out, region| region.write_json(out))?;
        write!(out, "],\"scratch\":[")?;
        comma_separated(out, &self.scratch, |out, entry| {
            write!(
                out,
                "{{\"first_step\":{},\"last_step\":{},\"range\":",
                entry.first_step, entry.last_step
            )?;
            entry.range.write_json(out)?;
            write!(out, "}}")
        })?;
        write!(out, "]}}")
    }
}

fn packed_bytes(rows: usize, width: usize) -> usize {
    rows * width.div_ceil(SCALE_BLOCK) * 9
}

fn comma_separated<W: Write, T>(
    out: &mut W,
    entries: &[T],
    mut write_entry: impl FnMut(&mut W, &T) -> io::Result<()>,
) -> io::Result<()> {
    for (index, entry) in entries.iter().enumerate() {
        if index != 0 {
            write!(out, ",")?;
        }
        write_entry(out, entry)?;
    }
    Ok(())
}

fn choose_chunk(
    tokens: usize,
    d: usize,
    h: usize,
    l2_bytes: usize,
    streaming: bool,
) -> Option<(usize, Layout, Layout)> {
    let max_rows = if streaming {
        MAX_STREAM_CHUNK_ROWS
    } else {
        MAX_CHUNK_ROWS
    };
    let groups = tokens.min(max_rows).div_ceil(TILE_ROWS);
    (1..=groups).rev().find_map(|groups| {
        let rows = groups * TILE_ROWS;
        let dense = Layout::new(rows, d, h, 9, streaming);
        let sparse = Layout::new(rows, d, h, 7, streaming);
        (dense.is_valid(l2_bytes) && sparse.is_valid(l2_bytes)).then_some((
            rows.min(tokens),
            dense,
            sparse,
        ))
    })
}

pub fn write_plan(
    args: &[String],
    out: &mut impl Write,
    streaming: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    let default_bytes = if streaming {
        STREAM_L2_BYTES
    } else {
        DEFAULT_L2_BYTES
    };
    let (shape, l2_bytes) = match args {
        [tokens, width, hidden] => ([tokens, width, hidden], default_bytes),
        [tokens, width, hidden, bytes] => ([tokens, width, hidden], bytes.parse::<usize>()?),
        _ => return Err(
            "usage: vexim-nn ffn-plan-v5|ffn-plan-v51 TOKENS MODEL_WIDTH HIDDEN_WIDTH [L2_BYTES]"
                .into(),
        ),
    };
    let [tokens, width, hidden] = shape;
    let (tokens, d, h) = (
        tokens.parse::<usize>()?,
        width.parse::<usize>()?,
        hidden.parse::<usize>()?,
    );
    if !(1..=4096).contains(&tokens) || !(1..=1024).contains(&d) || !(1..=1024).contains(&h) {
        return Err("v5 FFN requires 1..4096 tokens and widths of 1..1024".into());
    }
    let Some((chunk, dense, sparse)) = choose_chunk(tokens, d, h, l2_bytes, streaming) else {
        let minimum = Layout::new(TILE_ROWS, d, h, 9, streaming).peak_bytes();
        return Err(format!(
            "v5 FFN needs at least {minimum} L2 bytes for one tile row group, budget is {l2_bytes}"
        )
        .into());
    };
    let scratch_bytes = dense.peak_bytes() - dense.weights[2].end();
    write!(
        out,
        concat!(
        "{{\"shape\":[{},{},{}],\"chunk_tokens\":{},\"scratch_bytes\":{},",
        "\"dense_weight_bytes\":{},\"sparse_weight_bytes\":{},\"stages\":[",
        "{{\"name\":\"up\",\"resident_a\":true,\"resident_b\":true,\"resident_output\":true}},",
        "{{\"name\":\"gate\",\"resident_a\":true,\"resident_b\":true,\"resident_output\":true}},",
        "{{\"name\":\"down\",\"resident_a\":true,\"resident_b\":true,\"resident_output\":true}}],",
        "\"chunks\":["
    ),
        tokens,
        d,
        h,
        chunk,
        scratch_bytes,
        dense.weights_bytes(),
        sparse.weights_bytes()
    )?;
    for offset in (0..tokens).step_by(chunk) {
        if offset != 0 {
            write!(out, ",")?;
        }
        let rows = chunk.min(tokens - offset);
        write!(out, "{{\"row_offset\":{offset},\"rows\":{rows},\"padded_rows\":{},\"packed_input_bytes\":{},\"packed_output_bytes\":{}}}",
            rows.next_multiple_of(TILE_ROWS), packed_bytes(rows, d), packed_bytes(rows, d))?;
    }
    write!(
        out,
        concat!(
            "],\"l2\":{{\"capacity_bytes\":{},\"panel_slot_bytes\":{},\"panel_slots\":2,",
            "\"dense\":"
        ),
        l2_bytes, PANEL_BYTES
    )?;
    dense.write_json(out)?;
    write!(out, ",\"sparse\":")?;
    sparse.write_json(out)?;
    if streaming {
        write!(out, concat!(
            "}},\"stream_fifo_bytes\":{},\"chunk_schedule\":[",
            "{{\"step\":0,\"op\":\"prefetch_async\",\"next\":\"next_activation\",\"retire\":\"previous_output\"}},",
            "{{\"step\":1,\"op\":\"up\",\"from\":\"activation\",\"to\":\"up_i32\"}},",
            "{{\"step\":2,\"op\":\"gate_silu_multiply_pack_drain\",\"from\":[\"activation\",\"up_i32\"],\"to\":\"product\"}},",
            "{{\"step\":3,\"op\":\"barrier\",\"wait_for\":\"product\"}},",
            "{{\"step\":4,\"op\":\"down_pack_drain\",\"from\":\"product\",\"to\":\"packed_output\"}},",
            "{{\"step\":5,\"op\":\"barrier\",\"wait_for\":\"packed_output\"}},",
            "{{\"step\":6,\"op\":\"dma_store_output_async\",\"from\":\"packed_output\",\"to\":\"lpddr5\"}}]}}\n"
        ), STREAM_FIFO_BYTES)?;
        return Ok(());
    }
    write!(out, concat!(
        "}},\"chunk_schedule\":[",
        "{{\"step\":0,\"op\":\"dma_load_activation\",\"from\":\"lpddr5\",\"to\":\"activation\"}},",
        "{{\"step\":1,\"op\":\"up\",\"from\":\"activation\",\"to\":\"up_i32\"}},",
        "{{\"step\":2,\"op\":\"gate\",\"from\":\"activation\",\"to\":\"gate_i32\"}},",
        "{{\"step\":3,\"op\":\"silu_multiply_pack\",\"from\":[\"up_i32\",\"gate_i32\"],\"to\":\"product\"}},",
        "{{\"step\":4,\"op\":\"down\",\"from\":\"product\",\"to\":\"output_i32\"}},",
        "{{\"step\":5,\"op\":\"pack_output\",\"from\":\"output_i32\",\"to\":\"packed_output\"}},",
        "{{\"step\":6,\"op\":\"dma_store_output\",\"from\":\"packed_output\",\"to\":\"lpddr5\"}}]}}\n"
    ))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn layout_fits_reference_and_reuses_dead_ranges() {
        let (chunk, dense, sparse) =
            choose_chunk(1024, 1024, 1024, DEFAULT_L2_BYTES, false).unwrap();
        assert_eq!(chunk, 128);
        assert_eq!(dense.weights_bytes(), 1_769_472);
        assert_eq!(sparse.weights_bytes(), 1_376_256);
        assert_eq!(dense.peak_bytes() - dense.weights[2].end(), 1_196_032);
        assert_eq!(dense.scratch[1].range.offset, dense.scratch[4].range.offset);
        assert_eq!(dense.scratch[0].range.offset, dense.scratch[5].range.offset);
    }

    #[test]
    fn budget_reduces_chunks_and_detects_impossible_layout() {
        let minimum = Layout::new(TILE_ROWS, 1024, 1024, 9, false).peak_bytes();
        assert!(choose_chunk(1024, 1024, 1024, minimum - 1, false).is_none());
        let (chunk, _, _) = choose_chunk(1024, 1024, 1024, minimum, false).unwrap();
        assert_eq!(chunk, TILE_ROWS);
        let (tail, dense, _) = choose_chunk(17, 1023, 65, DEFAULT_L2_BYTES, false).unwrap();
        assert_eq!(tail, 17);
        assert_eq!(dense.scratch[0].range.bytes, packed_bytes(TILE_ROWS, 1023));
    }

    #[test]
    fn streaming_layout_has_distinct_dma_slots_and_no_full_gate_tensor() {
        let (chunk, dense, sparse) = choose_chunk(4096, 1024, 1024, STREAM_L2_BYTES, true).unwrap();
        assert_eq!(chunk, MAX_STREAM_CHUNK_ROWS);
        for layout in [dense, sparse] {
            assert!(layout.is_valid(STREAM_L2_BYTES));
            assert!(!layout
                .scratch
                .iter()
                .any(|region| region.range.name == "gate_i32"));
            assert_eq!(
                layout.scratch.last().unwrap().range.bytes,
                STREAM_FIFO_BYTES
            );
        }
    }
}
