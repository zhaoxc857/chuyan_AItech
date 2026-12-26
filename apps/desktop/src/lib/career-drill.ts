import { contributionActor } from "./career-match";

// 只定位可供学生核对的文字线索，不判断真实性、能力水平或回答质量。
const aspects = [
  {
    key: "action", label: "个人行动",
    pattern: /(?:我(?!们|方|司|的)|本人).{0,22}?(?:核实|核对|分析|整理|梳理|排查|沟通|联系|确认|协调|复核|提出|设计|开发|编写|撰写|搭建|创建|建立|实现|测试|改进|改善|修复|优化|处理|记录|对比|统计|分配|拆分|收集|调研|汇报|推动|制作|制定|跟进|安排|验证|询问|选择|评估|访谈|检查|演示|组织|执行|部署|调整|提交|交付|解决|完成|去重|清洗|筛选|分组|汇总|导出|复盘|对齐|回复|致电|通知|致歉)/u,
    prompt: "请具体说说你亲自做了哪一步，对象是谁或是什么？",
    exercise: "选一个你亲自完成的步骤，用“我先对……做了……”说明对象和动作。",
    missing: "加入一个明确的动作，区分个人贡献和团队成果。",
    check: "核对这一步中你和团队分别承担了什么。",
  },
  {
    key: "reason", label: "判断依据",
    pattern: /(?:因为|由于|考虑到|基于|根据|为了|以免|避免|原因是|目的是|担心|鉴于|所以|因此|之所以)[\p{L}\p{N} ]{2,}|(?:风险|成本|时间|资源)(?:较高|有限|不足|紧张)/u,
    prompt: "是什么限制或风险让你这样选？为什么不采用另一种办法？",
    exercise: "说出当时最重要的一个限制，再用“因为……所以我选择……”解释取舍。",
    missing: "补充当时的限制、风险或判断标准。",
    check: "看看理由能否解释你为什么放弃另一种方案。",
  },
  {
    key: "result", label: "结果核验",
    pattern: /(?:提升|提高|增加|减少|节省|降低|下降|缩短|增长|降至|升至|达到|降到|升到).{0,6}?(?:\d|[一二三四五六七八九十百千万])|(?:通过了?验收|验收通过|复测|回访|抽查|按时交付|如期上线|核验结果|客户确认|用户反馈|测试通过|跟踪.{0,6}指标|对照.{0,8}确认)/u,
    prompt: "你会怎么确认做法有效？可以说一个实际变化，或说明准备如何核验。",
    exercise: "补一句“我通过……确认……”，说明核验方式和观察到的变化。还没有结果就说准备怎样验证。",
    missing: "说明如何检验效果，可以用验收、回访或前后对比。",
    check: "分清已经看到的变化与预计结果，核对依据是否可信。",
  },
] as const;

const transfer = {
  key: "transfer",
  prompt: "如果可用时间减半，你会保留哪一步，改变哪一步？",
  exercise: "用三句话串起行动、取舍和核验方式，再试着向不熟悉项目的人解释这样做的价值。",
};

export const FOLLOWUP_TOPICS = ["个人贡献", "证据", "例外情形"] as const;
export type FollowupTopicKey = "contribution" | "evidence" | "exception";

export type FollowupSelfCheck = {
  step: 1 | 2 | 3;
  key: FollowupTopicKey;
  topic: (typeof FOLLOWUP_TOPICS)[number];
  excerpt: string | null;
  teamOnly: boolean;
  duplicateOf: number | null;
  status: string;
  question: string;
  hint: string;
};

const followupContributionPattern =
  /(?:我(?!们|方|司|的)|本人).{0,22}?(?:负责|主导|编写|撰写|写了|写过|核实|核对|分析|整理|梳理|排查|沟通|联系|确认|协调|复核|提出|设计|开发|搭建|创建|建立|实现|测试|改进|改善|修复|优化|处理|记录|对比|统计|分配|拆分|收集|调研|汇报|推动|制作|制定|跟进|安排|验证|询问|选择|评估|访谈|检查|演示|组织|执行|部署|调整|提交|交付|解决|完成|去重|清洗|筛选|分组|汇总|导出|复盘|对齐|回复|致电|通知|致歉)/u;

