use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
type Beat = [u8; 16];

#[derive(Clone)]
struct Tensor {
    address: u32,
    rows: usize,
    cols: usize,
    reference: Vec<i8>,
}

impl Tensor {
    fn stride(&self) -> usize {
        self.cols.next_multiple_of(32)
    }

    fn words(&self) -> [u32; 3] {
        [self.address, self.rows as u32, self.cols as u32]
    }

    fn get(&self, row: usize, col: usize) -> i8 {
        self.reference[row * self.cols + col]
    }
}

struct Program {
    arena: Vec<Beat>,
    tensors: BTreeMap<String, Tensor>,
    checked: Vec<String>,
    outputs: BTreeSet<String>,
    stages: Vec<Vec<u32>>,
}

impl Program {
    fn alloc(&mut self, count: usize) -> Result<u32> {
        let base = self.arena.len();
        // Bound the simulator image and keep all beat addresses in range.
        if count > (1 << 24) - base {
            return Err("DMA image exceeds 256 MiB".into());
        }
        self.arena.resize(base + count, [0; 16]);
        Ok(base as u32)
    }

    fn reserve(
        &mut self,
        name: &str,
        rows: usize,
        cols: usize,
        reference: Vec<i8>,
    ) -> Result<Tensor> {
        if self.tensors.contains_key(name) {
            return Err(format!("duplicate tensor {name}").into());
        }
        let address = self.alloc(rows.div_ceil(32) * 2 * cols.next_multiple_of(32))?;
        let tensor = Tensor {
            address,
            rows,
            cols,
            reference,
        };
        self.tensors.insert(name.into(), tensor.clone());
        self.checked.push(name.into());
        Ok(tensor)
    }

    fn lookup(&self, name: &str) -> Result<&Tensor> {
        self.tensors
            .get(name)
            .ok_or_else(|| format!("unknown tensor {name}").into())
    }

    fn input(&mut self, name: &str, rows: usize, cols: usize, data: Vec<i8>) -> Result<()> {
        if data.len() != rows * cols {
            return Err(format!("input {name} needs {} bytes", rows * cols).into());
        }
        let tensor = self.reserve(name, rows, cols, data)?;
        for r in 0..rows {
            for c in 0..cols {
                self.arena[tensor.address as usize + (r / 16) * tensor.stride() + c][r % 16] =
                    tensor.get(r, c) as u8;
            }
        }
        Ok(())
    }

