import type { ReactNode } from "react";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Card } from "@/components/ui/Card";
import "./auth.css";

/** 纯装饰图形，不参与阅读和焦点顺序。 */
export function WaterLight(): React.JSX.Element {
  return (
    <svg className="cs-auth-waves" viewBox="0 0 760 360" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <path fill="currentColor" fillOpacity=".16" d="M0 356C235 358 326 127 503 157S691 127 760 36V360H0Z" />
      <path fill="currentColor" fillOpacity=".2" d="M0 367C223 341 265 196 492 238S712 144 760 126V360H0Z" />
      <path fill="white" fillOpacity=".13" d="M0 367C202 348 315 139 522 221S699 233 760 186V360H0Z" />
      <g fill="none" stroke="white">
        <path strokeOpacity=".75" d="M0 356C235 358 326 127 503 157S691 127 760 36" />
        <path strokeOpacity=".54" d="M0 359C235 358 326 157 503 173S691 126 760 39" />
        <path strokeOpacity=".48" d="M0 367C223 341 265 196 492 238S712 144 760 126" />
      </g>
    </svg>
  );
}

interface AuthFrameProps {
  title: string;
  headline: string;
  intro: ReactNode;
  children: ReactNode;
  note?: ReactNode;
}

export function AuthFrame({ title, headline, intro, children, note }: AuthFrameProps): React.JSX.Element {
  return (
    <AppShell header={<PageHeader title={title} breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: title }]} />}>
      <div className="cs-auth cs-auth-entry">
        <Card className="cs-auth-panel">
          <div className="cs-auth-intro">
            <WaterLight />
            <span className="cs-auth-mark" aria-hidden="true" />
            <h2>{headline}</h2>
            <div className="cs-auth-description">{intro}</div>
          </div>
          <div className="cs-auth-fields">{children}</div>
        </Card>
        {note ? <div className="cs-auth-note">{note}</div> : null}
      </div>
    </AppShell>
  );
}
