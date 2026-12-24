import { QUAD_VS, HOLE_FS, SKY_FS, PLANET_FS, DUST_VS, DUST_FS } from './shaders.js';

// Scroll code writes targets here; the render loop eases towards them.
export const target = { dive: 0, form: 0, sx: 0, sy: 0, tilt: 0.5, zoom: 9, dust: 1, rise: 0, planet: 0, mx: 0, my: 0 };
export const now = { ...target, spin: 0 };

const TAU = Math.PI * 2;
const gauss = () => (Math.random() + Math.random() + Math.random() + Math.random() - 2) / 1.2;
const ball = (r) => [gauss() * r, gauss() * r, gauss() * r];
const onSphere = (r) => {
  const y = Math.random() * 2 - 1, a = Math.random() * TAU, s = Math.sqrt(1 - y * y);
  return [Math.cos(a) * s * r, y * r, Math.sin(a) * s * r];
};

export const WORKERS = [0, 1, 2, 3].map((i) => {
  const a = (i / 4) * TAU + 0.5;
  return [Math.cos(a) * 2.5, i % 2 ? 0.75 : -0.75, Math.sin(a) * 2.5];
});

const FORMS = [
  function galaxy() {
    if (Math.random() < 0.16) return ball(0.55);
    const r = 0.5 + Math.pow(Math.random(), 0.75) * 6.5;
    const a = (Math.floor(Math.random() * 3) / 3) * TAU + Math.log(r + 0.4) * 2.7 + gauss() * (0.55 / Math.sqrt(r));
    return [Math.cos(a) * r, gauss() * 0.16, Math.sin(a) * r];
  },
  function converge() {
    if (Math.random() < 0.42) return ball(0.42);
    const i = Math.floor(Math.random() * 5), k = Math.pow(Math.random(), 0.8);
    const a = (i / 5) * TAU + k * 1.9, r = 0.3 + k * 5.6, w = 0.03 + k * 0.16;
    return [Math.cos(a) * r + gauss() * w, Math.sin(i * 2.4) * k * 2 + gauss() * w, Math.sin(a) * r + gauss() * w];
  },
  function swarm() {
    const u = Math.random(), c = WORKERS[Math.floor(Math.random() * 4)];
    if (u < 0.12) return ball(0.26);
    if (u < 0.24) { const k = Math.random(); return c.map((v) => v * k + gauss() * 0.03); }
    const p = u < 0.7 ? onSphere(0.62) : ball(0.28);
    return c.map((v, i) => v + p[i]);
  },
  function ringed() {
    if (Math.random() < 0.5) return onSphere(1.15);
    const a = Math.random() * TAU, r = [1.75, 2.1, 2.7][Math.floor(Math.random() * 3)] + Math.random() * 0.26;
    return [Math.cos(a) * r, gauss() * 0.02, Math.sin(a) * r];
  },
  function sandbox() {
    const u = Math.random();
    if (u < 0.2) return ball(0.34);
    if (u < 0.32) return onSphere(3.6 + Math.random() * 3);
    const R = 2.35, a = Math.random() * TAU;
    if (Math.random() < 0.5) {
      const lon = (Math.floor(Math.random() * 9) / 9) * Math.PI;
      return [Math.cos(a) * Math.cos(lon) * R, Math.sin(a) * R, Math.cos(a) * Math.sin(lon) * R];
    }
    const lat = ((Math.floor(Math.random() * 7) + 1) / 8) * Math.PI;
    return [Math.cos(a) * Math.sin(lat) * R, Math.cos(lat) * R, Math.sin(a) * Math.sin(lat) * R];
  },
];

function program(gl, vs, fs) {
  const p = gl.createProgram();
  for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    gl.attachShader(p, s);
  }
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
    throw new Error(gl.getProgramInfoLog(p) || gl.getAttachedShaders(p).map((s) => gl.getShaderInfoLog(s)).join('\n'));
  }
  const at = {};
  return { p, u: (n) => (at[n] ??= gl.getUniformLocation(p, n)) };
}

let pulseAt = -1e9;
let clock = 0;
export const pulse = () => { pulseAt = clock; };

// Same rotation and projection as DUST_VS, for HTML labels that follow particle clusters.
export function project([x, y, z]) {
  const c = Math.cos(now.spin), s = Math.sin(now.spin);
  const x1 = c * x + s * z, z1 = -s * x + c * z;
  const ct = Math.cos(now.tilt), st = Math.sin(now.tilt);
  const y2 = ct * y + st * z1, z2 = -st * y + ct * z1;
  const k = 1.7 / (now.zoom - z2);
  return [
    (((x1 * k * innerHeight) / innerWidth + now.sx) * 0.5 + 0.5) * innerWidth,
    (0.5 - (y2 * k + now.sy) * 0.5) * innerHeight,
    z2,
  ];
}

