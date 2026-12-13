import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';
import { RoundedBoxGeometry } from './vendor/RoundedBoxGeometry.js';
import {
  BASE,
  BELT,
  CASTER,
  DRIVE,
  FOOTPRINTS,
  PSU,
  RIDE_HEIGHT,
  SIDE_PLATE,
  beltMotorPosition,
  centerOfMass,
  supportLoads,
  motorDeckClearance,
} from './layout.js';

const U = 0.1; // layout.js is millimetres; the three.js scene uses centimetres.
const mm = (value) => value * U;

// ---------------------------------------------------------------- renderer
const host = document.getElementById('app');
let renderer;
try {
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
} catch (error) {
  host.innerHTML = '<div class="webgl-fallback"><b>无法建立 WebGL 画布</b><br>仍可打开<a href="./drill-plan.svg">施工孔位图</a>或阅读<a href="./README.md">尺寸与装配说明</a>。</div>';
  throw error;
}
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.setSize(innerWidth, innerHeight);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
renderer.domElement.setAttribute('role', 'img');
renderer.domElement.setAttribute('aria-label', 'WALLY 供电与装配三维预览。可用鼠标或方向键旋转和缩放。');
renderer.domElement.tabIndex = 0;
host.appendChild(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color('#11151b');
scene.fog = new THREE.Fog('#11151b', 150, 290);

const camera = new THREE.PerspectiveCamera(38, innerWidth / innerHeight, 0.1, 600);
camera.position.set(46, 44, 70);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 8.5, 0);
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
  new THREE.PlaneGeometry(120, 100),
  new THREE.MeshStandardMaterial({ color: '#20252c', roughness: 0.96, metalness: 0.0 })
);
floor.rotation.x = -Math.PI / 2;
floor.position.y = 0;
floor.receiveShadow = true;
scene.add(floor);

const grid = new THREE.GridHelper(120, 24, 0x343c47, 0x272d35);
grid.position.y = 0.02;
scene.add(grid);

// ---------------------------------------------------------------- wooden chassis 300 x 400 x 15 mm (portrait)
const chassis = new THREE.Group();
chassis.position.y = mm(BASE.topY);
scene.add(chassis);

const plate = rbox(mm(BASE.width), mm(BASE.thickness), mm(BASE.depth), 0.5, '#8b6847', { roughness: 0.82, metalness: 0.02 });
plate.position.y = -mm(BASE.thickness) / 2;
plate.castShadow = true;
plate.receiveShadow = true;
chassis.add(plate);

// thin edge cap makes the 15 mm wooden build explicit without hiding the deck.
const edge = rbox(mm(BASE.width) + 0.08, 0.12, mm(BASE.depth) + 0.08, 0.04, '#5f452f', { roughness: 0.9 });
edge.position.y = -0.06;
chassis.add(edge);

// front edge label
const chassisLabelAnchor = new THREE.Object3D();
chassisLabelAnchor.position.set(0, 0.1, mm(BASE.depth / 2 - 0.8));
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

addLabel(chassisLabelAnchor, `<b>底板 300 × 400 × 15 mm</b>\n纵向布置 · 轴距 ${DRIVE.axleToCaster} / 轮距 ${DRIVE.track}\n离地 ${BASE.undersideY} mm（垫高 ${RIDE_HEIGHT.shim}）· 后驱双轮 + 前万向轮`, 2.4, 8, 0, 30, 8);

function isVisible(obj) {
  let node = obj;
  while (node) {
    if (!node.visible) return false;
    node = node.parent;
  }
  return true;
}

// ---------------------------------------------------------------- pads
const pads = new THREE.Group();
chassis.add(pads);

function addPad(w, d, x, z) {
  const mesh = rbox(w, 0.45, d, 0.18, '#12151a', { roughness: 0.97 });
  mesh.position.set(x, 0.225, z);
  mesh.castShadow = false;
  pads.add(mesh);
}

addPad(mm(FOOTPRINTS.powerStation.w + 20), mm(FOOTPRINTS.powerStation.d + 20), mm(FOOTPRINTS.powerStation.x), mm(FOOTPRINTS.powerStation.z)); // power station over the rear axle
addPad(mm(FOOTPRINTS.macMini.w + 4), mm(FOOTPRINTS.macMini.d + 10), mm(FOOTPRINTS.macMini.x), mm(FOOTPRINTS.macMini.z)); // mac mini vertical stand, front right
addPad(mm(FOOTPRINTS.electronicsBox.w + 4), mm(FOOTPRINTS.electronicsBox.d + 4), mm(FOOTPRINTS.electronicsBox.x), mm(FOOTPRINTS.electronicsBox.z)); // electronics box, front left

