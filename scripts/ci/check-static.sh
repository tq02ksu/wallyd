#!/usr/bin/env bash
# Repository hygiene, source syntax, and generated-contract parity.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

printf '[static] required files and secret scan\n'
bash scripts/ci/validate-baseline.sh

printf '[static] source syntax (Node, shell, Python, JSON, YAML)\n'
npm run lint --silent

printf '[static] CI configuration regression tests\n'
node scripts/ci/ci-config.test.mjs

printf '[static] generated contracts match sources\n'
npm run contract:check

printf '[static] docs links, index registration, frontmatter and status baseline\n'
node scripts/ci/check-docs.mjs
node scripts/ci/check-docs.test.mjs

printf '[static] power/assembly model geometry and drawing parity\n'
npm run power-model:test --silent

printf '[static] approval-parameter contract guards\n'
npm run contract:test --silent
