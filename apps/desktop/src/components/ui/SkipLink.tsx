/**
 * Skip-link（design.md §6.2）：shell 内第一个可聚焦元素，href="#main"。
 * 默认移出视口；:focus 时变为 fixed 定位、raised 底、shadow-md。
 */
export function SkipLink(): React.JSX.Element {
  return (
    <a
      href="#main"
      className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:flex focus:h-10 focus:items-center focus:rounded-md focus:bg-raised focus:px-4 focus:text-body focus:font-semibold focus:text-ink focus:shadow-md"
    >
      跳到主要内容
    </a>
  );
}
