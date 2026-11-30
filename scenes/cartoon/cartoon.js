// Cartoon engine: renders ANY episode (episode.json: lines with speakers, emotions, beats, callouts, lip-sync
// envelopes and event times) as a vertical animated reel. The world and the characters (Glim, Dot, the crowd, the
// dragonfish) are built once; a small "director" below plans shots, eyelines, expressions and events from the
// episode, so no per-episode choreography is needed. renderAt(t) is a pure function of time.
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

const EP = await (await fetch(new URLSearchParams(location.search).get('ep') || 'episode.json')).json();
const W = 1080, H = 1920, DUR = EP.duration, FPS = EP.fps;
function rng(seed) {
  return () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
}
const R = rng(777);
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); };
const lerp = (a, b, t) => a + (b - a) * t;
const ease = t => t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
function monotone(xs, ys) {
  const n = xs.length, d = [], m = [];
  if (n === 1) return () => ys[0];
  for (let i = 0; i < n - 1; i++) d.push((ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i]));
  m[0] = 0; m[n - 1] = 0;
  for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2;
  for (let i = 0; i < n - 1; i++) {
    if (d[i] === 0) { m[i] = 0; m[i + 1] = 0; continue; }
    const a = m[i] / d[i], b = m[i + 1] / d[i], s = a * a + b * b;
    if (s > 9) { const k = 3 / Math.sqrt(s); m[i] = k * a * d[i]; m[i + 1] = k * b * d[i]; }
  }
  return x => {
    if (x <= xs[0]) return ys[0]; if (x >= xs[n - 1]) return ys[n - 1];
    let i = 0; while (x > xs[i + 1]) i++;
    const h = xs[i + 1] - xs[i], t = (x - xs[i]) / h, t2 = t * t, t3 = t2 * t;
    return (2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * m[i] + (-2 * t3 + 3 * t2) * ys[i + 1] + (t3 - t2) * h * m[i + 1];
  };
}
const keyed = k => { const s = [...k].sort((a, b) => a[0] - b[0]); for (let i = 1; i < s.length; i++) if (s[i][0] <= s[i - 1][0]) s[i][0] = s[i - 1][0] + 1e-3; return monotone(s.map(a => a[0]), s.map(a => a[1])); };
function hash2(x, y) { const s = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return s - Math.floor(s); }
function vnoise(x, y) {
  const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi, u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
  return lerp(lerp(hash2(xi, yi), hash2(xi + 1, yi), u), lerp(hash2(xi, yi + 1), hash2(xi + 1, yi + 1), u), v);
}
function fbm(x, y, o = 4) { let s = 0, a = 0.5, f = 1; for (let i = 0; i < o; i++) { s += a * vnoise(x * f, y * f); f *= 2.03; a *= 0.5; } return s; }
const V = (x, y, z) => new THREE.Vector3(x, y, z);
const mouthEnv = (who, t) => { const a = EP.mouth[who] || []; const f = t * FPS, i = Math.floor(f); return lerp(a[i] || 0, a[i + 1] || 0, f - i); };

// layout; event times come from the episode (absent events are pushed past the end, in story order)
const G0 = V(0, 0, 0), C = V(-6.5, 2.6, -13), D0 = V(-2.3, 0.35, 0.5), G1 = G0, D1 = D0;
const E = EP.events, FAR = DUR + 100;
const T = { danger: E.danger ?? FAR, hunt: E.hunt ?? FAR + 2, panic: E.panic ?? FAR + 4, off: E.off ?? FAR + 6, saved: E.saved ?? FAR + 8,
  look: E.look ?? FAR + 10, glow: E.glow ?? FAR + 12, party: E.party ?? FAR + 14, strain: E.strain ?? FAR + 16, fact: E.fact ?? FAR + 18 };
const LN = { drag1: { t1: E.villain_t1 ?? T.hunt + 2.2 } };
const keyAt = t => (t > T.off && t < Math.min(T.glow, T.party) ? 5 : t > T.danger && t < T.off ? 14 : 30);

// ---------- renderer / scene ----------
const renderer = new THREE.WebGLRenderer({ antialias: false, preserveDrawingBuffer: true });
renderer.setPixelRatio(1); renderer.setSize(W, H);
renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.15;
document.body.prepend(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(42, W / H, 0.05, 600);
scene.add(camera);
scene.fog = new THREE.FogExp2(0x031322, 0.03);
{
  const envScene = new THREE.Scene();
  envScene.add(new THREE.Mesh(new THREE.SphereGeometry(10, 32, 16), new THREE.ShaderMaterial({ side: THREE.BackSide,
    vertexShader: 'varying vec3 d; void main(){ d = normalize(position); gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.); }',
    fragmentShader: 'varying vec3 d; void main(){ vec3 c = mix(vec3(0.0,0.01,0.02), vec3(0.25,0.5,0.75), smoothstep(-0.1,0.9,d.y)); gl_FragColor = vec4(c,1.); }' })));
  scene.environment = new THREE.PMREMGenerator(renderer).fromScene(envScene, 0.03).texture;
  scene.environmentIntensity = 0.35;
}
scene.add(new THREE.Mesh(new THREE.SphereGeometry(400, 32, 16), new THREE.ShaderMaterial({ side: THREE.BackSide, depthWrite: false, fog: false,
  vertexShader: 'varying vec3 d; void main(){ d = normalize(position); vec4 p = projectionMatrix*modelViewMatrix*vec4(position,1.); gl_Position = p.xyww; }',
  fragmentShader: `varying vec3 d; void main(){ float y = d.y; vec3 c = mix(vec3(0.0,0.006,0.016), vec3(0.012,0.07,0.13), smoothstep(-0.2, 0.25, y));
    c = mix(c, vec3(0.03,0.15,0.24), smoothstep(0.25, 1.0, y)); gl_FragColor = vec4(c, 1.0); }` })));
scene.add(new THREE.HemisphereLight(0x3a6ea8, 0x000000, 0.55));
const rim = new THREE.DirectionalLight(0x8fbcff, 1.3); rim.position.set(2, 9, -12); scene.add(rim);
const crowdLight = new THREE.PointLight(0x5fd0ff, 0, 32, 1.6); crowdLight.position.copy(C); scene.add(crowdLight);
const key = new THREE.SpotLight(0xd8ecff, 0, 30, 0.42, 0.9, 2); key.position.set(-1.2, 1.4, 0); camera.add(key); camera.add(key.target); key.target.position.set(0, 0, -8);

const sprite = (() => { const c = document.createElement('canvas'); c.width = c.height = 64; const g = c.getContext('2d');
  const gr = g.createRadialGradient(32, 32, 0, 32, 32, 32); gr.addColorStop(0, 'rgba(255,255,255,1)'); gr.addColorStop(0.28, 'rgba(255,255,255,.55)'); gr.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = gr; g.fillRect(0, 0, 64, 64); return new THREE.CanvasTexture(c); })();
const glowSprite = (col, scale, fog = true) => { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: sprite, color: col, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, fog })); s.scale.setScalar(scale); return s; };

