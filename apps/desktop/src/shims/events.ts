// Browser stand-in for Node's `events`, aliased in vite.config.ts.
// ponytail: covers the EventEmitter calls ketcher-core 3.21 makes (emit/on/off/
// addListener/removeListener) plus once; use the `events` npm package if more is needed.
type Listener = (...args: unknown[]) => void;

export class EventEmitter {
  private listeners = new Map<string | symbol, Listener[]>();

  on(name: string | symbol, fn: Listener) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), fn]);
    return this;
  }

  off(name: string | symbol, fn: Listener) {
    this.listeners.set(name, (this.listeners.get(name) ?? []).filter((f) => f !== fn));
    return this;
  }

  once(name: string | symbol, fn: Listener) {
    const wrapped: Listener = (...args) => {
      this.off(name, wrapped);
      fn(...args);
    };
    return this.on(name, wrapped);
  }

  emit(name: string | symbol, ...args: unknown[]) {
    const fns = this.listeners.get(name) ?? [];
    fns.forEach((fn) => fn(...args));
    return fns.length > 0;
  }

  addListener = this.on;
  removeListener = this.off;
}

export default EventEmitter;
