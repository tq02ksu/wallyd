#!/usr/bin/env node
/**
 * Regression tests for `scripts/ci/check-docs.mjs`.
 *
 * The docs gate is what makes "location means lifecycle" true: every Markdown
 * page under `docs/` must carry a machine-readable `status`, `current` pages
 * must pin a verifiable commit, and archived pages must actually live in
 * `docs/archive/`. Each rule below is a failure mode that used to pass CI, so
 * the checks run in-process against temporary trees, with `git` stubbed.
 */
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { checkDocs, parseFrontmatter } from './check-docs.mjs';

let failed = 0;
function check(name, condition, extra) {
  if (condition) {
    console.log(`  ok   ${name}`);
  } else {
    failed += 1;
    console.log(`  FAIL ${name}`, extra ?? '');
  }
}

const KNOWN_SHA = 'aefad4a6d7c7258e8127dd38c2b9ce6d4237c581';

// `git cat-file -t` only answers for the known sha; everything else looks like
// a missing object, exactly like a real repository without that commit.
function fakeGit(args) {
  const ref = args[args.length - 1];
  if (args[0] === 'cat-file' && ref === KNOWN_SHA) return { status: 0, stdout: 'commit\n', stderr: '' };
  return { status: 128, stdout: '', stderr: 'fatal: could not get object info' };
}

function tree(files) {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'wally-docs-'));
  for (const [rel, content] of Object.entries(files)) {
    const abs = path.join(dir, rel);
    mkdirSync(path.dirname(abs), { recursive: true });
    writeFileSync(abs, content);
  }
  return dir;
}

function run(files) {
  const dir = tree(files);
  try {
    return checkDocs({ root: dir, git: fakeGit });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

function frontmatter(fields) {
  return `---\n${fields}---\n\n# Page\n\nbody\n`;
}

const INDEX =
  '# Index\n\n- [current](project/current.md)\n- [draft](draft.md)\n- [archive](archive/README.md)\n- [old](archive/old.md)\n';
const ARCHIVE_README = frontmatter('title: Archive\nstatus: archived\n') + '\n- [old](old.md)\n';

const GOOD = {
  'docs/index.md': INDEX,
  'docs/draft.md': frontmatter('title: Draft\nstatus: draft\n'),
  'docs/project/current.md': frontmatter(
    `title: Current\nstatus: current\nverified:\n  against: ${KNOWN_SHA}\n  at: 2026-12-02\n`,
  ),
  'docs/archive/README.md': ARCHIVE_README,
  'docs/archive/old.md': frontmatter('title: Old\nstatus: archived\n'),
};

console.log('— frontmatter parsing');

const block = parseFrontmatter(frontmatter(`title: T\nstatus: current\nverified:\n  against: ${KNOWN_SHA}\n  at: 2026-12-02\n`));
check('parses scalar fields', block?.status === 'current' && block?.title === 'T', JSON.stringify(block));
check('parses the verified block', block?.verified?.against === KNOWN_SHA && block?.verified?.at === '2026-12-02', JSON.stringify(block));
const inline = parseFrontmatter(frontmatter(`title: T\nstatus: current\nverified: {against: ${KNOWN_SHA}, at: 2026-12-02}\n`));
check('parses inline verified maps', inline?.verified?.against === KNOWN_SHA, JSON.stringify(inline));
check('ignores list bodies inside frontmatter', parseFrontmatter('---\ntitle: T\nstatus: draft\nrelations:\n  - predicate: part-of\n    target: /x\n---\n\nbody\n')?.status === 'draft');
check('returns null without frontmatter', parseFrontmatter('# Page\n') === null);

console.log('— acceptance rules');

check('accepts a well-formed tree', run(GOOD).length === 0, run(GOOD).join('\n'));

const noStatus = { ...GOOD, 'docs/draft.md': frontmatter('title: Draft\n') };
check('rejects a page without status', /docs\/draft\.md.*status/.test(run(noStatus).join('\n')), run(noStatus).join('\n'));

const noFrontmatter = { ...GOOD, 'docs/draft.md': '# Draft\n\nbody\n' };
check('rejects a page without frontmatter', /docs\/draft\.md.*frontmatter/.test(run(noFrontmatter).join('\n')), run(noFrontmatter).join('\n'));

const badStatus = { ...GOOD, 'docs/draft.md': frontmatter('title: Draft\nstatus: done\n') };
check('rejects a status outside the vocabulary', /docs\/draft\.md.*status/.test(run(badStatus).join('\n')), run(badStatus).join('\n'));

const headRef = {
  ...GOOD,
  'docs/project/current.md': frontmatter('title: Current\nstatus: current\nverified:\n  against: HEAD\n  at: 2026-12-02\n'),
};
check('rejects verified.against: HEAD', /docs\/project\/current\.md.*verified\.against/.test(run(headRef).join('\n')), run(headRef).join('\n'));

const mainRef = {
  ...GOOD,
  'docs/project/current.md': frontmatter('title: Current\nstatus: current\nverified:\n  against: main\n  at: 2026-12-02\n'),
};
check('rejects verified.against: main', /verified\.against/.test(run(mainRef).join('\n')), run(mainRef).join('\n'));

const dateRef = {
  ...GOOD,
  'docs/project/current.md': frontmatter('title: Current\nstatus: current\nverified:\n  against: 2026-11-26\n  at: 2026-12-02\n'),
};
check('rejects a bare date as the verification basis', /verified\.against/.test(run(dateRef).join('\n')), run(dateRef).join('\n'));

const unknownSha = {
  ...GOOD,
  'docs/project/current.md': frontmatter(
    'title: Current\nstatus: current\nverified:\n  against: deadbeefdeadbeefdeadbeefdeadbeefdeadbeef\n  at: 2026-12-02\n',
  ),
};
check('rejects a commit that the repository does not contain', /verified\.against/.test(run(unknownSha).join('\n')), run(unknownSha).join('\n'));

const noVerified = {
  ...GOOD,
  'docs/project/current.md': frontmatter('title: Current\nstatus: current\n'),
};
check('rejects current without verified.against', /verified\.against/.test(run(noVerified).join('\n')), run(noVerified).join('\n'));

const archivedAtRoot = { ...GOOD, 'docs/legacy.md': frontmatter('title: Legacy\nstatus: archived\n') };
check('rejects status: archived in the docs root', /docs\/legacy\.md.*archive/.test(run(archivedAtRoot).join('\n')), run(archivedAtRoot).join('\n'));

const unregistered = { ...GOOD, 'docs/stray.md': frontmatter('title: Stray\nstatus: draft\n') };
check('rejects a docs page missing from index.md', /docs\/stray\.md.*index/.test(run(unregistered).join('\n')), run(unregistered).join('\n'));

const unlistedArchive = { ...GOOD, 'docs/archive/forgotten.md': frontmatter('title: Forgotten\nstatus: archived\n') };
check('rejects an archive page missing from archive/README.md', /docs\/archive\/forgotten\.md.*archive\/README\.md/.test(run(unlistedArchive).join('\n')), run(unlistedArchive).join('\n'));

const brokenLink = { ...GOOD, 'docs/draft.md': frontmatter('title: Draft\nstatus: draft\n') + '\n[gone](nope.md)\n' };
check('rejects a relative link with no target', /docs\/draft\.md.*nope\.md/.test(run(brokenLink).join('\n')), run(brokenLink).join('\n'));

if (failed > 0) {
  console.error(`\n文档门禁回归测试失败：${failed} 项`);
  process.exit(1);
}
console.log('OK 文档门禁回归测试通过');
