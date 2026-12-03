import './probe'; // first: self-test builds record load failures from the start
import { createRoot } from 'react-dom/client';
import type { Ketcher } from 'ketcher-core';
import 'ketcher-react/dist/index.css';
import './app.css';
import { App } from './App';
import { actions } from './store';

declare global {
  interface Window {
    ketcher?: Ketcher;
  }
}

let onKetcher = (k: Ketcher) => void (window.ketcher = k);

// Self-test build only (VITE_SELFTEST=1 with the `selftest` cargo feature); removed from normal builds.
if (import.meta.env.VITE_SELFTEST === '1') {
  const selftest = await import('./selftest');
  void selftest.start();
  onKetcher = (k) => {
    window.ketcher = k;
    selftest.ketcherReady(k);
  };
}

await actions.init();
createRoot(document.getElementById('root')!).render(<App onKetcher={(k) => onKetcher(k)} />);
