import {
  IconAccount,
  IconHome,
  IconCatalog,
  IconCareer,
  IconHistory,
  IconPractice,
  IconProgress,
  IconReport,
  IconScenario,
} from "../ui/icons";

export interface NavItem {
  href: string;
  label: string;
  icon: (props: { size?: number; className?: string }) => React.JSX.Element;
}

export interface NavGroup {
  title: string;
  items: NavItem[];
}

/**
 * 左侧竖排导航的页面组（design.md §4.3）。
 * 动态页一律用查询参数（/scenario?id=…、/practice?session=…、/report?session=…），
 * 因此这里只按路径匹配激活态。
 */
export const NAV_GROUPS: NavGroup[] = [
  {
    title: "练习",
    items: [
      { href: "/home", label: "训练中心", icon: IconHome },
      { href: "/catalog", label: "任务库", icon: IconCatalog },
      { href: "/career", label: "岗位训练", icon: IconCareer },
      { href: "/scenario", label: "情境详情", icon: IconScenario },
      { href: "/practice", label: "作答练习", icon: IconPractice },
      { href: "/report", label: "诊断报告", icon: IconReport },
    ],
  },
  {
    title: "成长",
    items: [
      { href: "/progress", label: "成长曲线", icon: IconProgress },
      { href: "/history", label: "历史记录", icon: IconHistory },
    ],
  },
];

export const NAV_ACCOUNT: NavItem = {
  href: "/account",
  label: "账号与模式",
  icon: IconAccount,
};
