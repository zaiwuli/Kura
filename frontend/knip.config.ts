import type { KnipConfig } from 'knip';

const config: KnipConfig = {
  entry: ['src/**/*.test.ts'],
  ignore: ['src/components/ui/**', 'src/routeTree.gen.ts'],
  // 以下依赖仅被已 ignore 的 src/components/ui/** 引用
  ignoreDependencies: [
    'tailwindcss',
    'tw-animate-css',
    '@radix-ui/react-avatar',
    '@radix-ui/react-progress',
    'vaul',
  ],
};

export default config;
