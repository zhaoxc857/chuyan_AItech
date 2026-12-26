"use client";

import { useRef, useState } from "react";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { Textarea } from "@/components/ui/Field";
import { LinkButton } from "@/components/ui/LinkButton";
import { CareerDrill } from "@/components/domain/CareerDrill";
import { CareerFollowup } from "@/components/domain/CareerFollowup";
import { IconCareer } from "@/components/ui/icons";
import { type CareerFocus, matchCareer } from "@/lib/career-match";
import { RESUME_ACCEPT, RESUME_FILE_HINT, readResumeFile } from "@/lib/resume-file";
import { useSettings } from "@/lib/settings";
import { useAuth } from "@/stores/auth";

const SAMPLE = {
  resume: "电商运营实习\n使用 SQL 核对订单数据，通过 Excel 整理每周退款原因。\n在一次促销活动中，我和客服团队一起复盘了退款环节，整理了异常订单清单。",
  job: "数据分析实习生\n熟练使用 SQL、Excel 进行数据分析。\n能用 Python 编写数据处理脚本，掌握数据可视化，具备跨部门沟通能力。",
};
const LIMIT = 20000;
const size = (s: string) => Array.from(s).length;
const empty: CareerFocus[] = [];

/** Highlight a literal match only. A related phrase may be recognised without an exact match. */
function Excerpt({ text, skill }: { text: string; skill: string }) {
  const index = text.toLowerCase().indexOf(skill.toLowerCase());
  if (index < 0 || !skill) return <>{text}</>;
  return <>{text.slice(0, index)}<strong className="underline decoration-2 underline-offset-4">
    {text.slice(index, index + skill.length)}
  </strong>{text.slice(index + skill.length)}</>;
}

