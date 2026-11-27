/**
 * 页脚（design.md §5.1 shell 内容区末端）：text-help / text-tertiary，
 * 与内容同底、上边 1px 线分隔，不做成重块。
 */
export function AppFooter(): React.JSX.Element {
  return (
    <footer className="mt-auto border-t border-line bg-canvas px-4 py-6 text-help text-ink-faint lg:px-7 xl:px-8">
      <div className="mx-auto flex max-w-content flex-wrap items-center justify-between gap-3">
        <p>
          雏雁计划 · AI 职业情境模拟与能力诊断平台 —— 报告仅用于学生自我诊断，
          不以分数进行课程淘汰、用工筛选或人员排名。
        </p>
        <p className="text-left">数据去向与保留范围以当前后端及授权说明为准</p>
      </div>
    </footer>
  );
}