export function startScene(canvas, { reduced, onFrame }) {
  const gl = canvas.getContext('webgl2', { antialias: false, alpha: false, powerPreference: 'high-performance' });
  if (!gl) return false;
  const hole = program(gl, QUAD_VS, HOLE_FS), sky = program(gl, QUAD_VS, SKY_FS);
  const planet = program(gl, QUAD_VS, PLANET_FS), dust = program(gl, DUST_VS, DUST_FS);

  const small = Math.min(innerWidth, innerHeight) < 700;
  const N = small ? 20000 : 46000;
  const quadVao = gl.createVertexArray(), dustVao = gl.createVertexArray();
  gl.bindVertexArray(dustVao);
  [...FORMS, null].forEach((form, i) => {
    const size = form ? 3 : 4, data = new Float32Array(N * size);
    for (let n = 0; n < N; n++) data.set(form ? form() : [Math.random(), Math.random(), Math.random(), Math.random()], n * size);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(i);
    gl.vertexAttribPointer(i, size, gl.FLOAT, false, 0, 0);
  });

  const dpr = Math.min(devicePixelRatio || 1, 1.5);
  // Ray-marched scenes start below native resolution and step down when frames run long.
  const quality = { hole: small ? 0.8 : 0.85, dust: dpr, planet: 1 };
  let slow = 0;

  function resize(scale) {
    const w = Math.round(innerWidth * scale), h = Math.round(innerHeight * scale);
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    gl.viewport(0, 0, w, h);
  }
  function use(prog, alpha) {
    gl.useProgram(prog.p);
    gl.uniform2f(prog.u('uRes'), canvas.width, canvas.height);
    gl.uniform1f(prog.u('uTime'), clock);
    gl.uniform1f(prog.u('uAlpha'), alpha);
    gl.uniform2f(prog.u('uMouse'), now.mx, now.my);
  }
  function quad() { gl.bindVertexArray(quadVao); gl.drawArrays(gl.TRIANGLES, 0, 3); }
  const step = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };

  function draw(intro) {
    const scene = now.planet > 0.5 ? 'planet' : now.dive < 0.985 ? 'hole' : 'dust';
    resize(quality[scene]);
    gl.disable(gl.BLEND);
    if (scene === 'hole') {
      use(hole, intro * (1 - step(0.8, 0.98, now.dive)));
      gl.uniform1f(hole.u('uDive'), now.dive);
      const wide = innerWidth > 900;
      gl.uniform2f(hole.u('uOff'), wide ? 0.36 : 0.06, wide ? 0.08 : 0.2);
      quad();
    } else if (scene === 'planet') {
      use(planet, step(0.5, 0.85, now.planet));
      gl.uniform1f(planet.u('uRise'), now.rise);
      quad();
    } else {
      const a = step(0.985, 1, now.dive) * (1 - step(0.15, 0.5, now.planet));
      use(sky, a * 0.48);
      gl.uniform1f(sky.u('uYaw'), now.form * 0.22);
      quad();
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE);
      use(dust, a * now.dust);
      gl.uniform2f(dust.u('uShift'), now.sx, now.sy);
      gl.uniform1f(dust.u('uForm'), now.form);
      gl.uniform1f(dust.u('uSpin'), now.spin);
      gl.uniform1f(dust.u('uTilt'), now.tilt);
      gl.uniform1f(dust.u('uZoom'), now.zoom);
      gl.uniform1f(dust.u('uPulse'), Math.min(clock - pulseAt, 20));
      gl.uniform1f(dust.u('uPx'), (quality.dust * Math.min(innerHeight, 1100)) / 900);
      gl.bindVertexArray(dustVao);
      gl.drawArrays(gl.POINTS, 0, N);
    }
    return scene;
  }

  let last = performance.now(), intro = reduced ? 1 : 0, lost = false, drawn = 0;
  function frame(t) {
    const raw = t - last;
    last = t;
    const dt = Math.min(raw, 50) / 1000;
    if (!reduced) { clock += dt; now.spin += dt * 0.07; }
    intro = Math.min(1, intro + dt / 2.4);
    const k = reduced ? 1 : 1 - Math.exp(-dt * 5.5);
    let moved = 0;
    for (const key in target) {
      const d = target[key] - now[key];
      now[key] += d * k;
      moved += Math.abs(d);
    }
    const size = innerWidth * 1e5 + innerHeight;
    const idle = reduced && moved < 1e-4 && intro === 1 && size === drawn;
    drawn = size;
    if (Math.abs(target.dive - now.dive) < 0.002) now.dive = target.dive;
    if (lost || idle) return requestAnimationFrame(frame);
    const scene = draw(intro * intro * (3 - 2 * intro));
    if (raw < 200) slow = raw > 24 ? slow + 1 : Math.max(0, slow - 0.5);
    if (slow > 24) { quality[scene] = Math.max(scene === 'dust' ? 0.8 : 0.4, quality[scene] * 0.84); slow = 0; }
    onFrame?.();
    requestAnimationFrame(frame);
  }
  clock = 6;
  canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); lost = true; });
  canvas.addEventListener('webglcontextrestored', () => location.reload());
  requestAnimationFrame(frame);
  return true;
}
