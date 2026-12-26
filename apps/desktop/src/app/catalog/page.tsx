"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import { announce } from "@/lib/announcer";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { ApiError, api } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { RolePortrait, roleProfile } from "@/components/domain/RolePortrait";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LoadingBlock } from "@/components/ui/LoadingBlock";
import { Select } from "@/components/ui/Field";
import { LinkButton } from "@/components/ui/LinkButton";
import { formatRelative } from "@/utils/time";
import { CRITERION_NAMES, DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import { studyForm } from "@/lib/study-use";
import type { ScenarioPage, ScenarioSummary } from "@/types/models";

const ALL = "all";

/** 输入方式文案：文字 / 语音二值来自契约 modalitySupport。 */
function modalityText(item: ScenarioSummary): string {
  if (item.modalitySupport.text && item.modalitySupport.voice) return "文字 / 语音";
  if (item.modalitySupport.text) return "文字";
  return "语音";
}

function ScenarioCard({ scenario, single }: { scenario: ScenarioSummary; single: boolean }): React.JSX.Element {
  const who = roleProfile(scenario.scenarioStableKey);
  const form = studyForm(scenario.scenarioStableKey);
  return (
    <Card className={`flex h-full min-w-0 flex-col ${single ? "sm:p-7" : ""}`}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <RolePortrait person={who.key} />
          <div>
            <p className="text-body font-semibold text-ink">{scenario.roleName || who.label}</p>
            <p className="text-help text-ink-soft">约 {scenario.estimatedMinutes} 分钟 · {modalityText(scenario)}</p>
          </div>
        </div>
        <span className="cs-numeric text-help font-semibold uppercase text-ink-soft">{scenario.scenarioStableKey}</span>
      </div>
      <h2 className="mt-5 text-h3 font-semibold text-ink">{scenario.scenarioTitle}</h2>
      <p className="mt-2 max-w-prose flex-1 text-body text-ink-soft">{scenario.goal}</p>
      {single && scenario.summary && scenario.summary !== scenario.goal ? (
        <p className="mt-2 max-w-prose text-body text-ink-soft">{scenario.summary}</p>
      ) : null}
      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <div className="flex flex-wrap items-center gap-2">
          {form ? <Badge variant="info">{form === "form_a" ? "等值卷 A" : "等值卷 B"}</Badge> : null}
          <span className="text-micro text-ink-soft">{formatRelative(scenario.publishedAt)}发布</span>
        </div>
        <LinkButton
          href={`/scenario?id=${encodeURIComponent(scenario.scenarioStableKey)}`}
          aria-label={`查看任务 · ${scenario.scenarioTitle}`}
          variant="primary"
        >
          查看任务
        </LinkButton>
      </div>
    </Card>
  );
}

// 服务端游标所指任务刚下架时可能从首页重新返回。避免把重复或残缺的目录当成完整结果。
class CatalogChangedError extends Error {}

async function loadCatalog(): Promise<ScenarioPage> {
  const items: ScenarioSummary[] = [];
  const keys = new Set<string>();
  const cursors = new Set<string>();
  let page = await api.scenarios();
  for (;;) {
    for (const task of page.items) {
      if (keys.has(task.scenarioStableKey)) throw new CatalogChangedError();
      keys.add(task.scenarioStableKey);
      items.push(task);
    }
    const cursor = page.nextCursor;
    if (!cursor) return { items, nextCursor: null };
    if (cursors.has(cursor)) throw new CatalogChangedError();
    cursors.add(cursor);
    page = await api.scenarios({ cursor });
  }
}

function errorText(error: unknown): string {
  if (error instanceof CatalogChangedError) return "目录在加载时发生变化，请重试以获取完整列表。";
  if (error instanceof ApiError) return error.message + errorGuidance(error.code);
  return "请重试。如果仍无法加载，请联系平台管理员。";
}

export default function CatalogPage(): React.JSX.Element {
  return (
    <AppShell
      header={
        <PageHeader
          title="任务库"
          subtitle="选一个想练的情境，先看看对话角色和开场白。"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "任务库" }]}
        />
      }
    >
      <div className="mx-auto max-w-content">
        <Suspense fallback={<LoadingBlock cards={3} />}>
          <CatalogContent />
        </Suspense>
      </div>
    </AppShell>
  );
}

function CatalogContent(): React.JSX.Element {
  const initialDimension = useSearchParams().get("dimension") || ALL;
  const { data, loading, error, reload } = useAsyncResource(loadCatalog, []);

  if (loading) return <LoadingBlock cards={3} />;
  if (error) {
    return (
      <ErrorAlert title="任务目录加载失败" onRetry={reload}>
        {errorText(error)}
      </ErrorAlert>
    );
  }
  if (!data?.items.length) {
    return (
      <EmptyState
        title="目前没有已发布任务"
        description="新任务发布后会出现在这里。你也可以先查看以前的练习记录。"
        action={
          <div className="flex flex-wrap items-center justify-center gap-3">
            <Button variant="secondary" onClick={reload}>重新加载</Button>
            <LinkButton href="/progress" variant="ghost">去成长页</LinkButton>
          </div>
        }
      />
    );
  }
  return <CatalogResults key={initialDimension} initialDimension={initialDimension} published={data.items} />;
}

