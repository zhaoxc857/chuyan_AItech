/**
 * 页脚（design.md §5.1 shell 内容区末端）：text-help / text-tertiary，
 * 与内容同底、上边 1px 线分隔，不做成重块。
 */
export function AppFooter(): React.JSX.Element {
  return (
    <footer className="mt-auto border-t border-line bg-canvas px-4 py-6 text-help text-ink-faint lg:px-7 xl:px-8">
      <div className="mx-auto flex max-w-content flex-wrap items-center justify-between gap-3">
        <p>数据去向与保留范围以当前后端及授权说明为准</p>
        <p>报告仅供自我提升，不用于课程淘汰、招聘筛选或排名。</p>
      </div>
    </footer>
  );
}
