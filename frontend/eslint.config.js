import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{js,jsx}'],
    extends: [
      js.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
      parserOptions: {
        ecmaVersion: 'latest',
        ecmaFeatures: { jsx: true },
        sourceType: 'module',
      },
    },
    rules: {
      'no-unused-vars': ['error', { varsIgnorePattern: '^[A-Z_]', argsIgnorePattern: '^_' }],
    },
  },
  // TypeScript — opt-in gradual: solo los archivos .ts/.tsx que se van
  // migrando explícitamente. El resto del codebase sigue en .js/.jsx sin
  // type-checking (ver tsconfig.json: checkJs:false).
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      ...tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
      parserOptions: {
        ecmaFeatures: { jsx: true },
        sourceType: 'module',
      },
    },
    rules: {
      'no-unused-vars': 'off',
      '@typescript-eslint/no-unused-vars': ['error', { varsIgnorePattern: '^[A-Z_]', argsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_' }],
      '@typescript-eslint/no-explicit-any': 'off',
    },
  },
  // Archivos de test (Vitest) — declarar sus globals (vi, describe, it, expect,
  // global/globalThis, etc.) para que ESLint no los marque como no-undef.
  {
    files: ['**/*.test.{js,jsx,ts,tsx}'],
    languageOptions: {
      globals: {
        ...globals.vitest,
        global: 'readonly',
      },
    },
  },
  // These modules intentionally expose pure formatting/configuration helpers
  // alongside their component so focused tests and registries share one source
  // of truth. Splitting them would add proxy modules without improving refresh.
  {
    files: [
      'src/components/DataAgeBadge.tsx',
      'src/components/DomTable.tsx',
      'src/components/LiquidityHeatmap.tsx',
      'src/components/nautilus/ConfigForm.tsx',
      'src/components/nautilus/TradesDetailTable.tsx',
      'src/components/nautilus/nautilusHelp.tsx',
      'src/components/setupProbability/charts/ProbabilityCIBar.tsx',
      'src/pages/TradingPage.tsx',
    ],
    rules: { 'react-refresh/only-export-components': 'off' },
  },
  // TanStack Virtual deliberately returns an imperative adapter. The React
  // compiler skips only these table components; virtualization remains valid.
  {
    files: [
      'src/components/AggressiveOrders.tsx',
      'src/components/LiquidationsTable.tsx',
      'src/components/generator/VirtualizedTradesTable.tsx',
      'src/components/nautilus/TradesDetailTable.tsx',
      'src/components/signals/SignalsHistoryPanel.tsx',
    ],
    rules: { 'react-hooks/incompatible-library': 'off' },
  },
  // The canvas geometry is an imperative render cache updated by ResizeObserver;
  // reading it is required to position matching DOM overlays without repainting.
  {
    files: ['src/components/LiquidityHeatmap.tsx'],
    rules: { 'react-hooks/refs': 'off' },
  },
])
