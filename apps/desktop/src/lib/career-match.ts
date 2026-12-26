/** 只在本地对照两段输入。原句用于练习，不推断熟练程度或录用概率。 */
export type CareerFocus = {
  label: string;
  requirement: string;
  evidence: string | null;
  teamContext?: string;
  question: string;
  followUp: string;
  scenarioKey: string;
  scenarioTitle: string;
};

// 只使用专项训练。每行分别是标题、围绕本人经历的提问、没有直接引文时的假设题和追问。
const scenarios = {
  i03: ["解释一个专业项目", "你亲自解决了什么问题", "接到一项新任务，你打算从哪一步开始", "怎样向不熟悉这个领域的人说明这样做的价值"],
  i04: ["面对团队意见冲突", "当时你和同事在哪一点上意见不同", "如果同事有不同意见，你会先了解什么", "你会用什么依据让双方作出决定"],
  i05: ["信息不全的优先级题", "信息还不齐时，你怎么决定先做什么", "如果几件急事同时出现，你会先核实什么", "哪个新信息会让你调整顺序"],
  i06: ["项目答疑与数据反例", "你依据什么材料得出结论", "如果需要验证一个判断，你会先找什么证据", "如果另一份记录得出相反结论，你会先核对什么"],
  i07: ["宣讲会临时换场", "你是怎样确认谁负责通知到场人员的", "宣讲会临时换场，你会先找谁核实", "谁在什么时间前确认所有人都收到了通知"],
  i08: ["版本提测遇到阻塞", "你是怎样跟进提测阻塞的", "拿到无法开始测试的版本，你会怎么处理", "下一步由谁在什么时间前确认可以恢复测试"],
  i09: ["借阅自助机为何闲置", "你怎样确认用户真正遇到了什么困难", "如果很少有人用自助机，你会怎样了解原因", "如果用户说法和操作记录不同，你会怎样继续核实"],
  p03: ["接手交接不完整的任务", "你如何确认自己接手的工作范围", "交接资料不全时，你准备先补齐什么", "怎样让下一位接手人检查你的工作是否完整"],
  p04: ["新人进度出现风险", "你怎么发现并处理进度风险", "如果新人迟迟没有进展，你准备怎样了解情况", "下一次跟进时，你会用什么来确认进展"],
  p05: ["数据不支持当前方案", "你怎样判断原方案是否值得继续", "如果第一批结果不理想，你会怎么排查", "出现什么信号时你会停止或调整方案"],
  p06: ["跨团队争论交付标准", "不同团队各自在意什么，你是怎样协调的", "如果双方对完成标准有分歧，你会怎么办", "怎样把达成的共识变成可检查的交付条件"],
  c03: ["处理交付范围变更", "你如何确定哪些变更可以接受", "客户临时增加要求时，你会怎样确认范围", "如果预算不变，你会怎样解释需要延后的部分"],
  c04: ["回应不满意反馈", "面对客户的不满，你先核实了哪件事", "客户说效果不理想时，你会怎样回应", "你会先向客户核实哪些情况，再约定怎样反馈"],
  c05: ["解释技术取舍", "你当时为什么选择这个方案", "如果客户需要你推荐一种做法，你会如何比较方案", "如果换一种做法，成本和风险会有什么变化"],
  c06: ["核对试用验收", "你用什么标准判断结果能否交付", "双方对结果是否达标有分歧时，你会如何核查", "你会把哪些内容写入验收清单，交给谁确认"],
  c07: ["门店培训临时改版", "你是怎样结合现场反馈调整培训的", "门店临时缩短了培训时间，你会先问什么", "如果客户又提出了新限制，你会怎样调整原安排"],
} as const;
type Scenario = keyof typeof scenarios;

