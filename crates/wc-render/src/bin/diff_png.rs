//! 调试 CLI：参考图 vs 渲染图 逐像素 diff + 剖面诊断。
//!
//! 逐像素差 = 三通道绝对差的最大值；两边都先按「alpha 预乘后铺到纯黑」归一，
//! 因为参考图是无 alpha 的 RGB 截图。
//!
//! 用法：
//! ```text
//! diff-png --ref 02-toast.png --render out.png --out heat.png --json report.json
//!          [--label toast] [--text x0,y0,x1,y1] [--glass x0,y0,x1,y1,radius]
//!          [--top 20] [--row 70 | --col 200] [--range 0,60] [--tol 0.5]
//! ```

use std::fs::File;
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use wc_render::glass::depth_normal;
use wc_render::{theme, RoundedRect};

struct Img {
    w: u32,
    h: u32,
    /// alpha 预乘后铺到黑底的 RGB。
    rgb: Vec<[f64; 3]>,
}

fn load(path: &Path) -> Result<Img, Box<dyn std::error::Error>> {
    let file = File::open(path)?;
    let dec = png::Decoder::new(file);
    let mut reader = dec.read_info()?;
    let mut buf = vec![0u8; reader.output_buffer_size()];
    let info = reader.next_frame(&mut buf)?;
    let (w, h) = (info.width, info.height);
    let ct = info.color_type;
    let bytes = &buf[..info.buffer_size()];
    let step = if matches!(info.bit_depth, png::BitDepth::Sixteen) { 2 } else { 1 };
    let n_ch = match ct {
        png::ColorType::Rgb => 3,
        png::ColorType::Rgba => 4,
        png::ColorType::Grayscale => 1,
        png::ColorType::GrayscaleAlpha => 2,
        png::ColorType::Indexed => return Err("索引色 PNG 不支持".into()),
    };
    let px_stride = n_ch * step;
    let mut rgb = Vec::with_capacity((w as usize) * (h as usize));
    for p in bytes.chunks_exact(px_stride) {
        let get = |i: usize| -> f64 { p[i * step] as f64 };
        let (r, g, b, a) = match ct {
            png::ColorType::Rgb => (get(0), get(1), get(2), 255.0),
            png::ColorType::Rgba => (get(0), get(1), get(2), get(3)),
            png::ColorType::Grayscale => {
                let v = get(0);
                (v, v, v, 255.0)
            }
            png::ColorType::GrayscaleAlpha => {
                let v = get(0);
                (v, v, v, get(1))
            }
            png::ColorType::Indexed => unreachable!(),
        };
        let k = a / 255.0;
        rgb.push([r * k, g * k, b * k]);
    }
    Ok(Img { w, h, rgb })
}

fn save_heat(
    path: &Path,
    w: u32,
    h: u32,
    data: &[[u8; 3]],
) -> Result<(), Box<dyn std::error::Error>> {
    let file = File::create(path)?;
    let mut enc = png::Encoder::new(BufWriter::new(file), w, h);
    enc.set_color(png::ColorType::Rgb);
    enc.set_depth(png::BitDepth::Eight);
    let mut wr = enc.write_header()?;
    let flat: Vec<u8> = data.iter().flat_map(|p| [p[0], p[1], p[2]]).collect();
    wr.write_image_data(&flat)?;
    Ok(())
}

