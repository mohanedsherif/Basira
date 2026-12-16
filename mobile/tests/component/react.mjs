// A small synchronous renderer for the component tests, standing in for 'react' and
// 'react/jsx-runtime'. It runs the REAL function components of src/ with these hook semantics,
// which are the ones React guarantees and the components rely on:
// - useState keeps its value per component instance; a setter with an equal value does nothing;
//   functional updates get the latest value; setters of an unmounted instance are ignored;
// - useEffect runs after the render pass, again only when a dependency changed (Object.is), and
//   the previous cleanup runs first; every cleanup runs when the instance unmounts;
// - instances are identified by their position and key, so a keyed child keeps its state and a
//   child that is no longer rendered is unmounted.
// The output is a tree of host nodes { type, props, children } (type: 'View', 'Image', ...).
// Not covered: concurrent rendering, batching across async boundaries, layout and painting.

export const Fragment = Symbol.for('test.fragment');

export function jsx(type, props, key) {
  return { $$element: true, type, props: props ?? {}, key: key ?? props?.key ?? null };
}
export const jsxs = jsx;
export const jsxDEV = jsx;

export function createElement(type, props, ...children) {
  const all = { ...(props ?? {}) };
  if (children.length) all.children = children.length === 1 ? children[0] : children;
  return jsx(type, all, props?.key ?? null);
}

let current = null;

function nextHook() {
  if (!current) throw new Error('hook called outside a component render');
  const index = current.index;
  current.index += 1;
  return [current.instance, index];
}

export function useState(initial) {
  const [instance, index] = nextHook();
  if (!(index in instance.hooks)) {
    const hook = { value: typeof initial === 'function' ? initial() : initial };
    hook.set = (update) => {
      if (instance.unmounted) return;
      const value = typeof update === 'function' ? update(hook.value) : update;
      if (Object.is(value, hook.value)) return;
      hook.value = value;
      instance.root.schedule();
    };
    instance.hooks[index] = hook;
  }
  const hook = instance.hooks[index];
  return [hook.value, hook.set];
}

export function useRef(initial) {
  const [instance, index] = nextHook();
  if (!(index in instance.hooks)) instance.hooks[index] = { current: initial };
  return instance.hooks[index];
}

function depsChanged(previous, deps) {
  return !previous || !deps || !previous.deps || previous.deps.length !== deps.length
    || deps.some((value, i) => !Object.is(value, previous.deps[i]));
}

export function useEffect(effect, deps) {
  const [instance, index] = nextHook();
  const previous = instance.hooks[index];
  if (!previous) instance.hooks[index] = { deps: undefined, cleanup: null, effect: true };
  if (depsChanged(previous, deps)) instance.pendingEffects.push({ index, effect, deps });
}

export function useMemo(compute, deps) {
  const [instance, index] = nextHook();
  const previous = instance.hooks[index];
  if (depsChanged(previous, deps)) instance.hooks[index] = { deps, value: compute() };
  return instance.hooks[index].value;
}

export const useCallback = (fn, deps) => useMemo(() => fn, deps);
export const useLayoutEffect = useEffect;

function cleanupAll(instance) {
  instance.unmounted = true;
  for (const hook of Object.values(instance.hooks)) {
    if (hook?.effect && typeof hook.cleanup === 'function') hook.cleanup();
  }
}

export function render(element) {
  const root = {
    instances: new Map(),
    order: [],
    tree: null,
    element,
    rendering: false,
    dirty: false,
    renders: 0,
  };

  function renderNode(node, path, seen) {
    if (node == null || typeof node === 'boolean') return [];
    if (typeof node === 'string' || typeof node === 'number') return [String(node)];
    if (Array.isArray(node)) {
      return node.flatMap((child, i) => renderNode(child, `${path}[${child?.key != null ? `k:${child.key}` : i}]`, seen));
    }
    if (!node.$$element) throw new Error(`cannot render ${typeof node}`);
    if (node.type === Fragment) return renderNode(node.props.children, `${path}/f`, seen);
    if (typeof node.type === 'function') {
      const id = `${path}/${node.type.name || 'Anonymous'}${node.key != null ? `#${node.key}` : ''}`;
      let instance = root.instances.get(id);
      if (!instance || instance.type !== node.type) {
        if (instance) cleanupAll(instance);
        instance = { type: node.type, hooks: {}, pendingEffects: [], unmounted: false, root };
        root.instances.set(id, instance);
      }
      seen.add(id);
      root.order.push(instance);
      instance.pendingEffects = [];
      const saved = current;
      current = { instance, index: 0 };
      let output;
      try {
        output = node.type(node.props);
      } finally {
        current = saved;
      }
      return renderNode(output, id, seen);
    }
    const { children, ...props } = node.props;
    const hostPath = `${path}/${node.type}${node.key != null ? `#${node.key}` : ''}`;
    return [{ type: node.type, key: node.key, props, children: renderNode(children, hostPath, seen) }];
  }

  function pass() {
    root.rendering = true;
    root.order = [];
    const seen = new Set();
    try {
      root.tree = renderNode(root.element, 'root', seen);
    } finally {
      root.rendering = false;
    }
    root.renders += 1;
    for (const [id, instance] of root.instances) {
      if (!seen.has(id)) {
        cleanupAll(instance);
        root.instances.delete(id);
      }
    }
    for (const instance of root.order) {
      const effects = instance.pendingEffects;
      instance.pendingEffects = [];
      for (const { index, effect, deps } of effects) {
        if (instance.unmounted) break;
        const hook = instance.hooks[index];
        if (typeof hook.cleanup === 'function') hook.cleanup();
        hook.deps = deps;
        const cleanup = effect();
        hook.cleanup = typeof cleanup === 'function' ? cleanup : null;
      }
    }
  }

  function flush() {
    let rounds = 0;
    do {
      root.dirty = false;
      pass();
      rounds += 1;
      if (rounds > 50) throw new Error('render loop: state keeps changing');
    } while (root.dirty);
  }

  root.schedule = () => {
    root.dirty = true;
    if (!root.rendering && !root.flushing) {
      root.flushing = true;
      try {
        flush();
      } finally {
        root.flushing = false;
      }
    }
  };

  root.flushing = true;
  try {
    flush();
  } finally {
    root.flushing = false;
  }

  const walk = (nodes, out = []) => {
    for (const node of nodes) {
      if (typeof node === 'string') continue;
      out.push(node);
      walk(node.children, out);
    }
    return out;
  };
  const textOf = (node) => (typeof node === 'string' ? node : node.children.map(textOf).join(''));

  return {
    get tree() { return root.tree; },
    get renders() { return root.renders; },
    rerender(next) {
      root.element = next;
      root.schedule();
    },
    unmount() {
      for (const instance of root.instances.values()) cleanupAll(instance);
      root.instances.clear();
      root.tree = [];
    },
    all: (type) => walk(root.tree).filter((n) => !type || n.type === type),
    byTestId: (id) => walk(root.tree).filter((n) => n.props.testID === id),
    text: () => root.tree.map(textOf).join('\n'),
    textOf,
  };
}

export default { Fragment, createElement, useState, useEffect, useRef, useMemo, useCallback, useLayoutEffect };
