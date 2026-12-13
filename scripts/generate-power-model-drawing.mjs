#!/usr/bin/env node
import { writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { renderDrillPlanSvg } from '../docs/design/power-model/drawing.js';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const output = path.join(root, 'docs/design/power-model/drill-plan.svg');
writeFileSync(output, renderDrillPlanSvg());
console.log(`wrote ${path.relative(root, output)}`);
