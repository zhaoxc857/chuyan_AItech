import path from "node:path";
import type { NextConfig } from "next";

/**
 * apps/desktop 的 Next.js 配置。
 *
 * 产物是纯静态站点：本地后端以同源方式静态挂载 `out/`（PLATFORM_UI_DIR），
 * Tauri 窗口加载 http://127.0.0.1:<port>/。因此：
 * - `output: 'export'`：纯静态导出，不依赖 Node 服务端；
 * - `images.unoptimized`：无服务端图片优化；
 * - `trailingSlash: true`：目录式 URL，静态根服务下刷新稳定；
 * - 不使用 route handlers / middleware / ISR / revalidate 等需要服务端的特性；
 * - 不使用 basePath / assetPrefix：资源以 `/_next/*` 绝对路径输出，同源根服务直接可用。
 *
 * `turbopack.root` 指向仓库根：mock 数据层（src/lib/mock/db.ts）按契约约定
 * **直读** `contracts/fixtures/*.json`（单一事实来源，不复制内容），相对路径
 * 需要越过 apps/desktop 边界到仓库根，因此必须把模块根放宽到仓库根。
 */
const nextConfig: NextConfig = {
  output: "export",
  images: { unoptimized: true },
  trailingSlash: true,
  reactStrictMode: true,
  turbopack: {
    root: path.resolve(__dirname, "..", ".."),
  },
};

export default nextConfig;
