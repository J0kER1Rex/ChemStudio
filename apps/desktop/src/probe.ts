// Self-test probe, imported first so it sees every load failure and CSP violation.
// The body compiles away unless VITE_SELFTEST=1.
export const collected = {
  failures: [] as string[],
  consoleErrors: [] as string[],
  violations: [] as { blocked: string; directive: string }[],
};

if (import.meta.env.VITE_SELFTEST === '1') {
  window.addEventListener(
    'error',
    (e) => {
      const el = e.target as (HTMLElement & { src?: string; href?: string }) | null;
      if (el && el !== (window as unknown)) collected.failures.push(`load failed: ${el.src ?? el.href ?? el.tagName}`);
      else collected.consoleErrors.push(`uncaught: ${e.message}`);
    },
    true,
  );
  window.addEventListener('unhandledrejection', (e) => collected.failures.push(`unhandled rejection: ${String(e.reason)}`));
  document.addEventListener('securitypolicyviolation', (e) =>
    collected.violations.push({ blocked: e.blockedURI, directive: e.violatedDirective }),
  );
  const error0 = console.error.bind(console);
  console.error = (...args: unknown[]) => {
    collected.consoleErrors.push(args.map(String).join(' '));
    error0(...args);
  };
  const fetch0 = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const res = await fetch0(input, init);
    if (!res.ok) collected.failures.push(`fetch ${res.status}: ${String(input)}`);
    return res;
  };
}