// 同义词只合并明确的别名。短语中提到数据库、语言或工具，不能反推另一门技能。
const skills: Array<[Scenario, string, ...string[]]> = [
  ["i03", "Python"], ["i03", "Java"], ["i03", "JavaScript", "JS"], ["i03", "TypeScript", "TS"],
  ["i03", "C++"], ["i03", "C#"], ["i03", ".NET"], ["i03", "Go", "Golang"], ["i03", "Rust"],
  ["i03", "React", "React.js"], ["i03", "Vue", "Vue.js"], ["i03", "Node.js", "NodeJS"],
  ["i03", "Spring Boot", "SpringBoot"], ["i03", "MySQL"], ["i03", "PostgreSQL"], ["i03", "Linux"],
  ["i03", "Docker"], ["i03", "Kubernetes", "K8s"], ["i03", "Git"], ["i03", "Figma"],
  ["i03", "Photoshop"], ["i03", "AutoCAD"], ["i03", "文案撰写", "文案写作", "copywriting"],
  ["i03", "活动策划"], ["i03", "内容运营"], ["i03", "用户运营"], ["i03", "产品设计"],
  ["i03", "英语", "英文", "English"], ["i03", "招聘管理"], ["i03", "营销策划"],
  ["i04", "团队协作", "团队合作", "teamwork"], ["i04", "冲突管理", "冲突处理", "conflict resolution"],
  ["i05", "优先级管理", "优先级排序", "prioritization"], ["i05", "项目管理", "project management"],
  ["i05", "资源调度"], ["i05", "库存管理"], ["i05", "采购管理"], ["i05", "需求分析", "需求调研"],
  ["i06", "数据分析", "data analysis", "data analytics"], ["i06", "数据清洗"], ["i06", "市场调研", "市场调查"],
  ["i06", "用户研究", "用户调研", "user research"], ["i06", "财务分析"], ["i06", "数据可视化"],
  ["i06", "财务报表"], ["i06", "成本核算"], ["i06", "税务申报"],
  ["i06", "Excel"], ["i06", "SQL"], ["i06", "Power BI", "PowerBI"], ["i06", "Tableau"],
  ["i07", "招聘宣讲", "宣讲会组织", "组织宣讲会"],
  ["i08", "版本提测"], ["i08", "软件测试", "software testing"],
  ["i09", "用户访谈", "user interviews"], ["i09", "可用性测试", "usability testing"],
  ["p03", "任务交接", "工作交接", "项目交接"], ["p03", "文档管理"], ["p03", "档案管理"],
  ["p04", "员工培训", "新人培训", "新人带教"], ["p04", "进度管理", "进度跟踪"], ["p04", "风险管理"],
  ["p05", "A/B 测试", "A/B测试", "A/B testing", "AB测试"], ["p05", "效果评估"], ["p05", "成本控制"],
  ["p06", "跨部门沟通", "跨部门协作", "跨团队合作", "跨团队协作", "跨团队沟通", "cross-functional collaboration"],
  ["c03", "需求变更", "范围变更"], ["c03", "商务谈判", "商务洽谈"], ["c03", "合同管理"],
  ["c04", "客户投诉处理", "处理客户投诉", "处理客诉", "客诉处理", "投诉处理", "complaint handling"],
  ["c04", "客户服务", "客户支持", "customer service", "customer support"], ["c04", "客户沟通", "与客户沟通"],
  ["c04", "电话销售"], ["c04", "销售"],
  ["c05", "技术方案选型", "技术选型"], ["c05", "方案对比"], ["c05", "方案设计"],
  ["c07", "门店培训"], ["c07", "客户培训"],
  ["c06", "验收标准", "项目验收", "交付验收"], ["c06", "质量管理", "质量控制", "质量检验", "quality control"],
];

type Skill = { scenario: Scenario; label: string; pattern: RegExp };
type Hit = Skill & { offset: number; length: number };

