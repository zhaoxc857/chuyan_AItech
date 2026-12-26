import assert from "node:assert/strict";
import test from "node:test";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const FORBIDDEN_JUDGMENT_RE =
  /紧张|焦虑|不自信|自信不足|胆怯|性格|内向|外向|情绪不稳|缺乏能力|能力较弱|能力较强|胜任度|不胜任|录用概率|表现优秀|表现较差|已达标|未达标/;

function renderAcousticCard(acoustic, className) {
  const driver = createPageDriver();
  const load = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks },
    },
  });
  const { AcousticMetricsCard } = load("components/domain/AcousticMetricsCard.tsx");
  const tree = driver.render(() =>
    React.createElement(AcousticMetricsCard, { acoustic, className }),
  );
  return {
    tree,
    text: textContent(tree),
    actionNodes: findNodes(tree, (n) => n.props?.["data-acoustic-action"] === "true"),
    dlNodes: findNodes(tree, (n) => n.type === "dl"),
    section: findNodes(tree, (n) => n.type === "section")[0],
  };
}

test("AcousticMetricsCard：兼容 acoustic/className，保留原始指标、统计口径与不计分说明，并给出 1 条可执行练习动作", () => {
  const rendered = renderAcousticCard(
    {
      speechRateCharsPerMin: 208.5,
      pauseCount: 3,
      totalPauseSec: 2.1,
      meanPauseSec: 0.7,
      fillerWordCount: 2,
      fillerRate: 0.04,
      effectiveSpeechSec: 18.0,
      sampleCount: 3,
    },
    "mt-6 custom-acoustic",
  );

  assert.equal(rendered.section?.props.className, "mt-6 custom-acoustic");
  assert.match(rendered.text, /表达声学参考/);
  assert.match(rendered.text, /辅助参考 · 不计分/);
  assert.match(rendered.text, /不计入六维主分与任务综合分/);
  assert.match(rendered.text, /208\.5 字\/分/);
  assert.match(rendered.text, /18\.0 秒/);
  assert.match(rendered.text, /3 次/);
  assert.match(rendered.text, /2\.1 秒/);
  assert.match(rendered.text, /0\.70 秒/);
  assert.match(rendered.text, /2 次/);
  assert.match(rendered.text, /4\.0%/);
  assert.match(rendered.text, /3 轮/);
  assert.match(rendered.text, /口径说明/);

  assert.equal(rendered.dlNodes.length, 1);
  assert.equal(rendered.actionNodes.length, 1, "有效样本必须且只提供 1 条可执行练习动作");
  const actionText = textContent(rendered.actionNodes[0]);
  assert.ok(actionText.length >= 12, "练习动作应具体可执行");
  assert.doesNotMatch(actionText, FORBIDDEN_JUDGMENT_RE, "练习动作不得包含心理或胜任力结论");
});

test("包含模拟转写的汇总不能展示个人语速或给出语速建议", () => {
  const rendered = renderAcousticCard({
    effectiveSpeechSec: 0.2, speechRateCharsPerMin: 20700, sampleCount: 2,
    notice: "压缩音频；本次使用模拟转写，声学数据仅供演示。",
  });
  assert.match(rendered.text, /模拟转写.*不计入/s);
  assert.doesNotMatch(rendered.text, /字\/分|样本不足/);
  assert.equal(rendered.actionNodes.length, 0);
  assert.equal(rendered.dlNodes.length, 0);
});

test("AcousticMetricsCard：缺省 sampleCount 时不渲染统计轮次，仍提供 1 条可执行动作", () => {
  const rendered = renderAcousticCard({
    speechRateCharsPerMin: 196.0,
    pauseCount: 2,
    totalPauseSec: 1.4,
    meanPauseSec: 0.7,
    fillerWordCount: 1,
    fillerRate: 0.02,
    effectiveSpeechSec: 12.5,
  });

  assert.doesNotMatch(rendered.text, /统计轮次/);
  assert.match(rendered.text, /196\.0 字\/分/);
  assert.equal(rendered.actionNodes.length, 1);
  assert.doesNotMatch(textContent(rendered.actionNodes[0]), FORBIDDEN_JUDGMENT_RE);
});

