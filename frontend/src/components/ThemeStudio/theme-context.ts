import { createContext, useContext } from 'react';
import { DEFAULT_THEME, type ThemeAction, type ThemeConfig } from '../../lib/theme';

export interface ThemeContextValue {
  config: ThemeConfig;
  studioOpen: boolean;
  setStudioOpen: (open: boolean) => void;
  dispatch: (action: ThemeAction) => void;
}

export const ThemeContext = createContext<ThemeContextValue>({
  config: DEFAULT_THEME,
  studioOpen: false,
  setStudioOpen: () => {},
  dispatch: () => {},
});

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}