    fn linear(&mut self, fields: Linear) -> Result<()> {
        let src = self.lookup(&fields.input)?.clone();
        let k = src.cols;
        let padded_k = k.next_multiple_of(4);
        let cols = fields.cols;
        if padded_k > 4096 || fields.weights.len() != k * cols || fields.bias.len() != cols {
            return Err("linear dimensions do not match weight/bias files or exceed K=4096".into());
        }
        let bias_beats = 4;
        let data_beats = if fields.sparse {
            padded_k / 4 * 3
        } else {
            padded_k
        };
        let weight_stride = data_beats + bias_beats;
        let weight_base = self.alloc(cols.div_ceil(32) * 2 * weight_stride)?;
        let w = |depth: usize, col: usize| {
            if depth < k && col < cols {
                fields.weights[depth * cols + col]
            } else {
                0
            }
        };
        for block in 0..cols.div_ceil(32) * 2 {
            let base = weight_base as usize + block * weight_stride;
            for lane in 0..16 {
                let col = block * 16 + lane;
                let bias = fields
                    .bias
                    .get(col)
                    .copied()
                    .unwrap_or_default()
                    .to_le_bytes();
                let offset = lane % 4 * 4;
                self.arena[base + lane / 4][offset..offset + 4].copy_from_slice(&bias);
            }
            if fields.sparse {
                for group in 0..padded_k / 4 {
                    for lane in 0..16 {
                        let col = block * 16 + lane;
                        let values = [
                            w(4 * group, col),
                            w(4 * group + 1, col),
                            w(4 * group + 2, col),
                            w(4 * group + 3, col),
                        ];
                        let mut active: Vec<usize> = (0..4).filter(|&i| values[i] != 0).collect();
                        if active.len() > 2 {
                            return Err(format!(
                                "{} has >2 nonzero weights in K group {group}, column {col}",
                                fields.output
                            )
                            .into());
                        }
                        for i in 0..4 {
                            if active.len() == 2 {
                                break;
                            }
                            if !active.contains(&i) {
                                active.push(i);
                            }
                        }
                        active.sort_unstable();
                        let offset = base + bias_beats + group * 3;
                        self.arena[offset][lane] = values[active[0]] as u8;
                        self.arena[offset + 1][lane] = values[active[1]] as u8;
                        let indices = (active[0] | active[1] << 2) as u8;
                        self.arena[offset + 2][lane / 2] |= indices << (lane % 2 * 4);
                    }
                }
            } else {
                for depth in 0..padded_k {
                    for lane in 0..16 {
                        self.arena[base + bias_beats + depth][lane] =
                            w(depth, block * 16 + lane) as u8;
                    }
                }
            }
        }
        // Scalar reference uses the original matrix, independently of tiling and sparse packing.
        let mut reference = Vec::with_capacity(src.rows * cols);
        for row in 0..src.rows {
            for col in 0..cols {
                let sum: i64 = (0..k)
                    .map(|d| i64::from(src.get(row, d)) * i64::from(w(d, col)))
                    .sum();
                let q = round_shift(sum + i64::from(fields.bias[col]), fields.shift)
                    .clamp(-128, 127) as i8;
                reference.push(match fields.activation {
                    1 => q.max(0),
                    2 => quant(f64::from(q) / (1.0 + (-1.702 * f64::from(q) / 16.0).exp())),
                    _ => q,
                });
            }
        }
        let out = self.reserve(&fields.output, src.rows, cols, reference)?;
        let row_frames = src.rows.div_ceil(32);
        let col_frames = cols.div_ceil(32);
        let mut stage = vec![
            0,
            k as u32,
            padded_k as u32,
            src.rows as u32,
            cols as u32,
            u32::from(fields.sparse),
            fields.activation,
            fields.shift,
            (row_frames * col_frames) as u32,
        ];
        for row in 0..row_frames {
            for col in 0..col_frames {
                for r in 0..2 {
                    stage.push(src.address + ((row * 2 + r) * src.stride()) as u32);
                }
                for c in 0..2 {
                    stage.push(weight_base + ((col * 2 + c) * weight_stride) as u32);
                }
                for r in 0..2 {
                    for c in 0..2 {
                        stage.push(
                            out.address + ((row * 2 + r) * out.stride() + col * 32 + c * 16) as u32,
                        );
                    }
                }
            }
        }
        self.stages.push(stage);
        Ok(())
    }

