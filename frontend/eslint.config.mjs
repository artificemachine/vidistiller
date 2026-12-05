import { defineConfig, globalIgnores } from 'eslint/config';
import nextVitals from 'eslint-config-next/core-web-vitals';

export default defineConfig([
  ...nextVitals.map((config) => {
    const plugin = config.plugins?.['jsx-a11y'];
    if (!plugin || plugin.rules || !plugin.default?.rules) return config;
    return { ...config, plugins: { ...config.plugins, 'jsx-a11y': plugin.default } };
  }),
  {
    rules: {
      'react-hooks/set-state-in-effect': 'warn',
    },
  },
  globalIgnores(['.next/**', 'node_modules/**', 'next-env.d.ts']),
]);
