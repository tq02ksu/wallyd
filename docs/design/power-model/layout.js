/**
 * Construction-candidate dimensions in millimetres.
 *
 * Coordinates use +X to the robot's right, +Z forward and +Y upward. The deck
 * centre is (x=0, z=0); the floor is y=0. Keep physical facts here so the
 * interactive model and printable drill plan cannot drift apart.
 */

export const BASE = Object.freeze({
  material: '15 mm 木质底板',
  width: 400,
  depth: 300,
  thickness: 15,
  undersideY: 70,
  topY: 85,
});

export const DRIVE = Object.freeze({
  motors: 2,
  wheels: 2,
  x: 225,
  z: -30,
  wheelDiameter: 85,
  wheelRadius: 42.5,
  wheelWidth: 30,
  axleDiameter: 6,
  axleCenterY: 42.5,
  motorShaftY: 42.5,
  track: 450,
  axleToCaster: 140,
  bearing: '696ZZ 6 × 15 × 5 mm',
  motor: '42BYGH47 / NEMA17',
  nemaHoleSpacing: 31,
  nemaHoleDiameter: 3.4,
  motorShaftHoleDiameter: 22,
  sidePlateX: 198,
  sidePlateThickness: 3,
  pulleyPlaneX: 204.5,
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
  z: 110,
  wheelDiameter: 50,
  overallHeight: 70,
  plateWidth: 38,
  plateDepth: 38,
  holeSpacing: 30,
  fastener: 'M4',
  position: 'front centre',
});

export const PSU = Object.freeze({
  x: 55,
  z: 30,
  width: 70,
  depth: 190,
  height: 35,
  orientation: 'long axis front-to-back',
});

export const FOOTPRINTS = Object.freeze({
  powerStation: Object.freeze({ x: -100, z: -85, w: 180, d: 100 }),
  electronicsBox: Object.freeze({ x: -132.5, z: 60, w: 125, d: 170 }),
  macMini: Object.freeze({ x: 155, z: 75, w: 86, d: 130 }),
  psu: Object.freeze({ x: PSU.x, z: PSU.z, w: PSU.width, d: PSU.depth }),
});

export const SIDE_PLATE = Object.freeze({
  length: 180,
  height: 60,
  thickness: 3,
  centreZ: -5,
  bottomY: 12.5,
  topY: 72.5,
  bearingHoleDiameter: 15,
  motorHoleDiameter: 3.4,
  motorShaftHoleDiameter: DRIVE.motorShaftHoleDiameter,
});

export const HOLES = Object.freeze({
  leftBracketFlange: Object.freeze([
    Object.freeze({ x: -190, z: -80, label: 'L1', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: -190, z: -15, label: 'L2', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: -190, z: 50, label: 'L3', fastener: 'M5 wood screw', hole: 4.5 }),
  ]),
  rightBracketFlange: Object.freeze([
    Object.freeze({ x: 190, z: -80, label: 'R1', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: 190, z: -15, label: 'R2', fastener: 'M5 wood screw', hole: 4.5 }),
    Object.freeze({ x: 190, z: 50, label: 'R3', fastener: 'M5 wood screw', hole: 4.5 }),
  ]),
  casterPlate: Object.freeze([
    Object.freeze({ x: -15, z: 95, label: 'C1', fastener: 'M4', hole: 4.5 }),
    Object.freeze({ x: 15, z: 95, label: 'C2', fastener: 'M4', hole: 4.5 }),
    Object.freeze({ x: -15, z: 125, label: 'C3', fastener: 'M4', hole: 4.5 }),
    Object.freeze({ x: 15, z: 125, label: 'C4', fastener: 'M4', hole: 4.5 }),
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
