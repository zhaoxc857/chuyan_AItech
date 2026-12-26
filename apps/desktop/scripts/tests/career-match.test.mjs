import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

const { matchCareer } = createSourceLoader()("lib/career-match.ts");
const byLabel = (rows, label) => {
  const found = rows.find((item) => item.label === label);
  assert.ok(found, `未识别 ${label}，实际为 ${rows.map((r) => r.label).join("、")}`);
  return found;
};

test("岗位提取对照简历原句，有具体操作时优先于技能清单，未提及只引导举例", () => {
  const job = "岗位职责：熟悉 Python；熟练使用 SQL 处理数据。负责客户投诉处理。";
  const resume = "技能：Python、Excel。项目：我用 Python 开发了库存管理工具。尚未接触 SQL。";
  const rows = matchCareer(resume, job);
  assert.equal(rows.length, 3);
  const python = byLabel(rows, "Python");
  assert.match(python.evidence, /库存管理工具/);
  assert.match(python.question, /库存管理工具/);
  assert.match(python.question, /Python/);
  assert.equal(byLabel(rows, "SQL").evidence, null);
  const complaint = byLabel(rows, "客户投诉处理");
  assert.equal(complaint.evidence, null);
  assert.equal(complaint.scenarioKey, "c04");
  assert.match(complaint.question, /客户投诉/);
  assert.doesNotMatch(complaint.question + complaint.followUp, /没有能力|缺少|不具备|欠缺|未掌握|短板/);
  for (const row of rows) {
    assert.ok(row.requirement && job.includes(row.requirement));
    assert.ok(row.evidence === null || resume.includes(row.evidence));
    assert.ok(row.question.endsWith("？") && row.followUp.endsWith("？"));
    assert.notEqual(row.question, row.followUp);
  }
});

test("中英文和带符号的技能按完整词匹配，不把 JavaScript、MySQL、ReactNative 误认成其他技能", () => {
  const job = "技能：Java、JavaScript、SQL、React、C++、C#、Power BI、Node.js。";
  const resume = "使用JavaScript编写组件。维护 MySQL 数据库，熟悉 ReactNative。C++开发经验。用 Power BI 和 node.JS 做项目。";
  const rows = matchCareer(resume, job);
  for (const label of ["Java", "SQL", "React", "C#"]) assert.equal(byLabel(rows, label).evidence, null);
  for (const label of ["JavaScript", "C++", "Power BI", "Node.js"]) assert.ok(byLabel(rows, label).evidence);
  assert.equal(rows.length, 8);
});

test("意愿、否定、正在学习、只看过文档或他人负责不算本人经历，转折后独立判断", () => {
  const job = "熟练使用 Python、SQL、Excel、Java、Figma、Docker、Tableau、Git";
  const resume = [
    "希望学习 Python 和 SQL。",
    "不了解 Java，也没有用过 Figma，但用 Excel 制作了预算表。",
    "Docker 还在学习中。Tableau 由同事负责。我只看过 Git 的教程。",
  ].join("\n");
  const rows = matchCareer(resume, job);
  for (const label of ["Python", "SQL", "Java", "Figma", "Docker", "Tableau", "Git"]) {
    assert.equal(byLabel(rows, label).evidence, null, label);
  }
  assert.match(byLabel(rows, "Excel").evidence, /预算表/);
});

test("技能意愿和否定同样适用于英文，岗位明确不要求的项目不出题", () => {
  const job = "Must have: Power BI, Tableau, Python and SQL. Docker is not required. 不要求 Java 经验。";
  const resume = "No experience with Tableau or SQL. Eager to learn Power BI. Built reporting tools using Python.";
  const rows = matchCareer(resume, job);
  assert.deepEqual(rows.map((r) => r.label), ["Power BI", "Tableau", "Python", "SQL"]);
  for (const label of ["Power BI", "Tableau", "SQL"]) assert.equal(byLabel(rows, label).evidence, null);
  assert.match(byLabel(rows, "Python").evidence, /reporting tools/);
});