    fn attention(&mut self, q: &str, k: &str, v: &str, dst: &str, heads: usize) -> Result<()> {
        let (q, k, v) = (
            self.lookup(q)?.clone(),
            self.lookup(k)?.clone(),
            self.lookup(v)?.clone(),
        );
        if [k.rows, v.rows] != [q.rows; 2]
            || [k.cols, v.cols] != [q.cols; 2]
            || q.cols % heads != 0
            || q.rows > 512
        {
            return Err(
                "attention requires equal Q/K/V shapes, divisible heads and <=512 tokens".into(),
            );
        }
        let lanes = q.cols / heads;
        let scale = 1.0 / (256.0 * (lanes as f64).sqrt());
        let mut reference = vec![0; q.rows * q.cols];
        for row in 0..q.rows {
            for head in 0..heads {
                let offset = head * lanes;
                let scores: Vec<f64> = (0..=row)
                    .map(|token| {
                        let dot: i32 = (offset..offset + lanes)
                            .map(|c| i32::from(q.get(row, c)) * i32::from(k.get(token, c)))
                            .sum();
                        f64::from(dot) * scale
                    })
                    .collect();
                let max = scores.iter().copied().fold(f64::NEG_INFINITY, f64::max);
                let probabilities: Vec<f64> = scores.iter().map(|s| (s - max).exp()).collect();
                let norm: f64 = probabilities.iter().sum();
                for c in offset..offset + lanes {
                    let weighted: f64 = probabilities
                        .iter()
                        .enumerate()
                        .map(|(t, p)| p * f64::from(v.get(t, c)))
                        .sum();
                    reference[row * q.cols + c] = quant(weighted / norm);
                }
            }
        }
        let out = self.reserve(dst, q.rows, q.cols, reference)?;
        let mut stage = vec![1, heads as u32];
        for tensor in [&q, &k, &v, &out] {
            stage.extend(tensor.words());
        }
        self.stages.push(stage);
        Ok(())
    }

    fn normalize(&mut self, src: &str, dst: &str) -> Result<()> {
        let src = self.lookup(src)?.clone();
        let mut reference = Vec::with_capacity(src.reference.len());
        for values in src.reference.chunks_exact(src.cols) {
            let mean = values.iter().map(|&v| f64::from(v)).sum::<f64>() / src.cols as f64;
            let var = values
                .iter()
                .map(|&v| (f64::from(v) - mean).powi(2))
                .sum::<f64>()
                / src.cols as f64;
            reference.extend(
                values
                    .iter()
                    .map(|&v| quant(16.0 * (f64::from(v) - mean) / (var + 0.00256).sqrt())),
            );
        }
        let out = self.reserve(dst, src.rows, src.cols, reference)?;
        let mut stage = vec![2];
        stage.extend(src.words());
        stage.extend(out.words());
        self.stages.push(stage);
        Ok(())
    }

    fn add(&mut self, a: &str, b: &str, dst: &str) -> Result<()> {
        let (a, b) = (self.lookup(a)?.clone(), self.lookup(b)?.clone());
        if (a.rows, a.cols) != (b.rows, b.cols) {
            return Err("residual shapes differ".into());
        }
        let reference = a
            .reference
            .iter()
            .zip(&b.reference)
            .map(|(&l, &r)| l.saturating_add(r))
            .collect();
        let out = self.reserve(dst, a.rows, a.cols, reference)?;
        let mut stage = vec![3];
        for tensor in [&a, &b, &out] {
            stage.extend(tensor.words());
        }
        self.stages.push(stage);
        Ok(())
    }

    fn write(&self, path: &Path) -> Result<()> {
        let mut file = std::io::BufWriter::new(fs::File::create(path)?);
        file.write_all(b"VXN3")?;
        words(
            &mut file,
            &[
                1,
                self.arena.len() as u32,
                self.stages.len() as u32,
                self.checked.len() as u32,
            ],
        )?;
        for beat in &self.arena {
            file.write_all(beat)?;
        }
        for stage in &self.stages {
            words(&mut file, stage)?;
        }
        for name in &self.checked {
            let tensor = self.lookup(name)?;
            words(&mut file, &tensor.words())?;
            words(
                &mut file,
                &[self.outputs.contains(name) as u32, name.len() as u32],
            )?;
            file.write_all(name.as_bytes())?;
            for byte in &tensor.reference {
                file.write_all(&[*byte as u8])?;
            }
        }
        file.flush()?;
        Ok(())
    }
}

struct Linear {
    input: String,
    output: String,
    cols: usize,
    sparse: bool,
    activation: u32,
    shift: u32,
    weights: Vec<i8>,
    bias: Vec<i32>,
}

fn words(file: &mut impl Write, values: &[u32]) -> Result<()> {
    for value in values {
        file.write_all(&value.to_le_bytes())?;
    }
    Ok(())
}