// ---------- marine snow, distant glows, floor ----------
const snowU = { uTime: { value: 0 } };
{
  const N = 9000, pos = new Float32Array(N * 3), seed = new Float32Array(N);
  for (let i = 0; i < N; i++) { pos.set([(R() - 0.5) * 70 - 4, (R() - 0.5) * 30 + 2, (R() - 0.5) * 70 - 10], i * 3); seed[i] = R(); }
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(pos, 3)); g.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1));
  const pts = new THREE.Points(g, new THREE.ShaderMaterial({ uniforms: snowU, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    vertexShader: `attribute float aSeed; uniform float uTime; varying float vB;
      void main(){ vec3 p = position; p.y = mod(p.y - uTime * (0.08 + aSeed*0.08) + 15.0, 30.0) - 13.0;
        p.x += sin(uTime*0.3 + aSeed*30.0)*0.2; vec4 mv = modelViewMatrix*vec4(p,1.); float d = max(-mv.z, 0.1);
        vB = (0.18 + 0.2*aSeed) * exp(-d*0.045); gl_PointSize = min((0.03 + aSeed*0.05) * 1300.0 / d, 16.0); gl_Position = projectionMatrix*mv; }`,
    fragmentShader: 'varying float vB; void main(){ vec2 c = gl_PointCoord-0.5; float a = smoothstep(0.5,0.0,length(c)); gl_FragColor = vec4(vec3(0.7,0.85,1.0)*vB*a,1.0); }' }));
  pts.frustumCulled = false; scene.add(pts);
}
const bokehU = { uTime: { value: 0 }, uOff: { value: T.off }, uOn: { value: T.party }, uGalaxy: { value: 0 } };
{
  const pos = [], col = [], dly = [], seed = [], extra = [];
  const pal = [[0.3, 1.2, 2.2], [0.25, 0.8, 2.4], [0.6, 0.4, 2.2], [0.3, 1.8, 1.2], [1.8, 0.9, 0.35]];
  for (let i = 0; i < 1300; i++) {
    const gal = i >= 650 ? 1 : 0, r = gal ? 22 + R() * 70 : 16 + R() * 55, a = R() * Math.PI * 2, y = (R() - 0.35) * (gal ? 40 : 26);
    const p = V(C.x + Math.cos(a) * r, C.y + y, C.z + Math.sin(a) * r - (gal ? 0 : 6));
    pos.push(p.x, p.y, p.z); col.push(...pal[Math.floor(R() * pal.length)]); dly.push(Math.min(2.2, p.distanceTo(G1) / 30)); seed.push(R()); extra.push(gal);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
  g.setAttribute('aDelay', new THREE.Float32BufferAttribute(dly, 1)); g.setAttribute('aSeed', new THREE.Float32BufferAttribute(seed, 1)); g.setAttribute('aGal', new THREE.Float32BufferAttribute(extra, 1));
  const pts = new THREE.Points(g, new THREE.ShaderMaterial({ uniforms: bokehU, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, vertexColors: true,
    vertexShader: `attribute float aDelay; attribute float aSeed; attribute float aGal; uniform float uTime, uOff, uOn, uGalaxy; varying vec3 vC;
      void main(){ vec4 mv = modelViewMatrix*vec4(position + vec3(sin(uTime*0.2+aSeed*20.0), cos(uTime*0.17+aSeed*9.0), 0.0)*0.6, 1.0); float d = max(-mv.z, 0.1);
        float on = 1.0 - smoothstep(uOff + aDelay * 0.6, uOff + aDelay * 0.6 + 0.4, uTime) + smoothstep(uOn + aDelay, uOn + aDelay + 0.6, uTime);
        float tw = 0.6 + 0.4 * sin(uTime * (0.8 + aSeed * 1.7) + aSeed * 40.0);
        vC = color * on * tw * mix(0.7, uGalaxy * 1.1, aGal) * exp(-d * 0.012);
        gl_PointSize = clamp((0.25 + aSeed * 0.35) * 900.0 / d, 2.0, 30.0); gl_Position = projectionMatrix*mv; }`,
    fragmentShader: 'varying vec3 vC; void main(){ vec2 c = gl_PointCoord-0.5; float a = smoothstep(0.5,0.0,length(c)); a *= a; gl_FragColor = vec4(vC*a,1.0); }' }));
  pts.frustumCulled = false; scene.add(pts);
}
{
  const g = new THREE.PlaneGeometry(160, 160, 160, 160), p = g.attributes.position;
  for (let i = 0; i < p.count; i++) p.setZ(i, (fbm(p.getX(i) * 0.05, p.getY(i) * 0.05, 5) - 0.5) * 4);
  g.computeVertexNormals();
  const floor = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ color: 0x2a3036, roughness: 1, envMapIntensity: 0.2 }));
  floor.rotation.x = -Math.PI / 2; floor.position.set(-6, -7.5, -14); scene.add(floor);
  const rockMat = new THREE.MeshStandardMaterial({ color: 0x232a31, roughness: 0.95, flatShading: true });
  for (let k = 0; k < 16; k++) {
    const h = 4 + R() * 12, rg = new THREE.ConeGeometry(1 + R() * 2.2, h, 7, 6), rp = rg.attributes.position;
    for (let i = 0; i < rp.count; i++) { const n = fbm(rp.getX(i) + k * 3, rp.getY(i) * 0.5 + k, 3) - 0.5; rp.setX(i, rp.getX(i) * (1 + n * 0.7)); rp.setZ(i, rp.getZ(i) * (1 + n * 0.7)); }
    rg.computeVertexNormals();
    const m = new THREE.Mesh(rg, rockMat); const a = R() * Math.PI * 2, r = 9 + R() * 26;
    m.position.set(C.x + Math.cos(a) * r, -7.5 + h / 2 - 1, C.z + Math.sin(a) * r - 4); m.rotation.y = R() * 6; scene.add(m);
  }
}

// ---------- shared face parts ----------
function makeEye(parent, pos, r, side, rotY, lidMat, irisA, irisB) {
  const e = new THREE.Group(); e.position.copy(pos); e.rotation.y = side * rotY; parent.add(e);
  const u = { uLook: { value: V(0, 0, 1) }, uPupil: { value: 0.24 }, uA: { value: new THREE.Color(...irisA) }, uB: { value: new THREE.Color(...irisB) } };
  const m = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.12, envMapIntensity: 1.2 });
  m.onBeforeCompile = sh => {
    Object.assign(sh.uniforms, u);
    sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nvarying vec3 vON;').replace('#include <begin_vertex>', '#include <begin_vertex>\nvON = normal;');
    sh.fragmentShader = sh.fragmentShader.replace('#include <common>', '#include <common>\nvarying vec3 vON; uniform vec3 uLook; uniform float uPupil; uniform vec3 uA; uniform vec3 uB;')
      .replace('#include <color_fragment>', `#include <color_fragment>
        float dd = dot(normalize(vON), normalize(uLook));
        float ir = smoothstep(cos(0.56) - 0.012, cos(0.56) + 0.012, dd);
        float pu = smoothstep(cos(uPupil) - 0.012, cos(uPupil) + 0.012, dd);
        vec3 iris = mix(uA, uB, smoothstep(cos(uPupil), cos(0.56), dd));
        diffuseColor.rgb = mix(vec3(0.95, 0.97, 0.97), iris, ir);
        diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.01), pu);`);
  };
  e.add(new THREE.Mesh(new THREE.SphereGeometry(r, 40, 28), m));
  const hiMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(1.15, 1.15, 1.15) });
  for (const [dx, dy, rr] of [[-0.11, 0.13, 0.052], [0.07, -0.06, 0.024]]) {
    const h = new THREE.Mesh(new THREE.SphereGeometry(rr * r / 0.31, 14, 10), hiMat); h.position.copy(V(dx, dy, 1).normalize().multiplyScalar(r * 0.985)); e.add(h);
  }
  const lid = new THREE.Mesh(new THREE.SphereGeometry(r * 1.05, 36, 18, 0, Math.PI * 2, 0, Math.PI / 2), lidMat); e.add(lid);
  return { e, u, lid, hiMat };
}
const _v = V(0, 0, 0), _w = V(0, 0, 0);
function aimEyes(eyes, target, lid, pupil, hi) {
  for (const e of eyes) {
    e.e.updateMatrixWorld();
    const local = e.e.worldToLocal(_v.copy(target)).normalize(); local.z = Math.max(local.z, 0.35); local.normalize();
    e.u.uLook.value.copy(local); e.u.uPupil.value = pupil; e.lid.rotation.x = lid; e.hiMat.color.setScalar(1.15 * hi);
  }
}
function makeMouth(parent, pos, rotX, scale, teeth) {
  const g = new THREE.Group(); g.position.copy(pos); g.rotation.x = rotX; g.scale.setScalar(scale); parent.add(g);
  const line = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshStandardMaterial({ color: 0x1a0c0c, roughness: 0.6 })); g.add(line);
  const open = new THREE.Mesh(new THREE.CircleGeometry(1, 32), new THREE.MeshStandardMaterial({ color: 0x220808, roughness: 0.7 })); open.position.set(0, -0.02, 0.035); g.add(open);
  const tongue = new THREE.Mesh(new THREE.CircleGeometry(1, 24, Math.PI, Math.PI), new THREE.MeshStandardMaterial({ color: 0xc8606a, roughness: 0.5 })); tongue.position.set(0, -0.03, 0.04); g.add(tongue);
  const tm = new THREE.MeshStandardMaterial({ color: 0xf4f1ea, roughness: 0.3 });
  const tt = teeth ? [-1, 1].map(s => { const t = new THREE.Mesh(new THREE.ConeGeometry(0.042, 0.11, 8), tm); t.position.set(s * 0.1, -0.015, 0.05); g.add(t); return t; }) : [];
  return { g, line, open, tongue, teeth: tt, last: '' };
}
function setMouth(M, smile, openAmt) {
  const key = `${smile.toFixed(2)}|${openAmt.toFixed(2)}`;
  if (M.last !== key) {
    const w = 0.27 - 0.1 * openAmt, c = -0.11 * smile;
    const curve = new THREE.QuadraticBezierCurve3(V(-w, 0.02 * smile, 0), V(0, c * 2, 0.05), V(w, 0.02 * smile, 0));
    M.line.geometry.dispose(); M.line.geometry = new THREE.TubeGeometry(curve, 24, 0.04, 10); M.last = key;
  }
  M.open.visible = M.tongue.visible = openAmt > 0.03;
  M.open.scale.set(0.17 + 0.07 * openAmt, 0.02 + 0.2 * openAmt, 1);
  M.tongue.scale.set(0.12 * openAmt + 0.001, 0.08 * openAmt + 0.001, 1); M.tongue.position.y = -0.03 - 0.1 * openAmt;
  M.teeth.forEach(t => { t.visible = smile > -0.45; t.position.y = 0.035 + 0.02 * smile - 0.09 * openAmt; });
}