test("否定或意愿涵盖后续枚举，明确转折后恢复；Go 不能匹配英文动词", () => {
  const rows = matchCareer("希望学习 Python，Excel 和 Java。对 SQL 没经验，但使用 Docker 部署服务。Go to market.", "Python、Java、Excel、SQL、Docker、Go");
  for (const label of ["Python", "Excel", "Java", "SQL", "Go"]) assert.equal(byLabel(rows, label).evidence, null);
  assert.match(byLabel(rows, "Docker").evidence, /部署/);
  assert.deepEqual(matchCareer("", "Go-to-market strategy. 有扎实的基础，能承受压力。"), []);
});

test("自定义工具与非技术任职要求中的动词不混入技能名", () => {
  const rows = matchCareer("使用 VHDL 设计模块。编制财务报表，核对本月收支。", "工作内容：编制财务报表、税务申报。具备 VHDL 开发经验。");
  assert.match(byLabel(rows, "财务报表").evidence, /编制/);
  assert.match(byLabel(rows, "VHDL").evidence, /设计/);
  assert.equal(byLabel(rows, "税务申报").evidence, null);
});

test("复合岗位要求分别核对同一次经历里的 SQL 和 Excel，不推断未写出的技能", () => {
  const rows = matchCareer("使用 SQL 核对订单数据，通过 Excel 整理每周退款原因。", "熟练使用 SQL、Excel 进行数据分析");
  assert.equal(byLabel(rows, "SQL").evidence, "使用 SQL 核对订单数据");
  assert.equal(byLabel(rows, "Excel").evidence, "通过 Excel 整理每周退款原因");
  assert.equal(byLabel(rows, "数据分析").evidence, null);
});

test("紧随操作的量化结果保留原标点、空格和小数，追问数字依据", () => {
  for (const quote of [
    "我用 SQL 清洗订单，错误率降低30%",
    "使用 SQL 清洗订单 ,  数据准确率提高了 3.5％",
    "我用 SQL 清洗订单，降低错误率约30%",
    "我用 SQL 清洗订单，准确率提高了约2个百分点",
    "我用 SQL 优化查询，耗时从 1.5 秒降至 0.2 秒",
    "I used SQL to clean orders, reducing errors by 30%",
  ]) {
    const sql = byLabel(matchCareer(`• ${quote}，电话：13812345678。`, "熟悉 SQL"), "SQL");
    assert.equal(sql.evidence, quote);
    assert.ok(sql.question.includes(quote));
    assert.match(sql.followUp, /口径/);
    assert.doesNotMatch(JSON.stringify(sql), /电话|13812345678/);
  }
});

test("不把其他主体、意愿、否定、联系方式或无关数字拼进技能证据", () => {
  const action = "我用 SQL 清洗订单";
  for (const tail of [
    "，同事将错误率降低30%", "，错误率没有降低30%", "，计划把错误率降低30%",
    "，错误率降低30%由同事负责", "，薪资增长30%", "，带领团队10人",
    "，通过 Excel 将错误率降低30%", "，电话：13812345678，错误率降低30%",
    "，联系人 赵某，错误率降低30%", "。错误率降低30%", "；错误率降低30%",
  ]) {
    const sql = byLabel(matchCareer(action + tail, "熟悉 SQL"), "SQL");
    assert.equal(sql.evidence, action, tail);
    assert.doesNotMatch(sql.followUp, /口径/);
  }
  for (const lead of ["我没有使用", "我没负责", "我未参与", "同事用", "由同事使用"]) {
    const rows = matchCareer(`${lead} SQL 清洗订单，错误率降低30%。`, "熟悉 SQL");
    assert.equal(byLabel(rows, "SQL").evidence, null, lead);
  }
  const shared = "同事和我用 SQL 清洗订单，错误率降低30%";
  assert.equal(byLabel(matchCareer(shared, "熟悉 SQL"), "SQL").evidence, shared);
});

test("本人操作优先于团队量化成果，团队数字不带进本人追问", () => {
  const mine = "我用 SQL 核对明细";
  const team = "团队使用 SQL 清洗订单，错误率降低30%";
  for (const resume of [mine + "。" + team, team + "。" + mine, team + "，" + mine]) {
    const sql = byLabel(matchCareer(resume, "熟悉 SQL"), "SQL");
    assert.equal(sql.evidence, mine);
    assert.doesNotMatch(sql.question + sql.followUp, /30%|口径/);
    assert.equal(sql.teamContext, undefined);
  }
});

