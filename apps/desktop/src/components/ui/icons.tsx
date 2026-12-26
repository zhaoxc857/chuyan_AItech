/**
 * 线性图标集（stroke-width 1.5，currentColor）。
 * 全部内联 SVG，零外部图标依赖；24px 视口，默认 20px 渲染。
 * 装饰性图标一律 `aria-hidden`，语义由相邻文字承担。
 */
import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function Icon({ size = 20, children, ...rest }: IconProps): React.JSX.Element {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {children}
    </svg>
  );
}

export function IconHome(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z" />
    </Icon>
  );
}

export function IconCareer(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <rect x="2.5" y="6.5" width="19" height="14" rx="2.5" />
      <path d="M8 6V4.5A1.5 1.5 0 0 1 9.5 3h5A1.5 1.5 0 0 1 16 4.5V6M3 11.5a24 24 0 0 0 18 0M12 12.9V16" />
    </Icon>
  );
}

export function IconCatalog(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <rect x="3" y="4" width="7" height="7" rx="1.5" />
      <rect x="14" y="4" width="7" height="7" rx="1.5" />
      <rect x="3" y="13" width="7" height="7" rx="1.5" />
      <rect x="14" y="13" width="7" height="7" rx="1.5" />
    </Icon>
  );
}

export function IconScenario(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M6 3h8l4 4v14a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z" />
      <path d="M14 3v4h4" />
      <path d="M9 12h6M9 16h4" />
    </Icon>
  );
}

export function IconPractice(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M4 20h4l10-10a2.5 2.5 0 0 0-3.5-3.5L4.5 16.5 4 20Z" />
      <path d="M13.5 6.5 17.5 10.5" />
    </Icon>
  );
}

export function IconReport(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M12 3 20 8v8l-8 5-8-5V8l8-5Z" />
      <path d="M12 8.5 15.5 10.5v3L12 15.5 8.5 13.5v-3L12 8.5Z" />
    </Icon>
  );
}

export function IconProgress(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M4 19V5" />
      <path d="M4 19h16" />
      <path d="M7 15l3.5-4 3 2.5L20 8" />
    </Icon>
  );
}

export function IconHistory(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3 2" />
    </Icon>
  );
}

export function IconAccount(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <circle cx="12" cy="8.5" r="3.5" />
      <path d="M5 20c0-3.3 3.1-5.5 7-5.5s7 2.2 7 5.5" />
    </Icon>
  );
}

export function IconCheck(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M5 12.5 10 17.5 19 7" />
    </Icon>
  );
}

export function IconClose(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M6 6l12 12M18 6 6 18" />
    </Icon>
  );
}

export function IconWarning(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M12 4.5 21 19.5H3L12 4.5Z" />
      <path d="M12 10v4" />
      <path d="M12 16.8h.01" />
    </Icon>
  );
}

export function IconInfo(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 11v5.5" />
      <path d="M12 7.8h.01" />
    </Icon>
  );
}

export function IconMenu(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M4 7h16M4 12h16M4 17h16" />
    </Icon>
  );
}

export function IconRefresh(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M20 12a8 8 0 1 1-2.5-5.8" />
      <path d="M20 4.5V10h-5.5" />
    </Icon>
  );
}

export function IconSuccess(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="m8.5 12.5 2.5 2.5 4.5-5" />
    </Icon>
  );
}

export function IconEmpty(p: IconProps): React.JSX.Element {
  return (
    <Icon {...p}>
      <path d="M4 7.5A2.5 2.5 0 0 1 6.5 5h11A2.5 2.5 0 0 1 20 7.5v9A2.5 2.5 0 0 1 17.5 19h-11A2.5 2.5 0 0 1 4 16.5v-9Z" />
      <path d="M8 10.5h8M8 14h5" />
    </Icon>
  );
}


export function IconSend(p: IconProps): React.JSX.Element {
  return <Icon {...p}><path d="m3 4 18 8-18 8 3-8zM6 12h14" /></Icon>;
}
export function IconSound(p: IconProps): React.JSX.Element {
  return <Icon {...p}><path d="M3 9v6h4l5 4V5L7 9H3ZM16 8q4 4 0 8M19 5q7 7 0 14"/></Icon>;
}
export function IconFocus(p: IconProps): React.JSX.Element {
  return <Icon {...p}><path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/><circle cx="12" cy="12" r="3"/></Icon>;
}
export function IconDown(p: IconProps): React.JSX.Element {
  return <Icon {...p}><path d="M12 4v16m-7-7 7 7 7-7"/></Icon>;
}
export function IconBulb(p: IconProps): React.JSX.Element {
  return <Icon {...p}><path d="M9 17c0-3-3-4-3-8a6 6 0 0 1 12 0c0 4-3 5-3 8ZM10 21h4M10 10l2 2 2-2m-2 2v5"/></Icon>;
}
export function IconMic(p: IconProps): React.JSX.Element {
  return <Icon {...p}><rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0m-7 7v3m-3 0h6"/></Icon>;
}
