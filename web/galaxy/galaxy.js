/* Fund Kundli: the homepage's 3D fund universe.
 *
 * Every direct (or single-plan) fund with a 5-year return, an expense ratio and a fund size is one shaded sphere:
 * up is 5-year return, right is expense ratio, nearer is bigger (log of fund size), colour is the kind of fund.
 * While the section is pinned, scroll forms the cloud and swings the camera round as the captions explain each axis;
 * after that it is a free 3D chart: drag to turn, point to read, click to open the fund.
 *
 * Bundled with three.js into web/static/galaxy.js (`npm run build` in this folder); app.js imports it lazily.
 */
import {
  AdditiveBlending, BufferGeometry, ConeGeometry, CylinderGeometry, DoubleSide, Float32BufferAttribute, Group,
  LineBasicMaterial, LineSegments, Mesh, MeshBasicMaterial, PerspectiveCamera, PlaneGeometry, Points, Quaternion, Scene,
  ShaderMaterial, Vector3, WebGLRenderer,
} from "three";

// Three groups only: a scatter can't keep more than three colours apart for every reader (validated palette).
export const GROUPS = [
  { key: "equity", label: "Equity", color: "#257de0", match: (f) => f.asset === "Equity" },
  { key: "debt", label: "Debt", color: "#f47230", match: (f) => f.asset === "Debt" },
  { key: "other", label: "Hybrid & other", color: "#00b894", match: () => true },
];

// The chart box, in world units.
const X0 = -1.7, X1 = 1.7;          // expense ratio 0% .. 2.5%
const Y0 = -1.0, Y1 = 1.25;         // 5-year return -2% .. 30% a year
const Z0 = -1.25, Z1 = 1.25;        // fund size ₹1 Cr .. ₹1,50,000 Cr (log), nearer = bigger
const TER_MAX = 0.025, R_MIN = -0.02, R_MAX = 0.30, AUM_LOG_MAX = Math.log10(150000);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const lerp = (a, b, t) => a + (b - a) * t;
const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
const xOf = (ter) => lerp(X0, X1, clamp(ter / TER_MAX, 0, 1));
const yOf = (r) => lerp(Y0, Y1, clamp((r - R_MIN) / (R_MAX - R_MIN), 0, 1));
const zOf = (aum) => lerp(Z0, Z1, clamp(Math.log10(Math.max(aum, 1)) / AUM_LOG_MAX, 0, 1));

const VERT = `
attribute vec3 start;
attribute vec3 tint;
attribute float size;
attribute float grp;
attribute float delay;
attribute float idx;
uniform float uForm;
uniform float uPx;
uniform float uHover;
uniform vec3 uVis;
varying vec3 vColor;
varying float vAlpha;
void main() {
  float t = clamp((uForm - delay * .35) / .65, 0., 1.);
  t = t * t * (3. - 2. * t);
  vec3 p = mix(start, position, t);
  vec4 mv = modelViewMatrix * vec4(p, 1.);
  gl_Position = projectionMatrix * mv;
  float vis = grp < .5 ? uVis.x : (grp < 1.5 ? uVis.y : uVis.z);
  float hov = abs(idx - uHover) < .5 ? 1.9 : 1.;
  gl_PointSize = size * uPx * hov * vis * (4.2 / -mv.z);
  vColor = tint;
  vAlpha = vis * (.25 + .75 * t);
}`;

// Each point is drawn as a lit sphere: a normal from the sprite coordinate, one key light, a small highlight.
const FRAG = `
varying vec3 vColor;
varying float vAlpha;
void main() {
  vec2 c = gl_PointCoord - .5;
  float d2 = dot(c, c);
  if (d2 > .25) discard;
  vec3 n = vec3(c.x * 2., -c.y * 2., sqrt(max(0., 1. - 4. * d2)));
  float diff = clamp(dot(n, normalize(vec3(-.45, .55, .75))), 0., 1.);
  float spec = pow(diff, 28.) * .55;
  vec3 col = vColor * (.5 + .62 * diff) + spec;
  float edge = smoothstep(.25, .19, d2);
  gl_FragColor = vec4(col, edge * vAlpha);
}`;

