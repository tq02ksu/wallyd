// OAS 3.0 Schema Object 合规检查（排他上下界）+ 本仓库数值扩展的可执行语义。
//
// 为什么需要独立门禁：openapi-backend 依赖的 openapi-schema-validator 12.1.3
// 内置的 openapi-3.0.json 把 exclusiveMinimum/exclusiveMaximum 指向 draft-07 的
// **数值**定义。于是「数值型 exclusiveMinimum 能通过实例探针」只能证明当前 AJV
// 能解析，不能证明发布的文档是有效 OAS 3.0。
//
// OAS 3.0 的 Schema Object 沿用 JSON Schema draft-04：
//   - exclusiveMinimum / exclusiveMaximum 只能是 boolean；
//   - 出现时必须与数值型 minimum / maximum 成对。
// 本模块只检查 Schema Object 本体，不会把 `properties` 里的同名字段当成关键字。
// 迁移到 OAS 3.1 时本门禁的规则必须一起改，不能静默沿用。

const SUBSCHEMA_SINGLE = ['items', 'additionalProperties', 'additionalItems', 'not'];
const SUBSCHEMA_LIST = ['allOf', 'anyOf', 'oneOf'];
const SUBSCHEMA_MAP = ['properties', 'patternProperties'];

function walkSchema(node, path, problems, seen) {
  if (!node || typeof node !== 'object' || Array.isArray(node) || seen.has(node)) return;
  seen.add(node);

  for (const [key, pair] of [
    ['exclusiveMinimum', 'minimum'],
    ['exclusiveMaximum', 'maximum'],
  ]) {
    if (!(key in node)) continue;
    const value = node[key];
    if (typeof value !== 'boolean') {
      problems.push(
        `${path}/${key} 必须是 boolean（OAS 3.0 沿用 draft-04）；数值写法 ${JSON.stringify(value)} 不是有效 OAS 3.0`,
      );
      continue;
    }
    if (typeof node[pair] !== 'number') {
      problems.push(`${path}/${key} 需要同时声明数值型 ${pair}（OAS 3.0/draft-04 要求成对）`);
    }
  }

  for (const key of SUBSCHEMA_SINGLE) {
    if (node[key] && typeof node[key] === 'object') walkSchema(node[key], `${path}/${key}`, problems, seen);
  }
  for (const key of SUBSCHEMA_LIST) {
    if (Array.isArray(node[key])) {
      node[key].forEach((sub, i) => walkSchema(sub, `${path}/${key}[${i}]`, problems, seen));
    }
  }
  for (const key of SUBSCHEMA_MAP) {
    for (const [name, sub] of Object.entries(node[key] ?? {})) {
      walkSchema(sub, `${path}/${key}/${name}`, problems, seen);
    }
  }
}

// 收集 Schema Object 根：`components.schemas` 直属项，以及文档里任何 `schema:` 位置。
function collectSchemaRoots(node, path, out, seen) {
  if (!node || typeof node !== 'object' || seen.has(node)) return;
  seen.add(node);
  if (Array.isArray(node)) {
    node.forEach((v, i) => collectSchemaRoots(v, `${path}[${i}]`, out, seen));
    return;
  }
  for (const [key, value] of Object.entries(node)) {
    if (key === 'schema' && value && typeof value === 'object' && !Array.isArray(value)) {
      out.push({ schema: value, path: `${path}/${key}` });
    }
    if (key === 'schemas' && path.endsWith('/components')) {
      for (const [name, sub] of Object.entries(value ?? {})) {
        out.push({ schema: sub, path: `${path}/${key}/${name}` });
      }
    }
    collectSchemaRoots(value, `${path}/${key}`, out, seen);
  }
}

export function oas30ComplianceProblems(spec) {
  const problems = [];
  const version = String(spec?.openapi ?? '');
  if (!/^3\.0\.\d+$/.test(version)) {
    problems.push(`openapi 必须是 3.0.x（本门禁只覆盖 OAS 3.0；迁移 3.1 需同时改规则），实际 ${JSON.stringify(spec?.openapi)}`);
  }
  const roots = [];
  collectSchemaRoots(spec, '#', roots, new Set());
  const seen = new Set();
  for (const { schema, path } of roots) walkSchema(schema, path, problems, seen);
  return problems;
}

// 执行本仓库的数值扩展（OAS 3.0 无法表达严格下界时的显式替代）。
// 契约、Node 测试与 Python 测试都读同一组扩展名，避免三份解释漂移。
export function numericExtensionProblems(schema, value, label) {
  const problems = [];
  const finite = typeof value === 'number' && Number.isFinite(value);
  if (schema?.['x-positive'] === true && !(finite && value > 0)) {
    problems.push(`${label} 必须 > 0（x-positive）`);
  }
  if (schema?.['x-nonzero'] === true && !(finite && value !== 0)) {
    problems.push(`${label} 不得为 0（x-nonzero）`);
  }
  return problems;
}
