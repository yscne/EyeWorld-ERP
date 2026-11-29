/* OptiFlow 3D Glasses Studio — parametric frame builder.
 * Drives a Three.js scene with glasses geometry generated from product data:
 * shape preset, frame color, lens tint, and size. No external models needed. */
import * as THREE from '../vendor/three.module.min.js';

const PALETTE = {
  black:    { c: 0x17181c, metal: 0.05, rough: 0.42 },
  tortoise: { c: 0x6b3f1d, metal: 0.05, rough: 0.38 },
  gunmetal: { c: 0x53585f, metal: 0.85, rough: 0.32 },
  gold:     { c: 0xc9a24b, metal: 0.95, rough: 0.28 },
  crystal:  { c: 0xdfe3e8, metal: 0.02, rough: 0.15 },
  navy:     { c: 0x1d2c4f, metal: 0.08, rough: 0.4 },
  burgundy: { c: 0x5c1a24, metal: 0.06, rough: 0.4 },
  matte_green: { c: 0x3d5245, metal: 0.05, rough: 0.55 },
};
export const COLOR_NAMES = Object.keys(PALETTE);
export const TINTS = {
  clear:   { c: 0xffffff, opacity: 0.12 },
  gray:    { c: 0x8a9099, opacity: 0.62 },
  brown:   { c: 0x8a5a2a, opacity: 0.6 },
  blue:    { c: 0x3a6ea5, opacity: 0.5 },
  green:   { c: 0x3f7d54, opacity: 0.55 },
  photo:   { c: 0x6f7d8c, opacity: 0.42 },
};

/* Shape presets: rim half-width/height, thickness, roundness, bridge lift,
 * wire (metal) frame, cat (cat-eye corner lift). */
export const SHAPES = {
  wayfarer: { w: 1.05, h: 0.72, t: 0.14, round: 0.22, bridge: 0.5, wire: false },
  round:    { w: 0.82, h: 0.82, t: 0.1,  round: 1.0,  bridge: 0.55, wire: false },
  aviator:  { w: 1.0,  h: 0.86, t: 0.06, round: 0.75, bridge: 0.35, wire: true  },
  cateye:   { w: 1.0,  h: 0.68, t: 0.12, round: 0.4,  bridge: 0.45, wire: false, cat: 0.28 },
  square:   { w: 1.02, h: 0.68, t: 0.13, round: 0.1,  bridge: 0.5,  wire: false },
};

function rimShape(s) {
  // Rounded-rectangle outline for one rim, centered at origin.
  const shape = new THREE.Shape();
  const w = s.w, h = s.h, r = Math.max(0.06, s.round * Math.min(w, h) * 0.9);
  const cat = s.cat || 0; // cateye: lift outer-top corner
  shape.moveTo(-w + r, -h);
  shape.lineTo(w - r, -h);
  shape.quadraticCurveTo(w, -h, w, -h + r - cat * 0.3);
  shape.lineTo(w, h - r + cat);
  shape.quadraticCurveTo(w, h + cat, w - r * 0.6, h + cat);
  shape.lineTo(-w + r, h);
  shape.quadraticCurveTo(-w, h, -w, h - r);
  shape.lineTo(-w, -h + r);
  shape.quadraticCurveTo(-w, -h, -w + r, -h);
  return shape;
}

function rimMesh(s, mat) {
  // Rim band = extruded outline with a smaller hole; wire frames use a tube ring.
  if (s.wire) {
    const pts = rimShape(s).getPoints(48);
    const curve = new THREE.CatmullRomCurve3(
      pts.map(p => new THREE.Vector3(p.x, p.y, 0)), true);
    return new THREE.Mesh(new THREE.TubeGeometry(curve, 96, s.t * 0.32, 12, true), mat);
  }
  const inner = rimShape({ ...s, w: s.w - s.t * 0.55, h: s.h - s.t * 0.55 });
  const outer = rimShape(s);
  outer.holes.push(inner);
  const geo = new THREE.ExtrudeGeometry(outer, {
    depth: s.t * 0.9, bevelEnabled: true, bevelThickness: s.t * 0.22,
    bevelSize: s.t * 0.2, bevelSegments: 3, curveSegments: 24,
  });
  geo.center();
  return new THREE.Mesh(geo, mat);
}

function lensMesh(s, mat) {
  const shape = rimShape({ ...s, w: s.w - s.t * 0.55, h: s.h - s.t * 0.55 });
  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: 0.045, bevelEnabled: true, bevelThickness: 0.02,
    bevelSize: 0.03, bevelSegments: 2, curveSegments: 24,
  });
  geo.center();
  return new THREE.Mesh(geo, mat);
}

