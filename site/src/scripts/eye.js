// A small port of the eye from esp32_display/src/main.cpp: same looks, drawn on a 2D canvas.
// [hot red, hot green, core radius, breathe speed, breathe depth, glow, jitter]
export const LOOKS = {
  idle: [230, 18, 13, 0.0012, 0.14, 0.92, 0],
  listening: [255, 60, 15, 0.0022, 0.12, 1.05, 0],
  thinking: [255, 150, 14, 0.0016, 0.1, 1.0, 0],
  speaking: [255, 105, 16, 0.003, 0.1, 1.05, 0.38],
  snarky: [255, 92, 11, 0.001, 0.08, 0.85, 0],
  amused: [255, 175, 16, 0.0042, 0.14, 1.06, 0],
  ominous: [210, 8, 8, 0.0006, 0.05, 0.8, 0],
  pleased: [255, 120, 17, 0.0014, 0.1, 1.1, 0],
  confused: [255, 140, 13, 0.0026, 0.12, 0.98, 0.2],
  alert: [255, 80, 22, 0.0036, 0.06, 1.15, 0],
};

export function startEye(canvas, { follow = false } = {}) {
  const g = canvas.getContext('2d');
  const S = canvas.width, c = S / 2, k = S / 480;
  let target = LOOKS.idle, live = [...target], gx = 0, gy = 0, tx = 0, ty = 0, visible = true, jitter = 0;
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const draw = (now) => {
    live = live.map((v, i) => v + (target[i] - v) * (still ? 1 : 0.08));
    gx += (tx - gx) * 0.08; gy += (ty - gy) * 0.08;
    const [r, gr, core, speed, amp, glow, jit] = live;
    jitter += ((Math.random() - 0.5) * jit - jitter) * 0.4;
    const b = Math.min(1.25, glow * (1 + (still ? 0 : amp * Math.sin(now * speed * 2) + jitter)));
    const x = c + gx * 18 * k, y = c + gy * 18 * k;
    const mix = (a, f) => `rgba(${Math.min(255, r * f * b) | 0},${Math.min(255, gr * f * b) | 0},${(8 * f) | 0},${a})`;
    g.fillStyle = '#000'; g.fillRect(0, 0, S, S);
    const lens = g.createRadialGradient(x, y, 0, c + gx * 6 * k, c + gy * 6 * k, 238 * k);
    lens.addColorStop(0, mix(1, 1)); lens.addColorStop(0.2, mix(1, 0.86)); lens.addColorStop(0.45, mix(1, 0.52)); lens.addColorStop(0.72, mix(1, 0.2)); lens.addColorStop(1, '#000');
    g.fillStyle = lens; g.beginPath(); g.arc(c, c, 238 * k, 0, 7); g.fill();
    const halo = g.createRadialGradient(x, y, 0, x, y, core * 4.2 * k);
    halo.addColorStop(0, '#fffbe4'); halo.addColorStop(0.2, '#ffe07a'); halo.addColorStop(0.42, 'rgba(255,150,40,.75)'); halo.addColorStop(1, 'rgba(255,60,10,0)');
    g.fillStyle = halo; g.beginPath(); g.arc(x, y, core * 4.2 * k, 0, 7); g.fill();
    if (visible && !still) requestAnimationFrame(draw);
  };
  const watch = new IntersectionObserver(([e]) => { const was = visible; visible = e.isIntersecting; if (visible && !was && !still) requestAnimationFrame(draw); });
  watch.observe(canvas);
  if (follow && !still) addEventListener('pointermove', (e) => { const b = canvas.getBoundingClientRect(); tx = Math.max(-1, Math.min(1, (e.clientX - b.x - b.width / 2) / 500)); ty = Math.max(-1, Math.min(1, (e.clientY - b.y - b.height / 2) / 500)); }, { passive: true });
  requestAnimationFrame(draw);
  return (name) => { target = LOOKS[name] ?? LOOKS.idle; if (still) requestAnimationFrame(draw); };
}
