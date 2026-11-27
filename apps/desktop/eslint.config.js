/**
 * ESLint flat config（eslint-config-next 16 + TypeScript 推荐集）。
 * `pnpm lint` 对本工程全部 TS/TSX 生效；scripts/ 下的 Node 脚本用宽松规则。
 */
import nextConfig from "eslint-config-next";
import nextTypeScript from "eslint-config-next/typescript";

const config = [
  {
    // node_modules / 构建产物一律不 lint；src-tauri/target 是 Rust 侧构建目录，
    // 里面的 codegen 资产是生成物（且体量巨大），不属于本工程源码。
    ignores: [
      "node_modules/**",
      ".next/**",
      "out/**",
      "next-env.d.ts",
      "src-tauri/target/**",
      "src-tauri/gen/**",
    ],
  },
  ...nextConfig,
  ...nextTypeScript,
  {
    rules: {
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
      "@typescript-eslint/consistent-type-imports": [
        "warn",
        { prefer: "type-imports", fixStyle: "separate-type-imports" },
      ],
    },
  },
  {
    files: ["scripts/**/*.mjs"],
    languageOptions: {
      globals: { console: "readonly", process: "readonly" },
    },
  },
];

export default config;