test("AcousticMetricsCard：按语速、填充词、长停顿、连续无停顿等有效特征分别给出 1 条具体动作，且均不下心理/胜任力结论", () => {
  const profiles = [
    {
      name: "偏快语速",
      acoustic: {
        speechRateCharsPerMin: 285.0,
        pauseCount: 2,
        totalPauseSec: 1.0,
        meanPauseSec: 0.5,
        fillerWordCount: 1,
        fillerRate: 0.02,
        effectiveSpeechSec: 20.0,
        sampleCount: 2,
      },
      expectAction: /停|结论/,
    },
    {
      name: "高频填充词",
      acoustic: {
        speechRateCharsPerMin: 195.0,
        pauseCount: 2,
        totalPauseSec: 1.2,
        meanPauseSec: 0.6,
        fillerWordCount: 6,
        fillerRate: 0.11,
        effectiveSpeechSec: 19.0,
        sampleCount: 2,
      },
      expectAction: /停顿|短句|衔接词/,
    },
    {
      name: "较长平均停顿",
      acoustic: {
        speechRateCharsPerMin: 175.0,
        pauseCount: 3,
        totalPauseSec: 5.4,
        meanPauseSec: 1.8,
        fillerWordCount: 1,
        fillerRate: 0.02,
        effectiveSpeechSec: 20.0,
        sampleCount: 2,
      },
      expectAction: /结论|要点|衔接/,
    },
    {
      name: "长时间无停顿",
      acoustic: {
        speechRateCharsPerMin: 215.0,
        pauseCount: 0,
        totalPauseSec: 0,
        meanPauseSec: 0,
        fillerWordCount: 0,
        fillerRate: 0,
        effectiveSpeechSec: 24.0,
        sampleCount: 2,
      },
      expectAction: /先说结论|停一下|拆成/,
    },
    {
      name: "偏慢语速",
      acoustic: {
        speechRateCharsPerMin: 118.0,
        pauseCount: 2,
        totalPauseSec: 1.6,
        meanPauseSec: 0.8,
        fillerWordCount: 1,
        fillerRate: 0.02,
        effectiveSpeechSec: 22.0,
        sampleCount: 2,
      },
      expectAction: /结论|短句|连贯/,
    },
  ];

  for (const profile of profiles) {
    const rendered = renderAcousticCard(profile.acoustic);
    assert.equal(rendered.actionNodes.length, 1, `${profile.name} 应给出 1 条练习动作`);
    const actionText = textContent(rendered.actionNodes[0]);
    assert.match(actionText, profile.expectAction, `${profile.name} 动作应对应其节奏特征`);
    assert.doesNotMatch(actionText, FORBIDDEN_JUDGMENT_RE, `${profile.name} 不得下心理或胜任力结论`);
  }
});

test("AcousticMetricsCard：停顿检测降级时保留原 notice 与不计分说明，不误把 pauseCount=0 当作未停顿", () => {
  const rendered = renderAcousticCard({
    speechRateCharsPerMin: 205.0,
    pauseCount: 0,
    totalPauseSec: 0,
    meanPauseSec: 0,
    fillerWordCount: 1,
    fillerRate: 0.02,
    effectiveSpeechSec: 25.0,
    sampleCount: 2,
    notice: "当前音频为压缩格式，未执行本地 PCM 停顿检测，语速基于录音总时长估算。",
  });

  assert.match(rendered.text, /未执行本地 PCM 停顿检测/);
  const pauseMetrics = findNodes(rendered.tree, (n) => n.type === "dd").slice(2, 5);
  assert.deepEqual(pauseMetrics.map(textContent), ["—", "—", "—"], "未检测的停顿不能显示为零");
  assert.match(rendered.text, /不参与能力维度打分|不计入六维主分/);
  assert.equal(rendered.actionNodes.length, 1);
  const actionText = textContent(rendered.actionNodes[0]);
  assert.doesNotMatch(actionText, /拆成/, "停顿未检测时不应触发无停顿长句提示");
  assert.doesNotMatch(actionText, FORBIDDEN_JUDGMENT_RE);
});

test("AcousticMetricsCard：混合来源仍展示实际测得的非零停顿数据，并保留降级说明", () => {
  const rendered = renderAcousticCard({
    speechRateCharsPerMin: 200, effectiveSpeechSec: 18, sampleCount: 2,
    pauseCount: 1, totalPauseSec: 1.25, meanPauseSec: 1.25,
    notice: "当前音频未执行本地 PCM 停顿检测，语速基于录音时长估算。",
  });
  assert.match(rendered.text, /停顿次数1 次/);
  assert.match(rendered.text, /平均停顿1\.25 秒/);
  assert.match(rendered.text, /未执行本地 PCM 停顿检测/);
});

