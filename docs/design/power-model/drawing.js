import {
  BASE,
  BELT,
  CASTER,
  DRIVE,
  FOOTPRINTS,
  HOLES,
  PSU,
  SIDE_PLATE,
  beltMotorPosition,
} from './layout.js';

const esc = (value) => String(value)
  .replaceAll('&', '&amp;')
  .replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;');

function rect(box, attrs = '') {
  return `<rect x="${box.x}" y="${box.y}" width="${box.w}" height="${box.h}" ${attrs}/>`;
}

export function renderDrillPlanSvg() {
  const scale = 2;
  const left = 150;
  const top = 130;
  const x = (mm) => left + (mm + BASE.width / 2) * scale;
  const y = (mm) => top + (BASE.depth / 2 - mm) * scale;
  const w = (mm) => mm * scale;
  const h = (mm) => mm * scale;
  const point = (p) => `${x(p.x)},${y(p.z)}`;

  const componentRects = Object.entries(FOOTPRINTS).map(([name, box]) => {
    const label = {
      powerStation: '20V 工具电池 + 逆变器',
      electronicsBox: '铝制电子盒 / 双 TB6600',
      macMini: 'Mac mini 立式支架',
      psu: '12V 5A 开关电源',
    }[name];
    return `<g><rect x="${x(box.x - box.w / 2)}" y="${y(box.z + box.d / 2)}" width="${w(box.w)}" height="${h(box.d)}" fill="#eef3f7" stroke="#6d7b89" stroke-width="1.5" rx="8"/><text x="${x(box.x)}" y="${y(box.z) - 2}" text-anchor="middle" font-size="15" font-weight="700" fill="#26313c">${esc(label)}</text><text x="${x(box.x)}" y="${y(box.z) + 18}" text-anchor="middle" font-size="12" fill="#50606e">中心 ${box.x}, ${box.z} · ${box.w} × ${box.d} mm</text></g>`;
  }).join('');

  const sideHoles = [...HOLES.leftBracketFlange, ...HOLES.rightBracketFlange, ...HOLES.casterPlate]
    .map((hole) => `<g><circle cx="${x(hole.x)}" cy="${y(hole.z)}" r="5.5" fill="#fff" stroke="#d34235" stroke-width="2"/><text x="${x(hole.x) + 10}" y="${y(hole.z) - 9}" font-size="12" font-weight="700" fill="#a33027">${esc(hole.label)} · Ø${hole.hole}</text></g>`)
    .join('');

  const motor = beltMotorPosition(1);
  const plateLeft = x(-DRIVE.sidePlateX - DRIVE.sidePlateThickness / 2);
  const plateTop = y(SIDE_PLATE.topY);
  const plateWidth = w(DRIVE.sidePlateThickness);
  const plateHeight = h(SIDE_PLATE.height);
  const detailScale = 2.4;
  const detailLeft = 165;
  const detailTop = 825;
  const dx = (coordinateZ) => detailLeft + (coordinateZ - (SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)) * detailScale;
  const dy = (coordinateY) => detailTop + (SIDE_PLATE.topY - coordinateY) * detailScale;
  const nemaY = [DRIVE.motorShaftY - DRIVE.nemaHoleSpacing / 2, DRIVE.motorShaftY + DRIVE.nemaHoleSpacing / 2];
  const nemaZ = [motor.z - DRIVE.nemaHoleSpacing / 2, motor.z + DRIVE.nemaHoleSpacing / 2];
  const nemaHoles = nemaZ.flatMap((hz) => nemaY.map((hy) => `<circle cx="${dx(hz)}" cy="${dy(hy)}" r="4" fill="#fff" stroke="#2463a8" stroke-width="2"/>`)).join('');

  const tableX = 1110;
  const rowY = 225;
  const holeRows = [...HOLES.leftBracketFlange, ...HOLES.rightBracketFlange, ...HOLES.casterPlate]
    .map((hole, index) => `<text x="${tableX}" y="${rowY + index * 22}" font-size="12" fill="#26313c">${esc(hole.label)}  x ${hole.x}  z ${hole.z}  Ø${hole.hole}</text>`)
    .join('');

  return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="1050" viewBox="0 0 1400 1050" role="img" aria-labelledby="title desc">
  <title id="title">WALLY 400×300 mm 底盘施工孔位图</title>
  <desc id="desc">Construction candidate top view and side bracket detail. Requires physical trial fitting before drilling.</desc>
  <defs>
    <marker id="arrow" markerWidth="10" markerHeight="10" refX="5" refY="5" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 Z" fill="#26313c"/></marker>
    <pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse"><path d="M 20 0 L 0 0 0 20" fill="none" stroke="#d9e1e7" stroke-width="1"/></pattern>
  </defs>
  <rect width="1400" height="1050" fill="#fff"/>
  <text x="40" y="48" font-size="26" font-weight="800" fill="#15202b">WALLY 底盘施工基准 V1 · construction candidate</text>
  <text x="40" y="74" font-size="14" fill="#5a6874">单位 mm · 原点为 400×300 板中心 · +Z 向前 · 底板下表面离地 70 mm · 建议 A3 横向 100% 打印</text>
  <text x="40" y="116" font-size="14" fill="#b13b30" font-weight="700">必须先做实物试装并核对轮宽、万向轮高度、电机轴与同步带轮；确认后再钻孔。</text>

  <rect x="${left}" y="${top}" width="${w(BASE.width)}" height="${h(BASE.depth)}" fill="url(#grid)" stroke="#26313c" stroke-width="3"/>
  <line x1="${x(0)}" y1="${top}" x2="${x(0)}" y2="${top + h(BASE.depth)}" stroke="#aab6c1" stroke-width="1" stroke-dasharray="8 7"/>
  <line x1="${left}" y1="${y(0)}" x2="${left + w(BASE.width)}" y2="${y(0)}" stroke="#aab6c1" stroke-width="1" stroke-dasharray="8 7"/>
  <text x="${x(0) + 8}" y="${top + 20}" font-size="13" fill="#667582">X=0</text>
  <text x="${left + 8}" y="${y(0) - 8}" font-size="13" fill="#667582">Z=0</text>

  ${componentRects}
  <rect x="${x(-DRIVE.x - DRIVE.wheelWidth / 2)}" y="${y(DRIVE.z + DRIVE.wheelRadius)}" width="${w(DRIVE.wheelWidth)}" height="${h(DRIVE.wheelDiameter)}" rx="10" fill="#33404c" opacity=".86"/>
  <rect x="${x(DRIVE.x - DRIVE.wheelWidth / 2)}" y="${y(DRIVE.z + DRIVE.wheelRadius)}" width="${w(DRIVE.wheelWidth)}" height="${h(DRIVE.wheelDiameter)}" rx="10" fill="#33404c" opacity=".86"/>
  <line x1="${x(-DRIVE.x - 43)}" y1="${y(DRIVE.z)}" x2="${x(-DRIVE.x + 43)}" y2="${y(DRIVE.z)}" stroke="#0b1015" stroke-width="2"/>
  <line x1="${x(DRIVE.x - 43)}" y1="${y(DRIVE.z)}" x2="${x(DRIVE.x + 43)}" y2="${y(DRIVE.z)}" stroke="#0b1015" stroke-width="2"/>
  <text x="${x(-DRIVE.x)}" y="${y(DRIVE.z) + 5}" text-anchor="middle" font-size="12" font-weight="700" fill="#fff">R225,-30</text>
  <text x="${x(DRIVE.x)}" y="${y(DRIVE.z) + 5}" text-anchor="middle" font-size="12" font-weight="700" fill="#fff">R225,-30</text>
  <rect x="${x(CASTER.x - CASTER.plateWidth / 2)}" y="${y(CASTER.z + CASTER.plateDepth / 2)}" width="${w(CASTER.plateWidth)}" height="${h(CASTER.plateDepth)}" fill="none" stroke="#f08a2d" stroke-width="2" stroke-dasharray="5 4"/>
  <text x="${x(CASTER.x)}" y="${y(CASTER.z) + 5}" text-anchor="middle" font-size="12" font-weight="700" fill="#b65d13">C0,110</text>
  <rect x="${plateLeft}" y="${plateTop}" width="${plateWidth}" height="${plateHeight}" fill="#2463a8" opacity=".7"/>
  <rect x="${x(DRIVE.sidePlateX - DRIVE.sidePlateThickness / 2)}" y="${plateTop}" width="${plateWidth}" height="${plateHeight}" fill="#2463a8" opacity=".7"/>
  <circle cx="${x(motor.x)}" cy="${y(motor.z)}" r="8" fill="none" stroke="#2463a8" stroke-width="2"/>
  ${sideHoles}

  <g stroke="#26313c" stroke-width="1.2" fill="none" marker-start="url(#arrow)" marker-end="url(#arrow)">
    <line x1="${left}" y1="${top - 35}" x2="${left + w(BASE.width)}" y2="${top - 35}"/>
    <line x1="${left - 35}" y1="${top}" x2="${left - 35}" y2="${top + h(BASE.depth)}"/>
    <line x1="${x(-DRIVE.x)}" y1="${top + h(BASE.depth) + 45}" x2="${x(DRIVE.x)}" y2="${top + h(BASE.depth) + 45}"/>
    <line x1="${x(0)}" y1="${y(DRIVE.z)}" x2="${x(0)}" y2="${y(CASTER.z)}"/>
  </g>
  <text x="${left + w(BASE.width) / 2}" y="${top - 45}" text-anchor="middle" font-size="14" fill="#26313c">400</text>
  <text x="${left - 52}" y="${top + h(BASE.depth) / 2}" text-anchor="middle" font-size="14" fill="#26313c" transform="rotate(-90 ${left - 52} ${top + h(BASE.depth) / 2})">300</text>
  <text x="${x(0)}" y="${top + h(BASE.depth) + 68}" text-anchor="middle" font-size="14" fill="#26313c">轮距 450（轮心 ±225）</text>
  <text x="${x(0) + 9}" y="${y(40)}" font-size="13" fill="#26313c">驱动轴→万向轮 140</text>

  <g>
    <text x="${tableX}" y="145" font-size="17" font-weight="800" fill="#15202b">底板孔位（板中心为原点）</text>
    <text x="${tableX}" y="172" font-size="12" fill="#5a6874">侧板法兰 M5 木螺丝 ×6</text>
    <text x="${tableX}" y="192" font-size="12" fill="#5a6874">万向轮 M4 ×4（30×30）</text>
    ${holeRows}
    <text x="${tableX}" y="${rowY + 9 * 22 + 20}" font-size="12" fill="#b13b30" font-weight="700">先钻 Ø3 导向孔，</text>
    <text x="${tableX}" y="${rowY + 9 * 22 + 40}" font-size="12" fill="#b13b30" font-weight="700">再按实物螺钉复核。</text>
  </g>

  <g>
    <rect x="135" y="750" width="510" height="255" fill="#f7fafc" stroke="#cbd5dd" rx="10"/>
    <text x="155" y="780" font-size="18" font-weight="800" fill="#15202b">左/右侧板详图（镜像）</text>
    <text x="155" y="804" font-size="13" fill="#5a6874">180 × 60 × 3 mm 铝板 · 轮轴孔 Ø15 配 696ZZ · 电机孔 NEMA17 31×31</text>
    <rect x="${dx(SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)}" y="${dy(SIDE_PLATE.topY)}" width="${SIDE_PLATE.length * detailScale}" height="${SIDE_PLATE.height * detailScale}" fill="#fff" stroke="#26313c" stroke-width="2"/>
    <circle cx="${dx(DRIVE.z)}" cy="${dy(DRIVE.axleCenterY)}" r="${(SIDE_PLATE.bearingHoleDiameter * detailScale) / 2}" fill="#e7f0f8" stroke="#2463a8" stroke-width="2"/>
    <circle cx="${dx(motor.z)}" cy="${dy(DRIVE.motorShaftY)}" r="${(SIDE_PLATE.motorShaftHoleDiameter * detailScale) / 2}" fill="#e7f0f8" stroke="#2463a8" stroke-width="2"/>
    ${nemaHoles}
    <line x1="${dx(DRIVE.z)}" y1="${dy(DRIVE.axleCenterY)}" x2="${dx(motor.z)}" y2="${dy(DRIVE.motorShaftY)}" stroke="#b13b30" stroke-width="1.5" stroke-dasharray="6 5"/>
    <text x="${(dx(DRIVE.z) + dx(motor.z)) / 2}" y="${detailTop + 23}" text-anchor="middle" font-size="13" fill="#b13b30">中心距 ${BELT.nominalCenter.toFixed(2)}（100T / 200 mm 带）</text>
    <text x="${dx(SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)}" y="${dy(SIDE_PLATE.bottomY) + 28}" font-size="13" fill="#26313c">轮轴 Z=${DRIVE.z} · 电机轴 Z=${motor.z.toFixed(2)} · 两者 Y=${DRIVE.axleCenterY}</text>
  </g>

  <g>
    <rect x="675" y="750" width="480" height="255" fill="#f7fafc" stroke="#cbd5dd" rx="10"/>
    <text x="695" y="780" font-size="18" font-weight="800" fill="#15202b">关键高度与装配顺序</text>
    <text x="695" y="808" font-size="14" fill="#26313c">15 mm 木底板：下表面 Y=70，上表面 Y=85</text>
    <text x="695" y="834" font-size="14" fill="#26313c">驱动轮 Ø85：轮心 Y=42.5；M6 光杆穿 696ZZ</text>
    <text x="695" y="860" font-size="14" fill="#26313c">万向轮：Ø50，总高 70；前部中心 C0,110</text>
    <text x="695" y="886" font-size="14" fill="#26313c">同步带：GT2 2 mm 齿距、6 mm 宽、100T、200 mm</text>
    <text x="695" y="912" font-size="14" fill="#26313c">减速比：20T→40T = 1:2；电机座保留 ±2 mm 张紧量</text>
    <text x="695" y="938" font-size="14" fill="#26313c">12V 5A 开关电源包络：190×70×35，中心 ${PSU.x},${PSU.z}</text>
    <text x="695" y="970" font-size="13" fill="#b13b30">轮宽按 30 mm 预留；若实物宽度不同，先改轮心 X 再钻孔。</text>
  </g>
</svg>
`;
}