export function mountGalaxy(root, { funds, fundUrl, fmt, reduce }) {
  const canvas = root.querySelector(".gx-canvas");
  const labels = root.querySelector(".gx-labels");
  const tip = root.querySelector(".gx-tip");
  const legend = root.querySelector(".gx-legend");
  const section = root.closest(".galaxy");

  let renderer;
  try {
    renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
  } catch {
    section.classList.add("gx-nogl");
    return;
  }
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setClearColor(0x000000, 0);

  // ---- data
  const pts = funds.filter((f) => f.plan !== "Regular" && f.r5 != null && f.ter != null && f.aum);
  const n = pts.length;
  const pos = new Float32Array(n * 3), start = new Float32Array(n * 3), tint = new Float32Array(n * 3);
  const size = new Float32Array(n), grp = new Float32Array(n), delay = new Float32Array(n), idx = new Float32Array(n);
  const counts = [0, 0, 0];
  const maxAum = Math.max(...pts.map((f) => f.aum));
  pts.forEach((f, i) => {
    const g = GROUPS.findIndex((G) => G.match(f));
    counts[g]++;
    pos.set([xOf(f.ter), yOf(f.r5), zOf(f.aum)], i * 3);
    // Start scattered on a wide shell, so the cloud gathers into the chart as you scroll.
    const u = Math.random() * 2 - 1, a = Math.random() * Math.PI * 2, r = 3.4 + Math.random() * 1.6;
    const s = Math.sqrt(1 - u * u);
    start.set([r * s * Math.cos(a), r * u * .7, r * s * Math.sin(a)], i * 3);
    // sRGB straight through: the shader writes these values as they are, so no linear conversion.
    const hex = parseInt(GROUPS[g].color.slice(1), 16);
    tint.set([(hex >> 16 & 255) / 255, (hex >> 8 & 255) / 255, (hex & 255) / 255], i * 3);
    size[i] = 7 + 15 * Math.sqrt(f.aum / maxAum);
    grp[i] = g; delay[i] = Math.random(); idx[i] = i;
  });

  const geo = new BufferGeometry();
  geo.setAttribute("position", new Float32BufferAttribute(pos, 3));
  for (const [k, v, d] of [["start", start, 3], ["tint", tint, 3], ["size", size, 1], ["grp", grp, 1], ["delay", delay, 1], ["idx", idx, 1]])
    geo.setAttribute(k, new Float32BufferAttribute(v, d));
  const uniforms = { uForm: { value: reduce ? 1 : 0 }, uPx: { value: renderer.getPixelRatio() }, uHover: { value: -1 },
    uVis: { value: new Vector3(1, 1, 1) } };
  const mat = new ShaderMaterial({ vertexShader: VERT, fragmentShader: FRAG, uniforms, transparent: true, depthWrite: true });
  const cloud = new Points(geo, mat);

  // ---- the chart box. WebGL draws lines one pixel thin, so the axes are solid rods with arrowheads; soft floor
  // and back-wall panels give the box its depth; the grid and the return guides are lines on those panels.
  const lines = [];
  const seg = (a, b) => lines.push(...a, ...b);
  for (let k = 0; k <= 10; k++) {                       // floor grid
    const x = lerp(X0, X1, k / 10), z = lerp(Z0, Z1, k / 10);
    seg([x, Y0, Z0], [x, Y0, Z1]); seg([X0, Y0, z], [X1, Y0, z]);
  }
  const grid = new LineSegments(new BufferGeometry().setAttribute("position", new Float32BufferAttribute(lines, 3)),
    new LineBasicMaterial({ color: 0x1d1d1f, transparent: true, opacity: .13 }));
  const yTicks = [0, .1, .2, .3];
  const guides = [];
  for (const r of yTicks) guides.push([X0, yOf(r), Z0], [X1, yOf(r), Z0]);  // return guides on the back wall
  const axes = new LineSegments(new BufferGeometry().setAttribute("position", new Float32BufferAttribute(guides.flat(), 3)),
    new LineBasicMaterial({ color: 0x1d1d1f, transparent: true, opacity: .3 }));

  const panel = (wd, ht, at, rot, opacity) => {
    const m = new Mesh(new PlaneGeometry(wd, ht), new MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity,
      side: DoubleSide, depthWrite: false }));
    m.position.set(...at); m.rotation.set(...rot); m.renderOrder = -1;
    return m;
  };
  const box = new Group();
  box.add(panel(X1 - X0, Z1 - Z0, [0, Y0 - .002, 0], [-Math.PI / 2, 0, 0], .75),          // floor
    panel(X1 - X0, Y1 - Y0, [0, (Y0 + Y1) / 2, Z0 - .002], [0, 0, 0], .45));              // back wall

  const ink = new MeshBasicMaterial({ color: 0x2c2c2e });
  const UP = new Vector3(0, 1, 0);
  const rod = (a, b, r = .011) => {
    const A = new Vector3(...a), B = new Vector3(...b), d = B.clone().sub(A);
    const m = new Mesh(new CylinderGeometry(r, r, d.length(), 10), ink);
    m.position.copy(A).add(B).multiplyScalar(.5);
    m.quaternion.copy(new Quaternion().setFromUnitVectors(UP, d.normalize()));
    box.add(m);
  };
  const arrow = (from, to) => {
    rod(from, to);
    const B = new Vector3(...to), d = B.clone().sub(new Vector3(...from)).normalize();
    const cone = new Mesh(new ConeGeometry(.045, .13, 18), ink);
    cone.position.copy(B).addScaledVector(d, .06);
    cone.quaternion.copy(new Quaternion().setFromUnitVectors(UP, d));
    box.add(cone);
  };
  arrow([X0, Y0, Z0], [X0, Y1 + .12, Z0]);           // return, up the back-left corner
  arrow([X0, Y0, Z1], [X1 + .12, Y0, Z1]);           // expense ratio, along the front edge
  arrow([X0, Y0, Z0], [X0, Y0, Z1 + .14]);           // fund size, toward the viewer
  for (const r of yTicks) rod([X0 - .07, yOf(r), Z0], [X0, yOf(r), Z0], .007);
  for (const t of [0, .01, .02]) rod([xOf(t), Y0, Z1], [xOf(t), Y0, Z1 + .07], .007);
  for (const a of [1, 100, 10000]) rod([X0 - .07, Y0, zOf(a)], [X0, Y0, zOf(a)], .007);

  // A faint glow under the cloud, so it reads as floating over the floor.
  const halo = new Points(new BufferGeometry().setAttribute("position", new Float32BufferAttribute([0, Y0 + .01, 0], 3)),
    new ShaderMaterial({ transparent: true, depthWrite: false, blending: AdditiveBlending, uniforms: { uPx: uniforms.uPx },
      vertexShader: "uniform float uPx; void main(){ vec4 mv = modelViewMatrix * vec4(position,1.); gl_Position = projectionMatrix * mv; gl_PointSize = 900. * uPx / -mv.z; }",
      fragmentShader: "void main(){ float d = length(gl_PointCoord - .5); gl_FragColor = vec4(.03,.45,.6, .10 * smoothstep(.5, 0., d)); }" }));

  const scene = new Scene();
  scene.add(box, grid, axes, halo, cloud);
  const camera = new PerspectiveCamera(38, 1, .1, 60);
  // On phones the captions sit at the bottom, so the chart is aimed a little higher on screen.
  const baseY = () => (w < 640 ? -.45 : .05);
  const target = new Vector3(0, .05, 0);

  // ---- HTML labels pinned to points in the scene
  const label = (text, at, cls, show) => {
    const el = document.createElement("span");
    el.className = "gx-label " + (cls || "");
    el.textContent = text;
    labels.append(el);
    return { el, at: new Vector3(...at), show };
  };
  const L = [
    label("5-year return, a year", [X0, Y1 + .16, Z0], "gx-axis", .30),
    ...yTicks.map((r) => label(`${Math.round(r * 100)}%`, [X0 - .12, yOf(r), Z0], "gx-tick", .30)),
    label("Expense ratio", [X1 + .55, Y0 + .02, Z1], "gx-axis", .52),
    ...[0, .01, .02].map((t) => label(`${t * 100}%`, [xOf(t), Y0 - .12, Z1 + .12], "gx-tick", .52)),
    label("Fund size: bigger is nearer", [X0, Y0 - .06, Z1 + .62], "gx-axis", .74),
    label("₹1 Cr", [X0 - .22, Y0 - .02, zOf(1)], "gx-tick", .74),
    label("₹100 Cr", [X0 - .26, Y0 - .02, zOf(100)], "gx-tick", .74),
    label("₹10,000 Cr", [X0 - .3, Y0 - .02, zOf(10000)], "gx-tick", .74),
  ];

  // ---- legend: counts, and a button per group to show or hide it
  const vis = [1, 1, 1], visTarget = [1, 1, 1];
  legend.querySelectorAll("button").forEach((b, g) => {
    b.querySelector(".gx-n").textContent = counts[g].toLocaleString("en-IN");
    b.addEventListener("click", () => {
      visTarget[g] = visTarget[g] ? 0 : 1;
      b.setAttribute("aria-pressed", String(!!visTarget[g]));
      if (reduce) vis[g] = visTarget[g];
      wake();
    });
  });
  const count = section.querySelector(".gx-count");
  if (count) count.textContent = n.toLocaleString("en-IN");

  // ---- camera: scroll drives the story, drag adds its own turn on top
  let progress = reduce ? 1 : 0, dragT = 0, dragP = 0, w = 1, h = 1;
  const story = (p) => ({
    form: reduce ? 1 : smooth(0, .3, p),
    theta: lerp(1.05, -.62, smooth(0, 1, p)),
    phi: lerp(.78, 1.28, smooth(0, .8, p)),
    radius: lerp(8.4, 6.1, smooth(0, .9, p)),
  });
  const place = () => {
    const s = story(reduce ? 1 : progress);
    const theta = s.theta + dragT, phi = clamp(s.phi + dragP, .35, 1.52);
    // Narrow screens see less sideways: pull back until the box fits the width.
    const rad = s.radius * Math.max(1, 1.1 / camera.aspect);
    camera.position.set(target.x + rad * Math.sin(phi) * Math.sin(theta), target.y + rad * Math.cos(phi),
      target.z + rad * Math.sin(phi) * Math.cos(theta));
    camera.lookAt(target);
    uniforms.uForm.value = s.form;
  };

  const v = new Vector3();
  const project = (p) => { v.copy(p).project(camera); return [(v.x + 1) / 2 * w, (1 - v.y) / 2 * h, v.z]; };

  const drawLabels = () => {
    const p = reduce ? 1 : progress;
    for (const l of L) {
      const [x, y, z] = project(l.at);
      const o = smooth(l.show, l.show + .08, p);
      l.half ??= l.el.offsetWidth / 2;                 // measured once; labels never change text
      const cx = clamp(x, l.half + 6, w - l.half - 6);  // keep every label inside the frame
      l.el.style.transform = `translate(${cx.toFixed(1)}px, ${clamp(y, 16, h - 18).toFixed(1)}px)`;
      l.el.style.opacity = z < 1 ? o : 0;
    }
  };

  // ---- hover and click: nearest visible sphere on screen within its own radius
  let hover = -1, lastPointer = null;
  const pick = (cx, cy) => {
    const r = canvas.getBoundingClientRect(), mx = cx - r.left, my = cy - r.top;
    let best = -1, bestD = Infinity;
    const p = new Vector3();
    for (let i = 0; i < n; i++) {
      if (!vis[grp[i]]) continue;
      p.set(pos[i * 3], pos[i * 3 + 1], pos[i * 3 + 2]);
      const [x, y] = project(p);
      const dist = Math.hypot(x - mx, y - my);
      const rad = Math.max(9, size[i] * .55);
      if (dist < rad && dist < bestD) { best = i; bestD = dist; }
    }
    return best;
  };
  const showTip = (i, cx, cy) => {
    hover = i; uniforms.uHover.value = i;
    if (i < 0) { tip.hidden = true; canvas.style.cursor = ""; return; }
    const f = pts[i], r = root.getBoundingClientRect();
    tip.innerHTML = "";
    const b = document.createElement("b"); b.textContent = f.name;
    const s = document.createElement("span"); s.textContent = f.category;
    const m = document.createElement("span"); m.className = "gx-tip-nums";
    m.textContent = `${fmt.pct(f.r5)} a year over 5Y · cost ${fmt.pct2(f.ter)} · ${fmt.crore(f.aum)}`;
    tip.append(b, s, m);
    tip.hidden = false;
    const tx = clamp(cx - r.left + 16, 8, r.width - tip.offsetWidth - 8), ty = clamp(cy - r.top + 16, 8, r.height - tip.offsetHeight - 8);
    tip.style.transform = `translate(${tx}px, ${ty}px)`;
    canvas.style.cursor = "pointer";
  };

  let down = null, moved = false;
  canvas.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; moved = false; });
  addEventListener("pointerup", () => { down = null; root.classList.remove("gx-dragging"); });
  canvas.addEventListener("pointermove", (e) => {
    lastPointer = e;
    if (down) {
      const dx = e.clientX - down[0], dy = e.clientY - down[1];
      if (!moved && Math.hypot(dx, dy) < 4) return;
      moved = true; root.classList.add("gx-dragging");
      dragT -= dx * .006;
      if (e.pointerType !== "touch") dragP = clamp(dragP - dy * .004, -.6, .4);
      down = [e.clientX, e.clientY];
      showTip(-1);
      wake();
      return;
    }
    if (e.pointerType === "mouse") showTip(pick(e.clientX, e.clientY), e.clientX, e.clientY);
  });
  canvas.addEventListener("pointerleave", () => { if (!down) showTip(-1); });
  canvas.addEventListener("click", (e) => {
    if (moved) return;
    const i = pick(e.clientX, e.clientY);
    // Touch: the first tap shows the fund, a second tap on it opens it.
    if (i >= 0 && (e.pointerType === "mouse" || i === hover)) location.href = fundUrl(pts[i]);
    else showTip(i, e.clientX, e.clientY);
  });

  // ---- sizing, scroll and the render loop (runs only while the section is on screen)
  const resize = () => {
    w = canvas.clientWidth; h = canvas.clientHeight;
    target.y = baseY();
    renderer.setSize(w, h, false);
    camera.aspect = w / Math.max(h, 1);
    camera.updateProjectionMatrix();
    wake();
  };
  new ResizeObserver(resize).observe(canvas);

  const readScroll = () => {
    const r = section.getBoundingClientRect(), span = r.height - innerHeight;
    progress = clamp(-r.top / Math.max(span * .82, 1), 0, 1);
    section.style.setProperty("--gx-p", progress.toFixed(3));
  };
  addEventListener("scroll", () => { if (!reduce) { readScroll(); wake(); } }, { passive: true });

  let onScreen = false, raf = 0;
  const frame = (now) => {
    raf = 0;
    let busy = false;
    for (let g = 0; g < 3; g++) {
      if (Math.abs(vis[g] - visTarget[g]) > .01) { vis[g] += (visTarget[g] - vis[g]) * .18; busy = true; } else vis[g] = visTarget[g];
    }
    uniforms.uVis.value.set(vis[0], vis[1], vis[2]);
    if (!reduce && onScreen && !down) { target.y = baseY() + Math.sin(now / 2400) * .03; busy = true; }   // a slow breath
    place();
    renderer.render(scene, camera);
    drawLabels();
    if (lastPointer && hover >= 0 && !down) uniforms.uHover.value = hover;
    if (busy && onScreen) wake();
  };
  function wake() { if (!raf && onScreen) raf = requestAnimationFrame(frame); }
  new IntersectionObserver(([e]) => { onScreen = e.isIntersecting; if (onScreen) { readScroll(); wake(); } }).observe(canvas);
  resize();
  readScroll();
  section.classList.add("gx-ready");
}