test("团队操作作为单独线索核对个人分工，不计入直接依据", () => {
  for (const quote of [
    "我们使用 SQL 清洗订单", "项目组使用 SQL 核对库存", "团队用 SQL 清洗订单，错误率降低30%",
    "团队在本季度使用 SQL 核对了库存", "我所在的团队通过 SQL 整理了报表",
  ]) {
    const sql = byLabel(matchCareer(`${quote}，我只负责整理访谈记录。`, "熟悉 SQL"), "SQL");
    assert.equal(sql.evidence, null);
    assert.equal(sql.teamContext, quote);
    assert.ok(sql.question.includes(quote));
    assert.ok(sql.question.endsWith("？"));
    assert.match(sql.question, /本人|你自己|你个人/);
    assert.match(sql.followUp, /分工|负责|独立/);
    if (quote.includes("%")) assert.match(sql.followUp, /口径/);
  }
});

test("同事操作、旁观和否定不会变成本人操作或团队线索，换句或换人后重新判断", () => {
  for (const other of [
    "后端同事用 SQL 清洗订单，我只负责确认字段",
    "项目中由同事使用 SQL 清洗订单，我只做需求访谈",
    "SQL 由后端同事负责",
    "我看到同事使用 SQL 核对订单",
    "同事负责数据处理，使用 SQL 清洗订单",
    "我并未亲自使用 SQL 清洗订单",
    "我没亲自使用 SQL",
    "我们未亲自操作 SQL",
    "同事也用 SQL 核对了订单，错误率下降10%",
    "团队没有使用 SQL 清洗订单",
  ]) {
    const sql = byLabel(matchCareer(other, "熟悉 SQL"), "SQL");
    assert.equal(sql.evidence, null, other);
    assert.equal(sql.teamContext, undefined, other);
    const mine = "本人使用 SQL 核对明细";
    assert.equal(byLabel(matchCareer(other + "。" + mine, "熟悉 SQL"), "SQL").evidence, mine);
  }
  const rows = matchCareer("后端同事用 SQL 清洗订单，我用 Excel 核对团队报表。", "SQL、Excel");
  assert.equal(byLabel(rows, "SQL").evidence, null);
  assert.equal(byLabel(rows, "Excel").evidence, "我用 Excel 核对团队报表");
  assert.doesNotMatch(byLabel(rows, "Excel").followUp, /这次合作/);
});

test("为同事执行的工作和共同操作保留本人角色，纯团队并列操作不串入个人经历", () => {
  for (const quote of ["我向同事核对 SQL 数据", "我使用 SQL 给同事整理清单", "我和同事一起用 SQL 核对退款单"]) {
    assert.equal(byLabel(matchCareer(quote, "熟悉 SQL"), "SQL").evidence, quote);
  }
  const rows = matchCareer("团队使用 SQL 核对订单，通过 Excel 汇总数据。我用 Python 清洗数据。", "SQL、Excel、Python");
  assert.equal(byLabel(rows, "SQL").evidence, null);
  assert.equal(byLabel(rows, "Excel").evidence, null);
  assert.equal(byLabel(rows, "Excel").teamContext, "通过 Excel 汇总数据");
  assert.equal(byLabel(rows, "Python").evidence, "我用 Python 清洗数据");
});

test("同技能的多段操作优先引用带成果的一段，数值太远时不截取残缺的数字", () => {
  const example = "使用 SQL 清洗订单，错误率下降15%";
  const rows = matchCareer(`我用 SQL 整理退款清单。${example}。`, "熟悉 SQL");
  assert.equal(byLabel(rows, "SQL").evidence, example);
  const long = "我用 SQL 清洗订单" + "数据".repeat(20);
  const tail = "，错误率降低13.2%";
  const sql = byLabel(matchCareer(long + tail, "熟悉 SQL"), "SQL");
  assert.equal(sql.evidence, long);
  assert.doesNotMatch(sql.followUp, /口径/);
});

test("不依赖固定职业列表，支持纯自定义中文技能和少见英文工具", () => {
  const job = "熟练掌握古籍修复及漆器髹饰；具备植物标本压制经验。Proficient in QuPath and MicroStation.";
  const resume = "曾独立完成古籍修复。使用 QuPath 标注组织切片。计划自学漆器髹饰。";
  const rows = matchCareer(resume, job);
  for (const label of ["古籍修复", "QuPath"]) assert.match(byLabel(rows, label).evidence, new RegExp(label));
  for (const label of ["漆器髹饰", "植物标本压制", "MicroStation"]) assert.equal(byLabel(rows, label).evidence, null);
  assert.equal(rows.length, 5);
  assert.match(byLabel(rows, "古籍修复").question, /古籍修复/);
});

