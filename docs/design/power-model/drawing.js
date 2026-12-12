import {
  BASE,
  BELT,
  CASTER,
  DRIVE,
  FOOTPRINTS,
  HOLES,
  MOTOR,
  PSU,
  SIDE_PLATE,
  UNDER_DECK,
  beltMotorPosition,
  centerOfMass,
  motorDeckClearance,
  supportLoads,
} from './layout.js';

const esc = (value) => String(value)
  .replaceAll('&', '&amp;')
  .replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;');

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
    }[name];
    return `<g><rect x="${x(box.x - box.w / 2)}" y="${y(box.z + box.d / 2)}" width="${w(box.w)}" height="${h(box.d)}" fill="#eef3f7" stroke="#6d7b89" stroke-width="1.5" rx="8"/><text x="${x(box.x)}" y="${y(box.z) - 2}" text-anchor="middle" font-size="15" font-weight="700" fill="#26313c">${esc(label)}</text><text x="${x(box.x)}" y="${y(box.z) + 18}" text-anchor="middle" font-size="12" fill="#50606e">中心 ${box.x}, ${box.z} · ${box.w} × ${box.d} mm</text></g>`;
  }).join('');

  const underDeck = UNDER_DECK.psu;
  const psuRect = `<rect x="${x(underDeck.x - underDeck.w / 2)}" y="${y(underDeck.z + underDeck.d / 2)}" width="${w(underDeck.w)}" height="${h(underDeck.d)}" fill="none" stroke="#2463a8" stroke-width="2" stroke-dasharray="7 5" rx="8"/>`;

  const sideHoles = [...HOLES.leftBracketFlange, ...HOLES.rightBracketFlange]
    .map((hole) => `<g><circle cx="${x(hole.x)}" cy="${y(hole.z)}" r="5.5" fill="#fff" stroke="#d34235" stroke-width="2"/><text x="${x(hole.x) + 10}" y="${y(hole.z) - 9}" font-size="12" font-weight="700" fill="#a33027">${esc(hole.label)} · Ø${hole.hole}</text></g>`)
    .join('');
  const casterHoles = HOLES.casterPlate
    .map((hole) => `<circle cx="${x(hole.x)}" cy="${y(hole.z)}" r="5.5" fill="#fff" stroke="#d34235" stroke-width="2"/>`)
    .join('');
  const casterHoleLabel = `<text x="${x(CASTER.x)}" y="${y(CASTER.z - CASTER.plateDepth / 2) + 20}" text-anchor="middle" font-size="12" font-weight="700" fill="#a33027">C1–C4 · Ø4.5</text>`;

  const motor = beltMotorPosition(1);
  const plateLeft = x(-DRIVE.sidePlateX - DRIVE.sidePlateThickness / 2);
  const plateTop = y(SIDE_PLATE.topY);
  const plateWidth = w(DRIVE.sidePlateThickness);
  const plateHeight = h(SIDE_PLATE.height);
  const detailScale = 2.4;
  const detailLeft = 175;
  const detailTop = 1095;
  const dx = (coordinateZ) => detailLeft + (coordinateZ - (SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)) * detailScale;
  const dy = (coordinateY) => detailTop + (SIDE_PLATE.topY - coordinateY) * detailScale;
  const nemaY = [DRIVE.motorShaftY - DRIVE.nemaHoleSpacing / 2, DRIVE.motorShaftY + DRIVE.nemaHoleSpacing / 2];
  const nemaZ = [motor.z - DRIVE.nemaHoleSpacing / 2, motor.z + DRIVE.nemaHoleSpacing / 2];
  const nemaHoles = nemaZ.flatMap((hz) => nemaY.map((hy) => `<circle cx="${dx(hz)}" cy="${dy(hy)}" r="4" fill="#fff" stroke="#2463a8" stroke-width="2"/>`)).join('');

  const com = centerOfMass();
  const loads = supportLoads(com);
  const supportTriangle = `<polygon points="${point({ x: -DRIVE.x, z: DRIVE.z })} ${point({ x: DRIVE.x, z: DRIVE.z })} ${point({ x: CASTER.x, z: CASTER.z })}" fill="#ffb45c" fill-opacity="0.08" stroke="#d98a25" stroke-width="1.5" stroke-dasharray="7 5"/>`;
  const comCross = `<g><line x1="${x(com.x) - 9}" y1="${y(com.z)}" x2="${x(com.x) + 9}" y2="${y(com.z)}" stroke="#b45309" stroke-width="2"/><line x1="${x(com.x)}" y1="${y(com.z) - 9}" x2="${x(com.x)}" y2="${y(com.z) + 9}" stroke="#b45309" stroke-width="2"/><text x="${x(com.x) + 13}" y="${y(com.z) - 6}" font-size="12" font-weight="700" fill="#b45309">CoM</text></g>`;

  const tableX = 1040;
  const rowY = 225;
  const holeRows = [...HOLES.leftBracketFlange, ...HOLES.rightBracketFlange, ...HOLES.casterPlate]
    .map((hole, index) => `<text x="${tableX}" y="${rowY + index * 22}" font-size="12" fill="#26313c">${esc(hole.label)}  x ${hole.x}  z ${hole.z}  Ø${hole.hole}</text>`)
    .join('');

  return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="1450" viewBox="0 0 1400 1450" role="img" aria-labelledby="title desc">
  <title id="title">WALLY 300×400 mm 纵向底盘施工孔位图</title>
  <desc id="desc">Construction candidate top view, balance envelope and side bracket detail. Requires physical trial fitting before drilling.</desc>
  <defs>
    <marker id="arrow" markerWidth="10" markerHeight="10" refX="5" refY="5" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 Z" fill="#26313c"/></marker>
    <pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse"><path d="M 20 0 L 0 0 0 20" fill="none" stroke="#d9e1e7" stroke-width="1"/></pattern>
  </defs>
  <rect width="1400" height="1450" fill="#fff"/>
  <text x="40" y="48" font-size="26" font-weight="800" fill="#15202b">WALLY 纵向底盘施工基准 V2 · construction candidate</text>
  <text x="40" y="74" font-size="14" fill="#5a6874">单位 mm · 原点为 300×400 板中心 · +Z 向前（长边）· 底板下表面离地 78 mm · 建议 A3 横向 100% 打印</text>
  <text x="40" y="116" font-size="14" fill="#b13b30" font-weight="700">必须先做实物试装并核对轮宽、万向轮高度、电机轴与同步带轮；确认后再钻孔。</text>

  <rect x="${left}" y="${top}" width="${w(BASE.width)}" height="${h(BASE.depth)}" fill="url(#grid)" stroke="#26313c" stroke-width="3"/>
  <line x1="${x(0)}" y1="${top}" x2="${x(0)}" y2="${top + h(BASE.depth)}" stroke="#aab6c1" stroke-width="1" stroke-dasharray="8 7"/>
  <line x1="${left}" y1="${y(0)}" x2="${left + w(BASE.width)}" y2="${y(0)}" stroke="#aab6c1" stroke-width="1" stroke-dasharray="8 7"/>
  <text x="${x(0) + 8}" y="${top + 20}" font-size="13" fill="#667582">X=0</text>
  <text x="${left + 8}" y="${y(0) - 8}" font-size="13" fill="#667582">Z=0</text>
  <text x="${left + 14}" y="${top + 26}" font-size="13" font-weight="700" fill="#26313c">前进方向 +Z ↑</text>

  ${supportTriangle}
  ${psuRect}
  ${componentRects}
  ${comCross}
  <rect x="${x(-DRIVE.x - DRIVE.wheelWidth / 2)}" y="${y(DRIVE.z + DRIVE.wheelRadius)}" width="${w(DRIVE.wheelWidth)}" height="${h(DRIVE.wheelDiameter)}" rx="10" fill="#33404c" opacity=".86"/>
  <rect x="${x(DRIVE.x - DRIVE.wheelWidth / 2)}" y="${y(DRIVE.z + DRIVE.wheelRadius)}" width="${w(DRIVE.wheelWidth)}" height="${h(DRIVE.wheelDiameter)}" rx="10" fill="#33404c" opacity=".86"/>
  <line x1="${x(-DRIVE.x - 43)}" y1="${y(DRIVE.z)}" x2="${x(-DRIVE.x + 43)}" y2="${y(DRIVE.z)}" stroke="#0b1015" stroke-width="2"/>
  <line x1="${x(DRIVE.x - 43)}" y1="${y(DRIVE.z)}" x2="${x(DRIVE.x + 43)}" y2="${y(DRIVE.z)}" stroke="#0b1015" stroke-width="2"/>
  <text x="${x(-DRIVE.x)}" y="${y(DRIVE.z) - 50}" text-anchor="middle" font-size="12" font-weight="700" fill="#fff">R${DRIVE.x},${DRIVE.z}</text>
  <text x="${x(DRIVE.x)}" y="${y(DRIVE.z) - 50}" text-anchor="middle" font-size="12" font-weight="700" fill="#fff">R${DRIVE.x},${DRIVE.z}</text>
  <rect x="${x(CASTER.x - CASTER.plateWidth / 2)}" y="${y(CASTER.z + CASTER.plateDepth / 2)}" width="${w(CASTER.plateWidth)}" height="${h(CASTER.plateDepth)}" fill="none" stroke="#f08a2d" stroke-width="2" stroke-dasharray="5 4"/>
  <text x="${x(CASTER.x)}" y="${y(CASTER.z) + 5}" text-anchor="middle" font-size="12" font-weight="700" fill="#b65d13">C${CASTER.x},${CASTER.z}</text>
  <rect x="${plateLeft}" y="${plateTop}" width="${plateWidth}" height="${plateHeight}" fill="#2463a8" opacity=".7"/>
  <rect x="${x(DRIVE.sidePlateX - DRIVE.sidePlateThickness / 2)}" y="${plateTop}" width="${plateWidth}" height="${plateHeight}" fill="#2463a8" opacity=".7"/>
  <circle cx="${x(motor.x)}" cy="${y(motor.z)}" r="8" fill="none" stroke="#2463a8" stroke-width="2"/>
  ${casterHoles}
  ${casterHoleLabel}
  ${sideHoles}

  <g stroke="#26313c" stroke-width="1.2" fill="none" marker-start="url(#arrow)" marker-end="url(#arrow)">
    <line x1="${left}" y1="${top - 35}" x2="${left + w(BASE.width)}" y2="${top - 35}"/>
    <line x1="${left - 35}" y1="${top}" x2="${left - 35}" y2="${top + h(BASE.depth)}"/>
    <line x1="${x(-DRIVE.x)}" y1="${top + h(BASE.depth) + 30}" x2="${x(DRIVE.x)}" y2="${top + h(BASE.depth) + 30}"/>
  </g>
  <text x="${left + w(BASE.width) / 2}" y="${top - 45}" text-anchor="middle" font-size="14" fill="#26313c">${BASE.width}</text>
  <text x="${left - 52}" y="${top + h(BASE.depth) / 2}" text-anchor="middle" font-size="14" fill="#26313c" transform="rotate(-90 ${left - 52} ${top + h(BASE.depth) / 2})">${BASE.depth}</text>
  <text x="${x(0)}" y="${top + h(BASE.depth) + 52}" text-anchor="middle" font-size="14" fill="#26313c">轮距 ${DRIVE.track}（轮心 ±${DRIVE.x}）· 轴距 ${DRIVE.axleToCaster}</text>

  <g>
    <text x="${tableX}" y="145" font-size="17" font-weight="800" fill="#15202b">底板孔位（板中心为原点）</text>
    <text x="${tableX}" y="172" font-size="12" fill="#5a6874">侧板法兰 M5 木螺丝 ×6</text>
    <text x="${tableX}" y="192" font-size="12" fill="#5a6874">万向轮 M4 ×4（30×30）</text>
    ${holeRows}
    <text x="${tableX}" y="${rowY + 9 * 22 + 20}" font-size="12" fill="#b13b30" font-weight="700">先钻 Ø3 导向孔，</text>
    <text x="${tableX}" y="${rowY + 9 * 22 + 40}" font-size="12" fill="#b13b30" font-weight="700">再按实物螺钉复核。</text>
  </g>

  <g>
    <rect x="${tableX - 25}" y="520" width="350" height="280" fill="#fff7ed" stroke="#e8c9a1" rx="10"/>
    <text x="${tableX}" y="552" font-size="17" font-weight="800" fill="#15202b">重量平衡（估算）</text>
    <text x="${tableX}" y="582" font-size="13" fill="#26313c">总重 ${com.mass.toFixed(2)} kg · 重心 x ${com.x.toFixed(1)} / z ${com.z.toFixed(1)}</text>
    <text x="${tableX}" y="610" font-size="13" fill="#26313c">万向轮 ${(loads.caster * 100).toFixed(0)}% · 后轴 ${(loads.rear * 100).toFixed(0)}%</text>
    <text x="${tableX}" y="638" font-size="13" fill="#26313c">后轴左/右 ${(loads.left * 100).toFixed(0)}% / ${(loads.right * 100).toFixed(0)}%</text>
    <text x="${tableX}" y="666" font-size="13" fill="#26313c">电机顶部间隙 ${motorDeckClearance()} mm</text>
    <text x="${tableX}" y="694" font-size="12" fill="#b45309">电池居中压在后轴上方，重件不悬臂</text>
    <text x="${tableX}" y="720" font-size="12" fill="#b45309">目标：万向轮 15–35%，左右差 ≤10%</text>
    <text x="${tableX}" y="746" font-size="12" fill="#2463a8">虚线：底板下 12V 电源 190×70×35，中心 0,30</text>
    <text x="${tableX}" y="772" font-size="12" fill="#5a6874">重量为估算值，称重后重新计算</text>
  </g>

  <g>
    <rect x="135" y="1000" width="510" height="350" fill="#f7fafc" stroke="#cbd5dd" rx="10"/>
    <text x="155" y="1032" font-size="18" font-weight="800" fill="#15202b">左/右侧板详图（镜像）</text>
    <text x="155" y="1058" font-size="13" fill="#5a6874">${SIDE_PLATE.length} × ${SIDE_PLATE.height} × ${SIDE_PLATE.thickness} mm 铝板 · 轮轴孔 Ø${SIDE_PLATE.bearingHoleDiameter} 配 696ZZ</text>
    <text x="155" y="1078" font-size="13" fill="#5a6874">电机孔 NEMA17 31×31 · 中心距 ${BELT.nominalCenter.toFixed(2)}（100T / 200 mm 带）</text>
    <rect x="${dx(SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)}" y="${dy(SIDE_PLATE.topY)}" width="${SIDE_PLATE.length * detailScale}" height="${SIDE_PLATE.height * detailScale}" fill="#fff" stroke="#26313c" stroke-width="2"/>
    <circle cx="${dx(DRIVE.z)}" cy="${dy(DRIVE.axleCenterY)}" r="${(SIDE_PLATE.bearingHoleDiameter * detailScale) / 2}" fill="#e7f0f8" stroke="#2463a8" stroke-width="2"/>
    <circle cx="${dx(motor.z)}" cy="${dy(DRIVE.motorShaftY)}" r="${(SIDE_PLATE.motorShaftHoleDiameter * detailScale) / 2}" fill="#e7f0f8" stroke="#2463a8" stroke-width="2"/>
    ${nemaHoles}
    <line x1="${dx(DRIVE.z)}" y1="${dy(DRIVE.axleCenterY)}" x2="${dx(motor.z)}" y2="${dy(DRIVE.motorShaftY)}" stroke="#b13b30" stroke-width="1.5" stroke-dasharray="6 5"/>
    <text x="${dx(SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)}" y="${dy(SIDE_PLATE.bottomY) + 30}" font-size="13" fill="#26313c">轮轴 Z=${DRIVE.z} · 电机轴 Z=${motor.z.toFixed(2)} · 两者 Y=${DRIVE.axleCenterY}</text>
    <text x="${dx(SIDE_PLATE.centreZ - SIDE_PLATE.length / 2)}" y="${dy(SIDE_PLATE.bottomY) + 52}" font-size="13" fill="#b13b30">侧板孔位以实物轴承和电机为准，先钻 Ø3 导向孔。</text>
  </g>

  <g>
    <rect x="675" y="1000" width="620" height="350" fill="#f7fafc" stroke="#cbd5dd" rx="10"/>
    <text x="695" y="1032" font-size="18" font-weight="800" fill="#15202b">关键高度与装配顺序</text>
    <text x="695" y="1062" font-size="14" fill="#26313c">15 mm 木底板：下表面 Y=${BASE.undersideY}，上表面 Y=${BASE.topY}</text>
    <text x="695" y="1090" font-size="14" fill="#26313c">驱动轮 Ø85：轮心 Y=${DRIVE.axleCenterY}；M6 光杆穿 696ZZ</text>
    <text x="695" y="1118" font-size="14" fill="#26313c">万向轮：Ø50，总高 ${CASTER.overallHeight}；前部中心 C${CASTER.x},${CASTER.z}</text>
    <text x="695" y="1146" font-size="14" fill="#26313c">同步带：GT2 2 mm 齿距、6 mm 宽、100T、200 mm</text>
    <text x="695" y="1174" font-size="14" fill="#26313c">减速比：20T→40T = 1:2；电机座保留 ±2 mm 张紧量</text>
    <text x="695" y="1202" font-size="14" fill="#26313c">12V 5A 电源：190×70×35，倒装底板下，中心 ${PSU.x},${PSU.z}</text>
    <text x="695" y="1230" font-size="14" fill="#26313c">轴距 ${DRIVE.axleToCaster} / 轮距 ${DRIVE.track}；电池居中压在后轴上方</text>
    <text x="695" y="1262" font-size="13" fill="#b13b30">轮宽按 ${DRIVE.wheelWidth} mm 预留；若实物宽度不同，先改轮心 X 再钻孔。</text>
    <text x="695" y="1290" font-size="13" fill="#b13b30">电机顶部按 ${MOTOR.measuredStackTopY} mm 实测堆叠留 ${motorDeckClearance()} mm；钻孔前复测。</text>
    <text x="695" y="1318" font-size="13" fill="#5a6874">先试装三点着地，再钻底板孔；侧板孔位以实物轴承和电机为准。</text>
  </g>
</svg>
`;
}