// ---------------------------------------------------------------- running gear
// Two rear wheels are belt-driven. The single front caster follows the chassis;
// all mechanical coordinates come from layout.js so the drill plan cannot drift.
const runningGear = new THREE.Group();
chassis.add(runningGear);

function makePulley(radius, width, teeth, color = '#d6dbe1') {
  const group = new THREE.Group();
  const body = cyl(radius, radius, width, color, { metalness: 0.78, roughness: 0.3 }, 40);
  body.rotation.z = Math.PI / 2;
  group.add(body);
  for (let i = 0; i < teeth; i += 1) {
    const angle = (i / teeth) * Math.PI * 2;
    const tooth = box(0.08, 0.2, 0.28, '#87919b', { metalness: 0.75, roughness: 0.35 });
    tooth.position.set(0, Math.cos(angle) * (radius + 0.04), Math.sin(angle) * (radius + 0.04));
    tooth.rotation.x = angle;
    group.add(tooth);
  }
  return group;
}

function beltLoop(wheel, motor, beltWidth) {
  const wheelRadius = mm(BELT.drivenTeeth * BELT.pitch / Math.PI) / 2;
  const motorRadius = mm(BELT.driverTeeth * BELT.pitch / Math.PI) / 2;
  const points = [];
  for (let i = 0; i <= 18; i += 1) {
    const angle = (55 + (250 * i) / 18) * Math.PI / 180;
    points.push(new THREE.Vector3(wheel.x, wheel.y + Math.sin(angle) * wheelRadius, wheel.z + Math.cos(angle) * wheelRadius));
  }
  for (let i = 0; i <= 10; i += 1) {
    const angle = (305 + (220 * i) / 10) * Math.PI / 180;
    points.push(new THREE.Vector3(motor.x, motor.y + Math.sin(angle) * motorRadius, motor.z + Math.cos(angle) * motorRadius));
  }
  const curve = new THREE.CatmullRomCurve3(points, true, 'centripetal');
  const belt = new THREE.Mesh(
    new THREE.TubeGeometry(curve, 180, beltWidth / 2, 6, true),
    material('#2d333b', { roughness: 0.8, metalness: 0.02 }),
  );
  belt.castShadow = true;
  return belt;
}

