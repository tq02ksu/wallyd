#!/usr/bin/env node
// 文档门禁：让「位置」和 frontmatter 都能被程序读取。
//   1. 所有 Markdown 相对链接都必须指向仓库里真实存在的文件（外链与页内锚点不管）
//   2. `docs/` 下每篇文档都必须登记进 `docs/index.md`（索引是唯一入口）
//   3. `docs/**/*.md`（`index.md` 除外）都有 frontmatter，`status` 属于词表，
//      且 `current` 的 `verified.against` 是可验证的 commit（不是 HEAD/main/日期）
//   4. `status: archived` 不能留在 `docs/` 根目录；`docs/archive/` 的每篇文档
//      都必须在 `docs/archive/README.md` 登记
// 用法：npm run docs:check（`scripts/ci/run-gates.sh` 第 1 步也会跑）
//
// 只做静态文件检查：除了 `git cat-file` 读本地对象库，不发网络请求、不依赖
// node_modules，因此离线可用。
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');

export const STATUSES = ['current', 'draft', 'mirrored', 'archived', 'superseded'];

const SKIP_DIRS = new Set([
  '.git',
  'node_modules',
  '.venv',
  '__pycache__',
  '.pytest_cache',
  '.ruff_cache',
  'work',
]);
// [text](target) / ![alt](target)；允许目标后面跟一个 "title"
const LINK = /!?\[[^\]]*\]\(\s*([^()\s]+)(?:\s+"[^"]*")?\s*\)/g;
// `verified.against` 必须是 commit 十六进制前缀；HEAD、main、日期在这里就被挡掉
const HEX_SHA = /^[0-9a-f]{7,40}$/i;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

function unquote(value) {
  const text = String(value ?? '').trim();
  if (
    (text.startsWith('"') && text.endsWith('"')) ||
    (text.startsWith("'") && text.endsWith("'"))
  ) {
    return text.slice(1, -1);
  }
  return text;
}

/**
 * Parse the YAML subset the docs use: top-level scalars, one level of nested
 * maps (`verified:`), and inline flow maps (`verified: {against: sha, at: d}`).
 * Lists and other structures are ignored — the gate only reads title/status/
 * verified.
 */
export function parseFrontmatter(text) {
  const lines = String(text).split(/\r?\n/);
  if (lines[0]?.trim() !== '---') return null;
  let end = -1;
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i].trim() === '---') {
      end = i;
      break;
    }
  }
  if (end === -1) return null;

  const fields = {};
  let i = 1;
  while (i < end) {
    const line = lines[i];
    if (!line.trim() || /^\s*#/.test(line)) {
      i += 1;
      continue;
    }
    const head = /^([A-Za-z0-9_.-]+):\s*(.*)$/.exec(line);
    if (!head) {
      i += 1;
      continue;
    }
    const key = head[1];
    const raw = head[2].trim();
    if (raw === '') {
      const nested = {};
      let j = i + 1;
      while (j < end) {
        const child = /^\s+([A-Za-z0-9_.-]+):\s*(.*)$/.exec(lines[j]);
        if (!child) break;
        nested[child[1]] = unquote(child[2]);
        j += 1;
      }
      fields[key] = Object.keys(nested).length > 0 ? nested : '';
      i = j;
      continue;
    }
    if (raw.startsWith('{') && raw.endsWith('}')) {
      const inline = {};
      for (const part of raw.slice(1, -1).split(',')) {
        const child = /^\s*([A-Za-z0-9_.-]+):\s*(.*)$/.exec(part);
        if (child) inline[child[1]] = unquote(child[2]);
      }
      fields[key] = inline;
    } else {
      fields[key] = unquote(raw);
    }
    i += 1;
  }
  return fields;
}

function walk(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (!SKIP_DIRS.has(entry.name)) walk(path.join(dir, entry.name), out);
    } else if (entry.isFile() && entry.name.endsWith('.md')) {
      out.push(path.join(dir, entry.name));
    }
  }
  return out;
}

// 代码块里的示例链接不是真链接
function stripFences(text) {
  return text.replace(/^ {0,3}```[^\n]*\n[\s\S]*?^ {0,3}```[ \t]*$/gm, '');
}

