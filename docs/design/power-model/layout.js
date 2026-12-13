/**
 * Construction-candidate dimensions in millimetres.
 *
 * Coordinates use +X to the robot's right, +Z forward and +Y upward. The deck
 * centre is (x=0, z=0); the floor is y=0. Keep physical facts here so the
 * interactive model and printable drill plan cannot drift apart.
 *
 * The deck is used portrait: 300 mm across and 400 mm front-to-back. The long
 * axis is the driving direction, giving a 350 mm track and a 270 mm wheelbase.
 */

export const BASE = Object.freeze({
  material: '15 mm 木质底板',
  width: 300,
  depth: 400,
  thickness: 15,
  undersideY: 78,
  topY: 93,
});

export const RIDE_HEIGHT = Object.freeze({
  measuredUndersideY: 63,
  shim: 15,
  targetUndersideY: 78,
  note: '63 mm 实测底盘离地，垫高 15 mm 后目标 78 mm',
});

export const MOTOR = Object.freeze({
  bodyHeight: 42,
  bodyLength: 42,
  bracketLift: 7,
  measuredStackTopY: 49,
  minDeckClearance: 20,
});

export const DRIVE = Object.freeze({
  motors: 2,
  wheels: 2,
  x: 175,
  z: -110,
  wheelDiameter: 85,
  wheelRadius: 42.5,
  wheelWidth: 30,
  axleDiameter: 6,
  axleCenterY: 42.5,
  motorShaftY: 42.5,
  track: 350,
  axleToCaster: 270,
  bearing: '696ZZ 6 × 15 × 5 mm',
  motor: '42BYGH47 / NEMA17',
  nemaHoleSpacing: 31,
  nemaHoleDiameter: 3.4,
  motorShaftHoleDiameter: 22,
  sidePlateX: 148.5,
  sidePlateThickness: 3,
  pulleyPlaneX: 155,
  pulleyWidth: 9,
});

export const BELT = Object.freeze({
  profile: 'GT2 / 2GT',
  pitch: 2,
  width: 6,
  pitchLength: 200,
  teeth: 100,
  driverTeeth: 20,
  drivenTeeth: 40,
  driverBore: 5,
  drivenBore: 6,
  nominalCenter: 69.7093036990305,
  measuredCenter: 70.4,
  tensionAdjustment: 2,
});

export const CASTER = Object.freeze({
  count: 1,
  x: 0,
  z: 160,
  wheelDiameter: 50,
  overallHeight: 78,
  plateWidth: 38,
  plateDepth: 38,
  holeSpacing: 30,
  fastener: 'M4',
  position: 'front centre',
});

// The 12V brick is mounted under the deck, long axis left-to-right.
export const PSU = Object.freeze({
  x: 0,
  z: 30,
  width: 190,
  depth: 70,
  height: 35,
  orientation: 'long axis left-to-right under the deck',
});

// Top-side component envelopes. The PSU lives under the deck and is kept apart
// in UNDER_DECK so it is not mistaken for a part standing on the wooden deck.
export const FOOTPRINTS = Object.freeze({
  powerStation: Object.freeze({ x: 0, z: -105, w: 180, d: 100 }),
  electronicsBox: Object.freeze({ x: -80, z: 65, w: 125, d: 170 }),
  macMini: Object.freeze({ x: 80, z: 65, w: 86, d: 130 }),
});

export const UNDER_DECK = Object.freeze({
  psu: Object.freeze({ x: PSU.x, z: PSU.z, w: PSU.width, d: PSU.depth, h: PSU.height }),
});

export const SIDE_PLATE = Object.freeze({
  length: 180,
  height: 65.5,
  thickness: 3,
  centreZ: -60,
  bottomY: 12.5,
  topY: 78,
  bearingHoleDiameter: 15,
  motorHoleDiameter: 3.4,
  motorShaftHoleDiameter: DRIVE.motorShaftHoleDiameter,
});