const followupEvidencePattern =
  /(?:抽样|抽查|复查|复核|核验|核查|回访|复测|验收通过|通过了?验收|测试通过|客户确认|用户反馈|对照|对比|比较|对照组|基线|前后|同期|上周|上月|原方案|旧版本|日志|台账|报表|清单|周报|看板|工单|截图|测试报告|提交记录|代码仓库|数据库|数据表|原始记录|流水|邮件|文档|问卷).{0,18}?(?:核实|核对|确认|验证|记录|留档|统计|显示|对比|对照|比较|复查|复核|检查|抽样|通过|变化|减少|降低|提升|提高|从|由|\d)|(?:独立复查|抽样核对|抽样复查|抽查复核|交叉核对|前后对比|同期对比|基线对比|通过了?验收|验收通过|测试通过|复测通过|客户确认|提交记录|测试报告|订单台账|退款记录|数据看板|核对清单)|(?:从|由)\s*\d+(?:\.\d+)?\s*(?:[%％倍条笔单次份小时分钟天]|个百分点).{0,8}?(?:降到|降至|降为|升到|升至|提到|提高到|减少到|增加到|变为)\s*\d+/u;

const exceptionTriggerPattern =
  /(?:超过|超出|低于|不足|超时|延迟|报错|失败|缺失|丢失|冲突|不一致|重复|撤单|退款|退货|驳回|拒收|宕机|中断|故障|变更|变动|临时|紧急|未按时|无法|差错|漏单|错单|投诉|超预算|延期|卡顿|阻塞)/u;

const exceptionActionPattern =
  /(?:暂停|回滚|降级|升级|转交|复核|核查|核对|补录|切换|改用|人工|逐条确认|单独复核|止损|兜底|重跑|重试|隔离|标记|排查|拦截|冻结|回退|重新校验|二次确认|先.{1,12}?再|由(?:我|本人|负责人|主管|组长|值班|研发|客服|财务|运营|产品|同学|同事|接口人))/u;

const exceptionNegationPattern = /(?:没遇到|未遇到|没有例外|无例外|从未遇到|没有特殊处理)/u;
const deniedAction = /(?:没|未|无法|并不|不曾|不(?:是|由|会|能|负责|参与|需要|打算|准备|再|做|去|想|用|应))/u;
const sharedAction = /(?:我(?!们)|本人)(?:和|与|跟|同).{1,10}?(?:共同|一起|一同|合作|协作|联合)/u;
const indirectAction = /(?:我(?!们)|本人).{0,6}?(?:看着|看到|听说|旁观|目睹|让|要求|委托|请|交给|安排).{1,12}(?:负责|主导|完成|核对|复核|编写|处理|整理|分析|开发|设计)/u;

function normalizeContent(answer: string): string {
  return answer.normalize().replace(/[\s\p{P}\p{Cf}]/gu, "");
}

function sliceExcerpt(text: string, index: number): string {
  const left = Array.from(text.slice(0, index).trimStart());
  const right = Array.from(text.slice(index).trimEnd());
  return (left.length > 18 ? "…" : "") + left.slice(-18).join("") +
    right.slice(0, 46).join("") + (right.length > 46 ? "…" : "");
}

/** 摘出命中词附近的原话，避免把很长的回答重复铺满页面。 */
function excerpt(answer: string, pattern: RegExp, personal: boolean): string | null {
  for (const clause of answer.split(/[，,。！？；;\n]/u)) {
    const match = pattern.exec(clause);
    if (!match) continue;
    if (personal) {
      const actor = contributionActor(match[0]);
      if (actor !== "self" && actor !== "shared") continue;
    }
    const end = match.index + match[0].length;
    if (/(?:没|未|不会|无法|并不|不曾)/u.test(clause.slice(Math.max(0, match.index - 5), end))) continue;
    return sliceExcerpt(clause, match.index);
  }
  return null;
}

function findDuplicateOf(answer: string, earlierAnswers: readonly string[]): number | null {
  const target = normalizeContent(answer);
  if (!target) return null;
  for (let i = 0; i < earlierAnswers.length; i++) {
    if (normalizeContent(earlierAnswers[i]) === target) return i + 1;
  }
  return null;
}

