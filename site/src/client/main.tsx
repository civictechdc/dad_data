import React from 'react';
import { createRoot } from 'react-dom/client';
import './styles/app.css';
import { App } from './App';
import { loadNewVersion } from '../static/new-version';
import { trackClientError } from './telemetry';

window.addEventListener('vite:preloadError', () => {
  trackClientError({
    surface: 'app_shell',
    action_name: 'vite_preload_error',
    status: 'preload_error',
  });
  loadNewVersion();
});

const rootEl = document.getElementById('root');
if (rootEl) {
  createRoot(rootEl).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>,
  );
}