export const HOLES = Object.freeze({
  leftBracketFlange: Object.freeze([
    Object.freeze({ x: -140, z: -135, label: 'L1', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: -140, z: -60, label: 'L2', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: -140, z: 15, label: 'L3', fastener: 'M5 wood screw', hole: 4.5 }),
  ]),
  rightBracketFlange: Object.freeze([
    Object.freeze({ x: 140, z: -135, label: 'R1', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: 140, z: -60, label: 'R2', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: 140, z: 15, label: 'R3', fastener: 'M5 wood screw', hole: 4.5 }),
  ]),
  casterPlate: Object.freeze([
    Object.freeze({ x: -15, z: 145, label: 'C1', fastener: 'M4', hole: 4.5 }),
    Object.freeze({ x: 15, z: 145, label: 'C2', fastener: 'M4', hole: 4.5 }),
    Object.freeze({ x: -15, z: 175, label: 'C3', fastener: 'M4', hole: 4.5 }),
    Object.freeze({ x: 15, z: 175, label: 'C4', fastener: 'M4', hole: 4.5 }),
  ]),
});

export function beltCenterDistance({ pitch, driverTeeth, drivenTeeth, pitchLength }) {
  const diameterSum = (pitch * (driverTeeth + drivenTeeth)) / Math.PI;
  const diameterDifference = (pitch * Math.abs(drivenTeeth - driverTeeth)) / Math.PI;
  const a = 2;
  const b = (Math.PI * diameterSum) / 2 - pitchLength;
  const c = diameterDifference ** 2 / 4;
  const discriminant = b ** 2 - 4 * a * c;
  if (discriminant < 0) throw new Error('belt geometry has no centre-distance solution');
  const positive = (-b + Math.sqrt(discriminant)) / (2 * a);
  const negative = (-b - Math.sqrt(discriminant)) / (2 * a);
  return Math.max(positive, negative);
}

export function beltPitchLength({ pitch, driverTeeth, drivenTeeth }, center) {
  const d1 = (pitch * driverTeeth) / Math.PI;
  const d2 = (pitch * drivenTeeth) / Math.PI;
  return 2 * center + (Math.PI * (d1 + d2)) / 2 + (d2 - d1) ** 2 / (4 * center);
}

export function beltMotorPosition(side) {
  return Object.freeze({
    x: side * DRIVE.sidePlateX,
    y: DRIVE.motorShaftY,
    z: DRIVE.z + BELT.nominalCenter,
  });
}

// Rough weights for layout balance only; replace with measured values before fabrication.
export const MASS_ESTIMATE = Object.freeze({
  powerStation: 1.7,
  electronicsBox: 1.0,
  macMini: 0.67,
  psu: 0.5,
});

// The deck, wheels, side plates, motors and caster are lumped into one estimate.
// Their mass sits behind the deck centre because the drive axle is at z=-110.
export const CHASSIS_MASS_ESTIMATE = Object.freeze({ mass: 2.6, x: 0, z: -30 });

export const WEIGHT_TARGET = Object.freeze({
  maxAbsComX: 40,
  casterLoadMin: 0.15,
  casterLoadMax: 0.35,
  maxWheelLoadDelta: 0.1,
});

export function centerOfMass() {
  const parts = [
    ['powerStation', MASS_ESTIMATE.powerStation, FOOTPRINTS.powerStation],
    ['electronicsBox', MASS_ESTIMATE.electronicsBox, FOOTPRINTS.electronicsBox],
    ['macMini', MASS_ESTIMATE.macMini, FOOTPRINTS.macMini],
    ['psu', MASS_ESTIMATE.psu, UNDER_DECK.psu],
    ['chassis', CHASSIS_MASS_ESTIMATE.mass, { x: CHASSIS_MASS_ESTIMATE.x, z: CHASSIS_MASS_ESTIMATE.z }],
  ];
  let mass = 0;
  let momentX = 0;
  let momentZ = 0;
  for (const [, partMass, part] of parts) {
    mass += partMass;
    momentX += partMass * part.x;
    momentZ += partMass * part.z;
  }
  return Object.freeze({ x: momentX / mass, z: momentZ / mass, mass });
}

export function supportLoads(com = centerOfMass()) {
  const caster = (com.z - DRIVE.z) / (CASTER.z - DRIVE.z);
  const rear = 1 - caster;
  const left = rear * (0.5 - com.x / DRIVE.track);
  const right = rear * (0.5 + com.x / DRIVE.track);
  return Object.freeze({ caster, left, right, rear });
}

export function motorDeckClearance() {
  return BASE.undersideY - MOTOR.measuredStackTopY;
}
