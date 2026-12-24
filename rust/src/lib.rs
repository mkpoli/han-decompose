//! The cutter's numeric kernels. Each evaluates its float expressions in one fixed order, so a
//! reading depends on the outline alone.
use numpy::ndarray::{Array2, ArrayView2};
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type Box4 = (f64, f64, f64, f64);

/// Refuses an array of other than `wanted` columns, or one that holds a NaN or an infinity: an outline
/// has neither, and no reading of one would mean anything.
fn checked(array: &ArrayView2<'_, f64>, wanted: usize) -> PyResult<()> {
    if array.ncols() != wanted {
        return Err(PyValueError::new_err(format!("expected {wanted} columns, got {}", array.ncols())));
    }
    finite(array.iter().all(|v| v.is_finite()))
}

fn finite(all: bool) -> PyResult<()> {
    if all {
        return Ok(());
    }
    Err(PyValueError::new_err("coordinates must be finite"))
}

/// The share of `sub` × `sub` samples of each cell that are ink. `edges` yields x0, y0, x1, y1, and `xs`
/// and `ys` are the sample positions in ascending order. An edge met at x changes the winding of the
/// samples right of it, and of one exactly at x where `at` says so.
fn cells(edges: impl Iterator<Item = [f64; 4]>, xs: &[f64], ys: &[f64], side: usize, sub: usize, winding: bool, at: bool) -> Array2<f64> {
    let fine = side * sub;
    let mut delta = vec![0i32; fine * (fine + 1)];
    for [x0, y0, x1, y1] in edges {
        let dy = y1 - y0;
        if dy == 0.0 {
            continue;
        }
        let slope = (x1 - x0) / dy;
        let (low, high, step) = if y1 > y0 { (y0, y1, 1) } else { (y1, y0, -1) };
        let first = ys.partition_point(|&y| y < low);
        let last = ys.partition_point(|&y| y < high);
        for row in first..last {
            let x = x0 + slope * (ys[row] - y0);
            let column = if at { xs.partition_point(|&c| c < x) } else { xs.partition_point(|&c| c <= x) };
            delta[row * (fine + 1) + column] += step;
        }
    }
    let mut counts = vec![0u32; side * side];
    for row in 0..fine {
        let mut wound = 0i32;
        let line = &delta[row * (fine + 1)..][..fine];
        let out = &mut counts[row / sub * side..][..side];
        for (cell, samples) in out.iter_mut().zip(line.chunks_exact(sub)) {
            for step in samples {
                wound += step;
                *cell += u32::from(if winding { wound != 0 } else { wound & 1 != 0 });
            }
        }
    }
    let full = (sub * sub) as f64;
    Array2::from_shape_fn((side, side), |(r, c)| f64::from(counts[r * side + c]) / full)
}

fn grid(side: usize, sub: usize) -> PyResult<usize> {
    if side == 0 || sub == 0 {
        return Err(PyValueError::new_err("side and sub must be positive"));
    }
    Ok(side * sub)
}

/// Ink per cell of a grid laid over `bx`, by the even-odd rule, or nonzero winding with `winding`. A
/// sample exactly on an edge lies left of it.
#[pyfunction]
fn coverage<'py>(py: Python<'py>, edges: PyReadonlyArray2<'py, f64>, bx: Box4, side: usize, sub: usize, winding: bool) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let edges = edges.as_array();
    checked(&edges, 4)?;
    finite([bx.0, bx.1, bx.2, bx.3].iter().all(|v| v.is_finite()))?;
    let fine = grid(side, sub)?;
    let (width, height) = ((bx.2 - bx.0).max(1e-6), (bx.3 - bx.1).max(1e-6));
    let along = |start: f64, length: f64| (0..fine).map(|i| start + length * (i as f64 + 0.5) / fine as f64).collect::<Vec<_>>();
    let (xs, ys) = (along(bx.0, width), along(bx.1, height));
    let rows = edges.rows().into_iter().map(|e| [e[0], e[1], e[2], e[3]]);
    Ok(cells(rows, &xs, &ys, side, sub, winding, false).into_pyarray(py))
}