function CareerWorkspace() {
  const [resume, setResume] = useState("");
  const [job, setJob] = useState("");
  const [example, setExample] = useState(false);
  const [results, setResults] = useState(empty);
  const [index, setIndex] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [clear, setClear] = useState(false);
  const [editing, setEditing] = useState(true);
  const upload = useRef<HTMLInputElement>(null);
  const revision = useRef(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const answered = results.filter(item => item.evidence).length;
  const active = results[index];
  const quote = active?.evidence ?? active?.teamContext;

  function focusTitle(target: "page" | "requirement" = "page") {
    const doc = heading.current?.ownerDocument;
    if (!doc) return;
    const previous = doc.activeElement;
    requestAnimationFrame(() => {
      // 本帧内用户可能已经转到下一控件。只有原控件卸载回到页面或焦点未动时才定位。
      const current = doc.activeElement;
      const returnedToBody = current === doc.body && !previous?.isConnected;
      if (!heading.current || (current !== previous && !returnedToBody)) return;
      (target === "requirement" ? doc.getElementById("career-focus") : heading.current)?.focus();
    });
  }
  function changeResume(text: string) {
    revision.current++;
    setResume(text);
    setError("");
    setBusy(false);
  }
  function reset() {
    changeResume("");
    setJob("");
    setExample(false);
    setClear(false);
    setResults(empty);
    setIndex(0);
    setEditing(true);
    focusTitle();
  }
  async function read(file: File) {
    const id = ++revision.current;
    setBusy(true);
    setError("");
    try {
      const text = await readResumeFile(file);
      if (id !== revision.current) return;
      if (size(text) > LIMIT) {
        setError("文件中的文字超过 20,000 字。请改为粘贴与目标岗位相关的段落。");
        return;
      }
      setResume(text);
    } catch (cause) {
      if (id === revision.current) setError(cause instanceof Error ? cause.message : "未能读取文件，请粘贴文字。");
    } finally {
      if (id === revision.current) setBusy(false);
    }
  }
  function analyse() {
    if (busy) return;
    if (!resume.trim() || !job.trim()) {
      setError("请先补充简历经历和目标岗位要求。");
      return;
    }
    if (size(resume) > LIMIT || size(job) > LIMIT) {
      setError("每栏最多可分析 20,000 字，请精简后再试。");
      return;
    }
    const items = matchCareer(resume, job);
    if (!items.length) {
      setError("还没识别到具体要求。请补充岗位职责或技能，例如用 SQL 核对业务数据。");
      return;
    }
    setIndex(Math.max(0, items.findIndex(item => item.evidence)));
    setError("");
    setResults(items);
    setEditing(false);
    focusTitle();
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-primary-tint text-primary-on-tint"><IconCareer size={23} /></span>
          <div>
            <h2 tabIndex={-1} ref={heading} className="text-h2 font-semibold text-ink">
              {editing ? "对照简历和岗位要求" : "选择一个面试重点"}
            </h2>
            <p className="mt-1 text-help text-ink-soft">{editing
              ? "岗位匹配在本机完成，离开即清空。请先删掉姓名、联系方式和公司机密。AI 追问需另填经历并逐次确认。"
              : "最多列出 8 项。没有找到文字依据时，可以补充经历或练习迁移已有技能。"}</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {example && <span className="text-help text-ink-soft">示例数据</span>}
          {!editing && <Button variant="secondary" size="sm" onClick={() => {setEditing(true); focusTitle();}}>编辑资料</Button>}
          {(resume || job || busy) ? (
            <Button variant="ghost" size="sm" onClick={() => setClear(true)}>清空资料</Button>
          ) : (
            <Button variant="secondary" size="sm" onClick={() => {
              changeResume(SAMPLE.resume); setJob(SAMPLE.job); setExample(true);
            }}>试用示例</Button>
          )}
        </div>
      </div>
      {editing ? (
        <Card padded="roomy">
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="min-w-0 space-y-3">
              <Textarea id="resume" label="简历经历" value={resume} rows={10} autoComplete="off" spellCheck={false}
                placeholder="粘贴实习、课程项目或社团经历，保留自己的具体做法和结果。"
                onChange={event => {changeResume(event.target.value); setExample(false);}}
                counter={size(resume).toLocaleString("zh-CN") + " 字"} />
              <input ref={upload} type="file" id="resume-file" accept={RESUME_ACCEPT} hidden
                onChange={event => {
                  const file = event.currentTarget.files?.[0];
                  event.currentTarget.value = "";
                  if (file) void read(file);
                }} />
              <div className="flex flex-wrap items-center gap-3">
                <Button size="sm" variant="secondary" loading={busy} loadingLabel="读取中" disabled={!!resume}
                  onClick={() => upload.current?.click()}>从文件读取</Button>
                <p className="min-w-0 flex-1 basis-44 text-help text-ink-soft">
                  {resume ? "可直接校对文字。删除本栏内容后可重新选择文件。" : RESUME_FILE_HINT}
                </p>
              </div>
            </div>
            <Textarea id="job" label="岗位职责与任职要求" value={job} rows={10} autoComplete="off" spellCheck={false}
              placeholder="粘贴招聘说明，包含岗位职责、工具和能力要求。"
              onChange={event => {setJob(event.target.value); setError(""); setExample(false);}}
              counter={size(job).toLocaleString("zh-CN") + " 字"} help="每栏最多 20,000 字。本地按文字线索匹配，不预测录用概率。" />
          </div>
          {error && <p role="alert" className="mt-4 text-help text-danger">{error}</p>}
          <div className="mt-6 flex justify-end border-t border-line pt-5">
            <Button disabled={busy} onClick={analyse}>分析岗位要求</Button>
          </div>
        </Card>
      ) : active && (
        <div className="grid min-w-0 items-start gap-5 lg:grid-cols-[minmax(15rem,0.8fr)_minmax(0,2fr)]">
          <Card className="min-w-0">
            <h3 className="text-h3 font-semibold text-ink">岗位要求</h3>
            <p className="mt-1 text-help text-ink-soft">找到 {answered} 项简历依据，{results.length - answered} 项待核对</p>
            <div className="mt-4 flex gap-1" aria-hidden="true">
              {results.map((item,i) => <span key={i} className={"h-1.5 flex-1 rounded-full " + (item.evidence ? "bg-primary" : "bg-line-strong")} />)}
            </div>
            <div className="mt-5 grid gap-2" id="career-options" role="group" aria-label="选择要练习的岗位要求">
              {results.map((item,i) => (
                <button key={i} aria-pressed={index === i}
                  className={"flex min-h-12 w-full items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-body " +
                    (index === i ? "border-primary bg-primary-tint text-primary-on-tint" : "border-line text-ink hover:border-primary")}
                  onClick={() => {setIndex(i); focusTitle("requirement");}}>
                  <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{item.label}</span>
                  <span className="shrink-0 text-help">{item.evidence ? "有依据" : "待核对"}</span>
                </button>
              ))}
            </div>
          </Card>
          <div className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
            <Card padded="roomy">
              <h3 tabIndex={-1} id="career-focus" className="text-h2 font-semibold text-ink">{active.label}</h3>
              <dl className="mt-5 grid gap-4">
                <div>
                  <dt className="text-help font-semibold text-ink-soft">岗位原文</dt>
                  <dd className="mt-1 text-body text-ink"><Excerpt text={active.requirement} skill={active.label} /></dd>
                </div>
                <div className="rounded-lg bg-primary-tint px-4 py-3 text-primary-on-tint">
                  <dt className="text-help font-semibold">{active.teamContext ? "团队线索，个人分工待核对" : "简历依据"}</dt>
                  <dd className="mt-1 text-body">{quote
                    ? <Excerpt text={quote} skill={active.label} />
                    : "暂未找到直接描述。可以用相近经历说明可迁移的做法，或说明准备如何补足。"}</dd>
                </div>
              </dl>
              <p className="mt-5 text-help text-ink-soft">对应专项任务</p>
              <LinkButton className="mt-2 max-w-full" size="sm" variant="secondary" href={"/scenario?id=" + encodeURIComponent(active.scenarioKey)}>
                {active.scenarioTitle}
              </LinkButton>
              <p className="mt-2 text-help text-ink-soft">任务只接收题号。标准对话与评分沿用账号的模型和授权设置。</p>
            </Card>
            {results.map((focus,i) => (
              <div hidden={index !== i} key={i}><CareerDrill focus={focus} /></div>
            ))}
            <p className="text-help text-ink-soft">切换要求会保留两轮专项演练，并清空 AI 追问。编辑资料、换账号、刷新或离开将清空本页练习。</p>
            <CareerFollowup key={`${index}:${active.label}`} skill={active.label} />
          </div>
        </div>
      )}
      <Dialog open={clear} onClose={() => setClear(false)} title="清空本次岗位训练？" variant="danger"
        footer={<><Button variant="secondary" onClick={() => setClear(false)}>保留资料</Button>
          <Button variant="danger" onClick={reset}>确认清空</Button></>}>
        简历、岗位要求和本页演练将一起清除。原文件不受影响。
      </Dialog>
    </div>
  );
}

export default function CareerPage() {
  const { principal } = useAuth();
  const { mode, apiBaseUrl } = useSettings();
  return (
    <AppShell header={<PageHeader title="岗位训练" subtitle="把招聘要求变成可以练习的面试问题。"
      breadcrumb={[{ label: "任务库", href: "/catalog" }, { label: "岗位训练" }]} />}>
      <CareerWorkspace key={JSON.stringify([mode, apiBaseUrl, principal?.kind, principal?.id])} />
    </AppShell>
  );
}