fn quant(value: f64) -> i8 {
    value.round_ties_even().clamp(-128.0, 127.0) as i8
}

fn round_shift(value: i64, shift: u32) -> i64 {
    let unit = 1_i64 << shift;
    let quotient = value.div_euclid(unit);
    let remainder = value.rem_euclid(unit);
    quotient + i64::from(2 * remainder > unit || (2 * remainder == unit && quotient % 2 != 0))
}

fn dimension(s: &str, max: usize) -> Result<usize> {
    let value = s.parse::<usize>()?;
    if value == 0 || value > max {
        return Err(format!("dimension {value} is outside 1..={max}").into());
    }
    Ok(value)
}

fn compile_line(program: &mut Program, line: &[&str], base: &Path) -> Result<()> {
    let bytes = |name: &str| -> Result<Vec<i8>> {
        Ok(fs::read(base.join(name))?
            .into_iter()
            .map(|v| v as i8)
            .collect())
    };
    match line {
        ["input", name, rows, cols, file] => program.input(
            name,
            dimension(rows, 4096)?,
            dimension(cols, 4096)?,
            bytes(file)?,
        ),
        ["linear", input, output, cols, mode, act, shift, weights, biases] => {
            let cols = dimension(cols, 4096)?;
            let sparse = match *mode {
                "dense" => false,
                "sparse24" => true,
                _ => return Err(format!("unknown linear mode {mode}").into()),
            };
            let activation = match *act {
                "identity" => 0,
                "relu" => 1,
                "gelu" => 2,
                _ => return Err(format!("unknown activation {act}").into()),
            };
            let shift = shift.parse::<u32>()?;
            if shift > 31 {
                return Err("shift must be 0..31".into());
            }
            let bias_bytes = fs::read(base.join(biases))?;
            if bias_bytes.len() != cols * 4 {
                return Err("invalid little-endian bias length".into());
            }
            let bias = bias_bytes
                .chunks_exact(4)
                .map(|word| i32::from_le_bytes(word.try_into().unwrap()))
                .collect();
            program.linear(Linear {
                input: (*input).into(),
                output: (*output).into(),
                cols,
                sparse,
                activation,
                shift,
                weights: bytes(weights)?,
                bias,
            })
        }
        ["attention", q, k, v, dst, heads] => {
            program.attention(q, k, v, dst, dimension(heads, 128)?)
        }
        ["layernorm", input, output] => program.normalize(input, output),
        ["add", a, b, out] => program.add(a, b, out),
        ["output", name] => {
            program.lookup(name)?;
            program.outputs.insert((*name).into());
            Ok(())
        }
        [] => Ok(()),
        _ => Err("unrecognized operation or operand count".into()),
    }
}

fn main() -> Result<()> {
    let args: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
    let [graph, output] = args.as_slice() else {
        return Err("usage: vexim-nn GRAPH OUTPUT.vxn".into());
    };
    let mut program = Program {
        arena: vec![],
        tensors: BTreeMap::new(),
        checked: vec![],
        outputs: BTreeSet::new(),
        stages: vec![],
    };
    let base = graph.parent().unwrap_or_else(|| Path::new("."));
    for (idx, line) in fs::read_to_string(graph)?.lines().enumerate() {
        let line: Vec<&str> = line
            .split('#')
            .next()
            .unwrap_or("")
            .split_whitespace()
            .collect();
        compile_line(&mut program, &line, base)
            .map_err(|err| format!("{}:{}: {err}", graph.display(), idx + 1))?;
    }
    if program.stages.is_empty() || program.outputs.is_empty() {
        return Err("graph needs at least one operation and an output".into());
    }
    program.write(output)?;
    println!(
        "compiled {} stages, {} DMA beats, {} checked tensors",
        program.stages.len(),
        program.arena.len(),
        program.checked.len()
    );
    Ok(())
}
