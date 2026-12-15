// Node module hooks for the component tests (tests/components.test.mjs).
// - The app's own source files (src/*.js) are compiled with Babel's JSX transform, from the app's
//   installed dependencies (npm ci), so the REAL component code runs under Node.
// - 'react', 'react/jsx-runtime' and 'react-native' resolve to the small test doubles next to this
//   file: a hook renderer (react.mjs) and plain host components (react-native.mjs).
// - Extensionless relative imports inside src/ ('./preview') resolve to '.js', as Metro does.
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = new URL('./', import.meta.url);
const SRC = new URL('../../src/', import.meta.url).href;
const require = createRequire(import.meta.url);
const babel = require('@babel/core');
const jsxPlugin = require.resolve('@babel/plugin-transform-react-jsx');

const MOCKS = {
  react: 'react.mjs',
  'react/jsx-runtime': 'react.mjs',
  'react/jsx-dev-runtime': 'react.mjs',
  'react-native': 'react-native.mjs',
};

export async function resolve(specifier, context, nextResolve) {
  if (MOCKS[specifier]) return { url: new URL(MOCKS[specifier], here).href, shortCircuit: true };
  if (context.parentURL?.startsWith(SRC) && specifier.startsWith('.') && !/\.[cm]?js$/.test(specifier)) {
    return nextResolve(`${specifier}.js`, context);
  }
  return nextResolve(specifier, context);
}

export async function load(url, context, nextLoad) {
  if (url.startsWith(SRC) && url.endsWith('.js')) {
    const filename = fileURLToPath(url);
    const source = await readFile(filename, 'utf8');
    const { code } = babel.transformSync(source, {
      filename,
      babelrc: false,
      configFile: false,
      sourceType: 'module',
      plugins: [[jsxPlugin, { runtime: 'automatic' }]],
    });
    return { format: 'module', source: code, shortCircuit: true };
  }
  return nextLoad(url, context);
}
