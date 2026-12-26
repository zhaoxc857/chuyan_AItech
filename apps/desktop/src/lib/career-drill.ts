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
    const left = Array.from(clause.slice(0, match.index).trimStart());
    const right = Array.from(clause.slice(match.index).trimEnd());
    return (left.length > 18 ? "…" : "") + left.slice(-18).join("") +
      right.slice(0, 46).join("") + (right.length > 46 ? "…" : "");
  }
  return null;
}

export function analyzeDrill(first: string, second = "") {
  const rows = aspects.map(({ key, label, pattern, missing, check }) => {
    const a = excerpt(first, pattern, key === "action");
    const b = excerpt(second, pattern, key === "action");
    return { key, label, first: a, second: b, hint: a || b ? check : missing };
  });
  const missing = rows.findIndex(row => !row.first && !row.second);
  const next = aspects[missing] ?? transfer;
  const content = (answer: string) => answer.normalize().replace(/[\s\p{P}\p{Cf}]/gu, "");
  const repeated = Boolean(second) && content(first) === content(second);
  return { rows, priority: next.key, prompt: next.prompt, exercise: next.exercise, repeated };
}