test("排除联系方式、福利、学历与空话，保留邻近的真实内容", () => {
  const job = "招聘信息\n本科及以上学历，工作认真负责，积极主动，抗压能力强。\n邮箱：java@example.com。联系电话 13812345678。\n熟练使用 Excel，联系人：赵某。";
  const resume = "联系方式：python@example.com\n我用 Excel 核对预算。电话：13512345678";
  const rows = matchCareer(resume, job);
  assert.deepEqual(rows.map((r) => r.label), ["Excel"]);
  assert.doesNotMatch(JSON.stringify(rows), /@|13812345678|13512345678|赵某/);
  assert.deepEqual(matchCareer("销售经验", "任职要求：积极向上、学习能力强、吃苦耐劳、良好的沟通能力。五险一金。"), []);
  assert.deepEqual(matchCareer("SQL", "  \n "), []);
  assert.equal(byLabel(matchCareer("", "掌握财务分析"), "财务分析").evidence, null);
});

test("岗位内重复要求和大小写别名不重复出题，条数、短摘有上限、结果可复现", () => {
  const job = "熟悉 Python、PYTHON、python、JavaScript、JS、SQL、Excel、Figma、Java、Docker、Tableau、Power BI。";
  const resume = "负责" + "项目的".repeat(55) + "Python 脚本开发" + "和后续维护".repeat(50);
  const rows = matchCareer(resume, job);
  assert.equal(rows.length, 8);
  assert.deepEqual(rows.map((r) => r.label), ["Python", "JavaScript", "SQL", "Excel", "Figma", "Java", "Docker", "Tableau"]);
  assert.deepEqual(rows, matchCareer(resume, job));
  assert.match(rows[0].evidence, /Python/);
  for (const row of rows) {
    assert.ok(row.requirement.length <= 80 && (row.evidence?.length ?? 0) <= 80);
    assert.ok(job.includes(row.requirement) && (!row.evidence || resume.includes(row.evidence)));
  }
});

test("生成真实非受控专项任务，覆盖专业项目、沟通、协商和交接类练习", () => {
  const root = new URL("../../../../content/", import.meta.url);
  const { packs } = JSON.parse(readFileSync(new URL("catalog.json", root), "utf8"));
  const scenarios = new Set();
  for (const job of [
    "Python、团队协作、优先级管理、数据分析、任务交接、员工培训、A/B 测试、跨部门沟通",
    "需求变更、客户投诉处理、技术方案选型、验收标准",
    "招聘宣讲、版本提测、用户访谈、门店培训",
  ]) {
    for (const row of matchCareer("", job)) {
      assert.match(row.scenarioKey, /^(?:i0[3-9]|c0[3-7]|p0[3-6])$/);
      const entry = packs.find((p) => p.stableKey === row.scenarioKey);
      assert.equal(entry.status, "published");
      const release = JSON.parse(readFileSync(new URL(entry.path, root), "utf8"));
      const source = new URL(entry.path, root);
      const scenario = JSON.parse(readFileSync(new URL(release.parts.scenario, source), "utf8"));
      assert.equal(row.scenarioTitle, scenario.title);
      scenarios.add(row.scenarioKey);
    }
  }
  assert.equal(scenarios.size, 16);
});

test("按岗位的具体要求推荐换场、提测、访谈和培训情境，同时保留原有带教推荐", () => {
  const job = "宣讲会组织、软件测试、可用性测试、客户培训、员工培训";
  const rows = matchCareer("我负责软件测试。我负责客户培训。", job);
  assert.deepEqual(rows.map((r) => r.scenarioKey), ["i07", "i08", "i09", "c07", "p04"]);
  assert.equal(rows[0].evidence, null);
  assert.match(rows[1].evidence, /软件测试/);
  assert.match(rows[2].followUp, /用户/);
  assert.match(rows[3].evidence, /客户培训/);
  assert.equal(rows[4].evidence, null);
});