// ---------- Glim ----------
const glim = new THREE.Group(); scene.add(glim);
const gBody = new THREE.Group(); glim.add(gBody);
const glimLid = new THREE.MeshStandardMaterial({ color: 0x3f8a9b, roughness: 0.4, side: THREE.DoubleSide, envMapIntensity: 0.9 });
const finMat = new THREE.MeshStandardMaterial({ color: 0x8fd8dc, roughness: 0.4, transparent: true, opacity: 0.62, side: THREE.DoubleSide, depthWrite: false });
let glimEyes, glimMouth, gFins, gTail, gRod, gBulb, gBulbMat, gBulbGlow, gLureLight, gCheeks;
{
  const g = new THREE.SphereGeometry(1, 72, 56), p = g.attributes.position, cols = [];
  const top = new THREE.Color(0x3f8fa0), belly = new THREE.Color(0xc2e4da), tmp = new THREE.Color();
  for (let i = 0; i < p.count; i++) {
    const x = p.getX(i), y = p.getY(i) * 0.93, z = p.getZ(i) * 1.04; p.setXYZ(i, x, y, z);
    tmp.copy(top).lerp(belly, smooth(0.0, -0.7, y)); if (fbm(x * 3.3 + 5, y * 3.3 + z * 2.1, 3) > 0.62 && y > -0.1) tmp.offsetHSL(0, 0, 0.06);
    cols.push(tmp.r, tmp.g, tmp.b);
  }
  g.setAttribute('color', new THREE.Float32BufferAttribute(cols, 3)); g.computeVertexNormals();
  gBody.add(new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.42, envMapIntensity: 0.9 })));
  glimEyes = [-1, 1].map(s => makeEye(gBody, V(s * 0.37, 0.25, 0.8), 0.31, s, 0.28, glimLid, [0.85, 0.55, 0.2], [0.3, 0.15, 0.05]));
  glimMouth = makeMouth(gBody, V(0, -0.2, 0.955), 0.22, 1, true);
  gCheeks = new THREE.MeshBasicMaterial({ map: sprite, color: new THREE.Color(1.0, 0.35, 0.4), transparent: true, opacity: 0.15, depthWrite: false });
  for (const s of [-1, 1]) { const c = new THREE.Mesh(new THREE.PlaneGeometry(0.42, 0.26), gCheeks); c.position.set(s * 0.66, -0.12, 0.74); c.lookAt(V(s * 1.6, -0.25, 2.2)); gBody.add(c); }
  gFins = [-1, 1].map(s => { const piv = new THREE.Group(); piv.position.set(s * 0.93, -0.22, 0.05); gBody.add(piv);
    const f = new THREE.Mesh(new THREE.CircleGeometry(0.36, 28), finMat); f.scale.set(1, 0.58, 1); f.position.set(s * 0.3, 0, -0.05); f.rotation.y = s * 1.15; piv.add(f); return piv; });
  gTail = new THREE.Group(); gTail.position.set(0, 0.02, -0.92); gBody.add(gTail);
  const sh = new THREE.Shape(); sh.moveTo(0, 0); sh.quadraticCurveTo(-0.45, 0.62, -0.78, 0.5); sh.quadraticCurveTo(-0.6, 0, -0.78, -0.5); sh.quadraticCurveTo(-0.45, -0.62, 0, 0);
  const tm = new THREE.Mesh(new THREE.ShapeGeometry(sh, 16), finMat); tm.rotation.y = -Math.PI / 2; gTail.add(tm);
  gRod = new THREE.Group(); gRod.position.set(0, 0.86, 0.18); gBody.add(gRod);
  const curve = new THREE.CatmullRomCurve3([V(0, 0, 0), V(0, 0.45, 0.22), V(0, 0.62, 0.66), V(0, 0.45, 1.06)]);
  gRod.add(new THREE.Mesh(new THREE.TubeGeometry(curve, 40, 0.032, 10), glimLid));
  gBulbMat = new THREE.MeshStandardMaterial({ color: 0x3e5559, roughness: 0.3, emissive: 0xffb04a, emissiveIntensity: 0 });
  gBulb = new THREE.Mesh(new THREE.SphereGeometry(0.15, 28, 20), gBulbMat); gBulb.position.copy(curve.getPoint(1)); gRod.add(gBulb);
  gBulbGlow = glowSprite(new THREE.Color(2.2, 1.4, 0.45), 0.2); gBulb.add(gBulbGlow);
  gLureLight = new THREE.PointLight(0xffbd66, 0, 12, 1.7); gBulb.add(gLureLight);
}