function tube(points, radius, mat, seg = 32) {
  const curve = new THREE.CatmullRomCurve3(points);
  return new THREE.Mesh(new THREE.TubeGeometry(curve, seg, radius, 10, false), mat);
}

/* Builds one glasses group. */
export function buildGlasses({ shapeKey = 'wayfarer', colorName = 'black',
                               tintName = 'clear', size = 1.0 } = {}) {
  const s = { ...SHAPES[shapeKey] };
  const pal = PALETTE[colorName] || PALETTE.black;
  const tint = TINTS[tintName] || TINTS.clear;
  const g = new THREE.Group();

  const frameMat = new THREE.MeshPhysicalMaterial({
    color: pal.c, metalness: pal.metal, roughness: pal.rough,
    clearcoat: s.wire ? 0.4 : 0.9, clearcoatRoughness: 0.25,
  });
  const lensMat = new THREE.MeshPhysicalMaterial({
    color: tint.c, metalness: 0, roughness: 0.05, transmission: 0.9,
    thickness: 0.12, opacity: tint.opacity, transparent: true,
    ior: 1.5, clearcoat: 1, clearcoatRoughness: 0.06,
    side: THREE.DoubleSide, depthWrite: false,
  });

  const gap = 0.09; // between rims
  const rimL = rimMesh(s, frameMat); rimL.position.x = -(s.w + gap);
  const rimR = rimMesh(s, frameMat); rimR.position.x = (s.w + gap);
  const lensL = lensMesh(s, lensMat); lensL.position.x = -(s.w + gap); lensL.position.z = 0.02;
  const lensR = lensMesh(s, lensMat); lensR.position.x = (s.w + gap); lensR.position.z = 0.02;
  g.add(rimL, rimR, lensL, lensR);

  // bridge: slight arch between rims
  const bw = (s.w + gap) - s.w + 0.02;
  g.add(tube([
    new THREE.Vector3(-bw, s.bridge * 0.12, 0.02),
    new THREE.Vector3(0, s.bridge * 0.34 + 0.04, 0.04),
    new THREE.Vector3(bw, s.bridge * 0.12, 0.02),
  ], s.wire ? 0.035 : 0.07, frameMat, 16));

  // nose pads
  const padMat = new THREE.MeshPhysicalMaterial({
    color: 0xd9cfc4, roughness: 0.5, metalness: 0, clearcoat: 0.6 });
  for (const sx of [-1, 1]) {
    const pad = new THREE.Mesh(new THREE.CapsuleGeometry(0.05, 0.09, 4, 8), padMat);
    pad.position.set(sx * (bw + 0.02), -0.12, -0.05);
    pad.rotation.z = sx * 0.5;
    g.add(pad);
  }

  // temples: hinge → straight back → curve down behind the ear
  const hingeX = (s.w + gap) + s.w - 0.02;
  const templeLen = 2.5 * size + (s.wire ? 0.15 : 0);
  for (const sx of [-1, 1]) {
    const hinge = new THREE.Mesh(new THREE.CylinderGeometry(0.06, 0.06, 0.16, 10), frameMat);
    hinge.rotation.x = Math.PI / 2;
    hinge.position.set(sx * hingeX, 0.06, -0.02);
    g.add(hinge);
    g.add(tube([
      new THREE.Vector3(sx * hingeX, 0.06, -0.04),
      new THREE.Vector3(sx * (hingeX + 0.06), 0.05, -templeLen * 0.45),
      new THREE.Vector3(sx * (hingeX + 0.02), 0.03, -templeLen * 0.8),
      new THREE.Vector3(sx * (hingeX - 0.02), -0.25, -templeLen),
      new THREE.Vector3(sx * (hingeX - 0.05), -0.62, -templeLen * 1.06),
    ], s.wire ? 0.035 : 0.065, frameMat, 48));
  }
  g.scale.setScalar(1.15 * size);
  return g;
}

