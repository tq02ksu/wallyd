#!/usr/bin/env node
/** Geometry and construction-drawing regressions for the power/assembly preview. */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  BASE,
  BELT,
  CASTER,
  DRIVE,
  FOOTPRINTS,
  HOLES,
  MOTOR,
  RIDE_HEIGHT,
  SIDE_PLATE,
  WEIGHT_TARGET,
  beltCenterDistance,
  beltPitchLength,
  centerOfMass,
  motorDeckClearance,
  supportLoads,
} from '../../docs/design/power-model/layout.js';
import { renderDrillPlanSvg } from '../../docs/design/power-model/drawing.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
let failed = 0;

function check(name, condition, detail = '') {
  if (condition) {
    console.log(`  ok   ${name}`);
  } else {
    failed += 1;
    console.log(`  FAIL ${name}${detail ? `: ${detail}` : ''}`);
  }
}

function close(actual, expected, tolerance) {
  return Math.abs(actual - expected) <= tolerance;
}

console.log('— mechanical dimensions');
check('400 x 300 mm base is 15 mm thick', BASE.width === 400 && BASE.depth === 300 && BASE.thickness === 15);
check('measured 63 mm underside plus 15 mm shim reaches the 78 mm target', RIDE_HEIGHT.measuredUndersideY + RIDE_HEIGHT.shim === RIDE_HEIGHT.targetUndersideY && BASE.undersideY === RIDE_HEIGHT.targetUndersideY);
check('caster overall height matches the raised deck underside', CASTER.overallHeight === BASE.undersideY);
check('side plate reaches the deck underside', SIDE_PLATE.topY === BASE.undersideY && close(SIDE_PLATE.height, SIDE_PLATE.topY - SIDE_PLATE.bottomY, 0.01));
check('motor stack keeps at least 20 mm deck clearance', motorDeckClearance() >= MOTOR.minDeckClearance, `${motorDeckClearance()} mm`);
check('two driven wheels share one rear axle line', DRIVE.motors === 2 && DRIVE.wheels === 2 && DRIVE.z === -30);
check('drive wheel diameter and axle are the requested sizes', DRIVE.wheelDiameter === 85 && DRIVE.axleDiameter === 6);
check('one passive caster is centred forward of the drive axle', CASTER.count === 1 && CASTER.x === 0 && CASTER.z === 110);
check('drive axle to caster distance is 140 mm', DRIVE.z - CASTER.z === -140);
check('wheel centres stay outside the 400 mm deck', Math.abs(DRIVE.x) - BASE.width / 2 > 0);
check('pulley clears the side plate and wheel hub', DRIVE.pulleyPlaneX - DRIVE.pulleyWidth / 2 >= DRIVE.sidePlateX + DRIVE.sidePlateThickness / 2 + 0.5 && DRIVE.x - DRIVE.wheelWidth / 2 >= DRIVE.pulleyPlaneX + DRIVE.pulleyWidth / 2 + 0.5);

console.log('— belt drive');
const calculatedCenter = beltCenterDistance(BELT);
check('GT2 belt has 100 teeth over 200 mm', BELT.pitch === 2 && BELT.pitchLength === 200 && BELT.teeth === 100);
check('20T to 40T is a 2:1 reduction', BELT.driverTeeth === 20 && BELT.drivenTeeth === 40 && BELT.drivenTeeth / BELT.driverTeeth === 2);
check('200 mm closed belt yields the 69.71 mm nominal centre', close(calculatedCenter, 69.71, 0.01), String(calculatedCenter));
check('70.4 mm is kept as a measured layout value, not the belt-derived value', BELT.measuredCenter === 70.4);
check('belt pitch length round-trips within 0.01 mm', close(beltPitchLength(BELT, calculatedCenter), 200, 0.01));

console.log('— footprint and drilling');
const halfW = BASE.width / 2;
const halfD = BASE.depth / 2;
for (const [name, box] of Object.entries(FOOTPRINTS)) {
  check(`${name} stays inside the wooden deck`, box.x - box.w / 2 >= -halfW && box.x + box.w / 2 <= halfW && box.z - box.d / 2 >= -halfD && box.z + box.d / 2 <= halfD);
}
const componentNames = Object.keys(FOOTPRINTS);
for (let i = 0; i < componentNames.length; i += 1) {
  for (let j = i + 1; j < componentNames.length; j += 1) {
    const a = FOOTPRINTS[componentNames[i]];
    const b = FOOTPRINTS[componentNames[j]];
    const overlaps = Math.abs(a.x - b.x) < (a.w + b.w) / 2 && Math.abs(a.z - b.z) < (a.d + b.d) / 2;
    check(`${componentNames[i]} and ${componentNames[j]} do not overlap`, !overlaps);
  }
}
for (const [name, points] of Object.entries(HOLES)) {
  check(`${name} hole set is non-empty`, Array.isArray(points) && points.length > 0);
  for (const point of points) {
    check(`${name} hole ${point.label ?? `${point.x},${point.z}`} stays on the deck`, Math.abs(point.x) < halfW && Math.abs(point.z) < halfD);
  }
}

console.log('— weight balance (estimated)');
const com = centerOfMass();
const loads = supportLoads(com);
check('estimated CoM stays within ±40 mm laterally', Math.abs(com.x) <= WEIGHT_TARGET.maxAbsComX, `${com.x.toFixed(1)} mm`);
check('estimated caster load stays between 15% and 35%', loads.caster >= WEIGHT_TARGET.casterLoadMin && loads.caster <= WEIGHT_TARGET.casterLoadMax, `${(loads.caster * 100).toFixed(1)}%`);
check('estimated left/right rear load delta is at most 10%', Math.abs(loads.left - loads.right) <= WEIGHT_TARGET.maxWheelLoadDelta, `${(loads.left * 100).toFixed(1)} / ${(loads.right * 100).toFixed(1)}`);
check('estimated CoM stays inside the three-wheel support triangle', loads.caster > 0 && loads.caster < 1 && loads.left > 0 && loads.right > 0);
check('motor measured stack matches body plus bracket', MOTOR.measuredStackTopY === MOTOR.bodyHeight + MOTOR.bracketLift);

console.log('— construction drawing');
const drawing = readFileSync(path.join(ROOT, 'docs/design/power-model/drill-plan.svg'), 'utf8');
const regenerated = renderDrillPlanSvg();
check('drill plan is generated from the current dimensions', drawing === regenerated);
check('drill plan exposes the wheel and caster coordinates', /R225,-30/.test(regenerated) && /C0,110/.test(regenerated));
check('drill plan warns against fabrication without a physical check', /physical|实物|试装/.test(regenerated));

if (failed > 0) {
  console.error(`\nPower model regression tests failed: ${failed}`);
  process.exit(1);
}
console.log('OK power model geometry and drawing tests passed');