/** 仅用本地文本线索做三轮追问自检提示，不给能力定级、不做真实性或录用背书。 */
export function analyzeFollowupRound(
  step: 1 | 2 | 3,
  answer: string,
  earlierAnswers: readonly string[] = [],
): FollowupSelfCheck {
  const duplicateOf = findDuplicateOf(answer, earlierAnswers);
  if (step === 1) {
    let found: string | null = null;
    let sawTeamOrShared = false;
    for (const clause of answer.split(/[，,。！？；;\n]/u)) {
      const actor = contributionActor(clause);
      if (sharedAction.test(clause)) {
        sawTeamOrShared = true;
        continue;
      }
      if (actor === "team" || actor === "shared") sawTeamOrShared = true;
      const match = followupContributionPattern.exec(clause);
      if (!match) continue;
      const end = match.index + match[0].length;
      if (deniedAction.test(clause.slice(0, end)) || indirectAction.test(clause)) continue;
      if (actor === "self") {
        found = sliceExcerpt(clause, match.index);
        break;
      }
    }
    const teamOnly = !found && sawTeamOrShared;
    return {
      step: 1,
      key: "contribution",
      topic: FOLLOWUP_TOPICS[0],
      excerpt: found,
      teamOnly,
      duplicateOf,
      status: found
        ? "本地规则摘录到个人动作线索，请自行核对与团队分工的边界。"
        : teamOnly
          ? "原话提到团队或共同完成，暂未匹配到明确由你独立负责的步骤。"
          : "本地规则暂未匹配到明确的个人行动线索，请结合实际经历核对。",
      question: "其中哪一步是你亲手完成的？",
      hint: found
        ? "核对这段原话是否已清楚区分你的独立动作与团队承接部分，不把团队成绩归给个人。"
        : "可只重练分工，说清你亲手处理的对象和步骤，不把团队成绩归给个人。",
    };
  }

  if (step === 2) {
    let found: string | null = null;
    for (const clause of answer.split(/[，,。！？；;\n]/u)) {
      const match = followupEvidencePattern.exec(clause);
      if (!match) continue;
      const end = match.index + match[0].length;
      const claim = clause.slice(0, end);
      if (deniedAction.test(claim) || claim.includes("无")) continue;
      found = sliceExcerpt(clause, match.index);
      break;
    }
    return {
      step: 2,
      key: "evidence",
      topic: FOLLOWUP_TOPICS[1],
      excerpt: found,
      teamOnly: false,
      duplicateOf,
      status: found
        ? "本地规则摘录到来源或核验线索，不代表已证实内容真实性。"
        : "本地规则暂未匹配到可核实的来源、验证方式或比较基准。",
      question: "别人能去哪里核实？当时拿什么作比较？",
      hint: found
        ? "请自行核对来源出处、统计口径和比较基准是否清楚，不编数据。"
        : "提示补来源和口径，说明可核实的位置与比较对象，不编数据。",
    };
  }

  let found: string | null = null;
  for (const sentence of answer.split(/[。！？；;\n]/u)) {
    const trimmed = sentence.trim();
    if (!trimmed || exceptionNegationPattern.test(trimmed)) continue;
    const trigger = exceptionTriggerPattern.exec(trimmed);
    if (!trigger) continue;
    for (const clause of trimmed.split(/[，,]/u)) {
      const handling = exceptionActionPattern.exec(clause);
      if (!handling || /(?:没有?|未曾?|无法|不(?:会|能|要|需|再|用)?)\s*$/u.test(clause.slice(0, handling.index))) continue;
      found = sliceExcerpt(trimmed, Math.min(trigger.index, trimmed.indexOf(clause) + handling.index));
      break;
    }
    if (found) break;
  }
  return {
    step: 3,
    key: "exception",
    topic: FOLLOWUP_TOPICS[2],
    excerpt: found,
    teamOnly: false,
    duplicateOf,
    status: found
      ? "本地规则摘录到触发条件或应对线索，请自行核对边界与负责角色。"
      : "本地规则暂未匹配到具体的触发条件或处理分工线索。",
    question: "什么情况会触发调整？谁来处理？",
    hint: found
      ? "核对触发边界、处理步骤与负责角色是否明确；仅在本页对照，不再发给模型。"
      : "可补充触发边界、负责角色和调整步骤；仅在本页对照，不再发给模型。",
  };
}

export function analyzeFollowupReview(answers: readonly string[]): FollowupSelfCheck[] {
  const steps: readonly (1 | 2 | 3)[] = [1, 2, 3];
  return steps.map((step, index) =>
    analyzeFollowupRound(step, answers[index] ?? "", answers.slice(0, index)));
}

export function analyzeDrill(first: string, second = "") {
  const rows = aspects.map(({ key, label, pattern, missing, check }) => {
    const a = excerpt(first, pattern, key === "action");
    const b = excerpt(second, pattern, key === "action");
    return { key, label, first: a, second: b, hint: a || b ? check : missing };
  });
  const missing = rows.findIndex(row => !row.first && !row.second);
  const next = aspects[missing] ?? transfer;
  const repeated = Boolean(second) && normalizeContent(first) === normalizeContent(second);
  return { rows, priority: next.key, prompt: next.prompt, exercise: next.exercise, repeated };
}
