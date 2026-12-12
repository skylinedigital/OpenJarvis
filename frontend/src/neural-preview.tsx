import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { CentralBrainView } from './components/Neural/CentralBrainView';
import { SAMPLE_TOPOLOGY } from './components/Neural/sample-topology';
import { ThemeProvider } from './components/ThemeStudio/ThemeProvider';
import { presetConfig } from './lib/theme';
import './index.css';

const root = document.getElementById('root');
if (root) {
  createRoot(root).render(
    <StrictMode>
      <BrowserRouter>
        <ThemeProvider initialConfig={presetConfig('midnight-neon')}>
          <div style={{ height: '100vh' }}>
            <CentralBrainView
              topology={SAMPLE_TOPOLOGY}
              live
              onToggleLive={() => undefined}
              onRefresh={() => undefined}
              ask={async (prompt) => `Preview reply for ${prompt}`}
            />
          </div>
        </ThemeProvider>
      </BrowserRouter>
    </StrictMode>,
  );
}