function patternFor(names: string[]): RegExp {
  const terms = names.map((name) => {
    const escaped = name.replace(/[.*+?^$(){}|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
    const start = /^[A-Za-z0-9.]/.test(name) ? "(?<![a-z0-9_+#])" : "";
    const end = /[A-Za-z0-9+#]$/.test(name) ? "(?![a-z0-9_+#])" : "";
    return start + escaped + end;
  });
  return new RegExp(terms.join("|"), "i");
}

const known: Skill[] = skills.map(([scenario, label, ...aliases]) => ({
  label, scenario, pattern: patternFor([label, ...aliases].sort((a, b) => b.length - a.length)),
}));
const aliases = new Set(skills.flatMap(([, ...terms]) => terms.map((term) => term.toLowerCase())));

// 删除整段联系方式，保留左右各自的原文。英文句号不能拆开 Node.js、.NET 或数字。
const contact = /(?:联系方式|联系人|联系电话|电话|手机|邮箱|微信号?|地址|姓名|身份证号?|QQ|tel|phone|e-?mail|wechat)\s*[:：]\s*[^，,。；;\n]+|https?:\/\/[^\s，,。；;]+|[\w.+-]+@[\w.-]+|\+?\d(?:[\d -]{6,}\d)/gi;
const heading = /^(?:[\s•·*#－-]|\d{1,2}[.、)）]\s*)+|^(?:岗位职责|工作内容|任职要求|任职资格|技能要求|专业技能|核心技能|岗位要求|技能|要求|(?:required )?skills?|must have|requirements?)\s*[:：]\s*/i;
const filler = /^(?:岗位|公司|职位|招聘|福利|团队介绍|工作内容|工作职责|职责|职位描述|工作要求|简历|工作经历|项目经历|经验|能力|专业|技能|工作|其他|工具|相关|不限|preferred|requirements?|skills?)$|招聘信息|学历|本科|大专|硕士|毕业生|工作年限|薪资|待遇|五险|双休|吃苦耐劳|热爱|积极|责任心|认真负责|学习能力|沟通能力|抗压|良好|踏实|上进|敬业|性格|优先考虑|优秀的|热情|团队精神|经验丰富|服从安排|福利|联系方式|工作地点|应届|years? of experience|bachelor|degree|salary|motivated|hard.?working/i;

const excerptLimit = 58;
const quantity = /\d+(?:\.\d+)?\s*(?:[%％倍万条人项]|个百分点|毫秒|秒|分钟|小时)/;
// 仅接续独立的量化结果。整段匹配可排除新动作、其他主体、否定和附加说明。
const metric = /(?:订单|数据|处理|查询|响应|整体|人工)?(?:错误率|差错率|出错率|重复率|准确率|正确率|通过率|转化率|满意度|效率|耗时|用时|时长|时间|成本|工时|延迟|速度)/;
const change = /(?:降低|提升|下降|上升|提高|增长|增加|减少|缩短|节省|达到|降至|升至)(?:了|至|到)?/;
const resultClause = new RegExp(
  `^(?:(?:使|将|把)?${metric.source}\\s*(?:[从由]\\s*${quantity.source}\\s*)?${change.source}|`
  + `${change.source}${metric.source}|`
  + "(?:reducing|reduced|improving|improved) (?:errors|costs|accuracy|efficiency|latency) by)"
  + `约?\\s*${quantity.source}$`, "i",
);

type Actor = "self" | "shared" | "team" | "other";
type Clause = { text: string; actor: Exclude<Actor, "other"> };

const teammate = /同事|他人|别人|同学|队友|组员|他们|她们/;
const group = /团队|项目组|小组/;
const operator = /(?:们)?(?:在.{1,8}?|独立|单独|共同|一起|主要|亲自|熟练|曾|来|也)?(?:负责|完成|用|使用|运用|通过|主导|处理|开发|核对|整理|清洗|编写|设计|优化|分析|操作|维护|部署)/;
const otherActor = new RegExp(`(?<![向给为])(?:${teammate.source})${operator.source}|\\b(?:colleagues?|teammates?) (?:used|handled|developed)\\b`, "i");
const teamActor = new RegExp(`我们|我方|(?:${group.source})${operator.source}|\\b(?:we|our team)\\b`, "i");
const partner = `(?:${teammate.source}|${group.source})`;
const shared = new RegExp(`(?:我|本人)[和与跟同].{0,5}${partner}|${partner}[和与跟同](?:我(?!们)|本人)`);
const observing = new RegExp(`(?:看到|看见|听说|听到|旁观|观看|观察|目睹).{0,6}${partner}`);

/** 只判断明确的主语。省略主语的并列分句沿用前文，换句后重新判断。 */
export function contributionActor(text: string): Actor | undefined {
  if (observing.test(text)) return "other";
  if (shared.test(text)) return "shared";
  if (otherActor.test(text)) return "other";
  if (/我(?!们|方|司|的|所在)|本人|\bI\b/i.test(text)) return "self";
  if (teamActor.test(text)) return "team";
}

function clauses(text: string, resume = false): Clause[] {
  const result: Clause[] = [];
  for (const sentence of text.replace(contact, "\n")
    .split(/[\n\r。！？；;!?]+|[.](?=\s|$)|但是|不过|而是|然而|但(?!凡)|\b(?:but|however)\b/i)) {
    let excluded = false;
    let actor: Actor = "self";
    const parts = sentence.split(/([，,])/);
    for (let i = 0; i < parts.length; i += 2) {
      const raw = parts[i].trimStart().replace(heading, "").replace(heading, "").trimStart();
      const part = raw.trimEnd();
      if (!part || /^(?:联系(?:电话|方式|人)|电话|手机|微信号?|邮箱|电子邮件|地址|姓名|phone|email|wechat|tel|qq)(?:\s|$)/i.test(part)) continue;
      // “想学 Python，SQL 和 Excel”中的意愿延续到整个枚举。新的明确动作可以结束该范围。
      if (resume) actor = contributionActor(part) ?? actor;
      if (negative.test(part) || (resume && aspiration.test(part))) excluded = true;
      else if (action.test(part) || ability.test(part)) excluded = false;
      if (excluded || actor === "other") continue;
      const next = parts[i + 2]?.trimEnd();
      if (resume && next && raw.length + 1 + next.length <= excerptLimit && action.test(part) && resultClause.test(next.trimStart())) {
        result.push({ text: raw + parts[i + 1] + next, actor });
        i += 2;
      } else {
        result.push({ text: part, actor });
      }
    }
  }
  return result;
}

const negative = /没有|没(?:经验|做过|学过)|[没未](?:亲自|直接|独立)?(?:负责|参与|操作|接触|使用|用)|未曾|从未|未掌握|尚未|并未|不(?:太|够|是很)?(?:熟|懂|擅长|会|能|了解|掌握|具备|涉及|使用|负责|精通|要求|需要)|无需|无须|无.{0,12}经验|零基础|非本人|由(?:同事|他人|别人)负责|(?:仅|只)(?:是)?(?:看过|听过)|\b(?:no|not|never|without|lack(?:ing)?|unfamiliar|haven't|didn't)\b/i;
const aspiration = /希望|想学|意愿|计划(?:学习|自学|掌握|接触)|准备(?:学习|自学|掌握)|有意|拟学习|期待|愿意|打算|想要|求职意向|期望|正在(?:自)?学|学习中|自学中|感兴趣|目标岗位|\b(?:willing|want|wish|hope|plan|eager|aim|aspire|interested|learning|looking forward)\b/i;
const action = /独立|本人|负责|主导|曾经|参与|完成|制作|设计|创建|实现|撰写|我用|搭建|操作|开发|编写|编制|维护|落地|核对|推动|处理|优化|分析了|提升|降低|增长|梳理|整理|汇总|统计|筛选|清洗|核算|追踪|复盘|生成|编排|部署|交付|解决|标注|绘制|培训了|\b(?:built|led|implemented|created|delivered|designed|improved|used|managed|developed|analyzed|compiled|prepared|organized|deployed)\b/i;
const ability = /使用|运用|应用|熟悉|熟练|掌握|精通|具备|擅长|实践|经验|技能|工具|我会|能用|\b(?:using|skills?|experience|proficient|familiar|knowledge|expert)\b/i;

function locate(skill: Skill, text: string): Hit | null {
  const found = skill.pattern.exec(text);
  if (!found || (skill.label === "Go" && /^go$/i.test(found[0]) && /\bgo[-\s]+(?:to|on|for|ahead|through|live|back|out)\b/i.test(text))) return null;
  return { ...skill, offset: found.index, length: found[0].length };
}

function customSkill(part: string, listed: boolean): string | null {
  // 词表外技能来自招聘方写出的名词短语，不按任意公共子串拼接“技能”。
  const lead = /^(?:需要|要求|能够|可以|应当|必须|能|可|需)?(?:独立)?(?:熟练|灵活)?(?:掌握|使用|运用|操作|具备|拥有|有|独立完成|完成|精通|了解|熟悉|擅长|负责|从事|胜任|会用|会|能用|能做|熟练|proficient in |experience (?:with|in) |knowledge of |familiar with |expertise in |ability to )\s*/i;
  const tail = /(?:的)?(?:相关)?(?:工作)?(?:实操|操作|项目|实践)?(?:经验(?:者?优先)?|技能|能力|技术|证书|优先|熟练| experience| skills?)$/i;
  const label = part.replace(lead, "").replace(tail, "").trim()
    .replace(/^([A-Za-z][A-Za-z\d.+/#-]+)\s*(?:开发|编程|建模|操作|设计|系统)$/, "$1");
  if (label.length < 2 || label.length > 30 || filler.test(label) || /[:：=<>@]/.test(label)) return null;
  if (/扎实|承受压力|性格|责任感|表达能力|能力强|吃苦|沟通$|协作$|go-to-market|^communicate$/i.test(label)) return null;
  if (/^[\u3400-\u9fff]{2,12}$/.test(label)) {
    if (/^(?:对|向|能够|具有|要求|须|需要|我们|你|可|应|岗位|日常|相关|参与|协助)|以及|较强|专业优先|相关工作|者优先|基本功|优先$/.test(label)) return null;
    return listed || label !== part || label.length <= 7 ? label : null;
  }
  if (!/^[A-Za-z][A-Za-z0-9+#./-]*(?: [A-Za-z0-9][A-Za-z0-9+#./-]*){0,3}$/.test(label)) return null;
  if (/\b(?:company|candidate|required|preferred|ability|skills?|work|must|experience|team|job|have|excellent|strong|good|responsible|tools?)\b/i.test(label)) return null;
  return listed || label !== part || /[A-Z]/.test(label) ? label : null;
}

function jobSkills(text: string): Hit[] {
  const hits = known.map((skill) => locate(skill, text)).filter((hit): hit is Hit => !!hit);
  const parts = text.split(/、|以及|及|与|和|或|\s+(?:and|or)\s+/i);
  let start = 0;
  for (const raw of parts) {
    const offset = text.indexOf(raw, start);
    start = offset + raw.length;
    if (hits.some((hit) => hit.offset < start && hit.offset + hit.length > offset)) continue;
    const label = customSkill(raw.trim(), parts.length > 1);
    if (!label || aliases.has(label.toLowerCase())) continue;
    hits.push({ label, scenario: "i03", pattern: patternFor([label]), offset: text.indexOf(label, offset), length: label.length });
  }
  return hits.sort((a, b) => a.offset - b.offset || b.length - a.length)
    .filter((hit, i, all) => !i || hit.offset >= all[i - 1].offset + all[i - 1].length);
}

/** 截取连续原文，长句从命中点附近截取，不改写原始内容。 */
function excerpt(text: string, hit: Hit): string {
  const start = Math.max(0, Math.min(hit.offset - 18, text.length - excerptLimit));
  return text.slice(start, start + excerptLimit).trim();
}

const priority = { team: 0, shared: 1, self: 2 };

function evidenceFor(skill: Skill, resume: Clause[]) {
  let best: { quote: string; actor: Clause["actor"]; rank: number } | null = null;
  for (const { text: part, actor } of resume) {
    const hit = locate(skill, part);
    if (!hit) continue;
    const list = part.length === hit.length || (/、|[与和]|\band\b/i.test(part) && part.length < 48);
    const quote = excerpt(part, hit);
    const rank = action.test(part) ? (quantity.test(quote) ? 4 : 3) : ability.test(part) ? 2 : list ? 1 : 0;
    if (!rank) continue;
    // 先按归属选择，再在同类引文中比较操作与量化结果。
    if (!best || priority[actor] > priority[best.actor] || (actor === best.actor && rank > best.rank)) {
      best = { quote, actor, rank };
    }
  }
  return best;
}

function trainingFocus(hit: Hit, requirement: string, answers: Clause[]): CareerFocus {
  const { label, scenario: scenarioKey } = hit;
  const [scenarioTitle, past, hypothetical, probe] = scenarios[scenarioKey];
  const focus = { label, requirement, scenarioKey, scenarioTitle };
  const intro = "岗位提到「" + requirement + "」。";
  const chosen = evidenceFor(hit, answers);
  if (chosen?.actor === "team") {
    const teamContext = chosen.quote;
    const question = intro + "简历中提到「" + teamContext + "」。围绕" + label + "，你本人是否参与，具体做了什么？";
    const followUp = quantity.test(teamContext)
      ? "这个数字的统计口径是什么？结合团队分工，哪些变化与你负责的工作有关？"
      : "团队如何分工？哪些步骤由你负责，哪些由其他成员完成？";
    return { ...focus, evidence: null, teamContext, question, followUp };
  }
  const evidence = chosen?.quote ?? null;
  const question = evidence
    ? intro + "你在简历里写了「" + evidence + "」。围绕" + label + "，"
      + (action.test(evidence) ? past : "你会选哪个真实任务或学习练习来说明自己的做法") + "？"
    : intro + "以" + label + "为例，" + hypothetical + "？";
  const followUp = evidence && quantity.test(evidence)
    ? "你提到的数字是按什么口径统计的，怎样核实其中与你的工作有关的部分？"
    : evidence && (chosen?.actor === "shared" || /协作|合作|协同/.test(evidence))
      ? "在这次合作中，哪一项工作是你独立完成的，又是怎样交给下一位同事的？"
      : "具体到" + label + "，" + probe + "？";
  return { ...focus, evidence, question, followUp };
}

export function matchCareer(resume: string, job: string): CareerFocus[] {
  const answers = clauses(resume, true);
  const found = new Set<string>();
  const results: CareerFocus[] = [];
  for (const { text: line } of clauses(job)) {
    for (const hit of jobSkills(line)) {
      const key = hit.label.toLowerCase();
      if (found.has(key)) continue;
      found.add(key);
      results.push(trainingFocus(hit, excerpt(line, hit), answers));
      if (results.length === 8) return results;
    }
  }
  return results;
}