/// Ink per cell with `bx` stretched to the unit square first, by the even-odd rule. A sample exactly on
/// an edge lies right of it.
#[pyfunction]
fn raster<'py>(py: Python<'py>, edges: PyReadonlyArray2<'py, f64>, bx: Box4, side: usize, sub: usize) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let edges = edges.as_array();
    checked(&edges, 4)?;
    finite([bx.0, bx.1, bx.2, bx.3].iter().all(|v| v.is_finite()))?;
    let fine = grid(side, sub)?;
    let (width, height) = ((bx.2 - bx.0).max(1e-9), (bx.3 - bx.1).max(1e-9));
    let centres: Vec<f64> = (0..fine).map(|i| (i as f64 + 0.5) / fine as f64).collect();
    let rows = edges.rows().into_iter().map(|e| [(e[0] - bx.0) / width, (e[1] - bx.1) / height, (e[2] - bx.0) / width, (e[3] - bx.1) / height]);
    Ok(cells(rows, &centres, &centres, side, sub, false, true).into_pyarray(py))
}

/// Whether each Zhang-Suen sub-iteration deletes a pixel, by its neighbours: bit i is P(i + 2), from north
/// clockwise.
fn deletable() -> [[bool; 256]; 2] {
    let mut table = [[false; 256]; 2];
    let [odd, even] = &mut table;
    for (around, (first, second)) in odd.iter_mut().zip(even).enumerate() {
        let p = |i: usize| around >> (i % 8) & 1 == 1;
        let count = around.count_ones();
        let transitions = (0..8).filter(|&i| !p(i) && p(i + 1)).count();
        if !(2..=6).contains(&count) || transitions != 1 {
            continue;
        }
        *first = !(p(0) && p(2) && p(4)) && !(p(2) && p(4) && p(6));
        *second = !(p(0) && p(2) && p(6)) && !(p(0) && p(4) && p(6));
    }
    table
}

/// Zhang-Suen thinning, `rounds` pairs of sub-iterations at most.
#[pyfunction]
fn thin<'py>(py: Python<'py>, mask: PyReadonlyArray2<'py, bool>, rounds: usize) -> Bound<'py, PyArray2<bool>> {
    let mask = mask.as_array();
    let (h, w) = mask.dim();
    let wide = w + 2;
    let mut ink = vec![0u8; (h + 2) * wide];
    for ((r, c), &on) in mask.indexed_iter() {
        ink[(r + 1) * wide + c + 1] = u8::from(on);
    }
    let table = deletable();
    let mut doomed = Vec::new();
    for _ in 0..rounds {
        let mut changed = false;
        for step in &table {
            doomed.clear();
            for r in 1..=h {
                for at in r * wide + 1..=r * wide + w {
                    if ink[at] == 0 {
                        continue;
                    }
                    let around = [at - wide, at - wide + 1, at + 1, at + wide + 1, at + wide, at + wide - 1, at - 1, at - wide - 1];
                    let bits = around.iter().enumerate().fold(0usize, |bits, (i, &n)| bits | usize::from(ink[n]) << i);
                    if step[bits] {
                        doomed.push(at);
                    }
                }
            }
            for &at in &doomed {
                ink[at] = 0;
            }
            changed |= !doomed.is_empty();
        }
        if !changed {
            break;
        }
    }
    Array2::from_shape_fn((h, w), |(r, c)| ink[(r + 1) * wide + c + 1] != 0).into_pyarray(py)
}

/// The distance from each point to the nearest of `reference`.
#[pyfunction]
fn nearest<'py>(py: Python<'py>, points: PyReadonlyArray2<'py, f64>, reference: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (points, reference) = (points.as_array(), reference.as_array());
    checked(&points, 2)?;
    checked(&reference, 2)?;
    let to: Vec<(f64, f64)> = reference.rows().into_iter().map(|q| (q[0], q[1])).collect();
    let found: Vec<f64> = points
        .rows()
        .into_iter()
        .map(|p| {
            to.iter()
                .map(|&(x, y)| {
                    let (dx, dy) = (p[0] - x, p[1] - y);
                    dx * dx + dy * dy
                })
                .fold(f64::INFINITY, |least, d| if d < least { d } else { least })
                .sqrt()
        })
        .collect();
    Ok(found.into_pyarray(py))
}

#[pymodule]
fn han_decompose_kernels(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(coverage, m)?)?;
    m.add_function(wrap_pyfunction!(raster, m)?)?;
    m.add_function(wrap_pyfunction!(thin, m)?)?;
    m.add_function(wrap_pyfunction!(nearest, m)?)
}
