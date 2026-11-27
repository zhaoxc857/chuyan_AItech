/**
 * 根路径直接渲染欢迎页。
 *
 * 不用 `redirect()`：静态导出（output: 'export'）下 Next 16 的 redirect 只做
 * 客户端跳转，窗口加载 http://127.0.0.1:<port>/ 时会先出现一帧空文档。
 * 直接复用欢迎页内容，静态托管与硬刷新都稳定。
 */
export { default } from "./welcome/page";