function makeDriveWheel(side) {
  const group = new THREE.Group();
  const wheelX = mm(side * DRIVE.x);
  const wheelZ = mm(DRIVE.z);
  const wheelY = mm(DRIVE.axleCenterY) - mm(BASE.topY);
  const motor = beltMotorPosition(side);
  const motorPosition = new THREE.Vector3(mm(motor.x), mm(motor.y) - mm(BASE.topY), mm(motor.z));
  const wheelPosition = new THREE.Vector3(wheelX, wheelY, wheelZ);
  const sidePlateX = mm(side * DRIVE.sidePlateX);
  const pulleyX = mm(side * DRIVE.pulleyPlaneX);

  const tyre = cyl(mm(DRIVE.wheelRadius), mm(DRIVE.wheelRadius), mm(DRIVE.wheelWidth), '#101216', { roughness: 0.9 }, 40);
  tyre.rotation.z = Math.PI / 2;
  tyre.position.copy(wheelPosition);
  group.add(tyre);

  const hub = cyl(mm(19), mm(19), mm(DRIVE.wheelWidth + 1), '#aab1b9', { metalness: 0.72, roughness: 0.35 }, 32);
  hub.rotation.z = Math.PI / 2;
  hub.position.copy(wheelPosition);
  group.add(hub);

  for (let i = 0; i < 20; i += 1) {
    const angle = (i / 20) * Math.PI * 2;
    const tread = box(mm(DRIVE.wheelWidth + 1), 0.18, 0.32, '#050607', { roughness: 0.98 });
    tread.position.set(
      wheelX,
      wheelY + Math.cos(angle) * mm(DRIVE.wheelRadius - 1.2),
      wheelZ + Math.sin(angle) * mm(DRIVE.wheelRadius - 1.2),
    );
    tread.rotation.x = angle;
    group.add(tread);
  }

  const axle = cyl(mm(DRIVE.axleDiameter / 2), mm(DRIVE.axleDiameter / 2), mm(42), '#d8dde2', { metalness: 0.9, roughness: 0.24 }, 20);
  axle.rotation.z = Math.PI / 2;
  axle.position.set(side * mm(DRIVE.sidePlateX + 20.5), wheelY, wheelZ);
  group.add(axle);

  const bearing = cyl(mm(7.5), mm(7.5), mm(5), '#7b858f', { metalness: 0.82, roughness: 0.3 }, 28);
  bearing.rotation.z = Math.PI / 2;
  bearing.position.set(sidePlateX + mm(side * 2), wheelY, wheelZ);
  group.add(bearing);

  const wheelPulley = makePulley(mm(BELT.drivenTeeth * BELT.pitch / Math.PI) / 2, mm(BELT.width + 3), BELT.drivenTeeth);
  wheelPulley.position.set(pulleyX, wheelY, wheelZ);
  group.add(wheelPulley);

  const motorPulley = makePulley(mm(BELT.driverTeeth * BELT.pitch / Math.PI) / 2, mm(BELT.width + 3), BELT.driverTeeth);
  motorPulley.position.set(pulleyX, motorPosition.y, motorPosition.z);
  group.add(motorPulley);

  group.add(beltLoop(wheelPosition, motorPosition, mm(BELT.width) / 2));

  const motorBody = rbox(4.7, 4.2, 4.2, 0.25, '#16191f', { roughness: 0.58, metalness: 0.18 });
  motorBody.position.set(side * mm(DRIVE.sidePlateX - 23.5), motorPosition.y, motorPosition.z);
  group.add(motorBody);
  const motorCap = cyl(1.95, 1.95, 0.16, '#252a31', { metalness: 0.55, roughness: 0.42 }, 32);
  motorCap.rotation.z = Math.PI / 2;
  motorCap.position.set(side * mm(DRIVE.sidePlateX - 47.1), motorPosition.y, motorPosition.z);
  group.add(motorCap);
  const motorShaft = cyl(0.25, 0.25, 2.2, '#d6dbe0', { metalness: 0.92, roughness: 0.2 }, 18);
  motorShaft.rotation.z = Math.PI / 2;
  motorShaft.position.set(side * mm(DRIVE.sidePlateX + 8), motorPosition.y, motorPosition.z);
  group.add(motorShaft);

  const sidePlate = rbox(mm(DRIVE.sidePlateThickness), mm(SIDE_PLATE.height), mm(SIDE_PLATE.length), 0.08, '#aab2ba', { metalness: 0.8, roughness: 0.3 });
  sidePlate.position.set(sidePlateX, mm((SIDE_PLATE.bottomY + SIDE_PLATE.topY) / 2) - mm(BASE.topY), mm(SIDE_PLATE.centreZ));
  group.add(sidePlate);
  const flange = rbox(mm(27), mm(3), mm(SIDE_PLATE.length), 0.06, '#969fa8', { metalness: 0.8, roughness: 0.34 });
  flange.position.set(side * mm(DRIVE.sidePlateX - 13.5), -mm(BASE.thickness) - mm(1.5), mm(SIDE_PLATE.centreZ));
  group.add(flange);

  return group;
}

for (const side of [-1, 1]) runningGear.add(makeDriveWheel(side));

const caster = new THREE.Group();
const casterX = mm(CASTER.x);
const casterZ = mm(CASTER.z);
caster.position.set(casterX, -mm(BASE.thickness), casterZ);
const casterMount = rbox(mm(CASTER.plateWidth), mm(3), mm(CASTER.plateDepth), 0.1, '#6e7882', { metalness: 0.65, roughness: 0.4 });
casterMount.position.y = -mm(1.5);
caster.add(casterMount);
for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
  const bolt = cyl(0.18, 0.18, 0.42, '#d4d9de', { metalness: 0.9, roughness: 0.25 }, 18);
  bolt.position.set(sx * mm(CASTER.holeSpacing / 2), -mm(3.4), sz * mm(CASTER.holeSpacing / 2));
  caster.add(bolt);
}
const casterForkHeight = mm(CASTER.overallHeight - CASTER.wheelDiameter / 2 - 3);
const casterFork = rbox(1.0, casterForkHeight, 1.2, 0.18, '#6d767f', { metalness: 0.68, roughness: 0.4 });
casterFork.position.set(0, -mm(3) - casterForkHeight / 2, 0);
caster.add(casterFork);
const casterWheel = cyl(mm(CASTER.wheelDiameter / 2), mm(CASTER.wheelDiameter / 2), 1.8, '#111317', { roughness: 0.92 }, 40);
casterWheel.rotation.z = Math.PI / 2;
casterWheel.position.set(0, -mm(CASTER.overallHeight - CASTER.wheelDiameter / 2), 0.7);
caster.add(casterWheel);
runningGear.add(caster);