fn parse_u32s(s: &str) -> Option<Vec<u32>> {
    let v: Vec<u32> = s.split(',').filter_map(|p| p.trim().parse().ok()).collect();
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

fn parse_f32s(s: &str) -> Option<Vec<f32>> {
    let v: Vec<f32> = s.split(',').filter_map(|p| p.trim().parse().ok()).collect();
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

#[derive(Default)]
struct Stats {
    n: u64,
    sum: f64,
    max: f64,
    gt16: u64,
    max_excl: f64,
    gt16_excl: u64,
    n_excl: u64,
}

impl Stats {
    fn add(&mut self, d: f64, corner: bool) {
        self.n += 1;
        self.sum += d;
        if d > self.max {
            self.max = d;
        }
        if d > 16.0 {
            self.gt16 += 1;
        }
        if !corner {
            self.n_excl += 1;
            if d > self.max_excl {
                self.max_excl = d;
            }
            if d > 16.0 {
                self.gt16_excl += 1;
            }
        }
    }
    fn mae(&self) -> f64 {
        if self.n == 0 {
            0.0
        } else {
            self.sum / self.n as f64
        }
    }
    fn ratio(&self) -> f64 {
        if self.n == 0 {
            0.0
        } else {
            self.gt16 as f64 * 100.0 / self.n as f64
        }
    }
    fn ratio_excl(&self) -> f64 {
        if self.n_excl == 0 {
            0.0
        } else {
            self.gt16_excl as f64 * 100.0 / self.n_excl as f64
        }
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("diff-png 失败：{e}");
            ExitCode::FAILURE
        }
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let mut refp: Option<PathBuf> = None;
    let mut renderp: Option<PathBuf> = None;
    let mut outp: Option<PathBuf> = None;
    let mut jsonp: Option<PathBuf> = None;
    let mut label = String::from("toast");
    let mut text = (40u32, 35u32, 408u32, 103u32);
    let mut glass = (
        theme::GLASS_X0,
        theme::GLASS_Y0,
        theme::GLASS_X1,
        theme::GLASS_Y1,
        theme::GLASS_RADIUS,
    );
    let mut top_n = 12usize;
    // --exclude x0,y0,x1,y1：把该矩形（半开区间）排除在全部统计外，可重复。
    // 用于参考图自身的编码伪影区域（该处像素在参考图里不可复现）。
    let mut excludes: Vec<(u32, u32, u32, u32)> = Vec::new();
    let mut probes: Vec<(String, u32, (u32, u32))> = Vec::new();
    let mut tol = 0.5f64;

    let mut i = 0;
    while i < argv.len() {
        let v = argv.get(i + 1).cloned();
        match argv[i].as_str() {
            "--ref" => {
                refp = v.map(PathBuf::from);
                i += 2;
            }
            "--render" => {
                renderp = v.map(PathBuf::from);
                i += 2;
            }
            "--out" => {
                outp = v.map(PathBuf::from);
                i += 2;
            }
            "--json" => {
                jsonp = v.map(PathBuf::from);
                i += 2;
            }
            "--label" => {
                if let Some(x) = v {
                    label = x;
                }
                i += 2;
            }
            "--text" => {
                if let Some(r) = v.as_deref().and_then(parse_u32s) {
                    if r.len() == 4 {
                        text = (r[0], r[1], r[2], r[3]);
                    }
                }
                i += 2;
            }
            "--glass" => {
                if let Some(g) = v.as_deref().and_then(parse_f32s) {
                    if g.len() == 5 {
                        glass = (g[0], g[1], g[2], g[3], g[4]);
                    }
                }
                i += 2;
            }
            "--top" => {
                if let Some(n) = v.as_deref().and_then(|s| s.parse().ok()) {
                    top_n = n;
                }
                i += 2;
            }
            "--probe" => {
                // 格式：--probe row:80:0,32 或 --probe col:200:0,32（可重复）
                if let Some(v) = v.as_deref() {
                    let parts: Vec<&str> = v.split(':').collect();
                    if parts.len() == 3 {
                        if let Ok(a) = parts[1].parse::<u32>() {
                            let r = parse_u32s(parts[2]).unwrap_or_default();
                            let rr = if r.len() == 2 {
                                (r[0], r[1])
                            } else {
                                (0, u32::MAX)
                            };
                            probes.push((parts[0].to_string(), a, rr));
                        }
                    }
                }
                i += 2;
            }
            "--exclude" => {
                if let Some(r) = v.as_deref().and_then(parse_u32s) {
                    if r.len() == 4 {
                        excludes.push((r[0], r[1], r[2], r[3]));
                    }
                }
                i += 2;
            }
            "--tol" => {
                if let Some(t) = v.as_deref().and_then(|s| s.parse().ok()) {
                    tol = t;
                }
                i += 2;
            }
            other => {
                eprintln!("忽略未知参数：{other}");
                i += 1;
            }
        }
    }

    let refp = refp.ok_or("缺少 --ref")?;
    let renderp = renderp.ok_or("缺少 --render")?;
    let refimg = load(&refp)?;
    let img = load(&renderp)?;
    if refimg.w != img.w || refimg.h != img.h {
        return Err(format!(
            "尺寸不一致：ref {}x{} / render {}x{}",
            refimg.w, refimg.h, img.w, img.h
        )
        .into());
    }
    let (w, h) = (refimg.w, refimg.h);
    let shape = RoundedRect::new(glass.0, glass.1, glass.2, glass.3, glass.4);

    let mut full = Stats::default();
    let mut text_s = Stats::default();
    let mut struct_s = Stats::default();
    let band_names = ["outside", "halo", "rim", "frame", "fill", "corner_aa"];
    let mut bands: Vec<Stats> = (0..band_names.len()).map(|_| Stats::default()).collect();
    let mut heat: Vec<[u8; 3]> = Vec::with_capacity((w * h) as usize);
    let mut worst: Vec<(f64, u32, u32)> = Vec::new();
    let mut excluded = Stats::default();

    for y in 0..h {
        for x in 0..w {
            let idx = (y as usize) * (w as usize) + (x as usize);
            let a = refimg.rgb[idx];
            let b = img.rgb[idx];
            let mut d = 0.0f64;
            for c in 0..3 {
                let dv = (a[c] - b[c]).abs();
                if dv > d {
                    d = dv;
                }
            }
            let (depth, _, _) = depth_normal(&shape, x as f32 + 0.5, y as f32 + 0.5);
            let in_corner_arc = {
                let r = glass.4 + 2.0;
                let cs = [
                    (shape.x0 + shape.radius, shape.y0 + shape.radius),
                    (shape.x1 - shape.radius, shape.y0 + shape.radius),
                    (shape.x0 + shape.radius, shape.y1 - shape.radius),
                    (shape.x1 - shape.radius, shape.y1 - shape.radius),
                ];
                cs.iter().any(|(cx, cy)| {
                    let dx = x as f32 + 0.5 - cx;
                    let dy = y as f32 + 0.5 - cy;
                    (dx * dx + dy * dy).sqrt() < r
                })
            };
            let is_corner_aa = in_corner_arc && depth > -1.5 && depth < 5.0;
            let in_text = x >= text.0 && x < text.2 && y >= text.1 && y < text.3;
            let skipped = excludes
                .iter()
                .any(|e| x >= e.0 && x < e.2 && y >= e.1 && y < e.3);
            if skipped {
                excluded.add(d, false);
                heat.push([0, 90, 160]);
                continue;
            }

            full.add(d, is_corner_aa);
            if in_text {
                text_s.add(d, is_corner_aa);
            } else {
                struct_s.add(d, is_corner_aa);
                let bi = if depth <= -1.0 {
                    0
                } else if depth < 0.0 {
                    1
                } else if depth < 1.0 {
                    2
                } else if depth < 5.0 {
                    3
                } else {
                    4
                };
                bands[bi].add(d, is_corner_aa);
                if is_corner_aa {
                    bands[5].add(d, true);
                }
            }
            worst.push((d, x, y));

            let dd = d.min(255.0);
            if d > 16.0 {
                heat.push([255, (dd * 0.5) as u8, 0]);
            } else {
                let g = (dd * 14.0).min(255.0) as u8;
                heat.push([g, g, g]);
            }
        }
    }

    if let Some(p) = outp.as_deref() {
        save_heat(p, w, h, &heat)?;
        println!("heat  -> {}", p.display());
    }

    println!(
        "{:<10} {:>8} {:>8} {:>8} {:>10}",
        "区域", "像素数", "MAE", "最大差", ">16占比%"
    );
    let row = |name: &str, s: &Stats| {
        println!(
            "{:<10} {:>8} {:>8.2} {:>8.1} {:>10.2}",
            name,
            s.n,
            s.mae(),
            s.max,
            s.ratio()
        )
    };
    row("整体", &full);
    row("结构区", &struct_s);
    row("文字区", &text_s);
    if excluded.n > 0 {
        row("已排除", &excluded);
    }
    for (i, n) in band_names.iter().enumerate() {
        row(n, &bands[i]);
    }
    println!(
        "结构区（排除圆角抗锯齿像素）：MAE {:.2} / 最大差 {:.1} / >16 占比 {:.2}%（样本 {}）",
        struct_s.mae(),
        struct_s.max_excl,
        struct_s.ratio_excl(),
        struct_s.n_excl
    );

    // 最差像素
    worst.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    println!("\n最差 {} 个像素：", top_n.min(worst.len()));
    for (d, x, y) in worst.iter().take(top_n) {
        let i = (*y as usize) * (w as usize) + (*x as usize);
        let a = refimg.rgb[i];
        let b = img.rgb[i];
        let (depth, _, _) = depth_normal(&shape, *x as f32 + 0.5, *y as f32 + 0.5);
        println!(
            "  ({x:>3},{y:>3}) d={d:>6.1} ref=({:>3.0},{:>3.0},{:>3.0}) ren=({:>3.0},{:>3.0},{:>3.0}) depth={depth:>7.2}",
            a[0], a[1], a[2], b[0], b[1], b[2]
        );
    }

    // 剖面
    let fmt = |px: &[f64; 3]| format!("({:>3.0},{:>3.0},{:>3.0})", px[0], px[1], px[2]);
    for (kind, a, (a0, a1)) in &probes {
        let is_row = kind == "row";
        let hi = if is_row { w } else { h };
        println!(
            "\n{} {}={} 剖面（{} {a0}..{}，仅列出 diff>{tol}）：",
            if is_row { "行" } else { "列" },
            if is_row { "y" } else { "x" },
            a,
            if is_row { "x" } else { "y" },
            a1.min(&hi)
        );
        for k in *a0..(*a1).min(hi) {
            let (x, y) = if is_row { (k, *a) } else { (*a, k) };
            let i = (y as usize) * (w as usize) + (x as usize);
            let ra = refimg.rgb[i];
            let rb = img.rgb[i];
            let mut d = 0.0f64;
            for c in 0..3 {
                d = d.max((ra[c] - rb[c]).abs());
            }
            if d > tol {
                let (depth, _, _) = depth_normal(&shape, x as f32 + 0.5, y as f32 + 0.5);
                println!(
                    "  {}={k:>3} ref={} ren={} d={d:>5.1} depth={depth:>7.2}",
                    if is_row { "x" } else { "y" },
                    fmt(&ra),
                    fmt(&rb)
                );
            }
        }
    }

    if let Some(p) = jsonp.as_deref() {
        let esc = |s: &str| s.replace('\\', "\\\\");
        let mut s = String::new();
        s.push_str("{\n");
        s.push_str(&format!("  \"label\": \"{label}\",\n"));
        s.push_str(&format!("  \"size\": [{w}, {h}],\n"));
        s.push_str(&format!("  \"ref\": \"{}\",\n", esc(&refp.display().to_string())));
        s.push_str(&format!(
            "  \"render\": \"{}\",\n",
            esc(&renderp.display().to_string())
        ));
        s.push_str(&format!(
            "  \"full\": {{\"n\": {}, \"mae\": {:.3}, \"max\": {:.1}, \"gt16_ratio\": {:.3}}},\n",
            full.n,
            full.mae(),
            full.max,
            full.ratio()
        ));
        s.push_str(&format!(
            "  \"structure\": {{\"n\": {}, \"mae\": {:.3}, \"max\": {:.1}, \"gt16_ratio\": {:.3}, \"n_excl_corner_aa\": {}, \"max_excl_corner_aa\": {:.1}, \"gt16_ratio_excl_corner_aa\": {:.3}}},\n",
            struct_s.n,
            struct_s.mae(),
            struct_s.max,
            struct_s.ratio(),
            struct_s.n_excl,
            struct_s.max_excl,
            struct_s.ratio_excl()
        ));
        s.push_str(&format!(
            "  \"text\": {{\"bbox\": [{}, {}, {}, {}], \"n\": {}, \"mae\": {:.3}, \"max\": {:.1}}},\n",
            text.0, text.1, text.2, text.3, text_s.n, text_s.mae(), text_s.max
        ));
        let rects: Vec<String> = excludes
            .iter()
            .map(|e| format!("[{}, {}, {}, {}]", e.0, e.1, e.2, e.3))
            .collect();
        s.push_str(&format!(
            "  \"excluded\": {{\"rects\": [{}], \"n\": {}, \"mae\": {:.3}, \"max\": {:.1}}},\n",
            rects.join(", "),
            excluded.n,
            excluded.mae(),
            excluded.max
        ));
        s.push_str("  \"bands\": [\n");
        for (i, n) in band_names.iter().enumerate() {
            let comma = if i + 1 == band_names.len() { "" } else { "," };
            let st = &bands[i];
            s.push_str(&format!(
                "    {{\"name\": \"{n}\", \"n\": {}, \"mae\": {:.3}, \"max\": {:.1}, \"gt16_ratio\": {:.3}}}{comma}\n",
                st.n,
                st.mae(),
                st.max,
                st.ratio()
            ));
        }
        s.push_str("  ]\n}\n");
        let mut f = File::create(p)?;
        f.write_all(s.as_bytes())?;
        println!("\njson  -> {}", p.display());
    }
    Ok(())
}
