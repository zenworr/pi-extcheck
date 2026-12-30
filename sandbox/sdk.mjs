// One process shared by all roots of this run. The controller, not this event loop, owns the clock.
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { registerHooks, stripTypeScriptTypes } from 'node:module';
import { Socket } from 'node:net';
import { resolve, sep } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as sleep } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

const spec = JSON.parse(readFileSync(process.env.XC_SPEC, 'utf8'));
const link = new Socket({ fd: Number(process.env.XC_FD), readable: true, writable: true });
const send = message => link.write(JSON.stringify(message) + '\n');
const problem = text => send({ event: 'problem', text: String(text).slice(0, 1800) });
const failed = error => problem(error?.stack ?? error);
process.on('unhandledRejection', failed);

// The scenario, target and checker must see the *same* SDK, even if a checkout has
// another Pi in devDependencies. Keep ordinary package resolution for everything else.
const cli = pathToFileURL(spec.cli).href, scenarios = new URL('.', pathToFileURL(spec.scenario)).href;
registerHooks({
  load(url, context, next) {
    // Installed packages may ship their scenarios as TS. Node won't strip types
    // under node_modules. Transform just those scenarios, never the installed target.
    if (url.startsWith(scenarios) && url.includes('/node_modules/') && url.endsWith('.ts')) {
      const source = stripTypeScriptTypes(readFileSync(new URL(url), 'utf8'), { mode: 'transform', sourceUrl: url });
      return { format: 'module', source, shortCircuit: true };
    }
    return next(url, context);
  },
  resolve(name, context, next) {
    if (name.startsWith('@earendil-works/pi-') || name === 'typebox') return next(name, { ...context, parentURL: cli });
    try { return next(name, context); }
    catch (error) {
      if (error.code === 'ERR_MODULE_NOT_FOUND' && name.startsWith('.') && name.endsWith('.js'))
        return next(name.slice(0, -3) + '.ts', context);
      throw error;
    }
  },
});

function clock() {
  const pending = new Map();
  let last = 0, stalled = false;
  createInterface({ input: link }).on('line', line => {
    const answer = JSON.parse(line);
    pending.get(answer.id).resolve(answer);
    pending.delete(answer.id);
  });
  function schedule(event, delay, name) {
    if (!Number.isFinite(delay) || delay < 0) throw Error(`Invalid delay: ${delay}`);
    const id = ++last, reply = Promise.withResolvers();
    pending.set(id, reply);
    send({ event, id, name, delay });
    return reply.promise;
  }
  return {
    timer: ms => schedule('timer', ms),
    async measure(name, work, { delay = 0 } = {}) {
      if (typeof name !== 'string' || !name) throw Error('A measurement needs a name');
      const due = schedule('measure', delay, name);
      const inject = !stalled && name === spec.stall?.window;
      if (inject) {
        // Block *before* accepting the controller's go, never inflate a recorded time.
        stalled = true;
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, spec.stall.ms + delay);
      }
      const { id } = await due;
      try { return await work(); }
      finally { send({ event: 'done', id, inject }); }
    },
  };
}

async function run(scenario, sdk, ai) {
  const { createRoots } = await import('./roots.ts');
  const target = spec.extensions[0]?.path ?? null;
  if (!target && spec.proof === 'remove') send({ event: 'injected' });
  let checked = false, participated = false;
  const witnessed = new Map();
  function loaded(path) {
    if (target && (path === target || path.startsWith(target + sep))) participated = true;
  }
  const { pendingOperations } = await import('./scenario.ts');
  const { track, unfinished } = pendingOperations(problem);
  const { timer, measure } = clock();
  const t = {
    sdk, ai, home: process.env.HOME, project: spec.project, size: spec.size, target, proof: spec.proof,
    sleep, timer, measure,
    async load(relative = '') {
      if (!target) throw Error('No target during removal');
      let file = resolve(target, relative);
      if (file.endsWith('.ts') && !existsSync(file) && existsSync(file.slice(0, -3) + '.js')) file = file.slice(0, -3) + '.js';
      file = realpathSync(file);
      if (file !== target && !file.startsWith(target + sep)) throw Error(`${file} is outside ${target}`);
      const module = await import(pathToFileURL(file));
      loaded(file);
      return module;
    },
    injected() {
      if (!spec.proof || ['remove', 'stall'].includes(spec.proof)) problem('Only custom proofs can call t.injected()');
      else send({ event: 'injected' });
    },
    check(ok, what) {
      checked = true;
      if (typeof ok?.then === 'function') problem(`t.check received a promise: ${what}`);
      else if (!ok) problem(`check failed: ${what}`);
    },
    assert(ok, { id, root, phase }, detail = '') {
      checked = true;
      if (![id, root, phase].every(value => typeof value === 'string' && value)) problem('t.assert needs an id, root and phase');
      else if (typeof ok?.then === 'function') problem(`t.assert received a promise: ${id}`);
      else if (!ok) send({ event: 'violation', violation: { id, root, phase, detail: String(detail).slice(0, 1500) } });
      else if (spec.count) witnessed.set(JSON.stringify([id, root, phase]), { id, root, phase });
    },
  };
  const roots = createRoots({ sdk, scenario, t, problem, failed, loaded });
  Object.assign(t, roots.tools);
  for (const name of ['measure', 'delta', 'finish', 'arrived', 'load']) t[name] = track(name, t[name]);
  try { await scenario.run(t); }
  catch (error) { failed(error); }
  finally { await roots.close(); }
  for (const what of unfinished()) problem(`The scenario did not wait for ${what}`);
  if (!checked) problem('No outcome was checked; use t.check or t.assert');
  if (target && !participated) problem(`The scenario did not load the target ${target}`);
  return { counts: roots.counts, workload: roots.workload(), witnessed: [...witnessed.values()] };
}

async function main() {
  const sdk = await import('@earendil-works/pi-coding-agent'), ai = await import('@earendil-works/pi-ai');
  const { default: scenario } = await import(pathToFileURL(spec.scenario));
  if (typeof scenario?.model !== 'function' || typeof scenario.run !== 'function') throw Error('An SDK scenario must export default { model, run }');
  const known = ['sizes', 'grows', 'files', 'limits', 'timeout', 'slow', 'proofs', 'model', 'run'];
  for (const key of Object.keys(scenario)) if (!known.includes(key)) throw Error(`Unknown SDK scenario option: ${key}`);
  if (spec.mode !== 'describe') return run(scenario, sdk, ai);
  const { sizes = [1], files } = scenario;
  return { description: { ...scenario, sizes, files: sizes.map(size => files?.(size) ?? {}), parts: 1, starting: false } };
}

try {
  const result = await main();
  await new Promise(resolve => setImmediate(resolve)); // surface unhandled rejections before reporting completion
  send({ event: 'finished', nodeVersion: process.version, ...result });
} finally {
  // Observe any late violations until actual exit. A leaked handle is not a successful shutdown.
  link.unref();
}
