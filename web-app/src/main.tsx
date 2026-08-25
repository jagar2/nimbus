import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { connect } from './ws';
import './tokens.css';

const container = document.getElementById('root');
if (!container) throw new Error('missing #root');

// One socket for the page's lifetime, opened before the first render so the
// initial burst (hello, publisher status, last state, last frame) is not missed.
connect();

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
