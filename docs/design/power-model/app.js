import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';
import { RoundedBoxGeometry } from './vendor/RoundedBoxGeometry.js';

// ---------------------------------------------------------------- renderer
const host = document.getElementById('app');
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.setSize(innerWidth, innerHeight);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
host.appendChild(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color('#11151b');
scene.fog = new THREE.Fog('#11151b', 150, 290);

const camera = new THREE.PerspectiveCamera(38, innerWidth / innerHeight, 0.1, 600);
camera.position.set(50, 42, 62);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(-16, 6, 0);
controls.enableDamping = true;
controls.dampingFactor = 0.07;
controls.minDistance = 30;
controls.maxDistance = 160;
controls.maxPolarAngle = Math.PI / 2.03;
controls.autoRotateSpeed = 0.7;

// ---------------------------------------------------------------- lights
scene.add(new THREE.HemisphereLight(0xdfefff, 0x181d24, 1.0));

const key = new THREE.DirectionalLight(0xffffff, 2.3);
key.position.set(55, 85, 45);
key.castShadow = true;
key.shadow.mapSize.set(2048, 2048);
key.shadow.camera.left = -75;
key.shadow.camera.right = 75;
key.shadow.camera.top = 70;
key.shadow.camera.bottom = -70;
key.shadow.camera.near = 10;
key.shadow.camera.far = 220;
key.shadow.bias = -0.0008;
scene.add(key);

const fill = new THREE.DirectionalLight(0x7fb7ff, 0.75);
fill.position.set(-70, 35, -50);
scene.add(fill);

const rim = new THREE.DirectionalLight(0xffc98a, 0.55);
rim.position.set(-35, 28, 70);
scene.add(rim);

// ---------------------------------------------------------------- floor
const floor = new THREE.Mesh(
  new THREE.PlaneGeometry(170, 125),
  new THREE.MeshStandardMaterial({ color: '#20252c', roughness: 0.96, metalness: 0.0 })
);
floor.rotation.x = -Math.PI / 2;
floor.position.y = -1.6;
floor.receiveShadow = true;
scene.add(floor);

const grid = new THREE.GridHelper(170, 34, 0x343c47, 0x272d35);
grid.position.y = -1.58;
scene.add(grid);

// ---------------------------------------------------------------- chassis 400 x 300 mm
const chassis = new THREE.Group();
scene.add(chassis);

const plate = rbox(40, 1, 30, 1.4, '#343a43', { metalness: 0.55, roughness: 0.42 });
plate.position.y = -0.5;
plate.castShadow = true;
plate.receiveShadow = true;
chassis.add(plate);

// mounting holes
for (const [x, z] of [[-18, -13], [18, -13], [-18, 13], [18, 13]]) {
  const hole = cyl(0.42, 0.42, 0.08, '#090b0e', { roughness: 0.8 });
  hole.position.set(x, 0.02, z);
  chassis.add(hole);
}

// rubber feet
for (const [x, z] of [[-17, -12], [17, -12], [-17, 12], [17, 12]]) {
  const foot = cyl(0.85, 0.85, 0.5, '#0c0e12', { roughness: 0.95 });
  foot.position.set(x, -1.25, z);
  chassis.add(foot);
}

// front edge label
const chassisLabelAnchor = new THREE.Object3D();
chassisLabelAnchor.position.set(0, 0.1, 14.2);
chassis.add(chassisLabelAnchor);


// ---------------------------------------------------------------- helpers
function material(color, opts = {}) {
  const { roughness = 0.62, metalness = 0.08, ...rest } = opts;
  return new THREE.MeshStandardMaterial({ color, roughness, metalness, ...rest });
}

function rbox(w, h, d, r, color, opts = {}) {
  const radius = Math.min(r, Math.min(w, h, d) / 2.05);
  const geo = radius > 0.01
    ? new RoundedBoxGeometry(w, h, d, 3, radius)
    : new THREE.BoxGeometry(w, h, d);
  const mesh = new THREE.Mesh(geo, material(color, opts));
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

function box(w, h, d, color, opts = {}) {
  return rbox(w, h, d, 0.01, color, opts);
}

function cyl(rt, rb, h, color, opts = {}, seg = 24) {
  const mesh = new THREE.Mesh(new THREE.CylinderGeometry(rt, rb, h, seg), material(color, opts));
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

function textTexture(text, opts = {}) {
  const {
    bg = '#04070a', fg = '#7ef4e7', w = 512, h = 256,
    font = '700 150px ui-monospace, SFMono-Regular, Menlo, monospace',
  } = opts;
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  const ctx = c.getContext('2d');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = fg;
  ctx.font = font;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, w / 2, h / 2 + 4);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 4;
  return tex;
}

function textPlane(text, width, height, opts = {}) {
  const geo = new THREE.PlaneGeometry(width, height);
  const mat = new THREE.MeshBasicMaterial({ map: textTexture(text, opts), transparent: false });
  return new THREE.Mesh(geo, mat);
}

const labels = [];
const labelHost = document.getElementById('labels');

function addLabel(obj, html, yOffset = 0, minStep = 0, dx = 0, dy = 0, maxStep = Infinity) {
  const el = document.createElement('div');
  el.className = 'label';
  el.innerHTML = html;
  labelHost.appendChild(el);
  labels.push({ el, obj, yOffset, minStep, dx, dy, maxStep });
}

addLabel(chassisLabelAnchor, '<b>底盘 400 × 300 mm</b>\n铝板 / 四角安装孔', 2.4, 0, 0, 26);

function isVisible(obj) {
  let node = obj;
  while (node) {
    if (!node.visible) return false;
    node = node.parent;
  }
  return true;
}

// ---------------------------------------------------------------- pads
const padMat = material('#14171c', { roughness: 0.96 });
const pads = new THREE.Group();
scene.add(pads);

function addPad(w, d, x, z) {
  const mesh = rbox(w, 0.45, d, 0.18, '#12151a', { roughness: 0.97 });
  mesh.position.set(x, 0.225, z);
  mesh.castShadow = false;
  pads.add(mesh);
}

addPad(20, 12, -10, -8.5); // power station
addPad(9, 14, 15.5, 7.5); // mac mini vertical stand
addPad(12.9, 17.4, -13.25, 6.0); // electronics box
addPad(9.6, 7.1, 5.5, 8.0); // 12V psu

// ---------------------------------------------------------------- power station
// 依据照片：电池组约 18 × 10 × 6.5 cm；上面逆变器约 10 × 10 × 7 cm。
const powerStation = new THREE.Group();
powerStation.position.set(-10, 0, -8.5);

// battery pack: heavy thing at the bottom
const battery = rbox(18, 6.5, 10, 0.7, '#191b1f', { roughness: 0.82 });
battery.position.y = 0.4 + 3.25;
powerStation.add(battery);

for (const side of [-1, 1]) {
  const red = rbox(1.2, 4.6, 8.8, 0.3, '#b3262e', { roughness: 0.55 });
  red.position.set(side * 9.05, 3.5, 0);
  powerStation.add(red);
}

const batteryStripe = rbox(16.2, 0.9, 0.16, 0.1, '#b3262e', { roughness: 0.55 });
batteryStripe.position.set(0, 2.9, 5.03);
powerStation.add(batteryStripe);

const batteryTop = rbox(17.4, 0.9, 9.2, 0.25, '#22252b', { roughness: 0.75 });
batteryTop.position.y = 6.75;
powerStation.add(batteryTop);

const cellBadge = textPlane('10 CELL · 18650', 7.2, 1.7, {
  bg: '#17191d', fg: '#f0f2f5', font: '600 48px -apple-system, BlinkMacSystemFont, sans-serif',
});
cellBadge.position.set(4.5, 4.35, 5.04);
powerStation.add(cellBadge);

// inverter body: 10 × 10 cm, sits on the left half of the battery pack
const inverter = rbox(10, 7, 10, 0.6, '#1d6d78', { roughness: 0.52, metalness: 0.18 });
inverter.position.set(-4, 10.4, 0);
powerStation.add(inverter);

const frontPanel = rbox(9.4, 4.9, 0.2, 0.14, '#0b0e13', { roughness: 0.45 });
frontPanel.position.set(-4, 10.6, 5.04);
powerStation.add(frontPanel);

const displayBezel = box(2.2, 1.5, 0.12, '#020406');
displayBezel.position.set(-7.2, 12.0, 5.14);
powerStation.add(displayBezel);

const display = textPlane('88.8', 1.95, 1.25, {
  bg: '#03070a', fg: '#7ef4e7', w: 384, h: 240,
  font: '700 150px ui-monospace, SFMono-Regular, Menlo, monospace',
});
display.position.set(-7.2, 12.0, 5.21);
powerStation.add(display);

// three USB ports stacked vertically under the display
const usbColors = ['#e8663c', '#39c46c', '#3f8cff'];
usbColors.forEach((color, i) => {
  const surround = box(1.5, 0.62, 0.12, '#05070a');
  surround.position.set(-7.2, 10.9 - i * 0.75, 5.13);
  powerStation.add(surround);
  const port = box(1.2, 0.38, 0.08, color, { metalness: 0.25, roughness: 0.35 });
  port.position.set(-7.2, 10.9 - i * 0.75, 5.2);
  powerStation.add(port);
});

// two AC outlets on the right half of the inverter front
for (const x of [-4.3, -0.7]) {
  const rim = rbox(3.0, 2.9, 0.22, 0.2, '#2b3139', { roughness: 0.55 });
  rim.position.set(x, 10.4, 5.1);
  powerStation.add(rim);
  const socket = rbox(2.7, 2.5, 0.24, 0.18, '#05070a', { roughness: 0.5 });
  socket.position.set(x, 10.4, 5.18);
  powerStation.add(socket);

  const hole1 = cyl(0.22, 0.22, 0.1, '#000000');
  hole1.rotation.x = Math.PI / 2;
  hole1.position.set(x - 0.6, 10.4, 5.33);
  powerStation.add(hole1);

  const hole2 = cyl(0.22, 0.22, 0.1, '#000000');
  hole2.rotation.x = Math.PI / 2;
  hole2.position.set(x + 0.6, 10.4, 5.33);
  powerStation.add(hole2);

  const ground = box(0.4, 0.4, 0.1, '#000000');
  ground.position.set(x, 9.6, 5.33);
  powerStation.add(ground);
}

// top switch + vents
const powerSwitch = rbox(1.6, 0.45, 0.9, 0.1, '#0a0c10');
powerSwitch.position.set(-0.9, 13.95, 2.8);
powerStation.add(powerSwitch);

const switchLed = cyl(0.11, 0.11, 0.08, '#e4564f', { metalness: 0.1, roughness: 0.3 });
switchLed.rotation.x = Math.PI / 2;
switchLed.position.set(-1.9, 13.95, 3.4);
powerStation.add(switchLed);

for (let i = 0; i < 4; i++) {
  const slot = box(1.0, 0.06, 0.22, '#090c10');
  slot.position.set(-6.9 + i * 1.5, 13.94, -3.1);
  powerStation.add(slot);
}

const inverterBadge = textPlane('AC 220V · 50Hz', 4.6, 0.9, {
  bg: '#123f46', fg: '#bfecec', font: '600 36px -apple-system, BlinkMacSystemFont, sans-serif',
});
inverterBadge.position.set(-3.9, 12.55, 5.14);
powerStation.add(inverterBadge);

// top power input (照片里逆变器的电源入口在顶部)
const topInlet = rbox(3.0, 0.8, 1.7, 0.12, '#080a0d', { roughness: 0.6 });
topInlet.position.set(-7.2, 13.95, -2.4);
powerStation.add(topInlet);

const topProngs = [-0.75, 0, 0.75];
for (const x of topProngs) {
  const prong = box(0.18, 0.35, 0.5, '#c9a84c', { metalness: 0.75, roughness: 0.3 });
  prong.position.set(-7.2 + x, 14.0, -2.4);
  powerStation.add(prong);
}

const topCableCurve = new THREE.CatmullRomCurve3([
  new THREE.Vector3(-7.2, 13.95, -2.4),
  new THREE.Vector3(-7.2, 15.2, -4.2),
  new THREE.Vector3(-10.5, 15.4, -6.2),
  new THREE.Vector3(-12.2, 9.0, -6.2),
]);
const topCable = new THREE.Mesh(
  new THREE.TubeGeometry(topCableCurve, 40, 0.18, 6, false),
  material('#111318', { roughness: 0.7 })
);
powerStation.add(topCable);

const topInletLabel = new THREE.Object3D();
topInletLabel.position.set(-7.2, 14.2, -2.4);
powerStation.add(topInletLabel);

powerStation.add(new THREE.Object3D()); // keep group non-empty
scene.add(powerStation);

addLabel(
  powerStation,
  '<b>电源 / 逆变器</b>\n电池 18 × 10 · 逆变器 10 × 10\n总高 13.5 cm · 顶部电源输入',
  17.5,
  1,
  -100,
  -20
);
addLabel(topInletLabel, '顶部电源输入', 2.0, 1, 50, -30);


// ---------------------------------------------------------------- Mac mini M4 (vertical)
// 立式：占地 3.4 × 12.7 cm，高 12.7 cm；底部散热面朝内，前后接口保持可用。
const mac = new THREE.Group();
mac.position.set(15.5, 0, 7.5);

const macStand = new THREE.Group();
mac.add(macStand);

const standBase = rbox(8.6, 0.5, 13.0, 0.2, '#2a2f37', { metalness: 0.5, roughness: 0.45 });
standBase.position.y = 0.7;
macStand.add(standBase);

for (const side of [-1, 1]) {
  const rail = rbox(0.5, 3.4, 12.6, 0.1, '#3a414b', { metalness: 0.6, roughness: 0.4 });
  rail.position.set(side * 1.95, 2.65, 0);
  macStand.add(rail);
}

const macBody = rbox(3.4, 12.7, 12.7, 0.5, '#c9cdd3', { metalness: 0.62, roughness: 0.34 });
macBody.position.y = 7.3;
mac.add(macBody);

// former bottom face is now the inward-facing side: vents + power switch
for (const radius of [1.6, 2.7, 3.8]) {
  const ring = new THREE.Mesh(
    new THREE.TorusGeometry(radius, 0.065, 6, 48),
    material('#090b0e', { roughness: 0.85 })
  );
  ring.rotation.y = Math.PI / 2;
  ring.position.set(1.71, 7.3, 0.4);
  mac.add(ring);
}

const bottomSwitch = rbox(0.22, 0.7, 1.2, 0.08, '#05070a', { roughness: 0.6 });
bottomSwitch.position.set(1.74, 4.0, 4.4);
mac.add(bottomSwitch);

// front face: power LED + two USB-C
const macLed = cyl(0.085, 0.085, 0.03, '#9ff3b8', { roughness: 0.3 });
macLed.rotation.x = Math.PI / 2;
macLed.position.set(1.15, 10.5, 6.38);
mac.add(macLed);

for (const y of [5.6, 4.7]) {
  const surround = rbox(0.95, 0.4, 0.1, 0.08, '#0a0c10');
  surround.position.set(0, y, 6.36);
  mac.add(surround);
  const port = box(0.7, 0.22, 0.08, '#030405');
  port.position.set(0, y, 6.42);
  mac.add(port);
}

// rear face: power inlet, HDMI, USB-C ×2, Ethernet stacked vertically
const portPanel = rbox(2.9, 9.2, 0.12, 0.12, '#14171b', { roughness: 0.55 });
portPanel.position.set(0, 7.0, -6.37);
mac.add(portPanel);

const rearPorts = [
  [2.8, 1.5, 1.1],
  [5.0, 1.35, 0.5],
  [6.2, 0.8, 0.3],
  [7.0, 0.8, 0.3],
  [8.5, 1.0, 0.72],
];
for (const [y, w, h] of rearPorts) {
  const p = box(w, h, 0.08, '#05070a');
  p.position.set(0, y, -6.44);
  mac.add(p);
}

const inletPins = [-0.4, 0, 0.4];
for (const x of inletPins) {
  const pin = box(0.13, 0.28, 0.1, '#c9a84c', { metalness: 0.8, roughness: 0.3 });
  pin.position.set(x, 2.8, -6.56);
  mac.add(pin);
}

scene.add(mac);
addLabel(mac, '<b>Mac mini M4 · 立式</b>\n12.7 × 12.7 × 3.5 cm\n占地 3.4 × 12.7 · 底部散热朝外', 15.0, 2, 70, -20);

// ---------------------------------------------------------------- 12V PSU
// 紧凑 12V 5A 电源，放中部：AC 入口朝后，DC 出口朝左，线最短。
const psu = new THREE.Group();
psu.position.set(5.5, 0, 8.0);

const psuBody = rbox(9.0, 3.4, 6.5, 0.4, '#24272d', { roughness: 0.72, metalness: 0.1 });
psuBody.position.y = 2.1;
psu.add(psuBody);

for (let i = 0; i < 5; i++) {
  const slot = box(0.55, 0.06, 4.6, '#0b0d11');
  slot.position.set(-3.0 + i * 1.5, 3.84, 0);
  psu.add(slot);
}

const psuBadge = textPlane('12V 5A', 4.2, 1.2, {
  bg: '#1d2026', fg: '#d7dce4', font: '600 64px -apple-system, BlinkMacSystemFont, sans-serif',
});
psuBadge.position.set(-0.9, 2.5, 3.27);
psu.add(psuBadge);

const psuLed = cyl(0.11, 0.11, 0.06, '#63d6ff', { metalness: 0.2, roughness: 0.3 });
psuLed.rotation.x = Math.PI / 2;
psuLed.position.set(3.2, 2.5, 3.27);
psu.add(psuLed);

const psuAcInlet = rbox(2.0, 1.1, 0.14, 0.1, '#080a0d');
psuAcInlet.position.set(0, 2.0, -3.29);
psu.add(psuAcInlet);

const psuDcJack = cyl(0.34, 0.34, 0.12, '#0a0c10');
psuDcJack.rotation.z = Math.PI / 2;
psuDcJack.position.set(-4.56, 2.0, 0);
psu.add(psuDcJack);

scene.add(psu);
addLabel(psu, '<b>12V 电源</b>\n9 × 6.5 × 3.4 cm\n220V → 12V DC', 6.5, 3, 0, -50);

// ---------------------------------------------------------------- aluminum electronics box
// 侧立式铝盒：双 TB6600S 贴在左侧铝板上（背板兼散热），ESP32-S3 固定在底板右侧。
const ebox = new THREE.Group();
ebox.position.set(-13.25, 0, 6.0);

const boxBase = rbox(12.5, 0.5, 17, 0.2, '#9aa3ad', { metalness: 0.72, roughness: 0.35 });
boxBase.position.y = 0.7;
ebox.add(boxBase);

const boxBack = rbox(0.5, 11.0, 17, 0.2, '#a3acb6', { metalness: 0.72, roughness: 0.35 });
boxBack.position.set(-6.0, 5.95, 0);
ebox.add(boxBack);

for (const z of [-8.3, 8.3]) {
  const wall = rbox(12.5, 0.7, 0.4, 0.1, '#8d96a1', { metalness: 0.7, roughness: 0.4 });
  wall.position.set(0, 1.3, z);
  ebox.add(wall);
}

// mounting holes / rivets on the aluminum side plate
for (const [y, z] of [[7.5, -5.5], [7.5, 5.5], [2.5, -5.5], [2.5, 5.5]]) {
  const hole = cyl(0.22, 0.22, 0.1, '#05070a');
  hole.rotation.z = Math.PI / 2;
  hole.position.set(-5.74, y, z);
  ebox.add(hole);
}

scene.add(ebox);

// ---------------------------------------------------------------- two TB6600S drivers
// 实物：57 × 96 × 36 mm，立式；散热面贴着铝侧板，端子朝右前方。
function makeDriver() {
  const g = new THREE.Group();

  const body = rbox(5.7, 9.6, 3.6, 0.28, '#0d0f13', { roughness: 0.52, metalness: 0.18 });
  body.position.y = 4.8;
  g.add(body);

  const panel = rbox(5.3, 9.2, 0.12, 0.15, '#15181d', { roughness: 0.55 });
  panel.position.set(0, 4.8, 1.82);
  g.add(panel);

  // top / bottom mounting ears
  for (const y of [0.55, 9.05]) {
    const ear = rbox(6.1, 1.0, 3.6, 0.18, '#1a1d22', { roughness: 0.6 });
    ear.position.set(0, y, 0);
    g.add(ear);
    for (const x of [-2.35, 2.35]) {
      const hole = cyl(0.22, 0.22, 0.1, '#05070a');
      hole.rotation.x = Math.PI / 2;
      hole.position.set(x, y, 1.85);
      g.add(hole);
    }
  }

  // DIP switches
  const dip = box(3.2, 0.82, 0.14, '#05070a');
  dip.position.set(-1.55, 8.7, 1.9);
  g.add(dip);
  for (let i = 0; i < 6; i++) {
    const sw = box(0.28, 0.42, 0.1, '#d9dde3');
    sw.position.set(-2.9 + i * 0.54, 8.7, 1.99);
    g.add(sw);
  }

  const badge = textPlane('Microstep Driver', 4.2, 0.72, {
    bg: '#15181d', fg: '#cfd5dd',
    font: '600 40px -apple-system, BlinkMacSystemFont, sans-serif',
  });
  badge.position.set(-1.2, 7.55, 1.9);
  g.add(badge);

  const badge2 = textPlane('TB6600S', 2.9, 0.85, {
    bg: '#15181d', fg: '#e8ecf2',
    font: '700 56px -apple-system, BlinkMacSystemFont, sans-serif',
  });
  badge2.position.set(-1.4, 1.7, 1.9);
  g.add(badge2);

  const ledP = box(0.22, 0.16, 0.06, '#4cff8c');
  ledP.position.set(-2.35, 8.1, 1.9);
  g.add(ledP);
  const ledR = box(0.22, 0.16, 0.06, '#ff4c4c');
  ledR.position.set(-1.95, 8.1, 1.9);
  g.add(ledR);

  // green terminal block on the front face, accessible from the chassis edge
  const xTerm = 1.75;
  const block = rbox(0.95, 6.8, 1.15, 0.1, '#2f7d53', { roughness: 0.55 });
  block.position.set(xTerm, 4.8, 2.0);
  g.add(block);
  for (let i = 0; i < 10; i++) {
    const screw = cyl(0.15, 0.15, 0.08, '#c9c9c9', { metalness: 0.85, roughness: 0.3 });
    screw.rotation.x = Math.PI / 2;
    screw.position.set(xTerm, 1.6 + i * 0.71, 2.62);
    g.add(screw);
  }

  // heatsink fins on the back
  for (let i = 0; i < 6; i++) {
    const fin = rbox(0.35, 6.8, 0.5, 0.06, '#aeb4bd', { metalness: 0.7, roughness: 0.35 });
    fin.position.set(-2.2 + i * 0.88, 4.8, -1.95);
    g.add(fin);
  }

  // mounting bracket / stand
  const base = rbox(5.9, 0.5, 4.0, 0.15, '#2a2f37', { metalness: 0.5, roughness: 0.5 });
  base.position.y = 0.25;
  g.add(base);
  for (const x of [-2.55, 2.55]) {
    const upright = rbox(0.35, 1.3, 3.6, 0.08, '#2a2f37', { metalness: 0.5, roughness: 0.5 });
    upright.position.set(x, 0.75, 0);
    g.add(upright);
  }
  return g;
}

const driverA = makeDriver();
driverA.position.set(-3.55, 0.95, -3.15);
driverA.rotation.y = Math.PI / 2;
ebox.add(driverA);

const driverB = makeDriver();
driverB.position.set(-3.55, 0.95, 3.15);
driverB.rotation.y = Math.PI / 2;
ebox.add(driverB);

addLabel(ebox, '<b>铝制电子盒</b>\n双 TB6600S 固定\n侧板兼作散热', 12.0, 4, 40, -40);

// ---------------------------------------------------------------- ESP32-S3
const esp32 = new THREE.Group();
esp32.position.set(-10.75, 0.5, 6.0);

const espPcb = rbox(7, 0.28, 2.6, 0.12, '#1b2c3a', { roughness: 0.72 });
espPcb.position.y = 1.2;
esp32.add(espPcb);

// standoffs keep the board off the chassis and make it visible
for (const [x, z] of [[-3.0, -1.0], [3.0, -1.0], [-3.0, 1.0], [3.0, 1.0]]) {
  const stand = cyl(0.16, 0.16, 0.6, '#c9a84c', { metalness: 0.7, roughness: 0.35 });
  stand.position.set(x, 0.75, z);
  esp32.add(stand);
}

const espShield = rbox(2.8, 0.13, 1.8, 0.06, '#b9bec6', { metalness: 0.7, roughness: 0.32 });
espShield.position.set(-1.15, 1.38, -0.25);
esp32.add(espShield);

const usbC = rbox(0.9, 0.36, 0.5, 0.1, '#080a0d', { metalness: 0.4, roughness: 0.4 });
usbC.position.set(0, 1.28, 1.45);
esp32.add(usbC);

for (const z of [-0.95, 0.95]) {
  const header = box(6.4, 0.3, 0.3, '#0a0c10');
  header.position.set(0, 1.4, z);
  esp32.add(header);
  for (let i = 0; i < 10; i++) {
    const pin = box(0.12, 0.18, 0.12, '#c9a84c', { metalness: 0.75, roughness: 0.35 });
    pin.position.set(-2.7 + i * 0.6, 1.58, z);
    esp32.add(pin);
  }
}

for (const [x, color] of [[2.1, '#4cff8c'], [2.45, '#ff4c4c']]) {
  const led = box(0.14, 0.1, 0.06, color);
  led.position.set(x, 1.39, 0.95);
  esp32.add(led);
}

const espBadge = textPlane('ESP32-S3', 2.8, 0.55, {
  bg: '#1b2c3a', fg: '#d7e2ee',
  font: '700 46px -apple-system, BlinkMacSystemFont, sans-serif',
});
espBadge.rotation.x = -Math.PI / 2;
espBadge.position.set(0.7, 1.35, 0.2);
esp32.add(espBadge);

scene.add(esp32);
addLabel(esp32, '<b>ESP32-S3</b>\n7 × 2.6 cm\n固定在盒底板', 1.0, 5, 30, 20);


// ---------------------------------------------------------------- cables
function makeCable(points, color, radius = 0.22) {
  const curve = new THREE.CatmullRomCurve3(points.map((p) => new THREE.Vector3(...p)));
  const geo = new THREE.TubeGeometry(curve, 80, radius, 8, false);
  const mat = new THREE.MeshStandardMaterial({
    color, roughness: 0.62, metalness: 0.05, transparent: true, opacity: 1.0,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  const group = new THREE.Group();
  group.add(mesh);

  for (const p of [points[0], points[points.length - 1]]) {
    const plug = rbox(1.1, 0.85, 1.1, 0.16, '#0b0d10', { roughness: 0.7 });
    plug.position.set(...p);
    group.add(plug);
  }
  return group;
}

function setGroupOpacity(group, value) {
  group.traverse((obj) => {
    if (!obj.isMesh) return;
    const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
    for (const m of mats) {
      m.transparent = true;
      m.opacity = value;
    }
  });
}

// 220V: power station front outlets -> Mac mini / PSU
const acCables = new THREE.Group();
acCables.visible = false;
acCables.add(makeCable([
  [-10.7, 10.4, -3.32],
  [-10.0, 7.0, -2.4],
  [-4.0, 3.5, -1.6],
  [3.0, 2.6, -0.8],
  [10.0, 2.4, 0.0],
  [15.5, 2.8, 1.06],
], '#111318', 0.24));

acCables.add(makeCable([
  [-14.3, 10.4, -3.32],
  [-13.5, 7.0, -2.2],
  [-10.0, 4.0, -0.8],
  [-4.0, 3.0, 0.8],
  [2.0, 2.4, 3.0],
  [5.5, 2.0, 4.71],
], '#111318', 0.24));

scene.add(acCables);

// 12V / motor / signal / USB
const dcCables = new THREE.Group();
dcCables.visible = false;

// 12V PSU -> left driver
dcCables.add(makeCable([
  [0.94, 2.0, 8.0],
  [-2.0, 1.6, 4.0],
  [-8.0, 1.5, 3.0],
  [-13.0, 1.6, 2.0],
  [-14.18, 2.55, 1.1],
], '#d24b45', 0.18));

// 12V PSU -> right driver
dcCables.add(makeCable([
  [0.94, 2.0, 8.0],
  [-2.0, 1.7, 8.0],
  [-8.0, 1.6, 7.8],
  [-13.5, 1.8, 7.6],
  [-14.18, 2.55, 7.4],
], '#d24b45', 0.18));

// left/right motor cables, out over the box front edge to the wheels
dcCables.add(makeCable([
  [-14.18, 4.5, 1.1],
  [-14.0, 1.0, 1.5],
  [-13.6, 0.9, 8.5],
  [-13.2, 0.9, 13.6],
  [-13.2, 1.9, 14.2],
  [-18.5, 0.9, 14.6],
], '#8b8f98', 0.14));

dcCables.add(makeCable([
  [-14.18, 4.5, 7.4],
  [-13.8, 1.0, 7.8],
  [-13.2, 0.9, 13.6],
  [-13.2, 1.9, 14.2],
  [0.0, 1.0, 14.45],
  [10.0, 0.9, 14.45],
  [18.5, 0.9, 14.5],
], '#8b8f98', 0.14));

// PUL/DIR/ENA -> ESP32 (separate from motor)
dcCables.add(makeCable([
  [-14.18, 7.0, 1.1],
  [-13.5, 4.0, 2.8],
  [-11.8, 2.1, 4.8],
  [-11.0, 2.05, 5.05],
], '#4d8fe0', 0.15));

dcCables.add(makeCable([
  [-14.18, 7.0, 7.4],
  [-13.5, 4.0, 6.8],
  [-11.5, 2.1, 5.4],
  [-10.5, 2.05, 5.05],
], '#4d8fe0', 0.15));

// ESP32-S3 <-> Mac mini front USB-C, along the front edge
dcCables.add(makeCable([
  [-10.75, 1.78, 7.45],
  [-9.0, 1.9, 13.9],
  [0.0, 1.7, 14.4],
  [8.0, 1.5, 14.45],
  [13.0, 2.5, 14.5],
  [15.2, 5.2, 14.4],
  [15.5, 5.6, 13.94],
], '#69c3ff', 0.12));

scene.add(dcCables);

setGroupOpacity(acCables, 0);
setGroupOpacity(dcCables, 0);

// ---------------------------------------------------------------- clearance + airflow
const clearance = new THREE.Group();
clearance.visible = false;
scene.add(clearance);

function addClearance(cx, cy, cz, w, h, d) {
  const geo = new THREE.BoxGeometry(w, h, d);
  const fillMat = new THREE.MeshBasicMaterial({
    color: '#5ad1c8', transparent: true, opacity: 0.06, depthWrite: false,
  });
  const mesh = new THREE.Mesh(geo, fillMat);
  mesh.position.set(cx, cy, cz);
  clearance.add(mesh);

  const edges = new THREE.LineSegments(
    new THREE.EdgesGeometry(geo),
    new THREE.LineBasicMaterial({ color: '#5ad1c8', transparent: true, opacity: 0.55 })
  );
  edges.position.set(cx, cy, cz);
  clearance.add(edges);
}

addClearance(-10, 8.0, -8.5, 22, 17, 13);
addClearance(15.5, 7.5, 7.5, 12, 15, 15);
addClearance(-13.25, 6.0, 6.0, 14.5, 14, 19);
addClearance(5.5, 4.0, 8.0, 11, 6, 8);

const airflow = new THREE.Group();
scene.add(airflow);

function arrow(origin, dir, length, color) {
  const a = new THREE.ArrowHelper(
    new THREE.Vector3(...dir).normalize(),
    new THREE.Vector3(...origin),
    length,
    color,
    1.5,
    0.7
  );
  a.line.material.transparent = true;
  a.line.material.opacity = 0.68;
  a.cone.material.transparent = true;
  a.cone.material.opacity = 0.78;
  airflow.add(a);
}

const HOT = '#ff765f';
const COOL = '#65b6ff';

// Mac mini vertical: side intake, rear exhaust
arrow([18.6, 7.3, 7.5], [-1, 0, 0], 1.6, COOL);
arrow([15.5, 7.3, 1.0], [0, 0, -1], 6.0, HOT);

// PSU: heat rises
arrow([4.0, 4.0, 8.0], [0, 1, 0], 4.0, HOT);
arrow([7.0, 4.0, 8.0], [0, 1, 0], 3.0, HOT);

// drivers: aluminum side plate spreads heat
arrow([-16.0, 10.8, 2.85], [0, 1, 0], 4.5, HOT);
arrow([-16.0, 10.8, 9.15], [0, 1, 0], 4.0, HOT);

// inverter: vents
arrow([-14.0, 14.1, -8.5], [0, 1, 0], 5.0, HOT);
arrow([-10.5, 14.1, -8.5], [0, 1, 0], 4.0, HOT);

// ---------------------------------------------------------------- assembly state
const target = (group) => group.position.clone();

const devices = [
  { group: powerStation, step: 1, from: new THREE.Vector3(0, 20, 0), target: target(powerStation) },
  { group: mac, step: 2, from: new THREE.Vector3(30, 0, 0), target: target(mac) },
  { group: psu, step: 3, from: new THREE.Vector3(0, 0, 26), target: target(psu) },
  { group: ebox, step: 4, from: new THREE.Vector3(0, 22, 0), target: target(ebox) },
  { group: esp32, step: 5, from: new THREE.Vector3(0, 16, 0), target: target(esp32) },
];

for (const d of devices) {
  d.group.visible = false;
  d.group.position.copy(d.target);
}

const steps = [
  { title: '0 · 空底盘 / 防滑垫', hint: '400 × 300 mm 底盘；重物靠中心，留出后侧走线空间。' },
  { title: '1 · 电池组 + 逆变器', hint: '电池组在下、逆变器在上；逆变器电源从顶部接入，卡扣/螺丝固定。' },
  { title: '2 · Mac mini M4', hint: '立式放在右侧支架上；底部散热面朝外（靠右），前后 USB-C 保持可插拔。' },
  { title: '3 · 12V 电源', hint: '放中部；AC 入口朝后，DC 出口朝左，远离 Mac mini 排风。' },
  { title: '4 · 电子盒 + 双步进控制器', hint: '两只 TB6600S 固定在铝制电子盒侧板上，侧板兼作散热；端子朝右前方。' },
  { title: '5 · ESP32-S3', hint: '固定在电子盒底板前部；USB-C 朝前，信号线接两只驱动器。' },
  { title: '6 · 接 220V', hint: 'Mac mini + 12V 电源插逆变器 AC 口；线沿后方走，留服务环。' },
  { title: '7 · 接 12V / 电机 / 信号 / USB', hint: '12V 从电源左侧出线；电机线从盒侧/前侧引出；信号与电机分开；USB 沿前缘到 Mac mini。' },
  { title: '8 · 上电前检查', hint: '间距、张力、极性、USB 与 AC 不拉扯；确认后再上电。' },
];

const stepsHost = document.getElementById('steps');
const stepButtons = [];
for (const [i, s] of steps.entries()) {
  const btn = document.createElement('button');
  btn.className = 'step';
  btn.innerHTML = `<span class="n">${i}</span><span class="t">${s.title}</span>`;
  btn.addEventListener('click', () => {
    playToken++;
    setStep(i, true);
  });
  stepsHost.appendChild(btn);
  stepButtons.push(btn);
}

let currentStep = 0;
let playToken = 0;
const tweens = [];
const fades = [];

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function setStep(n, animate) {
  currentStep = n;
  for (const [i, btn] of stepButtons.entries()) {
    btn.classList.toggle('active', i === n);
  }

  for (const d of devices) {
    const show = n >= d.step;
    if (!show) {
      d.group.visible = false;
      continue;
    }
    const appearing = !d.group.visible;
    d.group.visible = true;
    if (appearing && animate) {
      d.group.position.copy(d.target).add(d.from);
      tweens.push({
        obj: d.group,
        from: d.group.position.clone(),
        to: d.target.clone(),
        t: 0,
        dur: 0.72,
      });
    } else {
      d.group.position.copy(d.target);
    }
  }

  const showAc = n >= 6;
  const showDc = n >= 7;

  if (showAc && !acCables.visible) {
    acCables.visible = true;
    setGroupOpacity(acCables, animate ? 0 : 1);
    if (animate) fades.push({ group: acCables, from: 0, to: 1, t: 0, dur: 0.6 });
  } else if (!showAc) {
    acCables.visible = false;
  } else if (animate && n === 6) {
    setGroupOpacity(acCables, 0);
    fades.push({ group: acCables, from: 0, to: 1, t: 0, dur: 0.6 });
  }

  if (showDc && !dcCables.visible) {
    dcCables.visible = true;
    setGroupOpacity(dcCables, animate ? 0 : 1);
    if (animate) fades.push({ group: dcCables, from: 0, to: 1, t: 0, dur: 0.6 });
  } else if (!showDc) {
    dcCables.visible = false;
  } else if (animate && n === 7) {
    setGroupOpacity(dcCables, 0);
    fades.push({ group: dcCables, from: 0, to: 1, t: 0, dur: 0.6 });
  }

  if (n >= 8) {
    clearance.visible = true;
    document.getElementById('toggle-gap').classList.add('on');
  }

  document.getElementById('hint').textContent = steps[n].hint;
  airflow.visible = showAir && n >= 4;
}

async function playAssembly() {
  const token = ++playToken;
  for (let i = 1; i < steps.length; i++) {
    if (token !== playToken) return;
    setStep(i, true);
    await sleep(1050);
  }
}

function resetAssembly() {
  playToken++;
  tweens.length = 0;
  fades.length = 0;
  clearance.visible = false;
  document.getElementById('toggle-gap').classList.remove('on');
  for (const boxEl of document.querySelectorAll('.checklist input')) boxEl.checked = false;
  setStep(0, false);
}

document.getElementById('play').addEventListener('click', playAssembly);
document.getElementById('reset').addEventListener('click', resetAssembly);

// ---------------------------------------------------------------- toggles
let showLabels = true;
let showAir = true;
let autoRotate = false;

const airBtn = document.getElementById('toggle-air');
const gapBtn = document.getElementById('toggle-gap');
const labelBtn = document.getElementById('toggle-labels');
const rotateBtn = document.getElementById('toggle-rotate');

airBtn.addEventListener('click', () => {
  showAir = !showAir;
  airflow.visible = showAir && currentStep >= 4;
  airBtn.classList.toggle('on', showAir);
});

gapBtn.addEventListener('click', () => {
  clearance.visible = !clearance.visible;
  gapBtn.classList.toggle('on', clearance.visible);
});

labelBtn.addEventListener('click', () => {
  showLabels = !showLabels;
  labelBtn.classList.toggle('on', showLabels);
  if (!showLabels) for (const l of labels) l.el.style.display = 'none';
});

rotateBtn.addEventListener('click', () => {
  autoRotate = !autoRotate;
  rotateBtn.classList.toggle('on', autoRotate);
});

// ---------------------------------------------------------------- animate
const clock = new THREE.Clock();
const projected = new THREE.Vector3();

function updateTweens(dt) {
  for (let i = tweens.length - 1; i >= 0; i--) {
    const tw = tweens[i];
    tw.t += dt / tw.dur;
    const k = Math.min(1, tw.t);
    const e = 1 - Math.pow(1 - k, 3);
    tw.obj.position.lerpVectors(tw.from, tw.to, e);
    if (k >= 1) tweens.splice(i, 1);
  }
}

function updateFades(dt) {
  for (let i = fades.length - 1; i >= 0; i--) {
    const fd = fades[i];
    fd.t += dt / fd.dur;
    const k = Math.min(1, fd.t);
    setGroupOpacity(fd.group, fd.from + (fd.to - fd.from) * k);
    if (k >= 1) fades.splice(i, 1);
  }
}

function updateLabels() {
  if (!showLabels) return;
  const w = innerWidth;
  const h = innerHeight;
  for (const l of labels) {
    if (currentStep < l.minStep || currentStep > l.maxStep || !isVisible(l.obj)) {
      l.el.style.display = 'none';
      continue;
    }
    l.obj.getWorldPosition(projected);
    projected.y += l.yOffset;
    projected.project(camera);
    if (projected.z > 1) {
      l.el.style.display = 'none';
      continue;
    }
    const x = (projected.x * 0.5 + 0.5) * w;
    const y = (-projected.y * 0.5 + 0.5) * h;
    l.el.style.display = 'block';
    l.el.style.transform = `translate(-50%, -50%) translate(${x + l.dx}px, ${y + l.dy}px)`;
  }
}

function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(0.05, clock.getDelta());
  updateTweens(dt);
  updateFades(dt);
  controls.autoRotate = autoRotate;
  controls.update();
  renderer.render(scene, camera);
  updateLabels();
}

addEventListener('resize', () => {
  camera.aspect = innerWidth / innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(innerWidth, innerHeight);
});

setStep(0, false);
animate();