/* Contact-lens dome — a translucent curved shell shown instead of full frames. */
export function buildContactLens({ tintName = 'blue' } = {}) {
  const tint = TINTS[tintName] || TINTS.blue;
  const mat = new THREE.MeshPhysicalMaterial({
    color: tint.c, metalness: 0, roughness: 0.03, transmission: 0.95,
    thickness: 0.05, opacity: Math.max(tint.opacity, 0.25), transparent: true,
    ior: 1.4, clearcoat: 1, side: THREE.DoubleSide, depthWrite: false,
  });
  const g = new THREE.Group();
  const dome = new THREE.Mesh(
    new THREE.SphereGeometry(1.0, 48, 24, 0, Math.PI * 2, 0, Math.PI / 2.6), mat);
  dome.rotation.x = -Math.PI / 2;
  const ring = new THREE.Mesh(
    new THREE.TorusGeometry(0.94, 0.035, 12, 64),
    new THREE.MeshPhysicalMaterial({ color: 0x2c62a8, roughness: 0.2, clearcoat: 1 }));
  ring.rotation.x = Math.PI / 2;
  ring.position.y = 0.18;
  g.add(dome, ring);
  return g;
}

/* Viewer: renderer + custom orbit + lights + soft ground shadow.
 * Throws WebGLUnavailableError when the context cannot be created so callers
 * can fall back to a friendly message. */
export class WebGLUnavailableError extends Error {}

export function initViewer(canvas, { bg = 0xeef1f5 } = {}) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  } catch (e) {
    throw new WebGLUnavailableError(
      'WebGL is not available in this browser/session');
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(bg);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 100);

  scene.add(new THREE.HemisphereLight(0xffffff, 0x8899aa, 1.1));
  const key = new THREE.DirectionalLight(0xffffff, 2.2);
  key.position.set(2.5, 4, 3.5);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0xcfe0ff, 0.8);
  fill.position.set(-3, 1.5, 2);
  scene.add(fill);
  const rimLight = new THREE.DirectionalLight(0xffffff, 0.9);
  rimLight.position.set(0, 2.5, -4);
  scene.add(rimLight);

  // soft fake shadow (radial-gradient sprite)
  const c = document.createElement('canvas');
  c.width = c.height = 128;
  const ctx = c.getContext('2d');
  const grad = ctx.createRadialGradient(64, 64, 8, 64, 64, 64);
  grad.addColorStop(0, 'rgba(20,25,35,0.35)');
  grad.addColorStop(1, 'rgba(20,25,35,0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 128, 128);
  const shadow = new THREE.Mesh(
    new THREE.PlaneGeometry(5, 5),
    new THREE.MeshBasicMaterial({
      map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false }));
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = -1.35;
  scene.add(shadow);

  const state = {
    yaw: 0.5, pitch: 0.22, dist: 6.2, targetY: 0,
    auto: true, group: null, dragging: false, px: 0, py: 0,
  };

  function place() {
    camera.position.set(
      state.dist * Math.sin(state.yaw) * Math.cos(state.pitch),
      state.dist * Math.sin(state.pitch) + state.targetY + 0.6,
      state.dist * Math.cos(state.yaw) * Math.cos(state.pitch));
    camera.lookAt(0, state.targetY, 0);
  }
  function resize() {
    const w = canvas.clientWidth || canvas.parentElement.clientWidth;
    const h = canvas.clientHeight || 420;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }

  canvas.addEventListener('pointerdown', e => {
    state.dragging = true; state.auto = false;
    state.px = e.clientX; state.py = e.clientY;
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener('pointermove', e => {
    if (!state.dragging) return;
    state.yaw += (e.clientX - state.px) * 0.008;
    state.pitch = Math.max(-0.5, Math.min(1.1, state.pitch + (e.clientY - state.py) * 0.006));
    state.px = e.clientX; state.py = e.clientY;
  });
  canvas.addEventListener('pointerup', () => { state.dragging = false; });
  canvas.addEventListener('wheel', e => {
    e.preventDefault();
    state.dist = Math.max(3.2, Math.min(11, state.dist + e.deltaY * 0.004));
  }, { passive: false });

  function loop() {
    if (state.auto) state.yaw += 0.0035;
    place();
    renderer.render(scene, camera);
    requestAnimationFrame(loop);
  }
  window.addEventListener('resize', resize);
  resize();
  requestAnimationFrame(loop);

  return {
    setModel(group) {
      if (state.group) scene.remove(state.group);
      state.group = group;
      scene.add(group);
      state.yaw = 0.5; state.pitch = 0.22; state.dist = 6.2;
      state.auto = true;
    },
    get auto() { return state.auto; },
    setAuto(on) { state.auto = on; },
    view(yaw, pitch, dist) {
      state.yaw = yaw; state.pitch = pitch;
      if (dist) state.dist = dist;
      state.auto = false;
    },
    setBg(hex) { scene.background = new THREE.Color(hex); },
    snapshot() {
      renderer.render(scene, camera);
      return canvas.toDataURL('image/png');
    },
  };
}