// ---------- Dot, the lanternfish ----------
const dot = new THREE.Group(); scene.add(dot);
const dBody = new THREE.Group(); dot.add(dBody);
const dotLid = new THREE.MeshStandardMaterial({ color: 0x5f7f99, roughness: 0.35, metalness: 0.3, side: THREE.DoubleSide, envMapIntensity: 1.2 });
const photoMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(0.35, 1.5, 2.9) });
let dotEyes, dotMouth, dFins, dTail, dotLight;
const DX = 0.5, DY = 0.46, DZ = 0.95;
{
  const g = new THREE.SphereGeometry(1, 72, 48), p = g.attributes.position, cols = [];
  const top = new THREE.Color(0x5b7891), belly = new THREE.Color(0xd2e1ea), tmp = new THREE.Color();
  for (let i = 0; i < p.count; i++) {
    let x = p.getX(i) * DX, y = p.getY(i) * DY, z = p.getZ(i) * DZ;
    if (z < 0) { const k = -z / DZ; x *= 1 - 0.35 * k; y *= 1 - 0.3 * k; }          // taper toward the tail
    p.setXYZ(i, x, y, z);
    tmp.copy(top).lerp(belly, smooth(0.05, -0.3, y)); cols.push(tmp.r, tmp.g, tmp.b);
  }
  g.setAttribute('color', new THREE.Float32BufferAttribute(cols, 3)); g.computeVertexNormals();
  dBody.add(new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.3, metalness: 0.35, envMapIntensity: 1.5 })));
  dotEyes = [-1, 1].map(s => makeEye(dBody, V(s * 0.245, 0.17, 0.6), 0.235, s, 0.3, dotLid, [0.45, 0.75, 1.0], [0.08, 0.22, 0.45]));
  dotMouth = makeMouth(dBody, V(0, -0.15, 0.85), 0.3, 0.66, false);
  const ph = new THREE.SphereGeometry(0.038, 12, 8);
  for (const s of [-1, 1]) for (const [y, zs] of [[-0.25, [-0.55, -0.38, -0.21, -0.04, 0.13, 0.3, 0.46]], [-0.36, [-0.4, -0.2, 0, 0.2, 0.38]]]) for (const z of zs) {
    const xr = Math.max(0, 1 - (y / DY) ** 2 - (z / DZ) ** 2), taper = z < 0 ? 1 - 0.35 * (-z / DZ) : 1;
    const m = new THREE.Mesh(ph, photoMat); m.position.set(s * DX * Math.sqrt(xr) * taper * 1.0, y * (z < 0 ? 1 - 0.3 * (-z / DZ) : 1), z); dBody.add(m);
  }
  for (const s of [-1, 1]) { const m = new THREE.Mesh(new THREE.SphereGeometry(0.06, 14, 10), photoMat); m.position.set(s * 0.3, -0.05, 0.7); dBody.add(m); }
  const dfMat = new THREE.MeshStandardMaterial({ color: 0x9fb8cc, roughness: 0.4, transparent: true, opacity: 0.6, side: THREE.DoubleSide, depthWrite: false });
  dFins = [-1, 1].map(s => { const piv = new THREE.Group(); piv.position.set(s * 0.44, -0.12, 0.15); dBody.add(piv);
    const f = new THREE.Mesh(new THREE.CircleGeometry(0.2, 24), dfMat); f.scale.set(1, 0.55, 1); f.position.set(s * 0.16, 0, -0.04); f.rotation.y = s * 1.2; piv.add(f); return piv; });
  const dorsal = new THREE.Shape(); dorsal.moveTo(0, 0); dorsal.quadraticCurveTo(-0.1, 0.32, -0.42, 0.22); dorsal.lineTo(-0.5, 0); dorsal.lineTo(0, 0);
  const dm = new THREE.Mesh(new THREE.ShapeGeometry(dorsal, 8), dfMat); dm.rotation.y = -Math.PI / 2; dm.position.set(0, DY * 0.88, 0.1); dBody.add(dm);
  dTail = new THREE.Group(); dTail.position.set(0, 0, -DZ * 0.98); dBody.add(dTail);
  const ts = new THREE.Shape(); ts.moveTo(0, 0); ts.quadraticCurveTo(-0.3, 0.2, -0.55, 0.42); ts.quadraticCurveTo(-0.35, 0, -0.55, -0.42); ts.quadraticCurveTo(-0.3, -0.2, 0, 0);
  const tm = new THREE.Mesh(new THREE.ShapeGeometry(ts, 12), dfMat); tm.rotation.y = -Math.PI / 2; dTail.add(tm);
  dotLight = new THREE.PointLight(0x6fd8ff, 0, 6, 1.8); dotLight.position.set(0, -0.3, 0.6); dBody.add(dotLight);
}

// ---------- the crowd: lanternfish + jellies ----------
const lanternMat = new THREE.MeshStandardMaterial({ color: 0x5c6676, metalness: 0.75, roughness: 0.28, envMapIntensity: 1.4 });
const lanternFin = new THREE.MeshStandardMaterial({ color: 0x8a96a8, transparent: true, opacity: 0.6, side: THREE.DoubleSide, depthWrite: false, roughness: 0.4 });
const eyeW = new THREE.MeshStandardMaterial({ color: 0xe8eef0, roughness: 0.15 }), eyeB = new THREE.MeshStandardMaterial({ color: 0x050505, roughness: 0.1 });
const lGeo = new THREE.SphereGeometry(1, 24, 14); lGeo.scale(0.15, 0.14, 0.52);
const DOTS = [];
for (const s of [-1, 1]) for (const z of [-0.34, -0.18, -0.02, 0.14, 0.28]) DOTS.push(V(s * 0.115, -0.085, z));
const crowd = [];
for (let i = 0; i < 13; i++) {
  const g = new THREE.Group(); g.add(new THREE.Mesh(lGeo, lanternMat));
  const sh = new THREE.Shape(); sh.moveTo(0, 0); sh.lineTo(-0.3, 0.2); sh.quadraticCurveTo(-0.22, 0, -0.3, -0.2); sh.lineTo(0, 0);
  const tail = new THREE.Mesh(new THREE.ShapeGeometry(sh), lanternFin); tail.rotation.y = -Math.PI / 2; tail.position.z = -0.48; g.add(tail);
  for (const s of [-1, 1]) { const w = new THREE.Mesh(new THREE.SphereGeometry(0.07, 14, 10), eyeW); w.position.set(s * 0.085, 0.035, 0.3); g.add(w);
    const b = new THREE.Mesh(new THREE.SphereGeometry(0.046, 12, 8), eyeB); b.position.set(s * 0.12, 0.035, 0.32); g.add(b); }
  scene.add(g); crowd.push({ g, tail, r: 1.2 + R() * 2.6, y: (R() - 0.5) * 3.2, ph: R() * 6.28, dir: R() < 0.5 ? 1 : -1, sp: 0.25 + R() * 0.2, s: 0.9 + R() * 0.35, glow: 1 });
}
const dots = new THREE.InstancedMesh(new THREE.SphereGeometry(0.022, 10, 8), new THREE.MeshBasicMaterial({ color: 0xffffff }), crowd.length * DOTS.length);
dots.instanceColor = new THREE.InstancedBufferAttribute(new Float32Array(crowd.length * DOTS.length * 3), 3); dots.frustumCulled = false; scene.add(dots);
const jellyVert = `uniform float uPulse; varying vec3 vN; varying vec3 vV; varying vec3 vP;
  void main(){ vec3 p = position; float k = 1.0 - uPulse * 0.14 * (1.0 - p.y); p.xz *= k; p.y *= 1.0 + uPulse * 0.12; vP = position;
    vec4 wp = modelMatrix * vec4(p, 1.0); vN = normalize(mat3(modelMatrix) * normal); vV = normalize(cameraPosition - wp.xyz);
    gl_Position = projectionMatrix * viewMatrix * wp; }`;
const jellyFrag = `uniform vec3 uColor; uniform float uGlow; varying vec3 vN; varying vec3 vV; varying vec3 vP;
  void main(){ float f = 1.0 - abs(dot(normalize(vN), normalize(vV))); float rim = pow(f, 2.0);
    float canals = 0.75 + 0.25 * cos(atan(vP.z, vP.x) * 8.0);
    gl_FragColor = vec4(uColor * (rim * 1.4 * canals + 0.06 + 0.22 * smoothstep(0.75, 1.0, vP.y)) * uGlow, 1.0); }`;
