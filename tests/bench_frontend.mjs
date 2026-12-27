#!/usr/bin/env node
// Reproducible BEFORE vs AFTER Voronoi hit-test benchmark (linear scan vs 64x64 LUT).
import { performance } from 'node:perf_hooks';

const plates = [{ nx: 0.04, ny: -0.05 }];
for (let i = 0; i < 5; i++) { const a = (i / 5) * Math.PI * 2 + 0.25; plates.push({ nx: Math.cos(a) * 0.43, ny: Math.sin(a) * 0.43 }); }
for (let i = 0; i < 8; i++) { const a = (i / 8) * Math.PI * 2; plates.push({ nx: Math.cos(a) * 0.84, ny: Math.sin(a) * 0.84 }); }

const LUT_N = 64, LUT_MIN = -1.15, LUT_SPAN = 2.30;
const lut = new Uint8Array(LUT_N * LUT_N);
for (let iy = 0; iy < LUT_N; iy++) {
  const ly = LUT_MIN + ((iy + 0.5) / LUT_N) * LUT_SPAN;
  for (let ix = 0; ix < LUT_N; ix++) {
    const lx = LUT_MIN + ((ix + 0.5) / LUT_N) * LUT_SPAN;
    let bi = 0, bd = Infinity;
    for (let k = 0; k < plates.length; k++) {
      const dx = plates[k].nx - lx, dy = plates[k].ny - ly, d = dx * dx + dy * dy;
      if (d < bd) { bd = d; bi = k; }
    }
    lut[iy * LUT_N + ix] = bi;
  }
}

const N = 400000;
const xs = new Float64Array(1024), ys = new Float64Array(1024);
for (let i = 0; i < 1024; i++) { xs[i] = Math.sin(i * 1.7) * 0.95; ys[i] = Math.cos(i * 2.3) * 0.95; }

let sink = 0;
let t0 = performance.now();
for (let i = 0; i < N; i++) {
  const lx = xs[i & 1023], ly = ys[i & 1023];
  let bi = 0, bd = Infinity;
  for (let k = 0; k < 14; k++) {
    const dx = plates[k].nx - lx, dy = plates[k].ny - ly, d = dx * dx + dy * dy;
    if (d < bd) { bd = d; bi = k; }
  }
  sink += bi;
}
const linNs = ((performance.now() - t0) / N) * 1e6;

t0 = performance.now();
for (let i = 0; i < N; i++) {
  const lx = xs[i & 1023], ly = ys[i & 1023];
  const ix = ((lx - LUT_MIN) / LUT_SPAN * LUT_N) | 0;
  const iy = ((ly - LUT_MIN) / LUT_SPAN * LUT_N) | 0;
  sink += lut[iy * LUT_N + ix];
}
const lutNs = ((performance.now() - t0) / N) * 1e6;

console.log(`Voronoi hit-test: ${linNs.toFixed(1)} ns -> ${lutNs.toFixed(1)} ns (${(linNs / lutNs).toFixed(1)}x faster) [sink=${sink}]`);