function localTarget(raw) {
  if (/^(?:[a-z][a-z0-9+.-]*:|\/\/|#)/i.test(raw)) return null;
  const stripped = raw.split('#')[0].split('?')[0];
  if (!stripped) return null;
  try {
    return decodeURIComponent(stripped);
  } catch {
    return stripped;
  }
}

function targetsOf(file) {
  const text = stripFences(fs.readFileSync(file, 'utf8'));
  const out = [];
  for (const match of text.matchAll(LINK)) {
    const target = localTarget(match[1]);
    if (target === null) continue;
    out.push(path.resolve(path.dirname(file), target));
  }
  return out;
}

const isUnder = (file, dir) => file === dir || file.startsWith(dir + path.sep);

function defaultGit(root, args) {
  const result = spawnSync('git', ['-C', root, ...args], { encoding: 'utf8' });
  return { status: result.status, stdout: result.stdout ?? '', stderr: result.stderr ?? '' };
}

/**
 * Collect every docs-gate problem for the tree at `root`.
 * `git(args)` is injectable so the regression test can stub object lookups.
 */
export function checkDocs({ root = ROOT, git } = {}) {
  const runGit = git ?? ((args) => defaultGit(root, args));
  const docsRoot = path.join(root, 'docs');
  const index = path.join(docsRoot, 'index.md');
  const archiveRoot = path.join(docsRoot, 'archive');
  const archiveReadme = path.join(archiveRoot, 'README.md');
  const rel = (file) => path.relative(root, file);
  const problems = [];
  const files = walk(root).sort();

  // 1. 相对链接必须存在
  for (const file of files) {
    const text = stripFences(fs.readFileSync(file, 'utf8'));
    for (const match of text.matchAll(LINK)) {
      const target = localTarget(match[1]);
      if (target === null) continue;
      if (!fs.existsSync(path.resolve(path.dirname(file), target))) {
        problems.push(`${rel(file)}: 链接目标不存在 → ${match[1]}`);
      }
    }
  }

  // 2. docs/ 下每篇文档都必须登记进 index.md
  const registered = fs.existsSync(index) ? new Set(targetsOf(index)) : new Set();
  if (!fs.existsSync(index)) {
    problems.push('docs/index.md 不存在');
  } else {
    for (const page of files) {
      if (!isUnder(page, docsRoot)) continue;
      if (path.resolve(page) === path.resolve(index)) continue;
      if (!registered.has(path.resolve(page))) {
        problems.push(`${rel(page)}: 未登记到 docs/index.md`);
      }
    }
  }

  // 3. frontmatter / status / 核实基准
  const vocab = STATUSES.join(', ');
  for (const page of files) {
    if (!isUnder(page, docsRoot)) continue;
    if (path.resolve(page) === path.resolve(index)) continue;

    const fields = parseFrontmatter(fs.readFileSync(page, 'utf8'));
    if (!fields) {
      problems.push(`${rel(page)}: 缺少 frontmatter（首行必须是 ---）`);
      continue;
    }
    if (typeof fields.title !== 'string' || !fields.title) {
      problems.push(`${rel(page)}: frontmatter 缺少 title`);
    }

    const status = fields.status;
    if (typeof status !== 'string' || !status) {
      problems.push(`${rel(page)}: frontmatter 缺少 status（取值：${vocab}）`);
      continue;
    }
    if (!STATUSES.includes(status)) {
      problems.push(`${rel(page)}: status "${status}" 不在词表内（取值：${vocab}）`);
      continue;
    }
    if (status === 'archived' && path.dirname(page) === docsRoot) {
      problems.push(`${rel(page)}: 根目录不能放 status: archived 的文档，应移入 docs/archive/`);
    }
    if (isUnder(page, archiveRoot) && status !== 'archived' && status !== 'superseded' && page !== archiveReadme) {
      problems.push(`${rel(page)}: docs/archive/ 下的文档必须是 archived 或 superseded，当前是 "${status}"`);
    }
    if (status !== 'current') continue;

    const verified = fields.verified;
    if (!verified || typeof verified !== 'object') {
      problems.push(`${rel(page)}: status: current 必须有 verified.against（可验证的 commit sha）`);
      continue;
    }
    const against = String(verified.against ?? '');
    if (!HEX_SHA.test(against)) {
      problems.push(
        `${rel(page)}: verified.against 必须是 commit sha，不能是 HEAD、main 或日期 → ${against || '(空)'}`,
      );
      continue;
    }
    if (!ISO_DATE.test(String(verified.at ?? ''))) {
      problems.push(`${rel(page)}: verified.at 必须是 YYYY-MM-DD → ${verified.at ?? '(空)'}`);
    }
    const probe = runGit(['cat-file', '-t', against]);
    if (probe.status !== 0 || probe.stdout.trim() !== 'commit') {
      problems.push(`${rel(page)}: verified.against 无法用 git cat-file 验证为 commit → ${against}`);
    }
  }

  // 4. 归档目录自身要登记完整
  if (fs.existsSync(archiveReadme)) {
    const listed = new Set(targetsOf(archiveReadme));
    for (const page of files) {
      if (!isUnder(page, archiveRoot)) continue;
      if (path.resolve(page) === path.resolve(archiveReadme)) continue;
      if (!listed.has(path.resolve(page))) {
        problems.push(`${rel(page)}: 未登记到 docs/archive/README.md`);
      }
    }
  } else if (fs.existsSync(archiveRoot)) {
    problems.push('docs/archive/README.md 不存在');
  }

  return problems;
}

const invokedDirectly =
  process.argv[1] !== undefined && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (invokedDirectly) {
  const problems = checkDocs();
  if (problems.length > 0) {
    for (const problem of problems) console.error(`ERROR ${problem}`);
    console.error(`\n文档检查失败：${problems.length} 个问题`);
    process.exit(1);
  }
  const count = walk(ROOT).length;
  console.log(
    `OK 文档检查通过（${count} 篇 Markdown；链接、索引登记、frontmatter/status、核实基准一致）`,
  );
}
