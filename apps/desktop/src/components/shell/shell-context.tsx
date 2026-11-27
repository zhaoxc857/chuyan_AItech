"use client";

import { createContext, useContext } from "react";

/**
 * narrow 档抽屉的开关由 AppShell 持有；页头里的菜单按钮通过 context 打开抽屉，
 * 避免把抽屉状态逐层传参（design.md §5.6 narrow 档）。
 */
interface ShellDrawerState {
  openDrawer: () => void;
  drawerOpen: boolean;
  drawerId: string;
}

export const ShellDrawerContext = createContext<ShellDrawerState>({
  openDrawer: () => {},
  drawerOpen: false,
  drawerId: "navigation-drawer",
});

export function useShellDrawer(): ShellDrawerState {
  return useContext(ShellDrawerContext);
}