// 专项只认当前发布版本的显式绑定。旧目录和单题演示沿用角色、维度筛选。
function practiceCodes(task: ScenarioSummary): string[] {
  if (studyForm(task.scenarioStableKey) || !Array.isArray(task.boundCriterionCodes)) return [];
  return task.boundCriterionCodes.filter(code =>
    typeof code === "string" && /^D\d+\.\d+$/.test(code) && task.dimensionCodes?.includes(code.split(".")[0]),
  );
}

function CatalogResults({ published, initialDimension }: {
  published: ScenarioSummary[];
  initialDimension: string;
}): React.JSX.Element {
  const [role, setRole] = useState(ALL);
  const [dimension, setDimension] = useState(initialDimension);
  const [criterion, setCriterion] = useState(ALL);
  const roles = [...new Set(published.map(item => item.roleName))];
  const dimensions = new Set(published.flatMap(item => item.dimensionCodes ?? []));
  if (dimension !== ALL) dimensions.add(dimension);

  const codes = [...new Set(published.flatMap(practiceCodes))].sort();
  const available = codes.filter(code => dimension === ALL || code.startsWith(dimension + "."));
  const items = published.filter(item =>
    (role === ALL || item.roleName === role) &&
    (dimension === ALL || item.dimensionCodes?.includes(dimension)) &&
    (criterion === ALL || practiceCodes(item).includes(criterion)),
  );

  function clearFilters() {
    setRole(ALL);
    setDimension(ALL);
    setCriterion(ALL);
    announce("已清空筛选，显示全部任务");
  }

  return (
    <>
      <div className="flex flex-wrap items-end gap-3">
        <Select
          className="min-w-0 grow basis-36"
          label="按角色筛选"
          value={role}
          options={[
            { value: ALL, label: "全部角色" },
            ...roles.map(name => ({ value: name, label: name })),
          ]}
          onChange={event => {
            const next = event.target.value;
            setRole(next);
            announce(next === ALL ? "已显示全部角色的任务" : "已筛选角色：" + next);
          }}
        />
        <Select
          className="min-w-0 grow basis-36"
          label="按维度筛选"
          value={dimension}
          options={[
            { value: ALL, label: "全部维度" },
            ...[...dimensions].sort().map(code => ({
              value: code, label: DIMENSIONS[code] ? code + " " + DIMENSIONS[code] : code,
            })),
          ]}
          onChange={event => {
            const next = event.target.value;
            setDimension(next);
            if (next !== ALL && !criterion.startsWith(next + ".")) setCriterion(ALL);
            announce(next === ALL ? "已显示全部维度的任务" : "已筛选维度：" + (DIMENSIONS[next] ?? next));
          }}
        />
        {codes.length > 0 && (
          <Select
            className="min-w-0 grow-[2] basis-72"
            label="按行为筛选"
            value={criterion}
            disabled={!available.length}
            options={[
              { value: ALL, label: available.length ? "全部行为" : "该维度暂无专项练习" },
              ...available.map(code => ({
                value: code, label: CRITERION_NAMES[code] ? code + " " + CRITERION_NAMES[code] : code,
              })),
            ]}
            onChange={event => {
              const next = event.target.value;
              setCriterion(next);
              announce(next === ALL ? "已取消行为筛选" : "已筛选行为：" + (CRITERION_NAMES[next] ?? next));
            }}
          />
        )}
      </div>
      <div className="mt-3 mb-5 flex min-h-8 flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex-1 basis-48 break-words text-help text-ink-soft" aria-live="polite">
          {criterion === ALL ? (
            <p>
              共 {items.length} 个已发布任务
              {role !== ALL ? `（角色：${role}）` : ""}
              {dimension !== ALL ? `（维度：${dimension}）` : ""}
              {dimension !== ALL && items.length === published.length && (
                <span className="mt-1 block">全部任务都覆盖 {dimension}，可再按角色{available.length ? "或具体行为" : ""}缩小范围。</span>
              )}
            </p>
          ) : (
            <>
              <p className="font-medium text-ink">
                共 {items.length} 道专项练习题{items.length > 0 && PRACTICE_TIPS[criterion] ? " · " + PRACTICE_TIPS[criterion] : ""}
              </p>
              <p className="mt-1">专项练习不含前后测保留题。题目可评估这项行为，能否得分取决于实际作答。</p>
            </>
          )}
        </div>
        {items.length > 0 && (role !== ALL || dimension !== ALL || criterion !== ALL) && (
          <Button size="sm" variant="ghost" onClick={clearFilters}>清空筛选</Button>
        )}
      </div>
      {items.length === 0 ? (
        <EmptyState
          title="没有符合条件的任务"
          description={criterion !== ALL ? "换个角色练习同一行为，或选择其他行为。" : "试试其他角色或能力维度。"}
          action={<Button variant="secondary" onClick={clearFilters}>看全部任务</Button>}
        />
      ) : (
        <ul
          className="grid list-none gap-6 p-0"
          style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 300px), 1fr))" }}
        >
          {items.map(scenario => (
            <li key={scenario.scenarioStableKey} className="min-w-0">
              <ScenarioCard scenario={scenario} single={items.length === 1} />
            </li>
          ))}
        </ul>
      )}
      {criterion === ALL && items.length > 0 && (
        <p className="mt-6 text-help text-ink-soft">
          参加前后测时，请按要求选择等值卷 A（I01 与 C01）或等值卷 B（I02 与 P01）。
        </p>
      )}
    </>
  );
}