const bellGeo = new THREE.SphereGeometry(1, 40, 20, 0, Math.PI * 2, 0, Math.PI / 2);
const jellies = [[0.25, 1.2, 2.0], [1.6, 0.45, 1.5], [0.35, 1.8, 1.0], [0.8, 0.6, 2.1], [0.25, 1.2, 2.0], [1.7, 0.9, 0.35]].map(c => {
  const col = new THREE.Color(...c), u = { uPulse: { value: 0 }, uColor: { value: col }, uGlow: { value: 1 } };
  const bell = new THREE.Mesh(bellGeo, new THREE.ShaderMaterial({ uniforms: u, vertexShader: jellyVert, fragmentShader: jellyFrag, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide }));
  const s = 0.45 + R() * 0.6; bell.scale.setScalar(s); scene.add(bell);
  const TN = 9, SEG = 18, tg = new THREE.BufferGeometry(); tg.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(TN * SEG * 6), 3));
  const tent = new THREE.LineSegments(tg, new THREE.LineBasicMaterial({ color: col.clone().multiplyScalar(0.5), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
  tent.frustumCulled = false; scene.add(tent);
  return { bell, tent, u, s, off: V((R() - 0.5) * 7, (R() - 0.3) * 4, (R() - 0.5) * 5), ph: R() * 6.28, TN, SEG, len: 1.6 + R() * 2.2 };
});

// ---------- the dragonfish ----------
const dragon = new THREE.Group(); scene.add(dragon);
const dragonU = { uTime: { value: 0 } };
const dMat = new THREE.MeshStandardMaterial({ color: 0x0c0d12, metalness: 0.55, roughness: 0.32, envMapIntensity: 0.8 });
dMat.onBeforeCompile = sh => {
  Object.assign(sh.uniforms, dragonU);
  sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nuniform float uTime;').replace('#include <begin_vertex>', `#include <begin_vertex>
    float k = 1.0 - smoothstep(-6.0, -1.0, transformed.z); transformed.x += sin(transformed.z * 0.32 - uTime * 3.0) * 0.75 * k * k;`);
};
let dJaw;
{
  const prof = [[0.02, 0], [0.16, 1.5], [0.42, 4], [0.72, 8], [0.92, 12], [1.02, 15.5], [1.08, 17.6], [1.05, 19.0], [0.86, 20.3], [0.55, 21.2], [0.2, 21.75], [0, 21.85]].map(([r, y]) => new THREE.Vector2(r, y));
  const body = new THREE.LatheGeometry(prof, 40); body.rotateX(Math.PI / 2); body.rotateZ(Math.PI); body.translate(0, 0, -20.2);
  dragon.add(new THREE.Mesh(body, dMat));
  dJaw = new THREE.Group(); dJaw.position.set(0, -0.5, -0.9); dragon.add(dJaw);
  const jaw = new THREE.SphereGeometry(1, 32, 16); jaw.scale(0.88, 0.3, 2.3);
  const jm = new THREE.Mesh(jaw, dMat); jm.position.set(0, -0.12, 1.05); dJaw.add(jm);
  const fangMat = new THREE.MeshStandardMaterial({ color: 0xcfc6b8, roughness: 0.25, metalness: 0.1, transparent: true, opacity: 0.88 });
  const fang = new THREE.ConeGeometry(1, 1, 8);
  for (const [a, L] of [[-0.95, 0.35], [-0.55, 0.75], [-0.2, 0.42], [0.15, 0.95], [0.5, 0.5], [0.9, 0.62]]) {
    const up = new THREE.Mesh(fang, fangMat); up.scale.set(0.028, L, 0.028); up.rotation.set(Math.PI + 0.3, 0, a * 0.25); up.position.set(Math.sin(a) * 0.78, -0.3 - L / 2, 0.9 + Math.cos(a) * 0.7); dragon.add(up);
  }
  for (const [a, L] of [[-0.85, 0.7], [-0.4, 1.3], [0.05, 0.55], [0.35, 1.15], [0.8, 0.8]]) {
    const dn = new THREE.Mesh(fang, fangMat); dn.scale.set(0.032, L, 0.032); dn.rotation.set(-0.6, 0, -a * 0.3); dn.position.set(Math.sin(a) * 0.72, -0.7 + L / 2, 2.15 + Math.cos(a) * 0.6); dJaw.add(dn);
  }
  const eyeMat = new THREE.MeshStandardMaterial({ color: 0xc8d0d8, metalness: 1.0, roughness: 0.12, envMapIntensity: 2 });
  for (const s of [-1, 1]) {
    const e = new THREE.Mesh(new THREE.SphereGeometry(0.4, 24, 16), eyeMat); e.position.set(s * 0.62, 0.38, -0.2); dragon.add(e);
    const p = new THREE.Mesh(new THREE.SphereGeometry(0.22, 16, 12), new THREE.MeshStandardMaterial({ color: 0x000000, roughness: 0.05 })); p.position.set(s * 0.84, 0.4, -0.05); dragon.add(p);
    const red = new THREE.Mesh(new THREE.SphereGeometry(0.24, 16, 12), new THREE.MeshBasicMaterial({ color: new THREE.Color(5, 0.25, 0.18) }));
    red.position.set(s * 0.62, -0.18, -0.85); dragon.add(red); red.add(glowSprite(new THREE.Color(3.0, 0.18, 0.12), 1.5, false));
  }
  const barbel = new THREE.CatmullRomCurve3([V(0, -0.95, -0.4), V(0, -2.4, -1.0), V(0.35, -3.8, -1.4), V(0.1, -5.0, -1.1)]);
  dJaw.add(new THREE.Mesh(new THREE.TubeGeometry(barbel, 40, 0.04, 6), dMat));
  const tip = new THREE.Mesh(new THREE.SphereGeometry(0.13, 12, 8), new THREE.MeshBasicMaterial({ color: new THREE.Color(2.2, 0.5, 1.8) })); tip.position.copy(barbel.getPoint(1)); dJaw.add(tip);
  tip.add(glowSprite(new THREE.Color(1.4, 0.3, 1.2), 1.1));
}
const redLight = new THREE.PointLight(0xff2a1a, 0, 60, 1.5); redLight.position.set(0, -1.1, 1.6); dragon.add(redLight);
function dragonAt(t) {
  const a = T.danger, b = T.hunt, c = LN.drag1.t1 + 0.4;
  if (t < b) { const k = smooth(a, b, t) * 0.85 + clamp((t - a) / (b - a)) * 0.15; return [V(-14, 7, -88).lerp(V(-9, 5, -40), k), V(0.08, -0.03, 1)]; }
  if (t < c + 0.5) { const k = (t - b) / (c - b); return [V(-9, 5, -40).lerp(V(-9.6, 4.8, -32), k), V(-0.05, -0.02, 1)]; }
  const p0 = Math.min(T.off + 1.0, T.saved - 4.0), p1 = T.saved + 0.8;
  if (t < p0) return [V(-26, 5, -19), V(1, 0, 0.03)];
  if (t < p1) { const k = (t - p0) / (p1 - p0); return [V(-26, 5.1, -19.2).lerp(V(28, 4.2, -17.6), k), V(1, -0.02, 0.03)]; }
  const k = (t - p1) / 4; return [V(28, 4.2, -17.6).lerp(V(52, 3.2, -36), k), V(1, -0.03, -0.75)];
}

// ---------- the sparks that become Glim's light ----------
const SPK = 160, spkStart = [], spkT = [];
for (let i = 0; i < SPK; i++) { const a = R() * 6.28, b = (R() - 0.5) * 2.4, r = 2.2 + R() * 2.4; spkStart.push(V(Math.cos(a) * r, b, Math.sin(a) * r)); spkT.push([T.look - 0.6 + R() * 1.6, 1.0 + R() * 0.7]); }
const spkGeo = new THREE.BufferGeometry(); spkGeo.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(SPK * 3), 3));
const sparks = new THREE.Points(spkGeo, new THREE.PointsMaterial({ size: 0.06, map: sprite, color: new THREE.Color(2.4, 1.8, 0.7), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
sparks.frustumCulled = false; scene.add(sparks);


// ======================= the director: everything below is planned from the episode =======================
const lines = EP.lines;
const EXPR = { neutral: [-0.95, 0.24, 0.2], happy: [-0.85, 0.27, 0.85], excited: [-1.25, 0.32, 1.0], curious: [-1.05, 0.27, 0.3],
  sad: [-0.5, 0.22, -0.8], scared: [-1.2, 0.15, -0.5], determined: [-0.3, 0.22, 0.1], whisper: [-0.8, 0.25, 0.1], shout: [-1.1, 0.2, 0.2] };
const REACT = { neutral: 'neutral', happy: 'happy', excited: 'happy', curious: 'curious', sad: 'sad', scared: 'scared', determined: 'curious', whisper: 'curious', shout: 'scared' };
function exprTrack(who) {          // [lid, pupil, smile] over time: speakers act, listeners react
  const keys = [[0, 'neutral']];
  for (const l of lines) {
    if (l.who === 'NARR') continue;
    keys.push([l.t0 - 0.15, l.who === 'VILLAIN' ? 'scared' : l.who === who ? l.emotion : (REACT[l.emotion] || 'neutral')]);
  }
  if (E.danger != null) keys.push([T.danger + 0.3, 'scared']);
  if (E.off != null) keys.push([T.off + 0.3, 'whisper']);
  if (E.glow != null) keys.push([T.glow + 0.2, who === 'GLIM' ? 'excited' : 'happy']);
  if (E.party != null) keys.push([T.party, 'happy']);
  keys.sort((a, b) => a[0] - b[0]);
  const ex = e => EXPR[e] || EXPR.neutral;
  return [0, 1, 2].map(k => keyed(keys.flatMap(([tt, e], i) => [[tt, ex(i ? keys[i - 1][1] : e)[k]], [tt + 0.3, ex(e)[k]]])));
}
const glimExpr = exprTrack('GLIM'), dotExpr = exprTrack('DOT');
const blinksFor = seed => { const out = []; let t = 1.2 + seed; while (t < DUR) { out.push(t); t += 2.6 + ((t * 7.3 + seed * 13) % 2.2); } return out; };
const G_BLINKS = blinksFor(0.4), D_BLINKS = blinksFor(1.3);
const blinkOver = (lid, list, t) => { for (const b of list) lid = Math.max(lid, lerp(lid, 1.57, clamp(1 - Math.abs(t - b) / 0.09))); return lid; };
const squeezeAt = t => { const s = T.strain; return smooth(s + 0.4, s + 0.55, t) * (1 - smooth(s + 0.95, s + 1.1, t)) + smooth(s + 1.45, s + 1.6, t) * (1 - smooth(s + 1.9, s + 2.05, t)); };
const reOn = Math.min(T.glow, T.party);
function lureAt(t) {
  const s = T.strain;
  if (t > s + 1.05 && t < s + 1.2) return 0.45 * (Math.sin(t * 160) > 0 ? 1 : 0.3);
  if (t > s + 1.95 && t < s + 2.05) return 0.22;
  if (t > T.look + 0.5 && t < T.look + 0.62) return 0.5;
  if (t > T.look + 0.85 && t < T.look + 1.02) return 0.7;
  if (t > T.glow) return smooth(T.glow, T.glow + 0.55, t) * (1 + 0.07 * Math.sin(t * 2.4));
  if (EP.glim_glows) return 0.85 * (1 - smooth(T.off, T.off + 0.3, t) + smooth(T.party, T.party + 0.5, t)) * (1 + 0.06 * Math.sin(t * 2.4));
  return 0;
}
const dotGlowAt = t => (1 - smooth(T.off + 0.05, T.off + 0.35, t)) + smooth(reOn - 0.25, reOn + 0.05, t) * 1.15;
const crowdGlow = (t, dist) => { const d = Math.min(2.0, dist / 4) * 0.45; return (1 - smooth(T.off + d, T.off + d + 0.35, t)) + smooth(T.party + d * 0.6, T.party + d * 0.6 + 0.5, t) * 1.15; };
const lineAt = t => lines.find(l => t >= l.t0 - 0.1 && t < l.t1 + 0.15);

// shots: one per line (who speaks decides), plus the story events; repeated set-ups merge into one move
const shots = [{ t0: 0, kind: 'wide', who: '' }];
let nChar = 0;
lines.forEach(l => {
  const t0 = Math.max(0, l.t0 - 0.12);
  let kind;
  if (l.who === 'NARR') kind = t0 >= T.fact - 0.5 || t0 >= T.party ? 'pull' : 'wide';
  else if (l.who === 'VILLAIN') kind = 'villain';
  else { nChar += 1; kind = l.emotion === 'shout' ? 'shout' : (nChar === 1 || nChar % 4 === 0) ? 'two' : 'single'; }
  shots.push({ t0, kind, who: l.who, n: nChar });
});
for (const [ev, kind] of [[E.danger, 'dangerWide'], [E.off, 'darkWide'], [E.glow, 'glowClose'], [E.party, 'pull']]) if (ev != null) shots.push({ t0: ev, kind, who: 'GLIM' });
shots.sort((a, b) => a.t0 - b.t0);
for (let i = shots.length - 1; i > 0; i--) if (shots[i].kind === shots[i - 1].kind && shots[i].who === shots[i - 1].who) shots.splice(i, 1);
for (let i = 1; i < shots.length; i++) if (shots[i - 1].kind === 'pull') shots[i].kind = 'pull';    // once we pull back, we stay back
const shotAt = t => { let s = shots[0]; for (const x of shots) if (x.t0 <= t) s = x; return s; };
const shotEnd = s => { const i = shots.indexOf(s); return i + 1 < shots.length ? shots[i + 1].t0 : DUR; };

const shotCam = V(0, 0, 10);
const faceYaw = (pos, target, k) => { const a = V(target.x - pos.x, 0, target.z - pos.z).normalize(), b = V(shotCam.x - pos.x, 0, shotCam.z - pos.z).normalize(); a.lerp(b, k); return Math.atan2(a.x, a.z); };
const THREAT = V(-8, 4, -60);
function camFor(s, t) {
  const k = ease(clamp((t - s.t0) / Math.max(0.6, shotEnd(s) - s.t0))), L = (a, b) => a.clone().lerp(b, k);
  const side = (s.n || 0) % 2 ? 0.3 : -0.15;
  switch (s.kind) {
    case 'two': return [L(V(-1.2, 0.9, 11.4), V(-1.1, 0.8, 10.6)), V(-1.15, 0.45, 0), 42];
    case 'single': return s.who === 'DOT'
      ? [L(D0.clone().add(V(2.0 + side, 0.55, 6.2)), D0.clone().add(V(1.8 + side, 0.5, 5.6))), D0.clone().add(V(0.5, 0.1, 0.3)), 40]
      : [L(V(-0.7 + side, 0.8, 7.2), V(-0.55 + side, 0.75, 6.5)), V(-0.4, 0.3, 0), 38];
    case 'shout': return s.who === 'DOT' ? [L(D0.clone().add(V(2.6, 1.0, 6.4)), D0.clone().add(V(2.3, 0.95, 5.8))), D0.clone().add(V(0.3, 0.75, 0)), 42]
      : [L(V(1.2, 1.0, 7.4), V(1.0, 0.95, 6.8)), V(-0.4, 0.8, 0), 42];
    case 'villain': { const [h] = dragonAt(t); return [h.clone().add(V(3.4 - k * 0.8, 1.0, 9.6 - k * 2.4)), h.clone().add(V(0, -0.6, 0.4)), 40]; }
    case 'dangerWide': return [L(V(2.6, 2.6, 10.8), V(2.3, 2.7, 10.0)), L(V(-6, 3.0, -20), V(-6.5, 3.3, -22)), 42];
    case 'darkWide': return [L(V(2.8, 2.3, 9.0), V(2.4, 2.4, 8.2)), V(-5.5, 2.6, -15), 42];
    case 'glowClose': return [L(V(-0.3, 0.85, 7.0), V(-0.2, 0.8, 6.2)), L(V(-0.3, 0.35, 0), V(-0.3, 0.42, 0)), 38];
    case 'pull': { const kk = ease(clamp((t - s.t0) / 8)); return [V(-0.2, 0.8, 6.4).lerp(V(5.5, 6.5, 19), kk), V(-0.3, 0.4, 0).lerp(V(-1, 0.6, -3), kk), lerp(38, 46, kk)]; }
    default: return [L(V(5, 3.4, 10), V(4.2, 3.0, 8.4)), L(V(-3.8, 1.4, -8), V(-3.4, 1.1, -7)), 42];
  }
}
function placeCamera(t) {
  const [p, l, fov] = camFor(shotAt(t), t);
  key.intensity = keyAt(t);
  camera.position.copy(p); camera.fov = fov; camera.updateProjectionMatrix(); camera.lookAt(l);
  camera.rotation.z += 0.006 * Math.sin(t * 0.7); camera.updateMatrixWorld();
  shotCam.copy(p);
}
function yawFor(who, t, p, s) {
  const other = who === 'GLIM' ? D0 : G0;
  if (s.kind === 'dangerWide') return faceYaw(p, THREAT, 0);
  if (s.kind === 'darkWide') return faceYaw(p, C, 0);
  if (t > T.danger && t < T.hunt && (s.kind === 'two' || s.kind === 'villain' || s.kind === 'wide')) return faceYaw(p, THREAT, 0.35);
  if (s.kind === 'pull') return faceYaw(p, shotCam, 0.2);
  return faceYaw(p, other, who === 'GLIM' ? 0.55 : 0.68);
}
function lookFor(who, t, s, lure) {
  const other = who === 'GLIM' ? D0 : G0, cur = lineAt(t);
  if (who === 'GLIM' && t > T.strain && t < T.strain + 2.2) return lure;
  if (t > T.look - 0.6 && t < T.glow + 0.8) return lure;
  if ((t > T.danger && t < T.hunt) || (t > T.off && t < T.saved)) return dragonAt(t)[0];
  if (cur && cur.who === 'VILLAIN') return dragonAt(t)[0];
  if (cur && cur.who === 'NARR') return shotCam;
  if (s.kind === 'pull') return shotCam;
  return other.clone().add(V(0, 0.3, 0));
}

function animate(t) {
  snowU.uTime.value = t; bokehU.uTime.value = t; bokehU.uGalaxy.value = smooth(T.party + 0.8, T.party + 4.0, t);
  const s = shotAt(t);
  // Glim
  const gp = G0.clone(); gp.y += 0.08 * Math.sin(t * 1.4) + 0.04 * Math.sin(t * 2.3);
  glim.position.copy(gp); glim.rotation.set(0, yawFor('GLIM', t, gp, s), 0.04 * Math.sin(t * 0.9));
  const sqz = squeezeAt(t), cur = lineAt(t);
  const pop = cur && cur.emotion === 'shout' && cur.who === 'GLIM' ? Math.exp(-((t - cur.t0 - 0.1) ** 2) / 0.02) * 0.07 : 0;
  const sq = 1 - 0.08 * sqz + pop, pf = 1 + 0.05 * sqz;
  gBody.scale.set(pf / Math.sqrt(sq), pf * sq, pf / Math.sqrt(sq));
  gFins.forEach((f, i) => { f.rotation.y = (i ? -1 : 1) * (0.25 + 0.35 * Math.sin(t * 5 + i)); });
  gTail.rotation.y = 0.35 * Math.sin(t * 3.2);
  gRod.rotation.set(0.1 * Math.sin(t * 1.3), 0.12 * Math.sin(t * 0.9), 0);
  const k = lureAt(t);
  gBulbMat.emissiveIntensity = k * 2.4; gBulbGlow.scale.setScalar(0.12 + k * 0.5); gBulbGlow.material.opacity = Math.min(1, k * 1.1); gLureLight.intensity = k * 5;
  glim.updateMatrixWorld(true);
  const lure = gBulb.getWorldPosition(V(0, 0, 0));
  const darkness = smooth(T.off, T.off + 1.2, t) * (1 - smooth(reOn, reOn + 0.7, t));
  const [gl, gpu, gsm] = glimExpr.map(f => f(t));
  const lidG = Math.max(gl, sqz > 0.5 ? 0.72 : -9);
  aimEyes(glimEyes, lookFor('GLIM', t, s, lure), blinkOver(lidG, G_BLINKS, t), gpu, 1 - 0.4 * darkness);
  const gTalk = mouthEnv('GLIM', t), wonder = smooth(T.glow + 0.1, T.glow + 0.3, t) * (1 - smooth(T.glow + 0.9, T.glow + 1.2, t)) * 0.55;
  setMouth(glimMouth, gsm * (1 - 0.5 * Math.min(1, gTalk * 2)), Math.max(wonder, clamp((gTalk - 0.05) * 1.25)));
  gCheeks.opacity = 0.12 + 0.35 * Math.max(0, gsm - 0.5);
  // Dot
  const dp = D0.clone(); dp.y += 0.07 * Math.sin(t * 1.7 + 1) + (cur && cur.who === 'DOT' && cur.emotion === 'excited' ? 0.12 * Math.abs(Math.sin((t - cur.t0) * 7)) : 0);
  dot.position.copy(dp); dot.rotation.set(0, yawFor('DOT', t, dp, s), 0.05 * Math.sin(t * 1.1));
  dFins.forEach((f, i) => { f.rotation.y = (i ? -1 : 1) * (0.3 + 0.4 * Math.sin(t * 6 + i)); });
  dTail.rotation.y = 0.4 * Math.sin(t * 4.5);
  const dg = dotGlowAt(t); photoMat.color.setRGB(0.35 * dg, 1.5 * dg, 2.9 * dg); dotLight.intensity = 1.6 * dg;
  dot.updateMatrixWorld(true);
  const [dl, dpu, dsm] = dotExpr.map(f => f(t));
  aimEyes(dotEyes, lookFor('DOT', t, s, lure), blinkOver(dl, D_BLINKS, t), dpu, 1 - 0.4 * darkness);
  const dTalk = mouthEnv('DOT', t);
  setMouth(dotMouth, dsm * (1 - 0.5 * Math.min(1, dTalk * 2)), clamp((dTalk - 0.05) * 1.3));
  // sparks that become Glim's light
  const sp = spkGeo.attributes.position.array;
  for (let i = 0; i < SPK; i++) {
    const [t0, dur] = spkT[i], e = clamp((t - t0) / dur), a = e * 4.5, st = spkStart[i];
    _v.set(st.x * Math.cos(a) - st.z * Math.sin(a), st.y, st.x * Math.sin(a) + st.z * Math.cos(a)).multiplyScalar(1 - ease(e)).add(lure);
    if (t < t0 || e >= 1) _v.set(0, -999, 0);
    sp.set([_v.x, _v.y, _v.z], i * 3);
  }
  spkGeo.attributes.position.needsUpdate = true;
  // the crowd: idle, trembling in danger, dark, then a swirl around Glim
  const swirl = smooth(T.party, T.party + 2.5, t), fear = smooth(T.danger + 0.5, T.danger + 2, t) * (1 - smooth(T.saved, T.saved + 3, t));
  let glowSum = 0, n = 0, di = 0;
  const center = C.clone().lerp(G0.clone().add(V(-1.5, 1.5, -4.5)), swirl);
  for (const [i, f] of crowd.entries()) {
    const a2 = f.ph + t * f.sp * f.dir + swirl * t * 0.35 * f.dir, r = lerp(f.r, f.r * 1.4 + 1.6, swirl);
    _v.set(Math.cos(a2) * r, f.y * (1 - 0.3 * fear) + 0.2 * Math.sin(t * 1.1 + f.ph), Math.sin(a2) * r * 0.6).add(center);
    _v.x += fear * 0.03 * Math.sin(t * 37 + i); _v.y += fear * 0.03 * Math.cos(t * 41 + i);
    f.g.position.copy(_v); f.g.scale.setScalar(f.s); f.g.rotation.set(0, a2 + (f.dir > 0 ? 0 : Math.PI), 0);
    f.tail.rotation.y = -Math.PI / 2 + 0.4 * Math.sin(t * 9 + i);
    f.glow = crowdGlow(t, f.g.position.distanceTo(G0)); glowSum += f.glow; n++;
    f.g.updateMatrixWorld();
    for (const d of DOTS) {
      _w.copy(d).applyMatrix4(f.g.matrixWorld); _m4.makeTranslation(_w.x, _w.y, _w.z).scale(_v.setScalar(f.s));
      dots.setMatrixAt(di, _m4); dots.setColorAt(di, _col.setRGB(0.35, 1.5, 2.9).multiplyScalar(f.glow)); di++;
    }
  }
  dots.instanceMatrix.needsUpdate = true; dots.instanceColor.needsUpdate = true;
  for (const [i, j] of jellies.entries()) {
    const off = j.off.clone().multiplyScalar(lerp(1, 1.3, swirl)).applyAxisAngle(V(0, 1, 0), swirl * t * 0.12);
    const pulse = 0.5 + 0.5 * Math.sin(t * 2.4 + j.ph);
    j.bell.position.copy(center).add(off).add(V(fear * 0.02 * Math.sin(t * 33 + i), 0.25 * Math.sin(t * 1.2 + j.ph) + pulse * 0.07, 0));
    const g = crowdGlow(t, j.bell.position.distanceTo(G0)); glowSum += g; n++;
    j.u.uPulse.value = pulse; j.u.uGlow.value = 0.75 * g;
    const arr = j.tent.geometry.attributes.position.array; let q = 0; const bp = j.bell.position, r = j.s * (1 - pulse * 0.12);
    for (let a = 0; a < j.TN; a++) {
      const ang = a / j.TN * Math.PI * 2 + j.ph; let px = bp.x + Math.cos(ang) * r * 0.9, py = bp.y, pz = bp.z + Math.sin(ang) * r * 0.9;
      for (let sg = 0; sg < j.SEG; sg++) {
        const seg = j.len * j.s / j.SEG * 1.3, nx = px + Math.sin(t * 1.4 + sg * 0.4 + a) * 0.018 * sg * j.s, ny = py - seg, nz = pz + Math.cos(t * 1.1 + sg * 0.35 + a * 1.7) * 0.018 * sg * j.s;
        arr.set([px, py, pz, nx, ny, nz], q); q += 6; px = nx; py = ny; pz = nz;
      }
    }
    j.tent.geometry.attributes.position.needsUpdate = true; j.tent.material.opacity = Math.min(1, g);
  }
  crowdLight.position.copy(center); crowdLight.intensity = 9 * glowSum / n;
  // the villain (only in episodes that have one); its jaw moves with its voice
  const [hp, hd] = dragonAt(t);
  dragon.visible = !!EP.has_villain && t > T.danger - 0.1 && t < T.saved + 5;
  dragon.position.copy(hp); dragon.lookAt(_v.copy(hp).add(hd)); dragonU.uTime.value = t;
  dJaw.rotation.x = 0.32 + mouthEnv('VILLAIN', t) * 0.35;
  redLight.intensity = dragon.visible ? 70 * smooth(T.danger + 0.2, T.danger + 1.5, t) : 0;
}
const _m4 = new THREE.Matrix4(), _col = new THREE.Color();

// ---------- on-screen text ----------
const $ = id => document.getElementById(id);
const WHO = { GLIM: ['GLIM', '#ffd27a'], DOT: ['DOT', '#7fe0ff'], VILLAIN: ['???', '#ff6a5a'], NARR: ['', '#fff'] };
$('series').textContent = EP.series || ''; $('hookText').textContent = EP.hook || '';
$('fact').textContent = EP.endcard.fact; $('detail').textContent = EP.endcard.detail;
$('question').textContent = EP.endcard.question ? `💬 ${EP.endcard.question}` : ''; $('brand').textContent = EP.endcard.brand || '';
let subId = null;
function updateUI(t) {
  const ln = lines.find(l => t >= l.t0 - 0.08 && t < l.t1 + 0.4 && l.t0 < T.fact - 0.3 && l.emotion !== 'shout');
  const sub = $('sub');
  if (ln) {
    if (subId !== ln.id) {
      const [name, col] = WHO[ln.who] || [ln.who, '#fff'];
      $('who').textContent = name; $('who').style.display = name ? 'inline-block' : 'none'; $('who').style.color = col;
      $('txt').innerHTML = ln.text.split(' ').map(w => `<span>${w.replace(/</g, '&lt;')}</span>`).join(' ');
      sub.className = 'sub' + (ln.who === 'NARR' ? ' narr' : ''); subId = ln.id;
    }
    const words = [...$('txt').children], total = ln.text.length; let acc = 0;
    words.forEach(w => { const at = ln.t0 + (acc / total) * (ln.t1 - ln.t0) * 0.96; w.classList.toggle('on', t >= at - 0.04); acc += w.textContent.length + 1; });
    sub.style.opacity = smooth(ln.t0 - 0.08, ln.t0 + 0.06, t) * (1 - smooth(ln.t1 + 0.2, ln.t1 + 0.4, t));
  } else sub.style.opacity = 0;
  const hk = smooth(0.1, 0.4, t) * (1 - smooth(2.4, 2.8, t));
  $('hook').style.opacity = hk; $('hook').style.transform = `scale(${0.94 + 0.06 * hk})`;
  const co = lines.find(l => l.callout && t >= l.t0 + 0.05 && t < l.t1 + 0.6), callout = $('callout');
  if (co) {
    callout.textContent = co.callout;
    const a = smooth(co.t0 + 0.05, co.t0 + 0.2, t) * (1 - smooth(co.t1 + 0.4, co.t1 + 0.6, t));
    callout.style.opacity = a; callout.style.transform = `scale(${0.7 + 0.3 * smooth(co.t0 + 0.05, co.t0 + 0.2, t) + 0.12 * Math.exp(-((t - co.t0 - 0.22) ** 2) / 0.01)})`;
  } else callout.style.opacity = 0;
  const sh = lines.find(l => l.emotion === 'shout' && t >= l.t0 - 0.05 && t < l.t1 + 0.4), b = $('bubble');
  if (sh) {
    const head = (sh.who === 'DOT' ? dot : glim).localToWorld(V(0, sh.who === 'DOT' ? 1.0 : 1.75, 0.2)).project(camera);
    b.textContent = sh.text.toUpperCase();
    b.style.left = (((head.x + 1) / 2) * W - 120) + 'px'; b.style.top = (((1 - head.y) / 2) * H - 190) + 'px';
    const a = smooth(sh.t0 - 0.05, sh.t0 + 0.12, t) * (1 - smooth(sh.t1 + 0.2, sh.t1 + 0.4, t));
    b.style.opacity = a; b.style.transform = `scale(${0.6 + 0.4 * a + 0.15 * Math.exp(-((t - sh.t0 - 0.12) ** 2) / 0.01)}) rotate(-3deg)`;
  } else b.style.opacity = 0;
  $('end').style.opacity = smooth(T.fact, T.fact + 0.7, t);
  $('fade').style.opacity = Math.max(1 - smooth(0, 0.35, t), smooth(DUR - 0.45, DUR, t));
}

const rt = new THREE.WebGLRenderTarget(W, H, { type: THREE.HalfFloatType, samples: 4 });
const composer = new EffectComposer(renderer, rt);
composer.addPass(new RenderPass(scene, camera));
composer.addPass(new UnrealBloomPass(new THREE.Vector2(W, H), 0.62, 0.6, 0.8));
composer.addPass(new OutputPass());
window.DUR = DUR;
window.renderAt = t => { placeCamera(t); animate(t); updateUI(t); composer.render(); return true; };
window.renderAt(1.0);
await document.fonts.ready;
window.ready = true;