addLabel(runningGear, '<b>后驱 + 前万向轮</b>\n2× Ø85 驱动轮 · 2× 42 步进\nGT2 20T→40T（1:2）· 带长 200 mm\nM6 轴 / 696ZZ · 前部 Ø50 万向轮', -1.0, 0, 0, 42, 0);

// ---------------------------------------------------------------- power station
// 20V 工具电池约 18 × 10 × 6.5 cm；工具逆变器约 10 × 10 × 7 cm。
const powerStation = new THREE.Group();
powerStation.position.set(mm(FOOTPRINTS.powerStation.x), 0, mm(FOOTPRINTS.powerStation.z));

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

const cellBadge = textPlane('20V TOOL BATTERY', 8.4, 1.7, {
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

const inverterBadge = textPlane('20V DC → AC 220V', 5.4, 0.9, {
  bg: '#123f46', fg: '#bfecec', font: '600 36px -apple-system, BlinkMacSystemFont, sans-serif',
});
inverterBadge.position.set(-3.9, 12.55, 5.14);
powerStation.add(inverterBadge);

// top DC input from the 20V tool battery (not a 220V inlet).
const topInlet = rbox(3.0, 0.8, 1.7, 0.12, '#080a0d', { roughness: 0.6 });
topInlet.position.set(-7.2, 13.95, -2.4);
powerStation.add(topInlet);

for (const [x, color] of [[-0.55, '#ef5c54'], [0.55, '#202327']]) {
  const terminal = box(0.46, 0.35, 0.5, color, { metalness: 0.6, roughness: 0.35 });
  terminal.position.set(-7.2 + x, 14.0, -2.4);
  powerStation.add(terminal);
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

chassis.add(powerStation);

addLabel(
  powerStation,
  '<b>20V 工具电池 + 逆变器</b>\n电池 18 × 10 · 逆变器 10 × 10\n居中压在后轴上方 · 220V 朝前',
  17.5,
  1,
  -100,
  -20,
  1
);
addLabel(topInletLabel, '顶部 20V DC 电池输入', 2.0, 1, 50, -30, 1);


// ---------------------------------------------------------------- Mac mini M4 (vertical)
// 立式：占地 3.4 × 12.7 cm，高 12.7 cm；原底部散热面朝右外侧，前后接口保持可用。
const mac = new THREE.Group();
mac.position.set(mm(FOOTPRINTS.macMini.x), 0, mm(FOOTPRINTS.macMini.z));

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

chassis.add(mac);
addLabel(mac, `<b>Mac mini M4 · 立式</b>\n12.7 × 12.7 × 3.5 cm\n右前支架 · 底部散热朝外`, 15.0, 2, 70, -20, 2);

// ---------------------------------------------------------------- 12V PSU (under the deck)
// 190 × 70 × 35 mm brick, mounted under the deck with the vent face down.
// Long axis runs left-to-right; AC enters on -X and DC leaves on +X.
const psu = new THREE.Group();
psu.position.set(mm(PSU.x), -mm(BASE.thickness), mm(PSU.z));

const psuBody = rbox(PSU.width / 10, PSU.height / 10, PSU.depth / 10, 0.42, '#15171b', { roughness: 0.8, metalness: 0.08 });
psuBody.position.y = -PSU.height / 20;
psu.add(psuBody);

for (let i = 0; i < 9; i++) {
  const slot = box(0.22, 0.05, 6.1, '#07090c');
  slot.position.set(-7.5 + i * 1.8, -PSU.height / 10 - 0.02, 0);
  psu.add(slot);
}

const psuBadge = textPlane('12V 5A', 4.2, 1.2, {
  bg: '#1d2026', fg: '#d7dce4', font: '600 64px -apple-system, BlinkMacSystemFont, sans-serif',
});
psuBadge.position.set(0, -PSU.height / 20, PSU.depth / 20 + 0.06);
psu.add(psuBadge);

const psuLed = cyl(0.11, 0.11, 0.06, '#63d6ff', { metalness: 0.2, roughness: 0.3 });
psuLed.rotation.z = Math.PI / 2;
psuLed.position.set(PSU.width / 20 - 1.2, -PSU.height / 20, PSU.depth / 20 - 0.05);
psu.add(psuLed);

const psuAcInlet = rbox(0.14, 1.2, 2.4, 0.1, '#080a0d');
psuAcInlet.position.set(-PSU.width / 20 - 0.03, -PSU.height / 20, 0);
psu.add(psuAcInlet);

const psuDcJack = cyl(0.34, 0.34, 0.12, '#0a0c10');
psuDcJack.rotation.z = Math.PI / 2;
psuDcJack.position.set(PSU.width / 20 + 0.03, -PSU.height / 20, 0);
psu.add(psuDcJack);

// two straps tie the brick to the deck underside
for (const xStrap of [-7, 7]) {
  const strap = rbox(0.5, 4.0, PSU.depth / 10 + 0.8, 0.08, '#8b939c', { metalness: 0.65, roughness: 0.42 });
  strap.position.set(xStrap, -PSU.height / 20, 0);
  psu.add(strap);
}

chassis.add(psu);
const psuLabelAnchor = new THREE.Object3D();
psuLabelAnchor.position.set(mm(PSU.x), 0.15, mm(PSU.z));
chassis.add(psuLabelAnchor);
addLabel(psuLabelAnchor, '<b>12V 5A 开关电源 · 底板下</b>\n19 × 7 × 3.5 cm · 倒装\nAC 入口朝左 · DC 出口朝右', 1.5, 3, 0, -55, 3);

// ---------------------------------------------------------------- aluminum electronics box
// 侧立式铝盒：双 TB6600 贴在左侧铝板上（背板兼散热），ESP32-S3 固定在底板右侧。
const ebox = new THREE.Group();
ebox.position.set(mm(FOOTPRINTS.electronicsBox.x), 0, mm(FOOTPRINTS.electronicsBox.z));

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

chassis.add(ebox);

// ---------------------------------------------------------------- two TB6600 drivers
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

  const badge2 = textPlane('TB6600', 2.9, 0.85, {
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

// Fused 12V entry, 12V→5V opto rail and the single star-ground stud.
const fuseBlock = rbox(1.7, 0.55, 3.4, 0.12, '#6d1e19', { roughness: 0.58 });
fuseBlock.position.set(4.45, 1.15, -6.6);
ebox.add(fuseBlock);
const fuseLid = rbox(1.25, 0.12, 2.6, 0.08, '#d7a734', { roughness: 0.45, metalness: 0.2 });
fuseLid.position.set(4.45, 1.48, -6.6);
ebox.add(fuseLid);

const buck = new THREE.Group();
buck.position.set(4.45, 1.45, 0.8);
const buckPcb = rbox(0.22, 0.2, 3.4, 0.06, '#1f5d41', { roughness: 0.68 });
buck.add(buckPcb);
const buckCoil = cyl(0.42, 0.42, 0.9, '#7c6c51', { metalness: 0.25, roughness: 0.68 }, 24);
buckCoil.rotation.z = Math.PI / 2;
buckCoil.position.y = 0.35;
buck.add(buckCoil);
ebox.add(buck);

const groundStud = cyl(0.24, 0.24, 0.5, '#c99b3d', { metalness: 0.82, roughness: 0.28 }, 18);
groundStud.position.set(4.45, 0.85, 6.6);
ebox.add(groundStud);

const cutoff = rbox(0.28, 1.2, 1.7, 0.1, '#a52821', { roughness: 0.5 });
cutoff.position.set(6.05, 3.2, 5.2);
ebox.add(cutoff);
const cutoffLever = rbox(0.18, 0.65, 0.55, 0.06, '#f2d1c8', { roughness: 0.62 });
cutoffLever.position.set(6.22, 3.2, 5.2);
ebox.add(cutoffLever);

for (const z of [3.2, 4.3]) {
  const capacitor = cyl(0.32, 0.32, 1.2, '#1d2228', { metalness: 0.25, roughness: 0.66 }, 22);
  capacitor.position.set(4.45, 2.0, z);
  ebox.add(capacitor);
}

addLabel(ebox, '<b>铝制电子盒 · 左前</b>\n双 TB6600 固定 · 侧板散热\n保险座 → 12V→5V 光耦轨\n母线电容 · 单点星形接地 · 总断电', 12.0, 4, 40, -40, 4);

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

chassis.add(esp32);
addLabel(esp32, '<b>ESP32-S3</b>\n7 × 2.6 cm\n固定在盒底板', 1.0, 5, 30, 20, 5);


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

// 220V: tool inverter AC outlets -> Mac mini / under-deck 12V PSU.
const acCables = new THREE.Group();
acCables.visible = false;
acCables.add(makeCable([
  [-4.3, 10.4, -5.4],
  [-2.0, 9.6, -9.0],
  [3.0, 8.5, -14.0],
  [11.0, 5.5, -14.0],
  [13.0, 3.5, -8.0],
  [12.5, 2.8, -1.5],
  [10.0, 2.8, -0.3],
  [8.0, 2.8, -0.06],
], '#f0b44c', 0.24));

acCables.add(makeCable([
  [-0.7, 10.4, -5.4],
  [-5.0, 9.5, -11.0],
  [-12.0, 7.0, -15.0],
  [-14.0, 4.0, -10.0],
  [-14.0, -1.0, -3.0],
  [-12.0, -3.0, 1.0],
  [-10.0, -3.25, 2.5],
  [-9.5, -3.25, 3.0],
], '#f0b44c', 0.24));

chassis.add(acCables);

// 12V / motor / signal / USB
const dcCables = new THREE.Group();
dcCables.visible = false;

// 12V PSU -> fuse/distribution -> both drivers and the 5V opto rail.
dcCables.add(makeCable([
  [9.5, -3.25, 3.0],
  [10.0, -3.7, 0.0],
  [5.0, -3.7, -2.5],
  [-2.0, -3.7, -2.5],
  [-4.5, -1.2, -1.0],
  [-3.55, 1.15, -0.1],
], '#d24b45', 0.18));

dcCables.add(makeCable([
  [-3.55, 1.15, -0.1],
  [-5.5, 1.8, 0.5],
  [-8.0, 2.2, 1.1],
  [-9.55, 2.55, 1.6],
], '#d24b45', 0.18));

dcCables.add(makeCable([
  [-3.55, 1.15, -0.1],
  [-5.5, 1.6, 3.0],
  [-8.0, 2.2, 6.5],
  [-9.55, 2.55, 7.9],
], '#d24b45', 0.18));

dcCables.add(makeCable([
  [-3.55, 1.45, 7.3],
  [-6.0, 2.5, 4.5],
  [-8.5, 5.1, 2.0],
], '#f3c969', 0.12));

dcCables.add(makeCable([
  [-3.55, 1.45, 7.3],
  [-6.0, 2.8, 7.3],
  [-8.5, 5.1, 8.0],
], '#f3c969', 0.12));

// Motor phases leave the box and run down the protected underside to the two motors.
dcCables.add(makeCable([
  [-9.55, 4.5, 1.6],
  [-12.0, 1.0, -1.0],
  [-13.0, -4.0, -5.0],
  [-12.5, -5.0, -5.0],
  [-12.5, -5.05, -4.03],
], '#8b8f98', 0.14));

dcCables.add(makeCable([
  [-9.55, 4.5, 7.9],
  [-12.0, 1.0, 9.0],
  [-8.0, -4.0, 11.0],
  [8.0, -4.0, 11.0],
  [12.5, -5.0, 0.0],
  [12.5, -5.05, -4.03],
], '#8b8f98', 0.14));

// PUL/DIR/ENA -> ESP32 (separate from motor)
dcCables.add(makeCable([
  [-9.55, 7.0, 1.6],
  [-10.5, 4.5, 3.2],
  [-10.75, 2.1, 4.8],
  [-10.75, 2.05, 5.05],
], '#4d8fe0', 0.15));

dcCables.add(makeCable([
  [-9.55, 7.0, 7.9],
  [-10.5, 4.5, 6.6],
  [-10.75, 2.1, 6.6],
  [-10.75, 2.05, 6.95],
], '#4d8fe0', 0.15));

// ESP32-S3 <-> Mac mini front USB-C, along the front edge.
dcCables.add(makeCable([
  [-10.75, 1.78, 7.45],
  [-8.0, 1.9, 13.9],
  [0.0, 1.7, 14.4],
  [6.0, 1.5, 14.45],
  [8.0, 3.0, 14.0],
  [8.0, 5.0, 13.4],
  [8.0, 5.6, 12.88],
], '#69c3ff', 0.12));

chassis.add(dcCables);

setGroupOpacity(acCables, 0);
setGroupOpacity(dcCables, 0);

// ---------------------------------------------------------------- clearance + airflow
const clearance = new THREE.Group();
clearance.visible = false;
chassis.add(clearance);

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

addClearance(-2, 8.0, -10.5, 22, 17, 13);
addClearance(8.0, 7.5, 6.5, 10, 15, 14);
addClearance(-8.0, 6.0, 6.5, 14.5, 14, 19);
addClearance(0, -3.25, 3.0, 20, 4, 8);
addClearance(-17.5, -5.05, -11.0, 6.0, 9.5, 10.0);
addClearance(17.5, -5.05, -11.0, 6.0, 9.5, 10.0);
addClearance(0, -5.4, 16.0, 5.2, 7.8, 5.2);

// Estimated centre of mass and support loads, from the same footprints as the layout.
const com = centerOfMass();
const loads = supportLoads(com);
const cogAnchor = new THREE.Object3D();
cogAnchor.position.set(mm(com.x), 0.45, mm(com.z));
chassis.add(cogAnchor);
const cogRing = new THREE.Mesh(
  new THREE.TorusGeometry(1.4, 0.07, 8, 48),
  material('#ffb45c', { roughness: 0.35, metalness: 0.1 })
);
cogRing.rotation.x = -Math.PI / 2;
cogRing.position.set(mm(com.x), 0.45, mm(com.z));
chassis.add(cogRing);
addLabel(cogAnchor, `<b>估算重心</b>\n万向轮 ${(loads.caster * 100).toFixed(0)}% · 左/右 ${(loads.left * 100).toFixed(0)}/${(loads.right * 100).toFixed(0)}\n电机间隙 ${motorDeckClearance()} mm（实测堆叠）`, 4.0, 8, 0, -20, 8);

const airflow = new THREE.Group();
chassis.add(airflow);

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
arrow([11.1, 7.3, 6.5], [-1, 0, 0], 1.6, COOL);
arrow([8.0, 7.3, 0.0], [0, 0, -1], 6.0, HOT);

// PSU is under the deck; show heat leaving sideways at both ends.
arrow([10.0, -4.0, 3.0], [1, 0, 0], 3.0, HOT);
arrow([-10.0, -4.0, 3.0], [-1, 0, 0], 3.0, HOT);

// drivers: aluminum side plate spreads heat
arrow([-12.5, 10.8, 3.35], [0, 1, 0], 4.5, HOT);
arrow([-12.5, 10.8, 9.65], [0, 1, 0], 4.0, HOT);

// inverter: vents
arrow([-7.0, 14.1, -12.9], [0, 1, 0], 5.0, HOT);
arrow([-3.0, 14.1, -12.9], [0, 1, 0], 4.0, HOT);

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
  { title: '底板 + 后驱 / 前万向轮', hint: '300 × 400 × 15 mm 木底板纵向布置；轴距 270、轮距 350；先按施工图试装，不先钻全部孔。' },
  { title: '20V 工具电池 + 逆变器', hint: '电池居中压在后轴上方，逆变器在上；电池 DC 从顶部进入逆变器，220V 从逆变器前部输出。' },
  { title: 'Mac mini M4', hint: '立式放在右前支架；原底部散热面朝右外侧，前后 USB-C 保持可插拔。' },
  { title: '12V 5A 开关电源', hint: '190 × 70 × 35 mm 电源倒装在底板下方，长边左右向；AC 入口朝左，DC 出口朝右。' },
  { title: '电子盒 + 双 TB6600', hint: '电子盒放左前，两只 TB6600 贴铝侧板散热；12V 先过保险座，再由 12V→5V 模块供光耦共阳。' },
  { title: 'ESP32-S3', hint: 'ESP32 固定在电子盒底板；USB-C 朝前，PUL/DIR/ENA 与电机线分开走。' },
  { title: '接 220V', hint: '工具逆变器输出分别接 Mac mini 与底板下的 12V 电源；AC 沿后缘和外缘走，避开电子盒，留服务环。' },
  { title: '接 12V / 电机 / 信号 / USB', hint: '12V 经保险后分给两台驱动器；电机三相线走底盘下侧；信号、USB 与动力线分开。' },
  { title: '上电前检查', hint: '确认保险、总断电、极性、星形接地、同步带张紧、无热插拔电机线；先空载测，再接触地面。' },
];

const stepsHost = document.getElementById('steps');
const stepButtons = [];
for (const [i, s] of steps.entries()) {
  const btn = document.createElement('button');
  btn.className = 'step';
  btn.type = 'button';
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
  // A fast sequence of manual clicks must not leave two tweens fighting for one group.
  tweens.length = 0;
  fades.length = 0;
  currentStep = n;
  for (const [i, btn] of stepButtons.entries()) {
    btn.classList.toggle('active', i === n);
    if (i === n) btn.setAttribute('aria-current', 'step');
    else btn.removeAttribute('aria-current');
  }

  for (const d of devices) {
    const show = n >= d.step;
    if (!show) {
      d.group.visible = false;
      continue;
    }
    const appearing = !d.group.visible;
    d.group.visible = true;
    if (appearing && animate && !reduceMotion) {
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

  if (showAc) {
    acCables.visible = true;
    if (animate && !reduceMotion && n === 6) {
      setGroupOpacity(acCables, 0);
      fades.push({ group: acCables, from: 0, to: 1, t: 0, dur: 0.6 });
    } else {
      setGroupOpacity(acCables, 1);
    }
  } else {
    acCables.visible = false;
  }

  if (showDc) {
    dcCables.visible = true;
    if (animate && !reduceMotion && n === 7) {
      setGroupOpacity(dcCables, 0);
      fades.push({ group: dcCables, from: 0, to: 1, t: 0, dur: 0.6 });
    } else {
      setGroupOpacity(dcCables, 1);
    }
  } else {
    dcCables.visible = false;
  }

  if (n >= 8) {
    clearance.visible = true;
    const gapToggle = document.getElementById('toggle-gap');
    gapToggle.classList.add('on');
    gapToggle.setAttribute('aria-pressed', 'true');
  }

  document.getElementById('hint').textContent = steps[n].hint;
  document.getElementById('step-hint').textContent = steps[n].hint;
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
  setToggle(document.getElementById('toggle-gap'), false);
  for (const boxEl of document.querySelectorAll('.checklist input')) boxEl.checked = false;
  setStep(0, false);
}

document.getElementById('play').addEventListener('click', playAssembly);
document.getElementById('reset').addEventListener('click', resetAssembly);
document.getElementById('reset-view').addEventListener('click', () => {
  camera.position.set(46, 44, 70);
  controls.target.set(0, 8.5, 0);
  controls.update();
});

// ---------------------------------------------------------------- toggles
let showLabels = true;
let showAir = true;
let autoRotate = false;

const airBtn = document.getElementById('toggle-air');
const gapBtn = document.getElementById('toggle-gap');
const labelBtn = document.getElementById('toggle-labels');
const rotateBtn = document.getElementById('toggle-rotate');

function setToggle(button, on) {
  button.classList.toggle('on', on);
  button.setAttribute('aria-pressed', String(on));
}

for (const [button, on] of [[airBtn, showAir], [gapBtn, clearance.visible], [labelBtn, showLabels], [rotateBtn, autoRotate]]) {
  setToggle(button, on);
}

airBtn.addEventListener('click', () => {
  showAir = !showAir;
  airflow.visible = showAir && currentStep >= 4;
  setToggle(airBtn, showAir);
});

gapBtn.addEventListener('click', () => {
  clearance.visible = !clearance.visible;
  setToggle(gapBtn, clearance.visible);
});

labelBtn.addEventListener('click', () => {
  showLabels = !showLabels;
  setToggle(labelBtn, showLabels);
  if (!showLabels) for (const l of labels) l.el.style.display = 'none';
});

rotateBtn.addEventListener('click', () => {
  autoRotate = !autoRotate;
  setToggle(rotateBtn, autoRotate);
});

const panel = document.querySelector('.panel');
const panelToggle = document.getElementById('panel-toggle');
panelToggle.addEventListener('click', () => {
  const collapsed = panel.classList.toggle('collapsed');
  panelToggle.setAttribute('aria-expanded', String(!collapsed));
  panelToggle.textContent = collapsed ? '展开控制面板' : '收起控制面板';
});

renderer.domElement.addEventListener('keydown', (event) => {
  const offset = camera.position.clone().sub(controls.target);
  const spherical = new THREE.Spherical().setFromVector3(offset);
  let handled = true;
  if (event.key === 'ArrowLeft') spherical.theta -= 0.09;
  else if (event.key === 'ArrowRight') spherical.theta += 0.09;
  else if (event.key === 'ArrowUp') spherical.phi = Math.max(0.2, spherical.phi - 0.08);
  else if (event.key === 'ArrowDown') spherical.phi = Math.min(Math.PI / 2.03, spherical.phi + 0.08);
  else if (event.key === '+' || event.key === '=') spherical.radius = Math.max(controls.minDistance, spherical.radius - 5);
  else if (event.key === '-' || event.key === '_') spherical.radius = Math.min(controls.maxDistance, spherical.radius + 5);
  else handled = false;
  if (!handled) return;
  event.preventDefault();
  camera.position.copy(controls.target).add(new THREE.Vector3().setFromSpherical(spherical));
  controls.update();
});

// ---------------------------------------------------------------- animate
const clock = new THREE.Clock();
const projected = new THREE.Vector3();
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;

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
  if (!reduceMotion) {
    updateTweens(dt);
    updateFades(dt);
  }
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