test("AcousticMetricsCard：非整数的次数与轮次不得四舍五入编造可用样本", () => {
  const sample = {
    speechRateCharsPerMin: 200, effectiveSpeechSec: 18, sampleCount: 2,
    pauseCount: 0.4, totalPauseSec: 1.25, meanPauseSec: 1.25, fillerWordCount: 2.5,
  };
  const rendered = renderAcousticCard(sample);
  assert.match(rendered.text, /停顿次数—/);
  assert.match(rendered.text, /填充词次数—/);
  const invalid = renderAcousticCard({ ...sample, sampleCount: 1.5 });
  assert.equal(invalid.actionNodes.length, 0);
  assert.equal(invalid.dlNodes.length, 0);
});

test("AcousticMetricsCard：无有效样本或损坏数值时不编造指标、不生成练习动作，并保留口径与不计分说明", () => {
  const invalidCases = [
    {
      name: "sampleCount 为 0",
      acoustic: {
        speechRateCharsPerMin: 200.0,
        pauseCount: 2,
        totalPauseSec: 1.0,
        meanPauseSec: 0.5,
        fillerWordCount: 1,
        fillerRate: 0.02,
        effectiveSpeechSec: 12.0,
        sampleCount: 0,
      },
    },
    {
      name: "有效发声时长为 0 且无语音能量",
      acoustic: {
        speechRateCharsPerMin: 0,
        pauseCount: 0,
        totalPauseSec: 0,
        meanPauseSec: 0,
        fillerWordCount: 0,
        fillerRate: 0,
        effectiveSpeechSec: 0,
        sampleCount: 1,
        notice: "录音中未检测到有效语音能量。",
      },
    },
    {
      name: "压缩格式缺少时长导致语速停顿不可用",
      acoustic: {
        speechRateCharsPerMin: 0,
        pauseCount: 0,
        totalPauseSec: 0,
        meanPauseSec: 0,
        fillerWordCount: 2,
        fillerRate: 0.05,
        effectiveSpeechSec: 0,
        sampleCount: 1,
        notice: "当前音频为压缩格式且未提供时长，停顿与语速指标不可用，仅统计填充词。",
      },
    },
    {
      name: "NaN 或负数异常值",
      acoustic: {
        speechRateCharsPerMin: Number.NaN,
        pauseCount: -1,
        totalPauseSec: Number.POSITIVE_INFINITY,
        meanPauseSec: Number.NaN,
        fillerWordCount: 0,
        fillerRate: -0.2,
        effectiveSpeechSec: -3,
        sampleCount: 1,
      },
    },
  ];

  for (const item of invalidCases) {
    const rendered = renderAcousticCard(item.acoustic);
    assert.equal(rendered.dlNodes.length, 0, `${item.name}：无有效样本时不得渲染编造的指标卡片`);
    assert.equal(rendered.actionNodes.length, 0, `${item.name}：无有效样本时不得生成练习动作`);
    assert.doesNotMatch(rendered.text, /字\/分|NaN|Infinity/, `${item.name}：不得输出编造语速或非法数值`);
    assert.match(rendered.text, /有效语音样本/);
    assert.match(rendered.text, /辅助参考 · 不计分/);
    assert.match(rendered.text, /口径说明/);
    if (item.acoustic.notice) {
      assert.ok(rendered.text.includes(item.acoustic.notice), `${item.name}：应保留原始 notice`);
    }
  }
});

test("AcousticMetricsCard：单字段异常时降级为短横线而非 NaN，其余有效字段正常展示", () => {
  const rendered = renderAcousticCard({
    speechRateCharsPerMin: 192.3,
    pauseCount: Number.NaN,
    totalPauseSec: -1,
    meanPauseSec: Number.POSITIVE_INFINITY,
    fillerWordCount: 2,
    fillerRate: 0.03,
    effectiveSpeechSec: 15.2,
    sampleCount: 2,
  });

  assert.equal(rendered.dlNodes.length, 1);
  assert.match(rendered.text, /192\.3 字\/分/);
  assert.match(rendered.text, /15\.2 秒/);
  assert.doesNotMatch(rendered.text, /NaN|Infinity|-1/);
  assert.match(rendered.text, /—/);
  assert.equal(rendered.actionNodes.length, 1);
});
